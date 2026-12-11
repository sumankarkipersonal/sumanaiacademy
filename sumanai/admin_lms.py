"""Admin: lesson builder, quiz builder & results, assignment builder & grading,
self-paced enrollments, and the instructor blog."""
import json
import re
from pathlib import Path

from flask import Blueprint, abort, current_app, flash, g, redirect, render_template, request, send_from_directory, url_for

from .admin import _get_or_404, _int, slugify
from .certificates import eligible_users
from .db import execute, query, transaction
from .emails import send_template
from .enrollment import enrollment_refusal, find_enrollment, upsert_enrollment
from .gamification import award_badges
from .lms import correct_answer_text, grade_quiz, progress_map, progress_of, question_options, render_markdown, video_embed_url
from .notifications import notify
from .security import admin_required, require_course_scope
from .timeutil import local_input_to_utc_iso, utc_iso_to_local_input, utcnow_iso

bp = Blueprint("admin_lms", __name__, url_prefix="/admin")


def _back_to_course(course_id: int, anchor: str = "curriculum"):
    return redirect(url_for("admin.course_manage", course_id=course_id) + f"#{anchor}")


def _course_chapters(course_id: int):
    return query("SELECT * FROM chapters WHERE course_id = ? ORDER BY position, id", (course_id,))


def _chapter_id_for(course_id: int, raw):
    cid = _int(raw)
    if cid and query("SELECT 1 FROM chapters WHERE id = ? AND course_id = ?", (cid, course_id), one=True):
        return cid
    return None


# --- Lessons ------------------------------------------------------------------------

@bp.post("/chapters/<int:chapter_id>/lessons")
@admin_required
def lesson_create(chapter_id):
    ch = _get_or_404("SELECT * FROM chapters WHERE id = ?", (chapter_id,))
    title = request.form.get("title", "").strip()
    if not title:
        flash("Lesson needs a title.", "error")
        return _back_to_course(ch["course_id"])
    pos = query("SELECT COALESCE(MAX(position), 0) + 1 p FROM lessons WHERE chapter_id = ?", (chapter_id,), one=True)["p"]
    now = utcnow_iso()
    lesson_id = execute("INSERT INTO lessons (chapter_id, position, title, created_at, updated_at) VALUES (?, ?, ?, ?, ?)",
                        (chapter_id, pos, title, now, now))
    return redirect(url_for("admin_lms.lesson_edit", lesson_id=lesson_id))


@bp.route("/lessons/<int:lesson_id>/edit", methods=["GET", "POST"])
@admin_required
def lesson_edit(lesson_id):
    lesson = _get_or_404("SELECT l.*, c.course_id, c.title AS chapter_title FROM lessons l "
                         "JOIN chapters c ON c.id = l.chapter_id WHERE l.id = ?", (lesson_id,))
    errors = {}
    if request.method == "POST":
        f = request.form
        title, body = f.get("title", "").strip(), f.get("body", "")
        video = f.get("video_url", "").strip()
        duration = _int(f.get("duration_minutes") or 0, -1)
        if not title:
            errors["title"] = "Title is required."
        if video and not video_embed_url(video):
            errors["video_url"] = "Use a YouTube or Vimeo link."
        if duration < 0:
            errors["duration_minutes"] = "Whole minutes only."
        if not errors:
            execute("UPDATE lessons SET title=?, body=?, video_url=?, duration_minutes=?, is_preview=?, updated_at=? WHERE id = ?",
                    (title, body, video, duration, 1 if f.get("is_preview") else 0, utcnow_iso(), lesson_id))
            flash("Lesson saved.", "success")
            if f.get("action") == "save_close":
                return _back_to_course(lesson["course_id"])
            return redirect(url_for("admin_lms.lesson_edit", lesson_id=lesson_id))
        form = f
    else:
        form = dict(lesson)
    preview = render_markdown(form.get("body", ""))
    return render_template("admin/lesson_form.html", lesson=lesson, form=form, errors=errors, preview=preview,
                           embed=video_embed_url(form.get("video_url", "")))


