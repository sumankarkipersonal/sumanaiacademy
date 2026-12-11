"""In-app notification centre, site-wide notices and announcement audiences.

`notify` writes rows to `notifications` (the bell) and can also queue the same
message as email. Links are stored as site-relative paths so they can be opened
safely from the notification centre.
"""
from flask import Blueprint, current_app, g, has_request_context, redirect, render_template, request, url_for

from .db import execute, page_arg, query
from .emails import send_template
from .security import login_required, safe_next_url
from .timeutil import utcnow_iso

bp = Blueprint("notifications", __name__, url_prefix="/notifications")
PAGE_SIZE = 30


def _absolute(link: str) -> str:
    if not link:
        return ""
    base = request.host_url if has_request_context() else current_app.config["SITE_URL"]
    return base.rstrip("/") + link


def path_for(endpoint: str, **values) -> str:
    """Site-relative link for a notification; empty when no URL can be built
    (e.g. code running in a bare app context outside any request)."""
    try:
        return url_for(endpoint, **values)
    except RuntimeError:
        return ""


def notify(user_ids, kind: str, title: str, body: str = "", link: str = "", email: bool = False) -> int:
    """Create a notification for each user (duplicates removed). Returns the count."""
    ids = [user_ids] if isinstance(user_ids, int) else list(dict.fromkeys(user_ids))
    now = utcnow_iso()
    for uid in ids:
        execute("INSERT INTO notifications (user_id, kind, title, body, link, created_at) VALUES (?, ?, ?, ?, ?, ?)",
                (uid, kind, title[:200], body[:4000], link, now))
    if email:
        for i in range(0, len(ids), 500):
            chunk = ids[i:i + 500]
            marks = ",".join("?" * len(chunk))
            for u in query(f"SELECT email, first_name FROM users WHERE id IN ({marks})", chunk):
                send_template(u["email"], "notification", first_name=u["first_name"], title=title, body=body,
                              link_part=f"\n\n{_absolute(link)}" if link else "")
    return len(ids)


def admin_ids() -> list[int]:
    return [r["id"] for r in query("SELECT id FROM users WHERE role IN ('admin', 'instructor')")]


def audience_user_ids(audience: str, target) -> list[int]:
    """Resolve an announcement audience to user ids."""
    if audience == "all":
        rows = query("SELECT id FROM users WHERE role = 'student' AND deleted_at IS NULL")
    elif audience == "course":
        rows = query("SELECT DISTINCT user_id AS id FROM enrollments WHERE course_id = ? AND status = 'active'", (target,))
    elif audience == "cohort":
        rows = query("SELECT DISTINCT user_id AS id FROM enrollments WHERE cohort_id = ? AND status = 'active'", (target,))
    elif audience == "user":
        rows = query("SELECT id FROM users WHERE email = ?", ((target or "").strip().lower(),))
    else:
        rows = []
    return [r["id"] for r in rows]


def active_notices():
    now = utcnow_iso()
    return query("SELECT * FROM site_notices WHERE is_active = 1 AND (starts_at IS NULL OR starts_at <= ?) "
                 "AND (ends_at IS NULL OR ends_at > ?) ORDER BY id DESC", (now, now))


def inject_globals() -> dict:
    """Template context: banner notices for everyone; bell data for logged-in users."""
    try:
        ctx = {"site_notices": active_notices()}
        user = getattr(g, "user", None)
        if user:
            ctx["unread_notifications"] = query("SELECT COUNT(*) n FROM notifications WHERE user_id = ? AND is_read = 0",
                                                (user["id"],), one=True)["n"]
            ctx["recent_notifications"] = query("SELECT * FROM notifications WHERE user_id = ? ORDER BY id DESC LIMIT 6",
                                                (user["id"],))
        return ctx
    except Exception:  # never let the header break an error page (e.g. a database outage)
        current_app.logger.exception("Could not load notifications for the page header")
        return {}


# --- Routes ---------------------------------------------------------------------------

@bp.get("/")
@login_required
def index():
    page = page_arg()
    rows = query("SELECT * FROM notifications WHERE user_id = ? ORDER BY id DESC LIMIT ? OFFSET ?",
                 (g.user["id"], PAGE_SIZE + 1, (page - 1) * PAGE_SIZE))
    return render_template("notifications/index.html", items=rows[:PAGE_SIZE], page=page, has_more=len(rows) > PAGE_SIZE)


@bp.get("/<int:notification_id>/open")
@login_required
def open_one(notification_id):
    n = query("SELECT * FROM notifications WHERE id = ? AND user_id = ?", (notification_id, g.user["id"]), one=True)
    if n is None:
        return redirect(url_for("notifications.index"))
    execute("UPDATE notifications SET is_read = 1 WHERE id = ?", (notification_id,))
    return redirect(safe_next_url(n["link"]) or url_for("notifications.index"))


@bp.post("/read-all")
@login_required
def read_all():
    execute("UPDATE notifications SET is_read = 1 WHERE user_id = ? AND is_read = 0", (g.user["id"],))
    return redirect(safe_next_url(request.form.get("next")) or url_for("notifications.index"))
