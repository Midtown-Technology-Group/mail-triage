from __future__ import annotations

from pydantic import BaseModel, Field, computed_field


class MailItem(BaseModel):
    id: str
    subject: str
    sender: str
    sender_address: str
    mailbox: str = "me"
    received_at: str
    is_read: bool
    importance: str = "normal"
    web_link: str | None = None


class SenderSummary(BaseModel):
    sender: str
    sender_address: str
    unread_count: int
    total_count: int


class MailActionResult(BaseModel):
    action: str
    mailbox: str
    count: int = 0
    folder: str | None = None
    ids: list[str] = Field(default_factory=list)
    failed_ids: list[str] = Field(default_factory=list)


class MatchingReadResult(MailActionResult):
    uncertain_ids: list[str] = Field(default_factory=list)
    unattempted_ids: list[str] = Field(default_factory=list)
    cancelled: bool = False
    retry_after_seconds: int = 0

    @computed_field
    @property
    def complete(self) -> bool:
        return not (self.cancelled or self.failed_ids or self.uncertain_ids or self.unattempted_ids)


class SentMessageResult(BaseModel):
    action: str = "send"
    mailbox: str
    to: list[str]
    subject: str
