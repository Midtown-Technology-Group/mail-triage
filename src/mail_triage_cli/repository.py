from __future__ import annotations

import math
import time
from copy import copy
from datetime import timezone
from email.utils import parsedate_to_datetime
from urllib.parse import quote

import httpx
from mtg_microsoft_auth import GraphClient

from mail_triage_cli.models import MailItem

_BATCH_SIZE = 20
_MAX_RETRY_WAIT = 300


def _ids_with(outcomes: dict[str, str], state: str) -> list[str]:
    return [key for key, value in outcomes.items() if value == state]


class BatchInterrupted(Exception):
    """The usual (completed, failed) pair cannot describe a stopped batch."""

    def __init__(
        self, outcomes: dict[str, str], *, cancelled: bool = False, retry_after_seconds: int = 0
    ) -> None:
        super().__init__("Batch update incomplete")
        self.completed = _ids_with(outcomes, "completed")
        self.failed = _ids_with(outcomes, "failed")
        self.uncertain = _ids_with(outcomes, "uncertain")
        self.unattempted = _ids_with(outcomes, "unattempted")
        self.cancelled = cancelled
        self.retry_after_seconds = retry_after_seconds


def _batch_client(client):
    # GraphClient retries HTTP 429 independently of the per-item budget. Give
    # batch POSTs one attempt while sharing the auth app and cache with reads.
    if not isinstance(client, GraphClient):
        return client
    batch = copy(client)
    batch.auth_session = copy(client.auth_session)
    batch.auth_session.config = copy(client.auth_session.config)
    batch.auth_session.config.request_retry_count = 0
    return batch


def _batch_responses(payload) -> dict[str, dict]:
    # Only a unique response for this request ID can confirm a write.
    rows = payload.get("responses") if isinstance(payload, dict) else None
    if not isinstance(rows, list):
        return {}
    responses = {}
    for row in rows:
        if isinstance(row, dict):
            key = str(row.get("id"))
            responses[key] = row if key not in responses else {}
    return responses


def _retry_after(headers, fallback: int) -> int:
    if not isinstance(headers, dict):
        return fallback
    value = next((v for k, v in headers.items() if k.lower() == "retry-after"), None)
    if value is None:
        return fallback
    delay = str(value).strip()
    if delay.isascii() and delay.isdigit():
        try:
            return int(delay)
        except ValueError:  # More digits than Python can convert.
            return _MAX_RETRY_WAIT + 1
    try:
        deadline = parsedate_to_datetime(delay)
        if deadline.tzinfo is None:
            deadline = deadline.replace(tzinfo=timezone.utc)
        return max(0, math.ceil(deadline.timestamp() - time.time()))
    except (TypeError, ValueError, OverflowError, OSError):
        return fallback


def _rejected(status: int) -> bool:
    return 400 <= status < 500 and status != 408


def _record_batch(
    payload: dict, pending: list[str], outcomes: dict[str, str], fallback: int
) -> tuple[list[str], int]:
    """Leave missing, invalid or ambiguous responses uncertain."""
    responses = _batch_responses(payload)
    throttled = []
    wait = 0
    for index, message_id in enumerate(pending):
        response = responses.get(str(index), {})
        status = response.get("status")
        if not isinstance(status, int):
            continue
        if status in (200, 204):
            outcomes[message_id] = "completed"
        elif _rejected(status):
            outcomes[message_id] = "failed"
            if status == 429:
                throttled.append(message_id)
                wait = max(wait, _retry_after(response.get("headers"), fallback))
    if any(outcomes[key] == "uncertain" for key in pending):
        raise BatchInterrupted(outcomes, retry_after_seconds=wait)
    return throttled, wait


