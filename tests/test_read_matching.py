"""Check read-matching receipts from synthetic Graph responses through rendering."""

import json
from unittest.mock import Mock

import pytest

from mail_triage_cli.output import OutputRenderer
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
            [{"ok": 204, "gone": 404, "busy": 429}, {"busy": 429}, {"busy": 429}],
            [1, 2],
            ["ok"],
            ["gone", "busy"],
            "1 succeeded, 2 failed",
            id="mixed-throttling-exhausted",
        ),
    ],
)
def test_read_matching_outcomes(
    monkeypatch, capsys, output, attempts, delays, completed, failed, summary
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
    service = MailTriageService(MailRepository(client))

    result = service.mark_matching_read(limit=100)
    OutputRenderer(output).render_status(result)
    stdout = capsys.readouterr().out

    assert sleeps == delays
    assert client.post.call_count == len(attempts)
    for call, batch in zip(client.post.call_args_list, attempts, strict=True):
        path, payload = call.args
        assert path == "/$batch"
        assert [req["url"] for req in payload["requests"]] == [
            f"/me/messages/{item}" for item in batch
        ]
    if output == "interactive":
        # Failed batches may include recovery details below the summary.
        headline = stdout.splitlines()[0] if failed else stdout.strip()
        assert headline == f"mark-read: {summary} in me -> inbox"
    else:
        receipt = json.loads(stdout)
        assert receipt == result.model_dump()
        assert receipt["action"] == "mark-read"
        assert receipt["mailbox"] == "me"
        assert receipt["folder"] == "inbox"
        assert receipt["count"] == len(completed)
        assert receipt["ids"] == completed
        assert receipt["failed_ids"] == failed
