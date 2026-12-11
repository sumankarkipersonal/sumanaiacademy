"""Live-teaching tools: a month calendar of every live class and event, attendance
(marked by hand or imported from Zoom's participant report), uploaded recordings
with a publish switch, and the host "Start meeting" link."""
import calendar
from datetime import date, timedelta
from zoneinfo import ZoneInfo

from flask import Blueprint, abort, current_app, flash, g, redirect, render_template, request, url_for

from .admin import _get_or_404
from .db import execute, is_enrolled, query
from .notifications import notify, path_for
from .security import admin_required, can_teach, login_required
from .timeutil import parse_utc, utcnow
from .uploads import VIDEO_EXTS, remove, save, send_private
from .zoom import ZoomError, get_zoom_client

bp = Blueprint("live_tools", __name__)
LATE_AFTER_MINUTES = 10


# --- Calendar -------------------------------------------------------------------------------------------

@bp.get("/admin/calendar")
@admin_required
def calendar_view():
    tz = ZoneInfo(g.user["timezone"] or current_app.config["DEFAULT_TIMEZONE"])
    today = utcnow().astimezone(tz).date()
    try:
        year, month = (int(x) for x in request.args.get("month", f"{today.year}-{today.month}").split("-"))
        first = date(year, month, 1)
    except ValueError:
        first = date(today.year, today.month, 1)
    weeks = calendar.Calendar(firstweekday=0).monthdatescalendar(first.year, first.month)
    start, end = weeks[0][0] - timedelta(days=1), weeks[-1][-1] + timedelta(days=2)
    items = {}
    for s in query("SELECT ls.*, ch.name AS cohort_name, ch.id AS cid FROM live_sessions ls JOIN cohorts ch ON ch.id = ls.cohort_id "
                   "WHERE ls.starts_at >= ? AND ls.starts_at < ? ORDER BY ls.starts_at", (start.isoformat(), end.isoformat())):
        local = parse_utc(s["starts_at"]).astimezone(tz)
        items.setdefault(local.date(), []).append({
            "time": local.strftime("%H:%M"), "title": s["title"], "sub": s["cohort_name"], "cancelled": s["status"] == "cancelled",
            "url": url_for("live_tools.attendance", session_id=s["id"]), "kind": "session"})
    for e in query("SELECT * FROM events WHERE starts_at >= ? AND starts_at < ? AND status != 'draft' ORDER BY starts_at",
                   (start.isoformat(), end.isoformat())):
        local = parse_utc(e["starts_at"]).astimezone(tz)
        items.setdefault(local.date(), []).append({
            "time": local.strftime("%H:%M"), "title": e["title"], "sub": "Event", "cancelled": e["status"] == "cancelled",
            "url": url_for("events.admin_attendees", event_id=e["id"]), "kind": "event"})
    for b in query("SELECT s.id, s.starts_at, o.title, o.id AS oid, s.status, "
                   "(SELECT COUNT(*) FROM bookings b WHERE b.slot_id = s.id AND b.status = 'active') AS taken "
                   "FROM coaching_slots s JOIN coaching_offerings o ON o.id = s.offering_id "
                   "WHERE s.starts_at >= ? AND s.starts_at < ? ORDER BY s.starts_at", (start.isoformat(), end.isoformat())):
        if not b["taken"]:
            continue  # only booked coaching appears; open availability would clutter the month
        local = parse_utc(b["starts_at"]).astimezone(tz)
        items.setdefault(local.date(), []).append({
            "time": local.strftime("%H:%M"), "title": b["title"], "sub": f"Coaching · {b['taken']} booked",
            "cancelled": b["status"] == "cancelled", "url": url_for("coaching.admin_slots", offering_id=b["oid"]),
            "kind": "coaching"})
    prev_m = (first - timedelta(days=1)).replace(day=1)
    next_m = (first + timedelta(days=32)).replace(day=1)
    return render_template("admin/calendar.html", weeks=weeks, items=items, first=first, today=today,
                           prev_month=f"{prev_m.year}-{prev_m.month}", next_month=f"{next_m.year}-{next_m.month}",
                           tz_name=str(tz))


# --- Attendance -----------------------------------------------------------------------------------------

def _session(session_id):
    s = _get_or_404("SELECT ls.*, ch.name AS cohort_name, ch.course_id, c.slug, c.title AS course_title FROM live_sessions ls "
                    "JOIN cohorts ch ON ch.id = ls.cohort_id JOIN courses c ON c.id = ch.course_id WHERE ls.id = ?", (session_id,))
    return s


def attendance_rate(user_id: int, cohort_id: int | None = None) -> int | None:
    """% of past (non-cancelled) sessions attended where attendance was taken."""
    sql = ("SELECT COUNT(*) n, SUM(CASE WHEN a.status IN ('present', 'late') THEN 1 ELSE 0 END) here FROM attendance a "
           "JOIN live_sessions ls ON ls.id = a.session_id WHERE a.user_id = ? AND ls.status = 'scheduled'")
    params = [user_id]
    if cohort_id:
        sql += " AND ls.cohort_id = ?"
        params.append(cohort_id)
    row = query(sql, params, one=True)
    return round(row["here"] * 100 / row["n"]) if row["n"] else None