class MailRepository:
    def __init__(self, client) -> None:
        self.client = client

    def list_messages(self, limit: int, unread_only: bool = False, folder: str = "inbox", mailbox: str = "me") -> list[MailItem]:
        page_size = min(limit, 100)
        params = {
            "$top": page_size,
            "$orderby": "receivedDateTime desc",
            "$select": "id,subject,from,receivedDateTime,isRead,importance,webLink",
        }
        if unread_only:
            params["$filter"] = "isRead eq false"

        # Graph may return a short page even when more matches exist.
        payload = self.client.get_all(
            f"{self._mailbox_path(mailbox)}/mailFolders/{quote(folder, safe='')}/messages",
            params=params,
            max_items=limit,
        )
        rows = payload.get("value", [])[:limit]

        items = []
        for row in rows:
            sender = (row.get("from") or {}).get("emailAddress") or {}
            items.append(
                MailItem(
                    id=row["id"],
                    subject=row.get("subject") or "(no subject)",
                    sender=sender.get("name") or sender.get("address") or "Unknown",
                    sender_address=sender.get("address") or "",
                    mailbox=mailbox,
                    received_at=row.get("receivedDateTime") or "",
                    is_read=bool(row.get("isRead", False)),
                    importance=row.get("importance") or "normal",
                    web_link=row.get("webLink"),
                )
            )
        return items

    def mark_read(self, ids: list[str], mailbox: str = "me", is_read: bool = True) -> int:
        for message_id in ids:
            self.client.patch(
                f"{self._mailbox_path(mailbox)}/messages/{quote(message_id, safe='')}",
                {"isRead": is_read},
            )
        return len(ids)

    def mark_read_batched(
        self,
        ids: list[str],
        mailbox: str = "me",
        is_read: bool = True,
        max_attempts: int = 3,
    ) -> tuple[list[str], list[str]]:
        """Return completed and rejected IDs, or raise BatchInterrupted with the stopped run's receipt."""
        client = _batch_client(self.client)
        outcomes = dict.fromkeys(ids, "unattempted")
        selection = list(outcomes)
        deadline = None
        try:
            for offset in range(0, len(selection), _BATCH_SIZE):
                pending = selection[offset : offset + _BATCH_SIZE]
                wait = 0
                for attempt in range(max_attempts):
                    pending, wait = self._submit_batch(
                        client, pending, mailbox, is_read, outcomes, 2**attempt
                    )
                    if not pending or wait > _MAX_RETRY_WAIT or attempt + 1 == max_attempts:
                        break
                    deadline = time.monotonic() + wait
                    time.sleep(wait)
                    deadline = None
                if pending:
                    raise BatchInterrupted(outcomes, retry_after_seconds=wait)
        except KeyboardInterrupt as exc:
            remaining = 0 if deadline is None else max(0, math.ceil(deadline - time.monotonic()))
            raise BatchInterrupted(outcomes, cancelled=True, retry_after_seconds=remaining) from exc

        return _ids_with(outcomes, "completed"), _ids_with(outcomes, "failed")

    def _submit_batch(
        self,
        client,
        pending: list[str],
        mailbox: str,
        is_read: bool,
        outcomes: dict[str, str],
        fallback: int,
    ) -> tuple[list[str], int]:
        requests = [
            {
                "id": str(index),
                "method": "PATCH",
                "url": f"{self._mailbox_path(mailbox)}/messages/{quote(message_id, safe='')}",
                "headers": {"Content-Type": "application/json"},
                "body": {"isRead": is_read},
            }
            for index, message_id in enumerate(pending)
        ]
        # A throttle remains a known rejection until we submit that ID again.
        outcomes.update(dict.fromkeys(pending, "uncertain"))
        try:
            payload = client.post("/$batch", {"requests": requests})
        except httpx.HTTPStatusError as exc:
            status = exc.response.status_code
            if _rejected(status):
                outcomes.update(dict.fromkeys(pending, "failed"))
            if status == 429:
                return pending, _retry_after(dict(exc.response.headers), fallback)
            raise BatchInterrupted(outcomes) from exc
        except Exception as exc:
            # A lost or unreadable response cannot confirm any of these writes.
            raise BatchInterrupted(outcomes) from exc
        return _record_batch(payload, pending, outcomes, fallback)

    def delete_messages(self, ids: list[str], mailbox: str = "me") -> int:
        for message_id in ids:
            self.client.delete(f"{self._mailbox_path(mailbox)}/messages/{quote(message_id, safe='')}")
        return len(ids)

    def move_messages(self, ids: list[str], destination: str, mailbox: str = "me") -> int:
        destination_id = self._resolve_folder_id(destination, mailbox=mailbox)
        for message_id in ids:
            self.client.post(
                f"{self._mailbox_path(mailbox)}/messages/{quote(message_id, safe='')}/move",
                {"destinationId": destination_id},
            )
        return len(ids)

    def send_message(self, to: list[str], subject: str, body: str, mailbox: str = "me") -> None:
        recipients = [{"emailAddress": {"address": address}} for address in to]
        self.client.post(
            f"{self._mailbox_path(mailbox)}/sendMail",
            {
                "message": {
                    "subject": subject,
                    "body": {
                        "contentType": "Text",
                        "content": body,
                    },
                    "toRecipients": recipients,
                },
                "saveToSentItems": True,
            },
        )

    def _resolve_folder_id(self, destination: str, mailbox: str = "me") -> str:
        try:
            payload = self.client.get(f"{self._mailbox_path(mailbox)}/mailFolders/{quote(destination, safe='')}")
            folder_id = payload.get("id")
            if folder_id:
                return folder_id
        except Exception:
            pass

        payload = self.client.get(
            f"{self._mailbox_path(mailbox)}/mailFolders",
            params={"$top": 200, "$select": "id,displayName"},
        )
        lowered = destination.lower()
        for row in payload.get("value", []):
            if (row.get("displayName") or "").lower() == lowered:
                return row["id"]
        raise ValueError(f"No folder found matching '{destination}'.")

    @staticmethod
    def _mailbox_path(mailbox: str) -> str:
        normalized = mailbox.strip()
        if not normalized or normalized.lower() == "me":
            return "/me"
        return f"/users/{quote(normalized, safe='')}"
