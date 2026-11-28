"""Instructor/admin panel (Phase 1): course, cohort, live sessions, Zoom links,
chapter materials, enrollments, orders and contact messages."""
import re
import uuid
from datetime import date
from pathlib import Path

from flask import Blueprint, abort, current_app, flash, redirect, render_template, request, url_for
from werkzeug.utils import secure_filename

from .affiliates import void_commission
from .db import execute, query, seats_taken, transaction
from .mailer import send_email
from .notifications import notify
from .security import admin_required
from .lms import video_embed_url
from .scheduling import WEEKDAY_NAMES, describe_template, generate_occurrences, parse_weekdays
from .timeutil import local_input_to_utc_iso, parse_utc, utc_iso_to_local_input, utcnow_iso
from .zoom import ZoomError, get_zoom_client

bp = Blueprint("admin", __name__, url_prefix="/admin")

LEVELS = ("Beginner", "Intermediate", "Advanced")


def slugify(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")[:80] or "course"


def _get_or_404(sql, params):
    row = query(sql, params, one=True)
    if row is None:
        abort(404)
    return row


def _pounds_to_pence(value: str) -> int | None:
    try:
        amount = round(float(value) * 100)
    except (TypeError, ValueError):
        return None
    return amount if amount >= 0 else None


def _is_http_url(value: str) -> bool:
    return value == "" or value.startswith(("https://", "http://"))


# --- Overview -----------------------------------------------------------------

@bp.get("/")
@admin_required
def index():
    stats = {
        "students": query("SELECT COUNT(*) n FROM users WHERE role = 'student'", one=True)["n"],
        "enrollments": query("SELECT COUNT(*) n FROM enrollments WHERE status = 'active'", one=True)["n"],
        "revenue_pence": query("SELECT COALESCE(SUM(amount_pence), 0) n FROM orders WHERE status = 'paid'", one=True)["n"],
        "unread": query("SELECT COUNT(*) n FROM contact_messages WHERE is_read = 0", one=True)["n"],
        "refunds": query("SELECT COUNT(*) n FROM orders WHERE status = 'refund_required'", one=True)["n"],
        "to_grade": query("SELECT COUNT(*) n FROM submissions WHERE grade IS NULL", one=True)["n"],
        "email_backlog": query("SELECT COUNT(*) n FROM outbox WHERE sent_at IS NULL", one=True)["n"],
        "posts_to_review": query("SELECT COUNT(*) n FROM blog_posts WHERE status = 'pending'", one=True)["n"],
        "comments_to_review": query("SELECT COUNT(*) n FROM blog_comments WHERE status = 'pending'", one=True)["n"],
    }
    upcoming = query(
        "SELECT s.*, ch.name AS cohort_name FROM live_sessions s JOIN cohorts ch ON ch.id = s.cohort_id "
        "WHERE s.status = 'scheduled' AND s.ends_at >= ? ORDER BY s.starts_at LIMIT 8", (utcnow_iso(),),
    )
    courses = query("SELECT * FROM courses ORDER BY created_at DESC")
    return render_template("admin/index.html", stats=stats, upcoming=upcoming, courses=courses)


# --- Courses & curriculum --------------------------------------------------------

COURSE_FIELDS = ("title", "subtitle", "summary", "description", "objectives", "audience",
                 "prerequisites", "topic", "skill_level", "live_platform", "preview_video_url")
COURSE_TYPES = {"cohort": "Scheduled Cohort Course", "self_paced": "Self-Paced"}


def _int(value, default=None):
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


@bp.route("/courses/new", methods=["GET", "POST"])
@bp.route("/courses/<int:course_id>/edit", methods=["GET", "POST"])
@admin_required
def course_form(course_id=None):
    course = _get_or_404("SELECT * FROM courses WHERE id = ?", (course_id,)) if course_id else None
    errors = {}
    f = request.form
    if request.method == "POST":
        data = {k: f.get(k, "").strip() for k in COURSE_FIELDS}
        data["is_published"] = 1 if f.get("is_published") else 0
        data["course_type"] = f.get("course_type", "cohort")
        data["price_pence"] = _pounds_to_pence(f.get("price") or "0")
        data["est_hours"] = _int(f.get("est_hours") or 0, -1)
        data["tpl_weekdays"] = ",".join(str(d) for d in parse_weekdays(",".join(f.getlist("tpl_weekdays"))))
        data["tpl_start_time"] = f.get("tpl_start_time") or "19:00"
        data["tpl_duration_minutes"] = _int(f.get("tpl_duration_minutes"), 0)
        data["tpl_weeks"] = _int(f.get("tpl_weeks"), 0)
        data["default_capacity"] = _int(f.get("default_capacity"), 0)
        slug = slugify(f.get("slug") or data["title"])

        if not data["title"]:
            errors["title"] = "Title is required."
        if data["skill_level"] not in LEVELS:
            errors["skill_level"] = "Choose a skill level."
        if data["course_type"] not in COURSE_TYPES:
            errors["course_type"] = "Choose a course type."
        elif course and data["course_type"] != course["course_type"] and \
                query("SELECT 1 FROM enrollments WHERE course_id = ?", (course["id"],), one=True):
            errors["course_type"] = "Course type can't change once students have enrolled."
        if data["price_pence"] is None:
            errors["price"] = "Enter a price like 49 or 49.99."
        if data["est_hours"] < 0:
            errors["est_hours"] = "Enter a whole number of hours."
        if data["preview_video_url"] and not video_embed_url(data["preview_video_url"]):
            errors["preview_video_url"] = "Use a YouTube or Vimeo link."
        if data["course_type"] == "cohort":
            if not re.fullmatch(r"([01]\d|2[0-3]):[0-5]\d", data["tpl_start_time"]):
                errors["tpl_start_time"] = "Use 24-hour time like 19:00."
            if not 15 <= data["tpl_duration_minutes"] <= 600:
                errors["tpl_duration_minutes"] = "Between 15 and 600 minutes."
            if not 1 <= data["tpl_weeks"] <= 52:
                errors["tpl_weeks"] = "Between 1 and 52 weeks."
            if data["default_capacity"] < 1:
                errors["default_capacity"] = "At least 1 seat."
        if query("SELECT id FROM courses WHERE slug = ? AND id != ?", (slug, course_id or 0), one=True):
            errors["slug"] = "Another course already uses this URL slug."

        if not errors:
            now = utcnow_iso()
            data["slug"] = slug
            if course:
                sets = ", ".join(f"{k} = ?" for k in data)
                execute(f"UPDATE courses SET {sets}, updated_at = ? WHERE id = ?", (*data.values(), now, course_id))
                flash("Course saved.", "success")
            else:
                cols, marks = ", ".join(data), ", ".join("?" for _ in data)
                course_id = execute(f"INSERT INTO courses ({cols}, created_at, updated_at) VALUES ({marks}, ?, ?)",
                                    (*data.values(), now, now))
                nxt = "a cohort" if data["course_type"] == "cohort" else "lessons"
                flash(f"Course created. Now add chapters and {nxt}.", "success")
            return redirect(url_for("admin.course_manage", course_id=course_id))

    if request.method == "POST":
        form = f.to_dict()
        form["tpl_weekdays"] = ",".join(f.getlist("tpl_weekdays"))
    elif course:
        form = dict(course)
        form["price"] = f"{course['price_pence'] / 100:.2f}"
    else:
        form = {"course_type": "cohort", "tpl_weekdays": "1,3", "tpl_start_time": "19:00",
                "tpl_duration_minutes": 120, "tpl_weeks": 6, "default_capacity": 25, "price": "0"}
    return render_template("admin/course_form.html", course=course, errors=errors, levels=LEVELS, form=form,
                           course_types=COURSE_TYPES, weekday_names=WEEKDAY_NAMES,
                           selected_days=parse_weekdays(str(form.get("tpl_weekdays", ""))))


@bp.get("/courses/<int:course_id>")
@admin_required
def course_manage(course_id):
    course = _get_or_404("SELECT * FROM courses WHERE id = ?", (course_id,))
    chapters = []
    for ch in query("SELECT * FROM chapters WHERE course_id = ? ORDER BY position, id", (course_id,)):
        chapters.append({
            "chapter": ch,
            "materials": query("SELECT * FROM materials WHERE chapter_id = ?", (ch["id"],)),
            "lessons": query("SELECT * FROM lessons WHERE chapter_id = ? ORDER BY position, id", (ch["id"],)),
        })
    cohorts = [(c, seats_taken(c["id"])) for c in
               query("SELECT * FROM cohorts WHERE course_id = ? ORDER BY start_date", (course_id,))]
    quizzes = query("SELECT q.*, (SELECT COUNT(*) FROM quiz_questions WHERE quiz_id = q.id) AS n_questions "
                    "FROM quizzes q WHERE course_id = ? ORDER BY id", (course_id,))
    assignments = query("SELECT a.*, (SELECT COUNT(*) FROM submissions WHERE assignment_id = a.id) AS n_subs, "
                        "(SELECT COUNT(*) FROM submissions WHERE assignment_id = a.id AND grade IS NULL) AS n_pending "
                        "FROM assignments a WHERE course_id = ? ORDER BY id", (course_id,))
    students = query("SELECT COUNT(DISTINCT user_id) n FROM enrollments WHERE course_id = ? AND status = 'active'",
                     (course_id,), one=True)["n"]
    return render_template("admin/course_manage.html", course=course, chapters=chapters, cohorts=cohorts,
                           quizzes=quizzes, assignments=assignments, students=students,
                           template_text=describe_template(course))


@bp.post("/courses/<int:course_id>/chapters")
@admin_required
def chapter_create(course_id):
    _get_or_404("SELECT id FROM courses WHERE id = ?", (course_id,))
    title = request.form.get("title", "").strip()
    delivery = request.form.get("delivery", "live")
    if not title or delivery not in {"live", "supplementary"}:
        flash("Chapter needs a title.", "error")
    else:
        pos = query("SELECT COALESCE(MAX(position), 0) + 1 p FROM chapters WHERE course_id = ?", (course_id,), one=True)["p"]
        execute("INSERT INTO chapters (course_id, position, title, summary, delivery) VALUES (?, ?, ?, ?, ?)",
                (course_id, pos, title, request.form.get("summary", "").strip(), delivery))
    return redirect(url_for("admin.course_manage", course_id=course_id) + "#curriculum")


@bp.post("/chapters/<int:chapter_id>/move/<direction>")
@admin_required
def chapter_move(chapter_id, direction):
    ch = _get_or_404("SELECT * FROM chapters WHERE id = ?", (chapter_id,))
    siblings = query("SELECT id FROM chapters WHERE course_id = ? ORDER BY position, id", (ch["course_id"],))
    ids = [r["id"] for r in siblings]
    i = ids.index(chapter_id)
    j = i - 1 if direction == "up" else i + 1
    if 0 <= j < len(ids):
        ids[i], ids[j] = ids[j], ids[i]
        with transaction():
            for pos, cid in enumerate(ids, start=1):
                execute("UPDATE chapters SET position = ? WHERE id = ?", (pos, cid))
    return redirect(url_for("admin.course_manage", course_id=ch["course_id"]) + "#curriculum")


@bp.post("/chapters/<int:chapter_id>/delete")
@admin_required
def chapter_delete(chapter_id):
    ch = _get_or_404("SELECT * FROM chapters WHERE id = ?", (chapter_id,))
    for m in query("SELECT stored_name FROM materials WHERE chapter_id = ? AND stored_name IS NOT NULL", (chapter_id,)):
        (Path(current_app.config["UPLOAD_FOLDER"]) / m["stored_name"]).unlink(missing_ok=True)
    execute("DELETE FROM chapters WHERE id = ?", (chapter_id,))
    flash("Chapter deleted.", "info")
    return redirect(url_for("admin.course_manage", course_id=ch["course_id"]) + "#curriculum")


@bp.post("/chapters/<int:chapter_id>/materials")
@admin_required
def material_create(chapter_id):
    ch = _get_or_404("SELECT * FROM chapters WHERE id = ?", (chapter_id,))
    back = url_for("admin.course_manage", course_id=ch["course_id"]) + "#curriculum"
    title = request.form.get("title", "").strip()
    video_url = request.form.get("video_url", "").strip()
    upload = request.files.get("file")
    now = utcnow_iso()
    if not title:
        flash("Material needs a title.", "error")
    elif upload and upload.filename:
        original = secure_filename(upload.filename)
        ext = original.rsplit(".", 1)[-1].lower() if "." in original else ""
        if ext not in current_app.config["ALLOWED_UPLOAD_EXTENSIONS"]:
            flash(f"File type .{ext or '?'} isn't allowed.", "error")
            return redirect(back)
        stored = f"{uuid.uuid4().hex}.{ext}"  # random name: no guessing, no overwrites
        folder = Path(current_app.config["UPLOAD_FOLDER"])
        folder.mkdir(parents=True, exist_ok=True)
        upload.save(folder / stored)
        execute("INSERT INTO materials (chapter_id, title, kind, stored_name, original_name, created_at) VALUES (?, ?, 'file', ?, ?, ?)",
                (chapter_id, title, stored, original, now))
        flash("File uploaded.", "success")
    elif video_url:
        if not video_url.startswith("https://"):
            flash("Video link must start with https://", "error")
        else:
            execute("INSERT INTO materials (chapter_id, title, kind, video_url, created_at) VALUES (?, ?, 'video', ?, ?)",
                    (chapter_id, title, video_url, now))
            flash("Video added.", "success")
    else:
        flash("Choose a file or paste a video link.", "error")
    return redirect(back)


@bp.post("/materials/<int:material_id>/delete")
@admin_required
def material_delete(material_id):
    m = _get_or_404("SELECT m.*, ch.course_id FROM materials m JOIN chapters ch ON ch.id = m.chapter_id WHERE m.id = ?", (material_id,))
    if m["stored_name"]:
        (Path(current_app.config["UPLOAD_FOLDER"]) / m["stored_name"]).unlink(missing_ok=True)
    execute("DELETE FROM materials WHERE id = ?", (material_id,))
    return redirect(url_for("admin.course_manage", course_id=m["course_id"]) + "#curriculum")


# --- Cohorts --------------------------------------------------------------------

@bp.route("/courses/<int:course_id>/cohorts/new", methods=["GET", "POST"])
@bp.route("/cohorts/<int:cohort_id>/edit", methods=["GET", "POST"])
@admin_required
def cohort_form(course_id=None, cohort_id=None):
    cohort = _get_or_404("SELECT * FROM cohorts WHERE id = ?", (cohort_id,)) if cohort_id else None
    course_id = cohort["course_id"] if cohort else course_id
    course = _get_or_404("SELECT * FROM courses WHERE id = ?", (course_id,))
    if course["course_type"] != "cohort":
        abort(400, description="Self-paced courses don't have cohorts.")
    errors = {}
    form = request.form
    if request.method == "POST":
        name = form.get("name", "").strip()
        start, end = form.get("start_date", ""), form.get("end_date", "")
        generate = not cohort and bool(form.get("generate")) and bool(parse_weekdays(course["tpl_weekdays"]))
        occurrences = []
        if generate:
            try:
                occurrences = _template_occurrences(course, date.fromisoformat(start))
                end = end or utc_iso_to_local_input(occurrences[-1][0])[:10]
            except (ValueError, IndexError):
                pass
        deadline = form.get("enrollment_deadline", "")
        status = form.get("status", "open")
        price = _pounds_to_pence(form.get("price", ""))
        try:
            capacity = int(form.get("capacity", ""))
        except ValueError:
            capacity = 0
        if not name:
            errors["name"] = "Cohort name is required."
        try:
            if date.fromisoformat(end) < date.fromisoformat(start):
                errors["end_date"] = "End date must be on or after the start date."
        except ValueError:
            errors["start_date"] = "Enter valid start and end dates."
        if capacity < 1:
            errors["capacity"] = "Capacity must be at least 1."
        elif cohort and capacity < seats_taken(cohort["id"]):
            errors["capacity"] = "Capacity can't be lower than the number already enrolled."
        if price is None:
            errors["price"] = "Enter a price like 249 or 249.00."
        if status not in {"draft", "open", "closed"}:
            errors["status"] = "Choose a status."
        if not errors:
            deadline_utc = local_input_to_utc_iso(deadline) if deadline else None
            values = (name, start, end, deadline_utc, capacity, price, form.get("schedule_summary", "").strip(), status)
            if cohort:
                execute("UPDATE cohorts SET name=?, start_date=?, end_date=?, enrollment_deadline=?, capacity=?, "
                        "price_pence=?, schedule_summary=?, status=? WHERE id = ?", (*values, cohort["id"]))
                cohort_id = cohort["id"]
                flash("Cohort saved.", "success")
            else:
                cohort_id = execute(
                    "INSERT INTO cohorts (name, start_date, end_date, enrollment_deadline, capacity, price_pence, "
                    "schedule_summary, status, course_id, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (*values, course_id, utcnow_iso()),
                )
                if occurrences:
                    _insert_sessions(cohort_id, occurrences)
                    msg = f"Cohort created with {len(occurrences)} live sessions."
                    if form.get("create_zoom"):
                        msg += " " + _create_zoom_meetings(cohort_id)
                    flash(msg, "success")
                else:
                    flash("Cohort created. Add its live sessions next.", "success")
            return redirect(url_for("admin.cohort_manage", cohort_id=cohort_id))
    if request.method == "GET" and cohort:
        form = dict(cohort)
        form["price"] = f"{cohort['price_pence'] / 100:.2f}"
        form["enrollment_deadline"] = utc_iso_to_local_input(cohort["enrollment_deadline"]) if cohort["enrollment_deadline"] else ""
    elif request.method == "GET":
        form = {"capacity": course["default_capacity"], "schedule_summary": describe_template(course),
                "status": "open", "generate": "1", "create_zoom": "1" if get_zoom_client() else ""}
    return render_template("admin/cohort_form.html", course=course, cohort=cohort, form=form, errors=errors,
                           template_text=describe_template(course), zoom_ready=get_zoom_client() is not None)


def _template_occurrences(course, start: date):
    return generate_occurrences(start, parse_weekdays(course["tpl_weekdays"]), course["tpl_start_time"],
                                course["tpl_duration_minutes"], course["tpl_weeks"], current_app.config["DEFAULT_TIMEZONE"])


def _insert_sessions(cohort_id: int, occurrences) -> None:
    per_week = max(len(occurrences) // max(1, query(
        "SELECT c.tpl_weeks FROM cohorts ch JOIN courses c ON c.id = ch.course_id WHERE ch.id = ?",
        (cohort_id,), one=True)["tpl_weeks"]), 1)
    with transaction():
        for i, (s_utc, e_utc) in enumerate(occurrences):
            execute("INSERT INTO live_sessions (cohort_id, title, starts_at, ends_at) VALUES (?, ?, ?, ?)",
                    (cohort_id, f"Week {i // per_week + 1} · Class {i + 1}", s_utc, e_utc))