@bp.post("/lessons/<int:lesson_id>/move/<direction>")
@admin_required
def lesson_move(lesson_id, direction):
    lesson = _get_or_404("SELECT l.*, c.course_id FROM lessons l JOIN chapters c ON c.id = l.chapter_id WHERE l.id = ?", (lesson_id,))
    ids = [r["id"] for r in query("SELECT id FROM lessons WHERE chapter_id = ? ORDER BY position, id", (lesson["chapter_id"],))]
    i = ids.index(lesson_id)
    j = i - 1 if direction == "up" else i + 1
    if 0 <= j < len(ids):
        ids[i], ids[j] = ids[j], ids[i]
        with transaction():
            for pos, lid in enumerate(ids, start=1):
                execute("UPDATE lessons SET position = ? WHERE id = ?", (pos, lid))
    return _back_to_course(lesson["course_id"])


@bp.post("/lessons/<int:lesson_id>/delete")
@admin_required
def lesson_delete(lesson_id):
    lesson = _get_or_404("SELECT l.*, c.course_id FROM lessons l JOIN chapters c ON c.id = l.chapter_id WHERE l.id = ?", (lesson_id,))
    execute("DELETE FROM lessons WHERE id = ?", (lesson_id,))
    flash("Lesson deleted.", "info")
    return _back_to_course(lesson["course_id"])


# --- Quizzes ------------------------------------------------------------------------

@bp.route("/courses/<int:course_id>/quizzes/new", methods=["GET", "POST"])
@bp.route("/quizzes/<int:quiz_id>", methods=["GET", "POST"])
@admin_required
def quiz_manage(course_id=None, quiz_id=None):
    quiz = _get_or_404("SELECT * FROM quizzes WHERE id = ?", (quiz_id,)) if quiz_id else None
    course = _get_or_404("SELECT * FROM courses WHERE id = ?", (quiz["course_id"] if quiz else course_id,))
    errors = {}
    if request.method == "POST":
        f = request.form
        title = f.get("title", "").strip()
        pass_percent, attempts = _int(f.get("pass_percent"), -1), _int(f.get("max_attempts") or 0, -1)
        if not title:
            errors["title"] = "Title is required."
        if not 0 <= pass_percent <= 100:
            errors["pass_percent"] = "Between 0 and 100."  # noqa: S105
        if attempts < 0:
            errors["max_attempts"] = "0 (unlimited) or more."
        if not errors:
            values = (title, f.get("description", "").strip(), _chapter_id_for(course["id"], f.get("chapter_id")),
                      pass_percent, attempts, 1 if f.get("is_published") else 0)
            if quiz:
                execute("UPDATE quizzes SET title=?, description=?, chapter_id=?, pass_percent=?, max_attempts=?, is_published=? "
                        "WHERE id = ?", (*values, quiz["id"]))
                flash("Quiz settings saved.", "success")
            else:
                quiz_id = execute("INSERT INTO quizzes (title, description, chapter_id, pass_percent, max_attempts, is_published, "
                                  "course_id, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)", (*values, course["id"], utcnow_iso()))
                flash("Quiz created. Add questions below.", "success")
            return redirect(url_for("admin_lms.quiz_manage", quiz_id=quiz_id))
    form = request.form if request.method == "POST" else (dict(quiz) if quiz else {"pass_percent": 70, "max_attempts": 0})
    questions = query("SELECT * FROM quiz_questions WHERE quiz_id = ? ORDER BY position, id", (quiz["id"],)) if quiz else []
    return render_template("admin/quiz_manage.html", quiz=quiz, course=course, form=form, errors=errors,
                           chapters=_course_chapters(course["id"]), questions=questions,
                           options_of=question_options, answer_of=correct_answer_text,
                           lessons=query("SELECT l.id, l.title FROM lessons l JOIN chapters c ON c.id = l.chapter_id "
                                         "WHERE c.course_id = ? ORDER BY c.position, c.id, l.position, l.id", (course["id"],)))