@bp.route("/admin/sessions/<int:session_id>/attendance", methods=["GET", "POST"])
@admin_required
def attendance(session_id):
    s = _session(session_id)
    students = query("SELECT u.id, u.first_name, u.last_name, u.email, a.status, a.minutes, a.source FROM enrollments e "
                     "JOIN users u ON u.id = e.user_id LEFT JOIN attendance a ON a.session_id = ? AND a.user_id = u.id "
                     "WHERE e.cohort_id = ? AND e.status = 'active' ORDER BY u.last_name, u.first_name",
                     (session_id, s["cohort_id"]))
    if request.method == "POST":
        for st in students:
            status = request.form.get(f"status_{st['id']}", "")
            if status in {"present", "late", "absent"}:
                execute("INSERT INTO attendance (session_id, user_id, status, minutes, source) VALUES (?, ?, ?, ?, 'manual') "
                        "ON CONFLICT(session_id, user_id) DO UPDATE SET status = excluded.status, "
                        "source = CASE WHEN attendance.status = excluded.status THEN attendance.source ELSE 'manual' END",
                        (session_id, st["id"], status, st["minutes"] or 0))
        flash("Attendance saved.", "success")
        return redirect(url_for("live_tools.attendance", session_id=session_id))
    summary = {k: sum(1 for st in students if st["status"] == k) for k in ("present", "late", "absent")}
    return render_template("admin/attendance.html", s=s, students=students, summary=summary,
                           zoom_ready=get_zoom_client() is not None and bool(s["zoom_meeting_id"]))


@bp.post("/admin/sessions/<int:session_id>/attendance/zoom")
@admin_required
def import_zoom(session_id):
    s = _session(session_id)
    client = get_zoom_client()
    back = redirect(url_for("live_tools.attendance", session_id=session_id))
    if client is None or not s["zoom_meeting_id"]:
        flash("This session has no Zoom meeting created through the API, so there's no report to import.", "warning")
        return back
    try:
        people = client.participants(s["zoom_meeting_id"])
    except ZoomError as exc:
        flash(f"Zoom said: {exc}. Reports are available a few minutes after the meeting ends.", "error")
        return back
    minutes_by_email = {}
    for p in people:
        if p["email"]:
            minutes_by_email[p["email"]] = minutes_by_email.get(p["email"], 0) + p["minutes"]
    length = max(int((parse_utc(s["ends_at"]) - parse_utc(s["starts_at"])).total_seconds() // 60), 1)
    marked = 0
    for st in query("SELECT u.id, LOWER(u.email) email FROM enrollments e JOIN users u ON u.id = e.user_id "
                    "WHERE e.cohort_id = ? AND e.status = 'active'", (s["cohort_id"],)):
        mins = minutes_by_email.get(st["email"])
        status = "absent" if mins is None else ("present" if mins >= length - LATE_AFTER_MINUTES else "late")
        execute("INSERT INTO attendance (session_id, user_id, status, minutes, source) VALUES (?, ?, ?, ?, 'zoom') "
                "ON CONFLICT(session_id, user_id) DO UPDATE SET status = excluded.status, minutes = excluded.minutes, source = 'zoom'",
                (session_id, st["id"], status, mins or 0))
        marked += mins is not None
    flash(f"Imported from Zoom: {marked} enrolled student{'s' if marked != 1 else ''} attended. "
          "Students who joined under a different email show as absent: adjust them by hand.", "success")
    return back


# --- Recordings -----------------------------------------------------------------------------------------

@bp.post("/admin/sessions/<int:session_id>/recording")
@admin_required
def recording_upload(session_id):
    s = _session(session_id)
    action = request.form.get("action")
    if action == "upload":
        stored, _, error = save(request.files.get("recording"), "recordings", VIDEO_EXTS, max_mb=current_app.config["VIDEO_MAX_MB"])
        if error:
            flash(error, "error")
        else:
            remove("recordings", s["recording_file"])
            execute("UPDATE live_sessions SET recording_file = ? WHERE id = ?", (stored, session_id))
            if s["recording_published"]:
                _announce_recording(s)
            flash("Recording uploaded.", "success")
    elif action == "remove":
        remove("recordings", s["recording_file"])
        execute("UPDATE live_sessions SET recording_file = '' WHERE id = ?", (session_id,))
        flash("Recording removed.", "info")
    elif action == "toggle":
        publish = 0 if s["recording_published"] else 1
        execute("UPDATE live_sessions SET recording_published = ? WHERE id = ?", (publish, session_id))
        if publish and (s["recording_file"] or s["recording_url"]):
            _announce_recording(s)
        flash("Recording published to students." if publish else "Recording hidden from students.", "info")
    return redirect(url_for("live_tools.attendance", session_id=session_id) + "#recording")


def _announce_recording(s) -> None:
    ids = [r["user_id"] for r in query("SELECT user_id FROM enrollments WHERE cohort_id = ? AND status = 'active'", (s["cohort_id"],))]
    notify(ids, "recording", f"Recording available: {s['title']}", "Watch it any time from your course page.",
           path_for("student.course", cohort_id=s["cohort_id"]))


@bp.get("/dashboard/sessions/<int:session_id>/recording")
@login_required
def recording(session_id):
    s = _session(session_id)
    staff = can_teach(g.user, s["course_id"])
    if not (staff or is_enrolled(g.user["id"], s["cohort_id"])):
        abort(403)
    if not s["recording_file"] or not (s["recording_published"] or staff):
        abort(404)
    return send_private("recordings", s["recording_file"], as_attachment=False)


# --- Host start link --------------------------------------------------------------------------------------

@bp.post("/admin/sessions/<int:session_id>/start")
@admin_required
def start_meeting(session_id):
    s = _session(session_id)
    client = get_zoom_client()
    if client is None or not s["zoom_meeting_id"]:
        if s["zoom_url"]:
            return redirect(s["zoom_url"])
        abort(404)
    try:
        return redirect(client.start_url(s["zoom_meeting_id"]))
    except ZoomError as exc:
        flash(f"Couldn't get the host link from Zoom: {exc}", "error")
        return redirect(url_for("admin.cohort_manage", cohort_id=s["cohort_id"]) + "#sessions")
