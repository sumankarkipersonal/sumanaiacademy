"""Content tools for instructors and content managers: course SEO/thumbnail/certificate
pricing, drip release for chapters and lessons, lesson videos and downloadable
resources, drag-and-drop reordering, quiz timers, and image uploads for the lesson
and blog editors (students can upload images for their own blog posts too)."""
from flask import Blueprint, abort, current_app, flash, jsonify, redirect, render_template, request, url_for

from .admin import _get_or_404, _pounds_to_pence
from .db import execute, query, sql_int, transaction
from .security import admin_required, login_required
from .timeutil import local_input_to_utc_iso, utc_iso_to_local_input, utcnow_iso
from .uploads import IMAGE_EXTS, VIDEO_EXTS, remove, save

bp = Blueprint("content_tools", __name__, url_prefix="/admin")
RESOURCE_EXTS = {"pdf", "zip", "py", "ipynb", "pptx", "docx", "xlsx", "csv", "txt", "md", "json", "png", "jpg", "jpeg"}


def _release_from_form(f) -> tuple[int | None, str | None, str | None]:
    """(release_days, release_at, error) from a drip form."""
    mode = f.get("release_mode", "now")
    if mode == "days":
        days = f.get("release_days", type=sql_int)
        if days is None or days < 0 or days > 730:
            return None, None, "Enter a number of days between 0 and 730."
        return days or None, None, None
    if mode == "date":
        try:
            return None, local_input_to_utc_iso(f.get("release_at", "")), None
        except ValueError:
            return None, None, "Enter the date and time the content unlocks."
    return None, None, None


def release_label(item) -> str:
    if item["release_days"]:
        return f"Unlocks {item['release_days']} day{'s' if item['release_days'] != 1 else ''} after enrolling"
    if item["release_at"]:
        return "Unlocks on a set date"
    return ""


# --- Course extras ---------------------------------------------------------------------------------

@bp.route("/courses/<int:course_id>/extras", methods=["GET", "POST"])
@admin_required
def course_extras(course_id):
    course = _get_or_404("SELECT * FROM courses WHERE id = ?", (course_id,))
    if request.method == "POST":
        f = request.form
        cert_price = _pounds_to_pence(f.get("certificate_price", "0") or "0")
        if cert_price is None:
            flash("Enter the certificate price as a number, e.g. 15 (or 0 to include it).", "error")
            return redirect(url_for("content_tools.course_extras", course_id=course_id))
        thumb = course["thumbnail"]
        if f.get("remove_thumbnail"):
            remove("public", thumb)
            thumb = ""
        elif request.files.get("thumbnail") and request.files["thumbnail"].filename:
            stored, _, error = save(request.files["thumbnail"], "public", IMAGE_EXTS - {"gif"}, max_mb=3)
            if error:
                flash(error, "error")
                return redirect(url_for("content_tools.course_extras", course_id=course_id))
            remove("public", thumb)
            thumb = stored
        execute("UPDATE courses SET thumbnail = ?, meta_title = ?, meta_description = ?, certificate_price_pence = ?, "
                "in_subscription = ? WHERE id = ?",
                (thumb, f.get("meta_title", "").strip()[:70], f.get("meta_description", "").strip()[:170], cert_price,
                 1 if f.get("in_subscription") else 0, course_id))
        flash("Saved.", "success")
        return redirect(url_for("admin.course_manage", course_id=course_id))
    return render_template("admin/course_extras.html", course=course)


# --- Drip release ----------------------------------------------------------------------------------

@bp.post("/chapters/<int:chapter_id>/release")
@admin_required
def chapter_release(chapter_id):
    ch = _get_or_404("SELECT * FROM chapters WHERE id = ?", (chapter_id,))
    days, at, error = _release_from_form(request.form)
    if error:
        flash(error, "error")
    else:
        execute("UPDATE chapters SET release_days = ?, release_at = ? WHERE id = ?", (days, at, chapter_id))
        flash("Release schedule saved.", "success")
    return redirect(url_for("admin.course_manage", course_id=ch["course_id"]) + "#curriculum")


# --- Lesson extras: video upload, resources, release -------------------------------------------------

def _lesson(lesson_id):
    return _get_or_404("SELECT l.*, c.course_id, c.title AS chapter_title, co.slug FROM lessons l JOIN chapters c "
                       "ON c.id = l.chapter_id JOIN courses co ON co.id = c.course_id WHERE l.id = ?", (lesson_id,))