@bp.post("/quizzes/<int:quiz_id>/questions")
@admin_required
def question_create(quiz_id):
    quiz = _get_or_404("SELECT * FROM quizzes WHERE id = ?", (quiz_id,))
    f = request.form
    kind, prompt = f.get("kind"), f.get("prompt", "").strip()
    points = _int(f.get("points") or 1, 0)
    options, answer, error = [], "", None
    if kind == "mcq":
        options = [o.strip() for o in f.get("options", "").splitlines() if o.strip()]
        idx = _int(f.get("correct_option"), 0) - 1
        if len(options) < 2:
            error = "Multiple choice needs at least two options (one per line)."
        elif not 0 <= idx < len(options):
            error = f"Correct option must be a number from 1 to {len(options)}."
        answer = str(idx)
    elif kind == "true_false":
        answer = "true" if f.get("correct_tf") == "true" else "false"
    elif kind in {"short_answer", "fill_blank"}:
        field_name = "accepted" if kind == "short_answer" else "accepted_blank"
        accepted = [a.strip() for a in f.get(field_name, "").replace("\n", "|").split("|") if a.strip()]
        if not accepted:
            error = "Give at least one accepted answer."
        if kind == "fill_blank" and not re.search(r"_{3,}", prompt):
            error = "Mark the blank in the question with three underscores, e.g. “Python lists are ___ (mutable/immutable).”"
        answer = "|".join(accepted)
    else:
        error = "Choose a question type."
    if not prompt:
        error = "Question text is required."
    if points < 1:
        error = "Points must be at least 1."
    if error:
        flash(error, "error")
    else:
        pos = query("SELECT COALESCE(MAX(position), 0) + 1 p FROM quiz_questions WHERE quiz_id = ?", (quiz_id,), one=True)["p"]
        execute("INSERT INTO quiz_questions (quiz_id, position, kind, prompt, options, answer, points) VALUES (?, ?, ?, ?, ?, ?, ?)",
                (quiz_id, pos, kind, prompt, json.dumps(options), answer, points))
        flash("Question added.", "success")
    return redirect(url_for("admin_lms.quiz_manage", quiz_id=quiz["id"]) + "#questions")


@bp.post("/questions/<int:question_id>/delete")
@admin_required
def question_delete(question_id):
    q = _get_or_404("SELECT * FROM quiz_questions WHERE id = ?", (question_id,))
    execute("DELETE FROM quiz_questions WHERE id = ?", (question_id,))
    return redirect(url_for("admin_lms.quiz_manage", quiz_id=q["quiz_id"]) + "#questions")


@bp.post("/quizzes/<int:quiz_id>/delete")
@admin_required
def quiz_delete(quiz_id):
    quiz = _get_or_404("SELECT * FROM quizzes WHERE id = ?", (quiz_id,))
    if query("SELECT 1 FROM quiz_attempts WHERE quiz_id = ?", (quiz_id,), one=True):
        # Deleting would erase students' results and silently change certificate eligibility.
        flash("Students have taken this quiz, so it can't be deleted. Unpublish it instead to hide it.", "warning")
        return redirect(url_for("admin_lms.quiz_manage", quiz_id=quiz_id))
    execute("DELETE FROM quizzes WHERE id = ?", (quiz_id,))
    flash("Quiz deleted.", "info")
    return _back_to_course(quiz["course_id"], "assessments")


@bp.get("/quizzes/<int:quiz_id>/results")
@admin_required
def quiz_results(quiz_id):
    quiz = _get_or_404("SELECT q.*, c.title AS course_title FROM quizzes q JOIN courses c ON c.id = q.course_id WHERE q.id = ?", (quiz_id,))
    require_course_scope(quiz["course_id"])
    attempts = query("SELECT a.*, u.first_name, u.last_name, u.email FROM quiz_attempts a JOIN users u ON u.id = a.user_id "
                     "WHERE a.quiz_id = ? ORDER BY a.created_at DESC", (quiz_id,))
    summary = query("SELECT COUNT(*) n, COUNT(DISTINCT user_id) students, AVG(score * 100.0 / max_score) avg_pct, "
                    "SUM(passed) passes FROM quiz_attempts WHERE quiz_id = ? AND max_score > 0", (quiz_id,), one=True)
    # Per-question accuracy shows which concepts students commonly miss.
    questions = query("SELECT * FROM quiz_questions WHERE quiz_id = ? ORDER BY position, id", (quiz_id,))
    stats = {q["id"]: [0, 0] for q in questions}
    for a in attempts:
        _, _, res = grade_quiz(questions, json.loads(a["answers"]))
        for qid, ok in res.items():
            stats[qid][0] += ok
            stats[qid][1] += 1
    return render_template("admin/quiz_results.html", quiz=quiz, attempts=attempts, summary=summary,
                           questions=questions, stats=stats)


# --- Assignments & grading --------------------------------------------------------------

