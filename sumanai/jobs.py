"""Background jobs, run by `flask run-jobs` from cron (every 5 minutes is plenty):

    */5 * * * *  cd /srv/sumanai && .venv/bin/flask --app sumanai run-jobs

1. Live-class reminders at 24 hours, 1 hour and 10 minutes before each session.
2. Delivery of queued email.

Reminders are recorded in `session_reminders`, so a session never gets the same
reminder twice even if the job runs late or overlaps. When the job has been down
for a while, only the most relevant reminder is sent (no "24 hours to go" email
ten minutes before class).
"""
from datetime import timedelta

from flask import current_app, url_for

from .db import execute, query, transaction
from .mailer import deliver_pending, send_email
from .timeutil import format_local, parse_utc, utcnow, utcnow_iso

# (kind, lead time, wording) from the latest to the earliest window.
REMINDERS = [
    ("10m", timedelta(minutes=10), "starts in 10 minutes"),
    ("1h", timedelta(hours=1), "starts in 1 hour"),
    ("24h", timedelta(hours=24), "is tomorrow"),
]


def send_live_class_reminders(now=None) -> int:
    """Queue due reminders. Returns the number of emails queued."""
    now = now or utcnow()
    horizon = (now + timedelta(hours=24)).isoformat(timespec="seconds")
    sessions = query(
        "SELECT s.*, ch.name AS cohort_name, ch.course_id FROM live_sessions s JOIN cohorts ch ON ch.id = s.cohort_id "
        "WHERE s.status = 'scheduled' AND s.starts_at > ? AND s.starts_at <= ?",
        (now.isoformat(timespec="seconds"), horizon),
    )
    queued = 0
    for s in sessions:
        start = parse_utc(s["starts_at"])
        already = {r["kind"] for r in query("SELECT kind FROM session_reminders WHERE session_id = ?", (s["id"],))}
        due = next(((kind, text) for kind, lead, text in REMINDERS if now >= start - lead), None)
        if due is None or due[0] in already:
            continue
        kind, text = due
        # Mark this reminder and any earlier (longer-lead) ones as handled, atomically.
        handled = [k for k, _, _ in REMINDERS[[k for k, _, _ in REMINDERS].index(kind):]]
        with transaction():
            for k in handled:
                execute("INSERT OR IGNORE INTO session_reminders (session_id, kind, sent_at) VALUES (?, ?, ?)",
                        (s["id"], k, utcnow_iso()))
        students = query("SELECT u.* FROM enrollments e JOIN users u ON u.id = e.user_id "
                         "WHERE e.cohort_id = ? AND e.status = 'active'", (s["cohort_id"],))
        link = url_for("student.course", cohort_id=s["cohort_id"], _external=True)
        for u in students:
            when = format_local(s["starts_at"], u["timezone"])
            send_email(u["email"], f"Reminder: {s['title']} {text}",
                       f"Hi {u['first_name']},\n\nYour live class \"{s['title']}\" ({s['cohort_name']}) {text}.\n"
                       f"When: {when}\n\nJoin from your course page (the Join button unlocks shortly before class):\n{link}\n\n"
                       "See you there!\nSuman")
            queued += 1
    return queued


def run_all() -> dict:
    reminders = send_live_class_reminders()
    sent, failed = deliver_pending()
    current_app.logger.info("run-jobs: %s reminders queued, %s emails sent, %s failed", reminders, sent, failed)
    return {"reminders_queued": reminders, "emails_sent": sent, "emails_failed": failed}
