from __future__ import annotations

from functools import lru_cache
from typing import Literal

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class EmailChannelSettings(BaseSettings):
    """Typed configuration for IMAP Email-to-Ledger ingestion & SMTP decision replies."""

    email_enabled: bool = Field(
        default=False,
        description="Enable background IMAP Email-to-Ledger polling worker",
    )
    email_imap_host: str = Field(
        default="imap.gmail.com",
        description="IMAP server hostname (e.g., imap.gmail.com, outlook.office365.com)",
    )
    email_imap_port: int = Field(
        default=993,
        ge=1,
        le=65535,
        description="IMAP SSL port (default 993)",
    )
    email_username: str = Field(
        default="",
        description="Inbox email address used for IMAP & SMTP authentication",
    )
    email_password: str = Field(
        default="",
        description="IMAP/SMTP App Password",
    )
    email_mailbox: str = Field(
        default="INBOX",
        description="Target mailbox folder to poll (default INBOX)",
    )

    # Polling, Timeouts & Batch Caps
    email_poll_interval_seconds: int = Field(
        default=30,
        ge=10,
        le=3600,
        description="Polling interval in seconds",
    )
    email_socket_timeout_seconds: int = Field(
        default=20,
        ge=5,
        le=120,
        description="Socket timeout for IMAP connections",
    )
    email_max_messages_per_poll: int = Field(
        default=20,
        ge=1,
        le=100,
        description="Max unseen emails processed in a single poll cycle",
    )

    # Security Allowlist & Noise Controls
    email_allowed_senders: str = Field(
        default="",
        description="Comma-separated allowed sender emails (empty = allow all)",
    )
    email_subject_keywords: str = Field(
        default="",
        description="Comma-separated subject keywords (empty = allow all subjects)",
    )
    email_non_match_policy: Literal["leave_unread", "mark_seen"] = Field(
        default="leave_unread",
        description="Action on emails that fail sender/subject filter or have 0 valid attachments",
    )
    email_min_image_bytes: int = Field(
        default=10240,
        ge=0,
        le=1_000_000,
        description="Skip inline signature/logo images smaller than this byte threshold (10 KB)",
    )

    # Outbound SMTP Decision Reply Settings
    email_smtp_reply_enabled: bool = Field(
        default=False,
        description="Send SMTP email replies when HITL Approve/Reject decision is made",
    )
    email_smtp_host: str = Field(
        default="smtp.gmail.com",
        description="SMTP server hostname (e.g., smtp.gmail.com, smtp.office365.com)",
    )
    email_smtp_port: int = Field(
        default=587,
        ge=1,
        le=65535,
        description="SMTP port (587 for STARTTLS, 465 for SSL)",
    )
    email_smtp_timeout_seconds: int = Field(
        default=15,
        ge=5,
        le=60,
        description="Socket timeout for outbound SMTP replies",
    )
    email_send_receipt_ack: bool = Field(
        default=False,
        description="Send immediate acknowledgment email when attachments are queued",
    )

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
    )

    @field_validator("email_imap_host", "email_smtp_host", mode="before")
    @classmethod
    def _clean_hostname(cls, v: str | None) -> str:
        host = str(v or "").strip()
        changed = True
        while changed:
            changed = False
            for prefix in ("https://", "http://", "imaps://", "imap://", "smtps://", "smtp://"):
                if host.lower().startswith(prefix):
                    host = host[len(prefix):]
                    changed = True
        host = host.split("/", 1)[0].strip()
        return host


    @field_validator("email_username", mode="before")
    @classmethod
    def _clean_username(cls, v: str | None) -> str:
        return str(v or "").strip().lower()

    @field_validator("email_password", mode="before")
    @classmethod
    def _clean_password(cls, v: str | None) -> str:
        return str(v or "").replace(" ", "").strip()

    @field_validator("email_mailbox", mode="before")
    @classmethod
    def _clean_mailbox(cls, v: str | None) -> str:
        cleaned = str(v or "INBOX").strip()
        return cleaned or "INBOX"

    @field_validator("email_non_match_policy", mode="before")
    @classmethod
    def _validate_policy(cls, v: str | None) -> str:
        cleaned = str(v or "leave_unread").strip().lower()
        if cleaned not in ("leave_unread", "mark_seen"):
            raise ValueError(
                f"Invalid EMAIL_NON_MATCH_POLICY '{v}'. Allowed values: 'leave_unread', 'mark_seen'."
            )
        return cleaned

    @property
    def parsed_allowed_senders(self) -> set[str]:
        return {
            addr.strip().lower()
            for addr in (self.email_allowed_senders or "").split(",")
            if addr.strip()
        }

    @property
    def parsed_subject_keywords(self) -> list[str]:
        return [
            kw.strip().lower()
            for kw in (self.email_subject_keywords or "").split(",")
            if kw.strip()
        ]

    @property
    def is_imap_configured(self) -> bool:
        return bool(
            self.email_enabled
            and self.email_imap_host
            and self.email_username
            and self.email_password
        )

    @property
    def is_smtp_configured(self) -> bool:
        return bool(
            self.email_smtp_reply_enabled
            and self.email_smtp_host
            and self.email_username
            and self.email_password
        )


@lru_cache
def get_email_settings() -> EmailChannelSettings:
    return EmailChannelSettings()