@bp.route("/lessons/<int:lesson_id>/extras", methods=["GET", "POST"])
@admin_required
def lesson_extras(lesson_id):
    les = _lesson(lesson_id)
    back = url_for("content_tools.lesson_extras", lesson_id=lesson_id)
    if request.method == "POST":
        action = request.form.get("action")
        if action == "release":
            days, at, error = _release_from_form(request.form)
            if error:
                flash(error, "error")
            else:
                execute("UPDATE lessons SET release_days = ?, release_at = ? WHERE id = ?", (days, at, lesson_id))
                flash("Release schedule saved.", "success")
        elif action == "video":
            stored, _, error = save(request.files.get("video"), "videos", VIDEO_EXTS, max_mb=current_app.config["VIDEO_MAX_MB"])
            if error:
                flash(error, "error")
            else:
                remove("videos", les["video_file"])
                execute("UPDATE lessons SET video_file = ? WHERE id = ?", (stored, lesson_id))
                flash("Video uploaded. It plays in the lesson instead of any video link.", "success")
        elif action == "remove_video":
            remove("videos", les["video_file"])
            execute("UPDATE lessons SET video_file = '' WHERE id = ?", (lesson_id,))
            flash("Video removed.", "info")
        elif action == "resource":
            stored, original, error = save(request.files.get("file"), "resources", RESOURCE_EXTS, max_mb=50)
            if error:
                flash(error, "error")
            else:
                title = request.form.get("title", "").strip() or original
                execute("INSERT INTO lesson_resources (lesson_id, title, stored_name, original_name, created_at) "
                        "VALUES (?, ?, ?, ?, ?)", (lesson_id, title[:200], stored, original, utcnow_iso()))
                flash("Resource added.", "success")
        return redirect(back)
    resources = query("SELECT * FROM lesson_resources WHERE lesson_id = ? ORDER BY id", (lesson_id,))
    release_at_local = utc_iso_to_local_input(les["release_at"]) if les["release_at"] else ""
    return render_template("admin/lesson_extras.html", lesson=les, resources=resources, release_at_local=release_at_local,
                           video_max=current_app.config["VIDEO_MAX_MB"])


@bp.post("/resources/<int:resource_id>/delete")
@admin_required
def resource_delete(resource_id):
    res = _get_or_404("SELECT * FROM lesson_resources WHERE id = ?", (resource_id,))
    remove("resources", res["stored_name"])
    execute("DELETE FROM lesson_resources WHERE id = ?", (resource_id,))
    flash("Resource removed.", "info")
    return redirect(url_for("content_tools.lesson_extras", lesson_id=res["lesson_id"]))


# --- Drag-and-drop reordering ------------------------------------------------------------------------

@bp.post("/courses/<int:course_id>/reorder")
@admin_required
def reorder(course_id):
    """Save a new order sent by the drag-and-drop list: kind=chapters, or kind=lessons&chapter_id=N."""
    _get_or_404("SELECT id FROM courses WHERE id = ?", (course_id,))
    try:
        ids = [int(x) for x in request.form.get("order", "").split(",") if x]
    except ValueError:
        abort(400)
    if request.values.get("kind") == "lessons":
        chapter_id = request.values.get("chapter_id", type=sql_int)
        valid = {r["id"] for r in query("SELECT l.id FROM lessons l JOIN chapters c ON c.id = l.chapter_id "
                                        "WHERE l.chapter_id = ? AND c.course_id = ?", (chapter_id, course_id))}
        table = "lessons"
    else:
        valid = {r["id"] for r in query("SELECT id FROM chapters WHERE course_id = ?", (course_id,))}
        table = "chapters"
    if set(ids) != valid or len(ids) != len(valid):
        return jsonify(ok=False, error="The list changed: reload the page."), 409
    with transaction():
        for pos, item_id in enumerate(ids, start=1):
            execute(f"UPDATE {table} SET position = ? WHERE id = ?", (pos, item_id))
    return jsonify(ok=True)


# --- Quiz timer & lesson link ---------------------------------------------------------------------------

@bp.post("/quizzes/<int:quiz_id>/settings")
@admin_required
def quiz_settings(quiz_id):
    quiz = _get_or_404("SELECT * FROM quizzes WHERE id = ?", (quiz_id,))
    minutes = request.form.get("time_limit_minutes", type=sql_int) or 0
    lesson_id = request.form.get("lesson_id", type=sql_int)
    if lesson_id and not query("SELECT 1 FROM lessons l JOIN chapters c ON c.id = l.chapter_id WHERE l.id = ? AND c.course_id = ?",
                               (lesson_id, quiz["course_id"]), one=True):
        lesson_id = None
    execute("UPDATE quizzes SET time_limit_minutes = ?, lesson_id = ? WHERE id = ?",
            (max(0, min(minutes, 600)), lesson_id or None, quiz_id))
    flash("Timer and lesson link saved.", "success")
    return redirect(url_for("admin_lms.quiz_manage", quiz_id=quiz_id))


# --- Editor image uploads ------------------------------------------------------------------------------

def _back():
    ref = request.referrer or ""
    return ref if ref.startswith(request.host_url) else url_for("student.dashboard")


def _image_response():
    stored, original, error = save(request.files.get("image"), "public", IMAGE_EXTS, max_mb=3)
    if error:
        if request.accept_mimetypes.best == "application/json" or request.headers.get("X-Requested-With"):
            return jsonify(ok=False, error=error), 400
        flash(error, "error")
        return redirect(_back())
    url = url_for("site.media", name=stored)
    alt = (original.rsplit(".", 1)[0] or "image").replace("_", " ")
    markdown = f"![{alt}]({url})"
    if request.accept_mimetypes.best == "application/json" or request.headers.get("X-Requested-With"):
        return jsonify(ok=True, url=url, markdown=markdown)
    flash(f"Image uploaded. Paste this into the text: {markdown}", "success")
    return redirect(_back())


@bp.post("/upload-image")
@admin_required
def editor_image():
    return _image_response()


student_bp = Blueprint("content_uploads", __name__)


@student_bp.post("/dashboard/upload-image")
@login_required
def student_image():
    """Images for a student's own blog posts (public once the post is published)."""
    from flask import g

    from .community import can_blog
    from .permissions import is_staff
    if not (is_staff(g.user) or can_blog(g.user)):
        abort(403)
    return _image_response()
