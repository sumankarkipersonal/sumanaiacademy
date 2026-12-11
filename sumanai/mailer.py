"""Outbound email.

`send_email` only enqueues a row in `outbox`, so web requests never wait on a mail
server. `deliver_pending` (run by `flask run-jobs`, e.g. every 5 minutes from cron)
sends queued mail over SMTP, retrying failures up to MAX_ATTEMPTS times. Without
MAIL_SERVER configured, messages stay in the admin Email log.
"""
import json
import logging
import smtplib
import ssl
from email.message import EmailMessage
from email.utils import make_msgid

from flask import current_app

from .db import execute, query
from .timeutil import utcnow_iso

log = logging.getLogger("sumanai.mailer")

MAX_ATTEMPTS = 5
ALLOWED_HEADERS = {"List-Unsubscribe", "List-Unsubscribe-Post"}


def send_email(to_email: str, subject: str, body: str, headers: dict | None = None) -> None:
    execute("INSERT INTO outbox (to_email, subject, body, headers, created_at) VALUES (?, ?, ?, ?, ?)",
            (to_email, subject, body, json.dumps(headers) if headers else "", utcnow_iso()))
    current_app.logger.info("Email queued to %s: %s", to_email, subject)


def _smtp_connection():
    cfg = current_app.config
    if cfg["MAIL_PORT"] == 465:
        conn = smtplib.SMTP_SSL(cfg["MAIL_SERVER"], 465, timeout=20, context=ssl.create_default_context())
    else:
        conn = smtplib.SMTP(cfg["MAIL_SERVER"], cfg["MAIL_PORT"], timeout=20)
        if cfg["MAIL_USE_TLS"]:
            conn.starttls(context=ssl.create_default_context())
    if cfg["MAIL_USERNAME"]:
        conn.login(cfg["MAIL_USERNAME"], cfg["MAIL_PASSWORD"])
    return conn


def deliver_pending(limit: int = 200, connection_factory=None) -> tuple[int, int]:
    """Send queued emails. Returns (sent, failed). No-op without MAIL_SERVER."""
    if not current_app.config["MAIL_SERVER"] and connection_factory is None:
        return 0, 0
    rows = query("SELECT * FROM outbox WHERE sent_at IS NULL AND attempts < ? ORDER BY id LIMIT ?", (MAX_ATTEMPTS, limit))
    if not rows:
        return 0, 0
    sent = failed = 0
    try:
        conn = (connection_factory or _smtp_connection)()
    except (OSError, smtplib.SMTPException) as exc:
        current_app.logger.error("SMTP connection failed: %s", exc)
        for r in rows:
            execute("UPDATE outbox SET attempts = attempts + 1, last_error = ? WHERE id = ?", (str(exc)[:500], r["id"]))
        return 0, len(rows)
    try:
        for r in rows:
            msg = EmailMessage()
            msg["From"] = current_app.config["MAIL_FROM"]
            msg["To"] = r["to_email"]
            msg["Subject"] = r["subject"]
            msg["Message-ID"] = make_msgid(domain="sumanai.academy")
            for name, value in (json.loads(r["headers"]) if r["headers"] else {}).items():
                if name in ALLOWED_HEADERS:
                    msg[name] = value
            msg.set_content(r["body"])
            try:
                conn.send_message(msg)
                execute("UPDATE outbox SET sent_at = ?, attempts = attempts + 1, last_error = NULL WHERE id = ?",
                        (utcnow_iso(), r["id"]))
                sent += 1
            except smtplib.SMTPException as exc:
                execute("UPDATE outbox SET attempts = attempts + 1, last_error = ? WHERE id = ?", (str(exc)[:500], r["id"]))
                failed += 1
    finally:
        try:
            conn.quit()
        except (smtplib.SMTPException, OSError):  # the batch already finished; a failed goodbye isn't an error
            log.debug("SMTP quit failed", exc_info=True)
    return sent, failed
