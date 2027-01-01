"""Exercise the CLI through the real Graph client with offline, synthetic HTTP responses."""

import json
from types import SimpleNamespace

import httpx
import pytest
from typer.testing import CliRunner

from mail_triage_cli.cli import app, build_service
from mail_triage_cli.repository import BatchInterrupted


@pytest.fixture
def graph(monkeypatch):
    # Replace authentication and the transport only. Keep Graph pagination,
    # batch serialization, service, CLI exit codes and output in the test.
    state = SimpleNamespace(ids=[], replies=[], calls=[], sleeps=[])

    def send(request):
        path = request.url.raw_path.decode().split("?")[0].removeprefix("/v1.0")
        payload = json.loads(request.content) if request.content else None
        state.calls.append((request.method, path, payload))
        if request.method == "GET":
            return httpx.Response(200, json={"value": [{"id": i} for i in state.ids]})
        if request.method == "PATCH":
            return httpx.Response(204)
        assert (request.method, path) == ("POST", "/$batch")
        reply = state.replies.pop(0)
        if isinstance(reply, BaseException):
            raise reply
        if isinstance(reply, httpx.Response):
            return reply
        return httpx.Response(200, json=reply)

    monkeypatch.setattr(
        "mail_triage_cli.cli.GraphAuthSession",
        lambda config: SimpleNamespace(config=config, acquire_token=lambda: None),
    )
    client = httpx.Client
    monkeypatch.setattr(
        httpx, "Client", lambda **kw: client(transport=httpx.MockTransport(send), **kw)
    )
    monkeypatch.setattr("time.sleep", state.sleeps.append)
    monkeypatch.setenv("MAIL_TRIAGE_SCOPES", "Mail.ReadWrite,Mail.ReadWrite.Shared")
    return state


def batch(*statuses):
    return {"responses": [{"id": str(i), "status": s} for i, s in enumerate(statuses)]}


def run_matching(limit, mode="json"):
    return CliRunner().invoke(
        app,
        [
            "-o",
            mode,
            "read-matching",
            "--limit",
            str(limit),
            "--mailbox",
            "team@example.com",
        ],
    )


def test_timeout_keeps_completed_receipts_and_never_replays(graph):
    graph.ids = [f"synthetic-{i}" for i in range(21)]
    graph.replies = [batch(*([204] * 20)), httpx.ReadTimeout("omit this detail")]

    result = run_matching(21)

    assert result.exit_code == 1
    assert result.stdout, result.exception
    receipt = json.loads(result.stdout)
    assert receipt["count"] == 20
    assert receipt["ids"] == graph.ids[:20]
    assert receipt["uncertain_ids"] == graph.ids[20:]
    assert receipt["failed_ids"] == receipt["unattempted_ids"] == []
    assert receipt["complete"] is False
    assert "omit this detail" not in result.output
    assert [call[0] for call in graph.calls] == ["GET", "POST", "POST"]


@pytest.mark.parametrize("mode", ["json", "interactive"])
def test_denied_update_is_incomplete_in_both_modes(graph, mode):
    graph.ids = ["confirmed", "denied"]
    graph.replies = [batch(200, 403)]

    result = run_matching(2, mode)

    assert result.exit_code == 1, result.stdout
    if mode == "json":
        receipt = json.loads(result.stdout)
        assert receipt["count"] == 1
        assert receipt["ids"] == ["confirmed"]
        assert receipt["failed_ids"] == ["denied"]
        assert receipt["complete"] is False
    else:
        assert "incomplete" in result.stdout.lower()
        assert "confirmed" in result.stdout
        assert "denied" in result.stdout
    assert len(graph.calls) == 2


def test_backoff_and_retry_only_original_throttled_ids(graph):
    graph.ids = ["ok", "one/+", "two"]
    graph.replies = [
        {
            "responses": [
                {"id": "2", "status": 429, "headers": {"retry-after": "4"}},
                {"id": "0", "status": 204},
                {"id": "1", "status": 429, "headers": {"Retry-After": "60"}},
            ]
        },
        batch(204, 200),
    ]

    result = run_matching(3)

    assert result.exit_code == 0
    assert graph.sleeps == [60]
    assert [call[0] for call in graph.calls] == ["GET", "POST", "POST"]
    assert [row["url"] for row in graph.calls[-1][2]["requests"]] == [
        "/users/team%40example.com/messages/one%2F%2B",
        "/users/team%40example.com/messages/two",
    ]
    receipt = json.loads(result.stdout)
    assert receipt["ids"] == graph.ids
    assert receipt["complete"] is True


