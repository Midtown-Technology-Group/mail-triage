"""Exercise the inbox JSON used by the GitHub follow-up examples."""

import json
from unittest.mock import Mock

from typer.testing import CliRunner

from mail_triage_cli import cli
from mail_triage_cli.repository import MailRepository
from mail_triage_cli.service import MailTriageService


def test_inbox_json_has_github_workflow_fields(monkeypatch):
    client = Mock(spec=["get_all"])
    client.get_all.return_value = {
        "value": [
            {
                "id": "notification",
                "subject": "Review requested",
                "from": {
                    "emailAddress": {"name": "Alerts", "address": "noreply@github.com"}
                },
                "receivedDateTime": "2026-04-24T12:00:00Z",
            }
        ]
    }
    service = MailTriageService(MailRepository(client))
    monkeypatch.setenv("MAIL_TRIAGE_SCOPES", "Mail.ReadBasic")
    monkeypatch.setattr(cli, "build_service", lambda: service)

    result = CliRunner().invoke(
        cli.app, ["--output", "json", "inbox", "--unread-only", "--limit", "25"]
    )

    assert result.exit_code == 0, result.exception
    [item] = json.loads(result.stdout)
    assert item["id"] == "notification"
    assert item["subject"] == "Review requested"
    assert item["sender"] == "Alerts"
    assert item["sender_address"] == "noreply@github.com"
    assert item["received_at"] == "2026-04-24T12:00:00Z"
