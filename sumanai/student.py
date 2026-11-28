"""Logged-in student area: My Courses, course view (schedule, Zoom, materials), profile."""
from datetime import timedelta

from flask import Blueprint, abort, current_app, flash, g, redirect, render_template, request, send_from_directory, url_for

from .db import execute, is_enrolled, query
from .security import login_required
from .timeutil import COMMON_TIMEZONES, is_valid_timezone, parse_utc, utcnow

bp = Blueprint("student", __name__, url_prefix="/dashboard")


def session_state(session, now=None) -> str:
    """past | live | joinable | upcoming | cancelled"""
    if session["status"] == "cancelled":
        return "cancelled"
    now = now or utcnow()
    start, end = parse_utc(session["starts_at"]), parse_utc(session["ends_at"])
    if now > end:
        return "past"
    if start <= now <= end:
        return "live"
    if now >= start - timedelta(minutes=current_app.config["JOIN_WINDOW_MINUTES"]):
        return "joinable"
    return "upcoming"


def _require_access(cohort_id: int):
    is_admin = g.user["role"] == "admin"
    if not (is_admin or is_enrolled(g.user["id"], cohort_id)):
        abort(403)


@bp.get("/")
@login_required
def dashboard():
    rows = query(
        "SELECT ch.*, c.title AS course_title, c.slug FROM enrollments e "
        "JOIN cohorts ch ON ch.id = e.cohort_id JOIN courses c ON c.id = ch.course_id "
        "WHERE e.user_id = ? AND e.status = 'active' ORDER BY ch.start_date",
        (g.user["id"],),
    )
    now_iso = utcnow().isoformat(timespec="seconds")
    courses = []
    for cohort in rows:
        nxt = query(
            "SELECT * FROM live_sessions WHERE cohort_id = ? AND status = 'scheduled' AND ends_at >= ? ORDER BY starts_at LIMIT 1",
            (cohort["id"], now_iso), one=True,
        )
        courses.append({"cohort": cohort, "next_session": nxt})
    return render_template("student/dashboard.html", courses=courses)


@bp.get("/cohorts/<int:cohort_id>")
@login_required
def course(cohort_id):
    _require_access(cohort_id)
    cohort = query(
        "SELECT ch.*, c.title AS course_title, c.id AS course_id, c.live_platform FROM cohorts ch "
        "JOIN courses c ON c.id = ch.course_id WHERE ch.id = ?", (cohort_id,), one=True,
    )
    if cohort is None:
        abort(404)
    sessions = [
        {"s": s, "state": session_state(s)}
        for s in query("SELECT * FROM live_sessions WHERE cohort_id = ? ORDER BY starts_at", (cohort_id,))
    ]
    chapters = []
    for ch in query("SELECT * FROM chapters WHERE course_id = ? ORDER BY position, id", (cohort["course_id"],)):
        mats = query("SELECT * FROM materials WHERE chapter_id = ? ORDER BY id", (ch["id"],))
        chapters.append({"chapter": ch, "materials": mats})
    return render_template("student/course.html", cohort=cohort, sessions=sessions, chapters=chapters)


@bp.get("/materials/<int:material_id>/download")
@login_required
def download_material(material_id):
    mat = query(
        "SELECT m.*, ch.course_id FROM materials m JOIN chapters ch ON ch.id = m.chapter_id WHERE m.id = ?",
        (material_id,), one=True,
    )
    if mat is None or mat["kind"] != "file":
        abort(404)
    if g.user["role"] != "admin":
        allowed = query(
            "SELECT 1 FROM enrollments e JOIN cohorts c ON c.id = e.cohort_id "
            "WHERE e.user_id = ? AND e.status = 'active' AND c.course_id = ?",
            (g.user["id"], mat["course_id"]), one=True,
        )
        if not allowed:
            abort(403)
    return send_from_directory(current_app.config["UPLOAD_FOLDER"], mat["stored_name"],
                               as_attachment=True, download_name=mat["original_name"])


@bp.route("/profile", methods=["GET", "POST"])
@login_required
def profile():
    if request.method == "POST":
        first = request.form.get("first_name", "").strip()
        last = request.form.get("last_name", "").strip()
        tz = request.form.get("timezone", "")
        if not first or not last or not is_valid_timezone(tz):
            flash("Please fill in your name and choose a valid time zone.", "error")
        else:
            execute("UPDATE users SET first_name = ?, last_name = ?, timezone = ? WHERE id = ?",
                    (first, last, tz, g.user["id"]))
            flash("Profile updated.", "success")
            return redirect(url_for("student.profile"))
    timezones = COMMON_TIMEZONES if g.user["timezone"] in COMMON_TIMEZONES else [g.user["timezone"], *COMMON_TIMEZONES]
    return render_template("student/profile.html", timezones=timezones)