def test_recover_unsent_id_without_selecting_new_mail(graph):
    graph.ids = [f"synthetic-{i}" for i in range(20)] + ["unsent/+"]
    graph.replies = [httpx.ReadTimeout("ambiguous")]

    result = run_matching(21)
    assert result.exit_code == 1
    assert result.stdout, result.exception
    receipt = json.loads(result.stdout)
    assert receipt["uncertain_ids"] == graph.ids[:20]
    assert receipt["unattempted_ids"] == ["unsent/+"]
    assert receipt["mailbox"] == "team@example.com"

    graph.ids = ["fresh"]
    retry = CliRunner().invoke(
        app,
        ["read", "--mailbox", receipt["mailbox"], "--", *receipt["unattempted_ids"]],
    )

    assert retry.exit_code == 0
    assert [call[0] for call in graph.calls] == ["GET", "POST", "PATCH"]
    assert graph.calls[-1] == (
        "PATCH",
        "/users/team%40example.com/messages/unsent%2F%2B",
        {"isRead": True},
    )


def test_ambiguous_results_stop_with_per_item_receipts(graph):
    graph.ids = [
        "ok",
        "missing",
        "bad",
        "duplicate",
        "timeout",
        "busy",
        "rejected",
        "ok",
    ]
    rows = batch(204, 204, "bad", 204, 504, 429, 403)["responses"]
    del rows[1]
    rows.extend([{"id": "3", "status": 429}, {"id": "other", "status": 204}, None])
    graph.replies = [{"responses": rows}]

    result = run_matching(8)

    assert result.exit_code == 1
    receipt = json.loads(result.stdout)
    assert receipt["ids"] == ["ok"]
    assert receipt["uncertain_ids"] == ["missing", "bad", "duplicate", "timeout"]
    assert set(receipt["failed_ids"]) == {"busy", "rejected"}
    assert receipt["complete"] is False
    assert graph.sleeps == []
    assert len(graph.calls) == 2
    assert len(graph.calls[1][2]["requests"]) == 7


def test_timeout_during_retry_shows_only_outstanding_write_as_uncertain(graph):
    graph.ids = ["first", "second", "third"]
    graph.replies = [batch(204, 429, 403), httpx.ReadTimeout("omit this detail")]

    result = run_matching(3, "interactive")

    assert result.exit_code == 1
    assert "Incomplete" in result.stdout
    assert "Confirmed (1): first" in result.stdout
    assert "Failed (1): third" in result.stdout
    assert "Uncertain (verify before retrying) (1): second" in result.stdout
    assert "omit this detail" not in result.output
    assert len(graph.calls) == 3
    assert graph.sleeps == [1]


def test_throttle_exhaustion_stops_before_next_batch(graph):
    graph.ids = [f"synthetic-{i}" for i in range(21)]
    graph.replies = [batch(429, *([204] * 19)), batch(429), batch(429)]

    result = run_matching(21)

    assert result.exit_code == 1
    receipt = json.loads(result.stdout)
    assert receipt["ids"] == graph.ids[1:20]
    assert receipt["failed_ids"] == [graph.ids[0]]
    assert receipt["unattempted_ids"] == graph.ids[20:]
    assert receipt["uncertain_ids"] == []
    assert graph.sleeps == [1, 2]
    assert len(graph.calls) == 4


@pytest.mark.parametrize(
    ("header", "sleeps"),
    [
        ("Thu, 01 Jan 1970 00:01:00 GMT", [60]),
        ("Thu Jan  1 00:01:00 1970", [60]),
        ("invalid", [1]),
        ("301", []),
    ],
)
@pytest.mark.parametrize("whole_batch", [False, True])
def test_retry_after_date_fallback_and_long_delay(
    graph, monkeypatch, header, sleeps, whole_batch
):
    monkeypatch.setattr("time.time", lambda: 0)
    graph.ids = ["throttled"]
    headers = {"RETRY-AFTER": header}
    if whole_batch:
        reply = httpx.Response(429, headers=headers)
    else:
        reply = batch(429)
        reply["responses"][0]["headers"] = headers
    graph.replies = [reply, batch(204)]

    result = run_matching(1)

    assert graph.sleeps == sleeps
    assert len(graph.calls) == 2 + len(sleeps)
    assert result.exit_code == (0 if sleeps else 1)
    receipt = json.loads(result.stdout)
    assert receipt["failed_ids"] == ([] if sleeps else graph.ids)
    assert receipt["retry_after_seconds"] == (0 if sleeps else 301)


