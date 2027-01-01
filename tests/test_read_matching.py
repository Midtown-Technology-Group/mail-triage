"""Exercise read-matching through Typer with synthetic Graph subresponses."""

import json
from unittest.mock import Mock

import pytest
from typer.testing import CliRunner

from mail_triage_cli import cli
from mail_triage_cli.repository import MailRepository
from mail_triage_cli.service import MailTriageService


@pytest.mark.parametrize("output", ["interactive", "json"])
@pytest.mark.parametrize(
    "attempts, delays, completed, failed, summary",
    [
        pytest.param([], [], [], [], "0 item(s)", id="empty"),
        pytest.param([{"ok": 204}], [], ["ok"], [], "1 item(s)", id="success"),
        pytest.param(
            [{"gone": 404, "missing": 404}],
            [],
            [],
            ["gone", "missing"],
            "0 succeeded, 2 failed",
            id="all-failed",
        ),
        pytest.param(
            [{"ok": 204, "gone": 404, "busy": 503}, {"busy": 503}, {"busy": 503}],
            [1, 2],
            ["ok"],
            ["gone", "busy"],
            "1 succeeded, 2 failed",
            id="mixed-retries-exhausted",
        ),
    ],
)
def test_read_matching_outcomes(
    monkeypatch, output, attempts, delays, completed, failed, summary
):
    client = Mock(spec=["get_all", "post"])
    selected = list(attempts[0]) if attempts else []
    client.get_all.return_value = {"value": [{"id": item} for item in selected]}
    # Graph responses need not arrive in request order.
    client.post.side_effect = [
        {
            "responses": [
                {"id": str(index), "status": status}
                for index, status in enumerate(batch.values())
            ][::-1]
        }
        for batch in attempts
    ]
    sleeps = []
    monkeypatch.setattr("mail_triage_cli.repository.time.sleep", sleeps.append)
    monkeypatch.setenv("MAIL_TRIAGE_SCOPES", "Mail.ReadWrite")
    service = MailTriageService(MailRepository(client))
    monkeypatch.setattr(cli, "build_service", lambda: service)

    result = CliRunner().invoke(cli.app, ["--output", output, "read-matching"])

    assert result.exit_code == 0, result.exception
    assert sleeps == delays
    assert client.post.call_count == len(attempts)
    for call, batch in zip(client.post.call_args_list, attempts, strict=True):
        path, payload = call.args
        assert path == "/$batch"
        assert [req["url"] for req in payload["requests"]] == [
            f"/me/messages/{item}" for item in batch
        ]
    if output == "interactive":
        assert result.stdout.strip() == f"mark-read: {summary} in me -> inbox"
    else:
        assert json.loads(result.stdout) == {
            "action": "mark-read",
            "mailbox": "me",
            "count": len(completed),
            "folder": "inbox",
            "ids": completed,
            "failed_ids": failed,
        }
