"""Logged-in student area: My Courses, course view (schedule, Zoom, materials), profile."""
from datetime import timedelta

from flask import Blueprint, abort, current_app, flash, g, redirect, render_template, request, send_from_directory, url_for

from .auth import MAX_NAME
from .countries import countries
from .db import execute, is_enrolled, query
from .gamification import level_for, user_stats
from .lms import can_access_course, course_progress
from .marketing import subscribe, unsubscribe_email
from .permissions import is_learner
from .security import can_teach, login_required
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
    cohort = query("SELECT course_id FROM cohorts WHERE id = ?", (cohort_id,), one=True)
    if cohort is None:
        abort(404)
    if not (is_enrolled(g.user["id"], cohort_id) or can_teach(g.user, cohort["course_id"])):
        abort(403)


@bp.get("/")
@login_required
def dashboard():
    if not is_learner(g.user):  # staff have no learner area: their home is the admin dashboard
        return redirect(url_for("admin.index"))
    rows = query(
        "SELECT e.cohort_id, e.course_id, c.title AS course_title, c.slug, c.course_type, c.est_hours, c.thumbnail, "
        "ch.name AS cohort_name "
        "FROM enrollments e JOIN courses c ON c.id = e.course_id LEFT JOIN cohorts ch ON ch.id = e.cohort_id "
        "WHERE e.user_id = ? AND e.status = 'active' ORDER BY e.created_at DESC",
        (g.user["id"],),
    )
    now_iso = utcnow().isoformat(timespec="seconds")
    courses = []
    for r in rows:
        nxt = None
        if r["cohort_id"]:
            nxt = query("SELECT * FROM live_sessions WHERE cohort_id = ? AND status = 'scheduled' AND ends_at >= ? "
                        "ORDER BY starts_at LIMIT 1", (r["cohort_id"], now_iso), one=True)
        courses.append({"row": r, "next_session": nxt, "progress": course_progress(r["course_id"], g.user["id"])})
    stats = user_stats(g.user)
    bookings = query("SELECT b.id, s.starts_at, o.title FROM bookings b JOIN coaching_slots s ON s.id = b.slot_id "
                     "JOIN coaching_offerings o ON o.id = s.offering_id WHERE b.user_id = ? AND b.status = 'active' "
                     "AND s.status = 'open' AND s.ends_at >= ? ORDER BY s.starts_at LIMIT 3", (g.user["id"], now_iso))
    return render_template("student/dashboard.html", courses=courses, xp=stats["xp"], level=level_for(stats["xp"]),
                           streak=stats["current_streak"], bookings=bookings)


@bp.get("/cohorts/<int:cohort_id>")
@login_required
def course(cohort_id):
    _require_access(cohort_id)
    cohort = query(
        "SELECT ch.*, c.title AS course_title, c.id AS course_id, c.slug, c.live_platform FROM cohorts ch "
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
    if not can_access_course(g.user, mat["course_id"]):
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
        elif len(first) > MAX_NAME or len(last) > MAX_NAME:
            flash(f"Names can be up to {MAX_NAME} characters.", "error")
        else:
            country = request.form.get("country", "").upper()
            interests = ", ".join(t for t in request.form.getlist("interests") if t)[:500]
            execute("UPDATE users SET first_name = ?, last_name = ?, timezone = ?, country = ?, interests = ?, bio = ? "
                    "WHERE id = ?", (first, last, tz, country if country in countries() else "", interests,
                                     request.form.get("bio", "").strip()[:500], g.user["id"]))
            wants = bool(request.form.get("marketing_opt_in"))
            if wants and not g.user["marketing_opt_in"]:
                subscribe(g.user["email"], first, g.user["id"], "profile")
            elif not wants and g.user["marketing_opt_in"]:
                unsubscribe_email(g.user["email"])
            flash("Profile updated.", "success")
            return redirect(url_for("student.profile"))
    timezones = COMMON_TIMEZONES if g.user["timezone"] in COMMON_TIMEZONES else [g.user["timezone"], *COMMON_TIMEZONES]
    topics = [r["topic"] for r in query("SELECT DISTINCT topic FROM courses WHERE is_published = 1 AND topic != '' ORDER BY topic")]
    mine = {t.strip() for t in g.user["interests"].split(",") if t.strip()}
    pending_email = query("SELECT new_email FROM email_changes WHERE user_id = ?", (g.user["id"],), one=True)
    return render_template("student/profile.html", timezones=timezones, countries=countries(), topics=topics,
                           my_interests=mine, pending_email=pending_email["new_email"] if pending_email else None)
