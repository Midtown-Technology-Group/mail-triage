from __future__ import annotations

import json

from rich.console import Console
from rich.table import Table

from mail_triage_cli.models import MatchingReadResult


class OutputRenderer:
    def __init__(self, mode: str = "interactive") -> None:
        self.mode = mode
        self.console = Console(width=200)

    def render_mail_items(self, items) -> None:
        if self.mode == "json":
            print(json.dumps([item.model_dump() for item in items], separators=(",", ":")))
            return
        table = Table(title="Inbox")
        table.add_column("State")
        table.add_column("Received")
        table.add_column("Sender")
        table.add_column("Subject")
        for item in items:
            state = "Unread" if not item.is_read else "Read"
            table.add_row(state, item.received_at, item.sender, item.subject)
        self.console.print(table)

    def render_sender_summary(self, rows) -> None:
        if self.mode == "json":
            print(json.dumps([row.model_dump() for row in rows], separators=(",", ":")))
            return
        table = Table(title="Top Senders")
        table.add_column("Sender")
        table.add_column("Unread")
        table.add_column("Total")
        for row in rows:
            table.add_row(row.sender, str(row.unread_count), str(row.total_count))
        self.console.print(table)

    def render_status(self, payload) -> None:
        if self.mode == "json":
            print(json.dumps(payload.model_dump(), separators=(",", ":")))
            return
        if hasattr(payload, "count"):
            outcome = f"{payload.count} item(s)"
            if getattr(payload, "failed_ids", None):
                outcome = f"{payload.count} succeeded, {len(payload.failed_ids)} failed"
            summary = f"{payload.action}: {outcome} in {payload.mailbox}"
            if getattr(payload, "folder", None):
                summary += f" -> {payload.folder}"
            self.console.print(summary, markup=False)
            if isinstance(payload, MatchingReadResult) and not payload.complete:
                status = "Incomplete (cancelled)" if payload.cancelled else "Incomplete"
                print(f"{status}. Repeating read-matching can select new mail.")
                for label, ids in (
                    ("Confirmed", payload.ids),
                    ("Failed", payload.failed_ids),
                    ("Uncertain (verify before retrying)", payload.uncertain_ids),
                    ("Unattempted", payload.unattempted_ids),
                ):
                    if ids:
                        print(f"{label} ({len(ids)}):", *ids)
                if payload.retry_after_seconds:
                    print(f"Wait at least {payload.retry_after_seconds} seconds before retrying.")
                print("Use read with verified outstanding IDs in the same account and mailbox.")
            return
        if hasattr(payload, "to"):
            recipients = ", ".join(payload.to)
            self.console.print(f"send: {payload.subject} -> {recipients} via {payload.mailbox}")
