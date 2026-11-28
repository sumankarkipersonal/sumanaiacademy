"""Outbound email. Phase 1 records every message in the `outbox` table and logs it;
Phase 2 adds a provider (SendGrid / Amazon SES) behind the same `send_email` call."""
from flask import current_app

from .db import execute
from .timeutil import utcnow_iso


def send_email(to_email: str, subject: str, body: str) -> None:
    execute(
        "INSERT INTO outbox (to_email, subject, body, created_at) VALUES (?, ?, ?, ?)",
        (to_email, subject, body, utcnow_iso()),
    )
    current_app.logger.info("Email queued to %s: %s", to_email, subject)