def _create_zoom_meetings(cohort_id: int) -> str:
    """Create Zoom meetings for upcoming sessions that have no link yet. Returns a status message."""
    client = get_zoom_client()
    if client is None:
        return "Zoom isn't configured, so add links manually."
    cohort = query("SELECT * FROM cohorts WHERE id = ?", (cohort_id,), one=True)
    pending = query("SELECT * FROM live_sessions WHERE cohort_id = ? AND zoom_url = '' AND status = 'scheduled' "
                    "AND starts_at > ? ORDER BY starts_at", (cohort_id, utcnow_iso()))
    made = 0
    for s in pending:
        minutes = int((parse_utc(s["ends_at"]) - parse_utc(s["starts_at"])).total_seconds() // 60)
        try:
            meeting = client.create_meeting(f"{cohort['name']} · {s['title']}", s["starts_at"], minutes, s["agenda"])
        except ZoomError as exc:
            current_app.logger.error("Zoom create failed for session %s: %s", s["id"], exc)
            return f"Created {made} Zoom meeting(s), then Zoom returned an error: {exc}"
        execute("UPDATE live_sessions SET zoom_url = ?, zoom_meeting_id = ? WHERE id = ?",
                (meeting["join_url"], meeting["id"], s["id"]))
        made += 1
    return f"Created {made} Zoom meeting(s)."


@bp.post("/cohorts/<int:cohort_id>/generate-sessions")
@admin_required
def cohort_generate_sessions(cohort_id):
    cohort = _get_or_404("SELECT * FROM cohorts WHERE id = ?", (cohort_id,))
    course = query("SELECT * FROM courses WHERE id = ?", (cohort["course_id"],), one=True)
    if query("SELECT 1 FROM live_sessions WHERE cohort_id = ?", (cohort_id,), one=True):
        flash("This cohort already has sessions. Delete them first to regenerate.", "warning")
    elif not parse_weekdays(course["tpl_weekdays"]):
        flash("Set class days on the course template first.", "error")
    else:
        occ = _template_occurrences(course, date.fromisoformat(cohort["start_date"]))
        _insert_sessions(cohort_id, occ)
        flash(f"Generated {len(occ)} live sessions from the course template.", "success")
    return redirect(url_for("admin.cohort_manage", cohort_id=cohort_id) + "#sessions")


@bp.post("/cohorts/<int:cohort_id>/zoom")
@admin_required
def cohort_create_zoom(cohort_id):
    _get_or_404("SELECT id FROM cohorts WHERE id = ?", (cohort_id,))
    flash(_create_zoom_meetings(cohort_id), "info")
    return redirect(url_for("admin.cohort_manage", cohort_id=cohort_id) + "#sessions")


@bp.get("/cohorts/<int:cohort_id>")
@admin_required
def cohort_manage(cohort_id):
    cohort = _get_or_404("SELECT ch.*, c.title AS course_title, c.slug FROM cohorts ch JOIN courses c ON c.id = ch.course_id WHERE ch.id = ?", (cohort_id,))
    sessions = query("SELECT * FROM live_sessions WHERE cohort_id = ? ORDER BY starts_at", (cohort_id,))
    enrollments = query(
        "SELECT e.*, u.first_name, u.last_name, u.email, o.amount_pence FROM enrollments e "
        "JOIN users u ON u.id = e.user_id LEFT JOIN orders o ON o.id = e.order_id "
        "WHERE e.cohort_id = ? ORDER BY e.status, e.created_at", (cohort_id,),
    )
    return render_template("admin/cohort_manage.html", cohort=cohort, sessions=sessions,
                           enrollments=enrollments, seats=seats_taken(cohort_id), zoom_ready=get_zoom_client() is not None,
                           to_local_input=utc_iso_to_local_input)


# --- Live sessions ------------------------------------------------------------------

def _session_values(form):
    title = form.get("title", "").strip()
    starts, ends = form.get("starts_at", ""), form.get("ends_at", "")
    zoom = form.get("zoom_url", "").strip()
    recording = form.get("recording_url", "").strip()
    if not title or not starts or not ends:
        return None, "Session needs a title, start and end time."
    s_utc, e_utc = local_input_to_utc_iso(starts), local_input_to_utc_iso(ends)
    if e_utc <= s_utc:
        return None, "Session must end after it starts."
    if not (_is_http_url(zoom) and _is_http_url(recording)):
        return None, "Links must start with https://"
    return (title, form.get("agenda", "").strip(), s_utc, e_utc, zoom, recording), None


@bp.post("/cohorts/<int:cohort_id>/sessions")
@admin_required
def session_create(cohort_id):
    _get_or_404("SELECT id FROM cohorts WHERE id = ?", (cohort_id,))
    values, error = _session_values(request.form)
    if error:
        flash(error, "error")
    else:
        execute("INSERT INTO live_sessions (title, agenda, starts_at, ends_at, zoom_url, recording_url, cohort_id) "
                "VALUES (?, ?, ?, ?, ?, ?, ?)", (*values, cohort_id))
        flash("Live session added.", "success")
    return redirect(url_for("admin.cohort_manage", cohort_id=cohort_id) + "#sessions")


@bp.post("/sessions/<int:session_id>")
@admin_required
def session_update(session_id):
    s = _get_or_404("SELECT * FROM live_sessions WHERE id = ?", (session_id,))
    values, error = _session_values(request.form)
    if error:
        flash(error, "error")
    else:
        moved = (values[2], values[3]) != (s["starts_at"], s["ends_at"])
        execute("UPDATE live_sessions SET title=?, agenda=?, starts_at=?, ends_at=?, zoom_url=?, recording_url=? WHERE id = ?",
                (*values, session_id))
        client = get_zoom_client()
        if moved and s["zoom_meeting_id"] and client and values[4] == s["zoom_url"]:
            minutes = int((parse_utc(values[3]) - parse_utc(values[2])).total_seconds() // 60)
            try:
                client.update_meeting(s["zoom_meeting_id"], values[0], values[2], minutes, values[1])
            except ZoomError as exc:
                flash(f"Saved, but the Zoom meeting couldn't be moved: {exc}", "warning")
        if moved:
            _notify_cohort(s["cohort_id"], f"Schedule change: {values[0]}",
                           f"The live session \"{values[0]}\" has been rescheduled. Check My Courses for the new time.",
                           email=bool(request.form.get("notify")))
        if values[5] and values[5] != s["recording_url"]:
            _notify_cohort(s["cohort_id"], f"Recording available: {values[0]}",
                           f"The recording of \"{values[0]}\" is now available in your Live sessions list.", email=False)
        flash("Session updated.", "success")
    return redirect(url_for("admin.cohort_manage", cohort_id=s["cohort_id"]) + "#sessions")


@bp.post("/sessions/<int:session_id>/cancel")
@admin_required
def session_cancel(session_id):
    s = _get_or_404("SELECT * FROM live_sessions WHERE id = ?", (session_id,))
    new_status = "scheduled" if s["status"] == "cancelled" else "cancelled"
    execute("UPDATE live_sessions SET status = ? WHERE id = ?", (new_status, session_id))
    if new_status == "cancelled":
        _notify_cohort(s["cohort_id"], f"Cancelled: {s['title']}",
                       f"The live session \"{s['title']}\" has been cancelled. We'll share catch-up details soon.",
                       email=bool(request.form.get("notify")))
    flash(f"Session {'cancelled' if new_status == 'cancelled' else 'restored'}.", "info")
    return redirect(url_for("admin.cohort_manage", cohort_id=s["cohort_id"]) + "#sessions")


@bp.post("/sessions/<int:session_id>/delete")
@admin_required
def session_delete(session_id):
    s = _get_or_404("SELECT * FROM live_sessions WHERE id = ?", (session_id,))
    execute("DELETE FROM live_sessions WHERE id = ?", (session_id,))
    return redirect(url_for("admin.cohort_manage", cohort_id=s["cohort_id"]) + "#sessions")


def _notify_cohort(cohort_id: int, subject: str, body: str, email: bool = True) -> None:
    """In-app notification for every active student in the cohort; email too when asked."""
    students = query("SELECT u.id, u.email, u.first_name FROM enrollments e JOIN users u ON u.id = e.user_id "
                     "WHERE e.cohort_id = ? AND e.status = 'active'", (cohort_id,))
    notify([u["id"] for u in students], "schedule", subject, body, url_for("student.course", cohort_id=cohort_id))
    if email:
        for u in students:
            send_email(u["email"], subject, f"Hi {u['first_name']},\n\n{body}\n\nSuman")


# --- Enrollments --------------------------------------------------------------------

@bp.post("/cohorts/<int:cohort_id>/enrollments")
@admin_required
def enrollment_add(cohort_id):
    cohort = _get_or_404("SELECT * FROM cohorts WHERE id = ?", (cohort_id,))
    email = request.form.get("email", "").strip().lower()
    user = query("SELECT * FROM users WHERE email = ?", (email,), one=True)
    if user is None:
        flash("No account with that email. Ask the student to register first.", "error")
    else:
        with transaction():
            existing = query("SELECT * FROM enrollments WHERE user_id = ? AND cohort_id = ?", (user["id"], cohort_id), one=True)
            if existing and existing["status"] == "active":
                flash("Student is already enrolled.", "info")
            elif seats_taken(cohort_id) >= cohort["capacity"] and not request.form.get("override"):
                flash("Cohort is full. Tick 'allow over capacity' to add anyway.", "warning")
            else:
                if existing:
                    execute("UPDATE enrollments SET status = 'active', source = 'manual' WHERE id = ?", (existing["id"],))
                else:
                    execute("INSERT INTO enrollments (user_id, course_id, cohort_id, source, created_at) VALUES (?, ?, ?, 'manual', ?)",
                            (user["id"], cohort["course_id"], cohort_id, utcnow_iso()))
                flash(f"{user['first_name']} enrolled (complimentary).", "success")
    return redirect(url_for("admin.cohort_manage", cohort_id=cohort_id) + "#students")


@bp.post("/enrollments/<int:enrollment_id>/toggle")
@admin_required
def enrollment_toggle(enrollment_id):
    e = _get_or_404("SELECT * FROM enrollments WHERE id = ?", (enrollment_id,))
    new = "cancelled" if e["status"] == "active" else "active"
    execute("UPDATE enrollments SET status = ? WHERE id = ?", (new, enrollment_id))
    if new == "cancelled" and e["order_id"]:
        flash("Unenrolled. This was a paid enrollment — issue any refund in your payment dashboard.", "warning")
    else:
        flash("Enrollment updated.", "info")
    return redirect(url_for("admin.cohort_manage", cohort_id=e["cohort_id"]) + "#students")


# --- Orders, messages, outbox --------------------------------------------------------------

@bp.get("/orders")
@admin_required
def orders():
    status = request.args.get("status", "")
    sql = ("SELECT o.*, u.email, COALESCE(ch.name, c.title) AS cohort_name, cp.code AS coupon_code FROM orders o "
           "JOIN users u ON u.id = o.user_id JOIN courses c ON c.id = o.course_id "
           "LEFT JOIN cohorts ch ON ch.id = o.cohort_id LEFT JOIN coupons cp ON cp.id = o.coupon_id")
    params = []
    if status in {"pending", "paid", "failed", "refund_required", "refunded"}:
        sql += " WHERE o.status = ?"
        params.append(status)
    rows = query(sql + " ORDER BY o.created_at DESC LIMIT 500", params)
    return render_template("admin/orders.html", orders=rows, status=status)


@bp.post("/orders/<int:order_id>/mark-refunded")
@admin_required
def order_mark_refunded(order_id):
    o = _get_or_404("SELECT * FROM orders WHERE id = ?", (order_id,))
    if o["status"] in {"paid", "refund_required"}:
        execute("UPDATE orders SET status = 'refunded' WHERE id = ?", (order_id,))
        execute("UPDATE enrollments SET status = 'cancelled' WHERE order_id = ?", (order_id,))
        previous = void_commission(order_id)
        flash("Order marked refunded and enrollment cancelled."
              + (" The affiliate commission was already paid out: recover it manually." if previous == "paid"
                 else " Its affiliate commission was voided." if previous else ""), "info")
    return redirect(url_for("admin.orders"))


@bp.get("/messages")
@admin_required
def messages():
    return render_template("admin/messages.html",
                           messages=query("SELECT * FROM contact_messages ORDER BY created_at DESC LIMIT 500"))


@bp.post("/messages/<int:message_id>/read")
@admin_required
def message_read(message_id):
    execute("UPDATE contact_messages SET is_read = 1 - is_read WHERE id = ?", (message_id,))
    return redirect(url_for("admin.messages"))


@bp.get("/outbox")
@admin_required
def outbox():
    return render_template("admin/outbox.html", emails=query("SELECT * FROM outbox ORDER BY id DESC LIMIT 200"))
