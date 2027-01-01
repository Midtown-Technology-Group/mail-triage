from __future__ import annotations

import math
import time
from email.utils import parsedate_to_datetime
from urllib.parse import quote

from mail_triage_cli.models import MailItem

_BATCH_SIZE = 20
_MAX_RETRY_WAIT = 300


class BatchInterrupted(Exception):
    """The usual (completed, failed) pair cannot describe a stopped batch."""

    def __init__(
        self, completed: list[str], failed: list[str], uncertain: list[str], unattempted: list[str]
    ) -> None:
        super().__init__("Batch update incomplete")
        self.completed = completed
        self.failed = failed
        self.uncertain = uncertain
        self.unattempted = unattempted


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


def _retry_after(response: dict, fallback: int) -> int:
    headers = response.get("headers")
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
        deadline = parsedate_to_datetime(delay).timestamp()
        return max(0, math.ceil(deadline - time.time()))
    except (TypeError, ValueError, OverflowError, OSError):
        return fallback


def _record_batch(
    payload: dict, pending: list[str], completed: list[str], failed: list[str], fallback: int
) -> tuple[list[str], list[str], int]:
    """Record definitive receipts and separate rejected throttles from unknown writes."""
    responses = _batch_responses(payload)
    throttled, uncertain = [], []
    wait = 0
    for index, message_id in enumerate(pending):
        response = responses.get(str(index), {})
        status = response.get("status")
        if not isinstance(status, int):
            uncertain.append(message_id)
        elif status in (200, 204):
            completed.append(message_id)
        elif status == 429:
            throttled.append(message_id)
            wait = max(wait, _retry_after(response, fallback))
        elif 400 <= status < 500 and status != 408:
            failed.append(message_id)
        else:
            uncertain.append(message_id)
    return throttled, uncertain, wait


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
        selection = list(dict.fromkeys(ids))
        completed: list[str] = []
        failed: list[str] = []

        for offset in range(0, len(selection), _BATCH_SIZE):
            end = offset + _BATCH_SIZE
            pending = selection[offset:end]
            uncertain = []
            for attempt in range(max_attempts):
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
                try:
                    payload = self.client.post("/$batch", {"requests": requests})
                except Exception as exc:
                    # A lost response does not prove the PATCHes were rejected.
                    raise BatchInterrupted(completed, failed, pending, selection[end:]) from exc

                pending, uncertain, wait = _record_batch(payload, pending, completed, failed, 2**attempt)
                if uncertain or not pending or wait > _MAX_RETRY_WAIT or attempt + 1 == max_attempts:
                    break
                time.sleep(wait)

            failed.extend(pending)
            if uncertain or (pending and end < len(selection)):
                raise BatchInterrupted(completed, failed, uncertain, selection[end:])
        return completed, failed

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