def test_whole_batch_and_item_throttles_share_one_budget(graph):
    graph.ids = ["ok", "busy"]
    graph.replies = [
        httpx.Response(429, headers={"Retry-After": "60"}),
        batch(204, 429),
        httpx.Response(429, headers={"Retry-After": "17"}),
        batch(204),
    ]

    result = run_matching(2)

    assert [len(call[2]["requests"]) for call in graph.calls[1:]] == [2, 2, 1]
    assert graph.sleeps == [60, 2]
    assert result.exit_code == 1
    receipt = json.loads(result.stdout)
    assert receipt["ids"] == ["ok"]
    assert receipt["failed_ids"] == ["busy"]
    assert receipt["uncertain_ids"] == []
    assert receipt["retry_after_seconds"] == 17


@pytest.mark.parametrize("status", [403, 408, 504])
def test_whole_batch_rejection_or_ambiguity_stops_writes(graph, status):
    graph.ids = [f"id-{i}" for i in range(41)]
    graph.replies = [batch(*([204] * 20)), httpx.Response(status)]

    result = run_matching(41)

    assert result.exit_code == 1
    receipt = json.loads(result.stdout)
    assert receipt["ids"] == graph.ids[:20]
    assert receipt["failed_ids"] == (graph.ids[20:40] if status == 403 else [])
    assert receipt["uncertain_ids"] == ([] if status == 403 else graph.ids[20:40])
    assert receipt["unattempted_ids"] == graph.ids[40:]
    assert len(graph.calls) == 3
    assert graph.sleeps == []


@pytest.mark.parametrize("during_backoff", [False, True])
def test_ctrl_c_preserves_rejected_and_in_flight_receipts(
    graph, monkeypatch, during_backoff
):
    graph.ids = [f"id-{i}" for i in range(41)]
    graph.replies = [batch(*([204] * 20))]
    elapsed = 0
    monkeypatch.setattr("time.monotonic", lambda: elapsed)
    if during_backoff:
        reply = batch(*([204] * 19), 429)
        reply["responses"][-1]["headers"] = {"Retry-After": "300"}
        graph.replies.append(reply)

        def interrupt(wait):
            nonlocal elapsed
            elapsed = 12.25
            graph.sleeps.append(wait)
            raise KeyboardInterrupt()

        monkeypatch.setattr("time.sleep", interrupt)
    else:
        graph.replies.append(KeyboardInterrupt())

    result = run_matching(41)

    assert result.exit_code == 130
    assert result.stdout
    receipt = json.loads(result.stdout)
    assert receipt["cancelled"] is True
    assert receipt["complete"] is False
    assert receipt["count"] == (39 if during_backoff else 20)
    assert receipt["ids"] == graph.ids[: receipt["count"]]
    assert receipt["failed_ids"] == (["id-39"] if during_backoff else [])
    assert receipt["uncertain_ids"] == ([] if during_backoff else graph.ids[20:40])
    assert receipt["unattempted_ids"] == ["id-40"]
    assert receipt["retry_after_seconds"] == (288 if during_backoff else 0)
    assert len(graph.calls) == 3
    assert graph.sleeps == ([300] if during_backoff else [])


def test_single_submission_budget_leaves_original_client_unchanged(graph):
    service = build_service()
    session = service.repo.client.auth_session
    retries = session.config.request_retry_count
    assert retries > 0
    graph.replies = [httpx.Response(429), batch(204)]

    with pytest.raises(BatchInterrupted) as stopped:
        service.repo.mark_read_batched(["busy"], max_attempts=1)

    assert stopped.value.completed == []
    assert stopped.value.failed == ["busy"]
    assert len(graph.calls) == 1
    assert graph.sleeps == []
    assert service.repo.client.auth_session is session
    assert session.config.request_retry_count == retries


def test_long_throttle_wait_shown_in_human_receipt(graph):
    graph.ids = ["busy"]
    graph.replies = [httpx.Response(429, headers={"Retry-After": "600"})]

    result = run_matching(1, "interactive")

    assert result.exit_code == 1
    assert "600 seconds" in result.stdout
    assert graph.sleeps == []
    assert len(graph.calls) == 2


def test_ctrl_c_during_retry_only_marks_retried_id_uncertain(graph):
    graph.ids = ["confirmed", "retry", "denied"]
    graph.replies = [batch(204, 429, 403), KeyboardInterrupt()]

    result = run_matching(3, "interactive")

    assert result.exit_code == 130
    assert "cancelled" in result.stdout.lower()
    assert "Confirmed (1): confirmed" in result.stdout
    assert "Failed (1): denied" in result.stdout
    assert "Uncertain (verify before retrying) (1): retry" in result.stdout
    assert len(graph.calls) == 3
    assert graph.sleeps == [1]
