"""Background jobs, run by `flask run-jobs` from cron (every 5 minutes is plenty):

    */5 * * * *  cd /srv/sumanai && .venv/bin/flask --app sumanai run-jobs

1. Live-class reminders at 24 hours, 1 hour and 10 minutes before each session.
2. Event reminders (24 hours and 1 hour), waitlist seat alerts, drip-unlock notices,
   email sequences, new-course interest alerts, All-Access expiry (Phase 5).
3. Delivery of queued email.

Reminders are recorded in `session_reminders`, so a session never gets the same
reminder twice even if the job runs late or overlaps. When the job has been down
for a while, only the most relevant reminder is sent (no "24 hours to go" email
ten minutes before class).
"""
from datetime import timedelta

from flask import current_app, url_for

from .affiliates import approve_due_commissions
from .db import execute, query, transaction
from .emails import send_template
from .lms import assignment_due
from .mailer import deliver_pending
from .marketing import deliver_events, send_cart_reminders, sync_mailchimp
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
            send_template(u["email"], "live_reminder", first_name=u["first_name"], session=s["title"],
                          cohort=s["cohort_name"], when_text=text, when=when, link=link)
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


DRIP_NOTICE_WINDOW = timedelta(days=3)   # don't announce lessons that unlocked long ago


def send_drip_notices(now=None) -> int:
    """Tell students when a scheduled lesson unlocks for them (once per lesson)."""
    from .lms import access_start, lesson_unlock_at
    now = now or utcnow()
    sent = 0
    lessons = query("SELECT l.*, c.course_id, c.release_days AS ch_days, c.release_at AS ch_at, co.slug FROM lessons l "
                    "JOIN chapters c ON c.id = l.chapter_id JOIN courses co ON co.id = c.course_id "
                    "WHERE l.release_days IS NOT NULL OR l.release_at IS NOT NULL OR c.release_days IS NOT NULL "
                    "OR c.release_at IS NOT NULL")
    for les in lessons:
        chapter = {"release_days": les["ch_days"], "release_at": les["ch_at"]}
        students = query("SELECT DISTINCT e.user_id FROM enrollments e WHERE e.course_id = ? AND e.status = 'active' "
                         "AND NOT EXISTS (SELECT 1 FROM drip_notices d WHERE d.user_id = e.user_id AND d.lesson_id = ?)",
                         (les["course_id"], les["id"]))
        for st in students:
            opens = lesson_unlock_at(les, chapter, access_start(st["user_id"], les["course_id"]))
            if opens is None or opens > now:
                continue
            execute("INSERT OR IGNORE INTO drip_notices (user_id, lesson_id, sent_at) VALUES (?, ?, ?)",
                    (st["user_id"], les["id"], utcnow_iso()))
            if now - opens <= DRIP_NOTICE_WINDOW:
                notify(st["user_id"], "lesson", f"New lesson unlocked: {les['title']}", "",
                       url_for("learn.lesson", slug=les["slug"], lesson_id=les["id"]))
                sent += 1
    return sent


def run_all() -> dict:
    from .coaching import send_booking_reminders
    from .events import send_event_reminders
    from .growth import announce_courses, run_sequences
    from .payments import reconcile_pending_orders
    from .security import prune_rate_events
    from .subscriptions import expire_lapsed
    from .waitlist import notify_open_seats
    result = {
        # First, so paid students aren't sent abandoned-cart reminders below.
        "orders_reconciled": reconcile_pending_orders(),
        "subscriptions_expired": expire_lapsed(),
        "event_reminders": send_event_reminders(),
        "booking_reminders": send_booking_reminders(),
        "waitlist_alerts": notify_open_seats(),
        "drip_notices": send_drip_notices(),
        "sequence_emails": run_sequences(),
        "course_alerts": announce_courses(),
        "reminders_queued": send_live_class_reminders(),
        "deadline_alerts": send_assignment_deadline_alerts(),
        "cart_reminders": send_cart_reminders(),
        "commissions_approved": approve_due_commissions(),
        "mailchimp_synced": sync_mailchimp(),
        "rate_events_pruned": prune_rate_events(),
    }
    result["crm_delivered"], result["crm_failed"] = deliver_events()
    result["emails_sent"], result["emails_failed"] = deliver_pending()  # last, so this run's emails go out now
    current_app.logger.info("run-jobs: %s", result)
    return result
