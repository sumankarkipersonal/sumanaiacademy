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
from .affiliates import approve_due_commissions
from .lms import assignment_due
from .marketing import deliver_events, send_cart_reminders, sync_mailchimp
from .mailer import deliver_pending, send_email
from .notifications import notify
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
        notify([u["id"] for u in students], "reminder", f"{s['title']} {text}",
               f"Live class for {s['cohort_name']}.", url_for("student.course", cohort_id=s["cohort_id"]))
        for u in students:
            when = format_local(s["starts_at"], u["timezone"])
            send_email(u["email"], f"Reminder: {s['title']} {text}",
                       f"Hi {u['first_name']},\n\nYour live class \"{s['title']}\" ({s['cohort_name']}) {text}.\n"
                       f"When: {when}\n\nJoin from your course page (the Join button unlocks shortly before class):\n{link}\n\n"
                       "See you there!\nSuman")
            queued += 1
    return queued


def send_assignment_deadline_alerts(now=None) -> int:
    """Alert students (in-app + email) once, when an assignment they haven't submitted
    is due within the next 24 hours. Handles fixed and enrollment-relative deadlines."""
    now = now or utcnow()
    horizon = now + timedelta(hours=24)
    sent = 0
    for a in query("SELECT a.*, c.slug, c.title AS course_title FROM assignments a JOIN courses c ON c.id = a.course_id "
                   "WHERE a.is_published = 1 AND (a.due_at IS NOT NULL OR a.due_days IS NOT NULL)"):
        if a["due_at"] and not now < parse_utc(a["due_at"]) <= horizon:
            continue  # cheap skip for fixed deadlines outside the window
        students = query(
            "SELECT u.*, MIN(e.created_at) AS enrolled_at FROM enrollments e JOIN users u ON u.id = e.user_id "
            "WHERE e.course_id = ? AND e.status = 'active' "
            "AND NOT EXISTS (SELECT 1 FROM submissions s WHERE s.assignment_id = ? AND s.user_id = u.id) "
            "AND NOT EXISTS (SELECT 1 FROM assignment_reminders r WHERE r.assignment_id = ? AND r.user_id = u.id) "
            "GROUP BY u.id", (a["course_id"], a["id"], a["id"]))
        for u in students:
            due = assignment_due(a, u["enrolled_at"])
            if due is None or not now < due <= horizon:
                continue
            execute("INSERT OR IGNORE INTO assignment_reminders (assignment_id, user_id, sent_at) VALUES (?, ?, ?)",
                    (a["id"], u["id"], utcnow_iso()))
            when = format_local(due.isoformat(timespec="seconds"), u["timezone"])
            notify(u["id"], "deadline", f"Due soon: {a['title']}",
                   f"Your assignment for {a['course_title']} is due {when}. Upload your work before the deadline.",
                   url_for("learn.assignment", slug=a["slug"], assignment_id=a["id"]), email=True)
            sent += 1
    return sent


def run_all() -> dict:
    result = {
        "reminders_queued": send_live_class_reminders(),
        "deadline_alerts": send_assignment_deadline_alerts(),
        "cart_reminders": send_cart_reminders(),
        "commissions_approved": approve_due_commissions(),
        "mailchimp_synced": sync_mailchimp(),
    }
    result["crm_delivered"], result["crm_failed"] = deliver_events()
    result["emails_sent"], result["emails_failed"] = deliver_pending()  # last, so this run's emails go out now
    current_app.logger.info("run-jobs: %s", result)
    return result