@bp.route("/courses/<int:course_id>/assignments/new", methods=["GET", "POST"])
@bp.route("/assignments/<int:assignment_id>/edit", methods=["GET", "POST"])
@admin_required
def assignment_form(course_id=None, assignment_id=None):
    a = _get_or_404("SELECT * FROM assignments WHERE id = ?", (assignment_id,)) if assignment_id else None
    course = _get_or_404("SELECT * FROM courses WHERE id = ?", (a["course_id"] if a else course_id,))
    errors = {}
    if request.method == "POST":
        f = request.form
        title = f.get("title", "").strip()
        max_points = _int(f.get("max_points"), 0)
        due_mode = f.get("due_mode", "none")
        due_at = due_days = None
        if due_mode == "fixed":
            if f.get("due_at"):
                try:
                    due_at = local_input_to_utc_iso(f["due_at"])
                except ValueError:
                    errors["due_at"] = "Enter a valid date and time."
            else:
                errors["due_at"] = "Pick a deadline."
        elif due_mode == "relative":
            due_days = _int(f.get("due_days"), -1)
            if due_days < 0:
                errors["due_days"] = "Number of days after enrollment."
        types = ",".join(sorted({t.strip().lower().lstrip(".") for t in f.get("allowed_types", "").split(",") if t.strip()}))
        bad = set(types.split(",")) - current_app.config["ALLOWED_UPLOAD_EXTENSIONS"] if types else set()
        if not title:
            errors["title"] = "Title is required."
        if max_points < 1:
            errors["max_points"] = "At least 1 point."
        if not types:
            errors["allowed_types"] = "List at least one file type, e.g. py,zip,pdf"
        elif bad:
            errors["allowed_types"] = f"Not allowed: {', '.join(sorted(bad))}"
        if not errors:
            values = (title, f.get("instructions", ""), _chapter_id_for(course["id"], f.get("chapter_id")),
                      due_at, due_days, max_points, types, 1 if f.get("is_published") else 0)
            if a:
                execute("UPDATE assignments SET title=?, instructions=?, chapter_id=?, due_at=?, due_days=?, max_points=?, "
                        "allowed_types=?, is_published=? WHERE id = ?", (*values, a["id"]))
            else:
                execute("INSERT INTO assignments (title, instructions, chapter_id, due_at, due_days, max_points, allowed_types, "
                        "is_published, course_id, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                        (*values, course["id"], utcnow_iso()))
            flash("Assignment saved.", "success")
            return _back_to_course(course["id"], "assessments")
        form = f.to_dict()
    elif a:
        form = dict(a)
        form["due_mode"] = "fixed" if a["due_at"] else ("relative" if a["due_days"] is not None else "none")
        form["due_at"] = utc_iso_to_local_input(a["due_at"]) if a["due_at"] else ""
    else:
        form = {"max_points": 100, "allowed_types": "py,ipynb,zip,pdf",
                "due_mode": "relative" if course["course_type"] == "self_paced" else "fixed"}
    return render_template("admin/assignment_form.html", a=a, course=course, form=form, errors=errors,
                           chapters=_course_chapters(course["id"]))


@bp.get("/courses/<int:course_id>/submissions")
@admin_required
def submissions(course_id):
    from .grading_tools import submission_filters
    course = _get_or_404("SELECT * FROM courses WHERE id = ?", (course_id,))
    require_course_scope(course_id)
    where, params, chosen = submission_filters(course_id, request.args)
    rows = query("SELECT s.*, a.title AS assignment_title, a.max_points, u.first_name, u.last_name, u.email "
                 "FROM submissions s JOIN assignments a ON a.id = s.assignment_id JOIN users u ON u.id = s.user_id "
                 "WHERE " + where + " ORDER BY s.submitted_at", params)
    assignments = query("SELECT id, title FROM assignments WHERE course_id = ? ORDER BY id", (course_id,))
    cohorts = query("SELECT id, name FROM cohorts WHERE course_id = ? ORDER BY start_date DESC", (course_id,))
    return render_template("admin/submissions.html", course=course, rows=rows, status=chosen["status"], chosen=chosen,
                           assignments=assignments, cohorts=cohorts,
                           filter_args={k: v for k, v in request.args.items() if v})


@bp.route("/submissions/<int:submission_id>", methods=["GET", "POST"])
@admin_required
def grade_submission(submission_id):
    sub = _get_or_404("SELECT s.*, a.title AS assignment_title, a.max_points, a.course_id, a.instructions, "
                      "u.first_name, u.last_name, u.email, c.slug FROM submissions s "
                      "JOIN assignments a ON a.id = s.assignment_id JOIN users u ON u.id = s.user_id "
                      "JOIN courses c ON c.id = a.course_id WHERE s.id = ?", (submission_id,))
    require_course_scope(sub["course_id"])
    from .grading_tools import rubric_for, save_feedback_file, save_rubric_scores
    criteria = rubric_for(sub["assignment_id"])
    error = None
    if request.method == "POST":
        grade = _int(request.form.get("grade"), -1)
        feedback = request.form.get("feedback", "").strip()
        rubric_total, error = save_rubric_scores(submission_id, sub["assignment_id"], request.form)
        if rubric_total is not None:
            grade = min(rubric_total, sub["max_points"])
        upload = request.files.get("feedback_file")
        if not error and upload and upload.filename:
            error = save_feedback_file(sub, upload)
        if error:
            pass
        elif not 0 <= grade <= sub["max_points"]:
            error = f"Grade must be between 0 and {sub['max_points']}."
        else:
            first_time = sub["grade"] is None
            execute("UPDATE submissions SET grade = ?, feedback = ?, graded_at = ? WHERE id = ?",
                    (grade, feedback, utcnow_iso(), submission_id))
            notify(sub["user_id"], "grade", f"{'Graded' if first_time else 'Grade updated'}: {sub['assignment_title']}",
                   f"You scored {grade}/{sub['max_points']}." + (" Feedback is on your Grades page." if feedback else ""),
                   url_for("learn.grades", slug=sub["slug"]))
            if request.form.get("notify"):
                send_template(sub["email"], "grade", first_name=sub["first_name"],
                              verb="Graded" if first_time else "Grade updated", assignment=sub["assignment_title"],
                              grade=grade, max_points=sub["max_points"],
                              link=url_for("learn.grades", slug=sub["slug"], _external=True))
            flash("Grade saved.", "success")
            return redirect(url_for("admin_lms.submissions", course_id=sub["course_id"]))
    scores = {r["criterion_id"]: r["points"] for r in query("SELECT * FROM rubric_scores WHERE submission_id = ?",
                                                             (submission_id,))}
    return render_template("admin/grade_submission.html", sub=sub, error=error, criteria=criteria, scores=scores)


@bp.get("/submissions/<int:submission_id>/download")
@admin_required
def submission_download(submission_id):
    sub = _get_or_404("SELECT s.*, a.course_id FROM submissions s JOIN assignments a ON a.id = s.assignment_id WHERE s.id = ?",
                      (submission_id,))
    require_course_scope(sub["course_id"])
    return send_from_directory(Path(current_app.config["UPLOAD_FOLDER"]) / "submissions", sub["stored_name"],
                               as_attachment=True, download_name=sub["original_name"])


# --- Self-paced enrollments -------------------------------------------------------------

@bp.post("/courses/<int:course_id>/enrollments")
@admin_required
def course_enrollment_add(course_id):
    course = _get_or_404("SELECT * FROM courses WHERE id = ?", (course_id,))
    require_course_scope(course_id)
    if course["course_type"] != "self_paced":
        abort(400)
    user = query("SELECT * FROM users WHERE email = ?", (request.form.get("email", "").strip().lower(),), one=True)
    if user is None:
        flash("No account with that email. Ask the student to register first.", "error")
    elif problem := enrollment_refusal(user):
        flash(problem, "error")
    else:
        existing = find_enrollment(user["id"], course_id, None)
        if existing and existing["status"] == "active":
            flash("Student is already enrolled.", "info")
        else:
            with transaction():
                upsert_enrollment(user["id"], course_id, None, "manual")
            flash(f"{user['first_name']} enrolled (complimentary).", "success")
    return _back_to_course(course_id, "students")


@bp.get("/courses/<int:course_id>/students")
@admin_required
def course_students(course_id):
    course = _get_or_404("SELECT * FROM courses WHERE id = ?", (course_id,))
    require_course_scope(course_id)
    rows = query("SELECT e.*, u.first_name, u.last_name, u.email, ch.name AS cohort_name FROM enrollments e "
                 "JOIN users u ON u.id = e.user_id LEFT JOIN cohorts ch ON ch.id = e.cohort_id "
                 "WHERE e.course_id = ? ORDER BY e.status, e.created_at", (course_id,))
    certs = {c["user_id"]: c for c in query("SELECT * FROM certificates WHERE course_id = ?", (course_id,))}
    pmap = progress_map(course_id)
    eligible = eligible_users(course_id, pmap)
    students = [{"e": r, "progress": progress_of(pmap, r["user_id"]), "cert": certs.get(r["user_id"]),
                 "eligible": r["user_id"] in eligible} for r in rows]
    return render_template("admin/course_students.html", course=course, students=students)


# --- Blog ---------------------------------------------------------------------------------

@bp.get("/blog")
@admin_required
def blog_list():
    status = request.args.get("status", "")
    sql = ("SELECT b.*, u.first_name, u.last_name, u.role AS author_role, "
           "(SELECT COUNT(*) FROM blog_comments c WHERE c.post_id = b.id) AS n_comments "
           "FROM blog_posts b JOIN users u ON u.id = b.author_id")
    params = []
    if status in {"pending", "published", "draft", "rejected"}:
        sql += " WHERE b.status = ?"
        params.append(status)
    elif status == "students":
        sql += " WHERE u.role = 'student' AND b.status != 'draft'"
    order = " ORDER BY b.submitted_at" if status == "pending" else " ORDER BY b.updated_at DESC"
    counts = {r["status"]: r["n"] for r in query("SELECT status, COUNT(*) n FROM blog_posts GROUP BY status")}
    return render_template("admin/blog_list.html", posts=query(sql + order, params), status=status, counts=counts)


@bp.route("/blog/new", methods=["GET", "POST"])
@bp.route("/blog/<int:post_id>/edit", methods=["GET", "POST"])
@admin_required
def blog_form(post_id=None):
    post = _get_or_404("SELECT * FROM blog_posts WHERE id = ?", (post_id,)) if post_id else None
    errors = {}
    if request.method == "POST":
        f = request.form
        title = f.get("title", "").strip()
        slug = slugify(f.get("slug") or title)
        status = "published" if f.get("action") == "publish" else ("draft" if f.get("action") == "draft" else (post["status"] if post else "draft"))
        if not title:
            errors["title"] = "Title is required."
        if query("SELECT id FROM blog_posts WHERE slug = ? AND id != ?", (slug, post_id or 0), one=True):
            errors["slug"] = "Another post uses this URL slug."
        if not errors:
            now = utcnow_iso()
            published_at = (post["published_at"] if post and post["published_at"] else now) if status == "published" else None
            tags = ", ".join(t.strip() for t in f.get("tags", "").split(",") if t.strip())
            values = (title, slug, f.get("excerpt", "").strip(), f.get("body", ""), f.get("category", "").strip(),
                      tags, status, published_at, now)
            if post:
                execute("UPDATE blog_posts SET title=?, slug=?, excerpt=?, body=?, category=?, tags=?, status=?, "
                        "published_at=?, updated_at=? WHERE id = ?", (*values, post_id))
            else:
                post_id = execute("INSERT INTO blog_posts (title, slug, excerpt, body, category, tags, status, published_at, "
                                  "updated_at, author_id, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                                  (*values, g.user["id"], now))
            if post and post["author_id"] != g.user["id"] and status == "published" and post["status"] != "published":
                notify(post["author_id"], "blog_review", f"Your post is live: {title}",
                       "Your blog post was reviewed and published.", url_for("blog.post", slug=slug), email=True)
                award_badges(post["author_id"])
            flash("Post published." if status == "published" else "Draft saved.", "success")
            return redirect(url_for("admin_lms.blog_form", post_id=post_id))
        form = f
    else:
        form = dict(post) if post else {}
    author = query("SELECT * FROM users WHERE id = ?", (post["author_id"],), one=True) if post else None
    return render_template("admin/blog_form.html", post=post, form=form, errors=errors, author=author,
                           preview=render_markdown(form.get("body", "")))


@bp.post("/blog/<int:post_id>/delete")
@admin_required
def blog_delete(post_id):
    _get_or_404("SELECT id FROM blog_posts WHERE id = ?", (post_id,))
    execute("DELETE FROM blog_posts WHERE id = ?", (post_id,))
    flash("Post deleted.", "info")
    return redirect(url_for("admin_lms.blog_list"))
