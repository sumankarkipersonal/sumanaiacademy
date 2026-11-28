"""Instructor/admin panel (Phase 1): course, cohort, live sessions, Zoom links,
chapter materials, enrollments, orders and contact messages."""
import re
import uuid
from datetime import date
from pathlib import Path

from flask import Blueprint, abort, current_app, flash, redirect, render_template, request, url_for
from werkzeug.utils import secure_filename

from .db import execute, query, seats_taken, transaction
from .mailer import send_email
from .security import admin_required
from .timeutil import local_input_to_utc_iso, utc_iso_to_local_input, utcnow_iso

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
    }
    upcoming = query(
        "SELECT s.*, ch.name AS cohort_name FROM live_sessions s JOIN cohorts ch ON ch.id = s.cohort_id "
        "WHERE s.status = 'scheduled' AND s.ends_at >= ? ORDER BY s.starts_at LIMIT 8", (utcnow_iso(),),
    )
    courses = query("SELECT * FROM courses ORDER BY created_at DESC")
    return render_template("admin/index.html", stats=stats, upcoming=upcoming, courses=courses)


# --- Courses & curriculum --------------------------------------------------------

COURSE_FIELDS = ("title", "subtitle", "summary", "description", "objectives", "audience",
                 "prerequisites", "topic", "skill_level", "live_platform")


@bp.route("/courses/new", methods=["GET", "POST"])
@bp.route("/courses/<int:course_id>/edit", methods=["GET", "POST"])
@admin_required
def course_form(course_id=None):
    course = _get_or_404("SELECT * FROM courses WHERE id = ?", (course_id,)) if course_id else None
    errors = {}
    if request.method == "POST":
        data = {f: request.form.get(f, "").strip() for f in COURSE_FIELDS}
        data["is_published"] = 1 if request.form.get("is_published") else 0
        slug = slugify(request.form.get("slug") or data["title"])
        if not data["title"]:
            errors["title"] = "Title is required."
        if data["skill_level"] not in LEVELS:
            errors["skill_level"] = "Choose a skill level."
        clash = query("SELECT id FROM courses WHERE slug = ? AND id != ?", (slug, course_id or 0), one=True)
        if clash:
            errors["slug"] = "Another course already uses this URL slug."
        if not errors:
            now = utcnow_iso()
            if course:
                sets = ", ".join(f"{f} = ?" for f in data)
                execute(f"UPDATE courses SET {sets}, slug = ?, updated_at = ? WHERE id = ?",
                        (*data.values(), slug, now, course_id))
                flash("Course saved.", "success")
            else:
                cols = ", ".join(data)
                marks = ", ".join("?" for _ in data)
                course_id = execute(
                    f"INSERT INTO courses ({cols}, slug, course_type, created_at, updated_at) VALUES ({marks}, ?, 'cohort', ?, ?)",
                    (*data.values(), slug, now, now),
                )
                flash("Course created. Now add chapters and a cohort.", "success")
            return redirect(url_for("admin.course_manage", course_id=course_id))
    return render_template("admin/course_form.html", course=course, errors=errors, levels=LEVELS,
                           form=request.form if request.method == "POST" else (dict(course) if course else {}))


@bp.get("/courses/<int:course_id>")
@admin_required
def course_manage(course_id):
    course = _get_or_404("SELECT * FROM courses WHERE id = ?", (course_id,))
    chapters = []
    for ch in query("SELECT * FROM chapters WHERE course_id = ? ORDER BY position, id", (course_id,)):
        chapters.append({"chapter": ch, "materials": query("SELECT * FROM materials WHERE chapter_id = ?", (ch["id"],))})
    cohorts = [(c, seats_taken(c["id"])) for c in
               query("SELECT * FROM cohorts WHERE course_id = ? ORDER BY start_date", (course_id,))]
    return render_template("admin/course_manage.html", course=course, chapters=chapters, cohorts=cohorts)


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
    errors = {}
    form = request.form
    if request.method == "POST":
        name = form.get("name", "").strip()
        start, end = form.get("start_date", ""), form.get("end_date", "")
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
                flash("Cohort created. Add its live sessions next.", "success")
            return redirect(url_for("admin.cohort_manage", cohort_id=cohort_id))
    if request.method == "GET" and cohort:
        form = dict(cohort)
        form["price"] = f"{cohort['price_pence'] / 100:.2f}"
        form["enrollment_deadline"] = utc_iso_to_local_input(cohort["enrollment_deadline"]) if cohort["enrollment_deadline"] else ""
    return render_template("admin/cohort_form.html", course=course, cohort=cohort, form=form, errors=errors)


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
                           enrollments=enrollments, seats=seats_taken(cohort_id),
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
        if moved and request.form.get("notify"):
            _notify_cohort(s["cohort_id"], f"Schedule change: {values[0]}",
                           f"The live session \"{values[0]}\" has been rescheduled. Check My Courses for the new time.")
        flash("Session updated.", "success")
    return redirect(url_for("admin.cohort_manage", cohort_id=s["cohort_id"]) + "#sessions")


@bp.post("/sessions/<int:session_id>/cancel")
@admin_required
def session_cancel(session_id):
    s = _get_or_404("SELECT * FROM live_sessions WHERE id = ?", (session_id,))
    new_status = "scheduled" if s["status"] == "cancelled" else "cancelled"
    execute("UPDATE live_sessions SET status = ? WHERE id = ?", (new_status, session_id))
    if new_status == "cancelled" and request.form.get("notify"):
        _notify_cohort(s["cohort_id"], f"Cancelled: {s['title']}",
                       f"The live session \"{s['title']}\" has been cancelled. We'll share catch-up details soon.")
    flash(f"Session {'cancelled' if new_status == 'cancelled' else 'restored'}.", "info")
    return redirect(url_for("admin.cohort_manage", cohort_id=s["cohort_id"]) + "#sessions")


@bp.post("/sessions/<int:session_id>/delete")
@admin_required
def session_delete(session_id):
    s = _get_or_404("SELECT * FROM live_sessions WHERE id = ?", (session_id,))
    execute("DELETE FROM live_sessions WHERE id = ?", (session_id,))
    return redirect(url_for("admin.cohort_manage", cohort_id=s["cohort_id"]) + "#sessions")


def _notify_cohort(cohort_id: int, subject: str, body: str) -> None:
    for u in query("SELECT u.email, u.first_name FROM enrollments e JOIN users u ON u.id = e.user_id "
                   "WHERE e.cohort_id = ? AND e.status = 'active'", (cohort_id,)):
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
                    execute("INSERT INTO enrollments (user_id, cohort_id, source, created_at) VALUES (?, ?, 'manual', ?)",
                            (user["id"], cohort_id, utcnow_iso()))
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
    rows = query("SELECT o.*, u.email, ch.name AS cohort_name FROM orders o JOIN users u ON u.id = o.user_id "
                 "JOIN cohorts ch ON ch.id = o.cohort_id ORDER BY o.created_at DESC LIMIT 500")
    return render_template("admin/orders.html", orders=rows)


@bp.post("/orders/<int:order_id>/mark-refunded")
@admin_required
def order_mark_refunded(order_id):
    o = _get_or_404("SELECT * FROM orders WHERE id = ?", (order_id,))
    if o["status"] in {"paid", "refund_required"}:
        execute("UPDATE orders SET status = 'refunded' WHERE id = ?", (order_id,))
        execute("UPDATE enrollments SET status = 'cancelled' WHERE order_id = ?", (order_id,))
        flash("Order marked refunded and enrollment cancelled.", "info")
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
