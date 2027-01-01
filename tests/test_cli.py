from typer.testing import CliRunner

from mail_triage_cli.cli import app
from mail_triage_cli.config import DEFAULT_CLIENT_ID, load_auth_config
from mail_triage_cli.models import (
    MailActionResult,
    MailItem,
    MatchingReadResult,
    SenderSummary,
    SentMessageResult,
)


class FakeService:
    def __init__(self) -> None:
        self.read_calls = []
        self.sent_calls = []

    def inbox(self, limit: int, unread_only: bool = False, folder: str = "inbox", mailbox: str = "me"):
        return [
            MailItem(
                id="1",
                subject="Quarterly update",
                sender="Alex",
                sender_address="alex@example.com",
                mailbox=mailbox,
                received_at="2026-04-24T12:00:00Z",
                is_read=False,
            )
        ]

    def top_senders(self, limit: int, unread_only: bool = False, folder: str = "inbox", mailbox: str = "me"):
        return [
            SenderSummary(
                sender="Alex",
                sender_address="alex@example.com",
                unread_count=2,
                total_count=3,
            )
        ]

    def mark_read(self, ids, mailbox: str = "me", is_read: bool = True):
        self.read_calls.append((ids, mailbox, is_read))
        return MailActionResult(
            action="mark-read" if is_read else "mark-unread",
            mailbox=mailbox,
            count=len(ids),
            ids=ids,
        )

    def mark_matching_read(
        self,
        limit: int,
        unread_only: bool = True,
        folder: str = "inbox",
        mailbox: str = "me",
    ):
        self.read_calls.append((["matching"], mailbox, True, limit, unread_only, folder))
        return MatchingReadResult(
            action="mark-read",
            mailbox=mailbox,
            count=1,
            folder=folder,
            ids=["matching"],
        )

    def send(self, to, subject: str, body: str, mailbox: str = "me"):
        self.sent_calls.append((to, subject, body, mailbox))
        return SentMessageResult(mailbox=mailbox, to=to, subject=subject)


def test_inbox_command_supports_json_output(monkeypatch):
    monkeypatch.setattr("mail_triage_cli.cli.build_service", lambda: FakeService())
    runner = CliRunner()

    result = runner.invoke(app, ["--output", "json", "inbox", "--limit", "5"])

    assert result.exit_code == 0
    assert '"subject":"Quarterly update"' in result.stdout
    assert '"sender":"Alex"' in result.stdout


def test_senders_command_supports_json_output(monkeypatch):
    monkeypatch.setattr("mail_triage_cli.cli.build_service", lambda: FakeService())
    runner = CliRunner()

    result = runner.invoke(app, ["--output", "json", "senders"])

    assert result.exit_code == 0
    assert '"sender":"Alex"' in result.stdout
    assert '"unread_count":2' in result.stdout


def test_missing_scope_explains_required_mail_permission(monkeypatch):
    monkeypatch.setattr("mail_triage_cli.cli.has_required_scope", lambda: False)
    runner = CliRunner()

    result = runner.invoke(app, ["inbox"])

    assert result.exit_code != 0
    assert "Mail.ReadBasic" in result.stdout


def test_read_command_uses_write_path(monkeypatch):
    service = FakeService()
    monkeypatch.setattr("mail_triage_cli.cli.build_service", lambda: service)
    monkeypatch.setattr("mail_triage_cli.cli.has_write_scope", lambda shared_mailbox=False: True)
    runner = CliRunner()

    result = runner.invoke(app, ["--output", "json", "read", "abc123"])

    assert result.exit_code == 0
    assert service.read_calls == [(["abc123"], "me", True)]


def test_read_matching_command_marks_query_results(monkeypatch):
    service = FakeService()
    monkeypatch.setattr("mail_triage_cli.cli.build_service", lambda: service)
    monkeypatch.setattr("mail_triage_cli.cli.has_write_scope", lambda shared_mailbox=False: True)
    runner = CliRunner()

    result = runner.invoke(app, ["--output", "json", "read-matching", "--limit", "250"])

    assert result.exit_code == 0
    assert '"count":1' in result.stdout
    assert service.read_calls == [(["matching"], "me", True, 250, True, "inbox")]


def test_send_command_uses_shared_mailbox_bundle(monkeypatch):
    service = FakeService()
    monkeypatch.setattr("mail_triage_cli.cli.build_service", lambda: service)
    monkeypatch.setattr("mail_triage_cli.cli.has_send_scope", lambda shared_mailbox=False: True)
    runner = CliRunner()

    result = runner.invoke(
        app,
        [
            "--output",
            "json",
            "send",
            "--to",
            "person@example.com",
            "--subject",
            "Test",
            "--body",
            "Hello",
            "--mailbox",
            "shared@example.com",
        ],
    )

    assert result.exit_code == 0
    assert service.sent_calls == [(["person@example.com"], "Test", "Hello", "shared@example.com")]


def test_load_auth_config_defaults_to_shared_client_id(monkeypatch):
    monkeypatch.delenv("MAIL_TRIAGE_CLIENT_ID", raising=False)

    config = load_auth_config()

    assert config.client_id == DEFAULT_CLIENT_ID


def test_load_auth_config_allows_client_id_override(monkeypatch):
    monkeypatch.setenv("MAIL_TRIAGE_CLIENT_ID", "11111111-1111-1111-1111-111111111112")

    config = load_auth_config()

    assert config.client_id == "11111111-1111-1111-1111-111111111112"
