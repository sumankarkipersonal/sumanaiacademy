"""Grading tools: rubrics, feedback files, bulk download of submissions, filters, and
quiz attempt review with manual score overrides. Teaching assistants only see the
courses they're assigned to."""
import io
import json
import zipfile
from pathlib import Path

from flask import Blueprint, current_app, flash, redirect, render_template, request, send_file, url_for
from werkzeug.utils import secure_filename

from .admin import _get_or_404
from .db import execute, query, sql_int
from .lms import blank_parts, correct_answer_text, grade_quiz, question_options
from .notifications import notify
from .security import admin_required, require_course_scope
from .uploads import send_private

bp = Blueprint("grading_tools", __name__, url_prefix="/admin")
FEEDBACK_EXTS = {"pdf", "zip", "py", "ipynb", "docx", "pptx", "txt", "md", "png", "jpg", "jpeg"}


def submission_filters(course_id: int, args) -> tuple[str, list, dict]:
    """SQL WHERE fragment + params for the submissions list and the ZIP download."""
    where, params = ["a.course_id = ?"], [course_id]
    chosen = {"status": args.get("status", "pending"), "assignment": args.get("assignment", type=sql_int),
              "cohort": args.get("cohort", type=sql_int), "student": args.get("student", "").strip()}
    if chosen["status"] == "pending":
        where.append("s.grade IS NULL")
    elif chosen["status"] == "graded":
        where.append("s.grade IS NOT NULL")
    elif chosen["status"] == "late":
        where.append("s.is_late = 1")
    if chosen["assignment"]:
        where.append("a.id = ?")
        params.append(chosen["assignment"])
    if chosen["cohort"]:
        where.append("EXISTS (SELECT 1 FROM enrollments e WHERE e.user_id = s.user_id AND e.cohort_id = ? AND e.status = 'active')")
        params.append(chosen["cohort"])
    if chosen["student"]:
        like = f"%{chosen['student'].lower()}%"
        where.append("(LOWER(u.email) LIKE ? OR LOWER(u.first_name || ' ' || u.last_name) LIKE ?)")
        params += [like, like]
    return " AND ".join(where), params, chosen


# --- Rubrics -----------------------------------------------------------------------------------------

def rubric_for(assignment_id: int):
    return query("SELECT * FROM rubric_criteria WHERE assignment_id = ? ORDER BY position, id", (assignment_id,))


@bp.route("/assignments/<int:assignment_id>/rubric", methods=["GET", "POST"])
@admin_required
def rubric(assignment_id):
    a = _get_or_404("SELECT a.*, c.title AS course_title FROM assignments a JOIN courses c ON c.id = a.course_id "
                    "WHERE a.id = ?", (assignment_id,))
    require_course_scope(a["course_id"])
    if request.method == "POST":
        title = request.form.get("title", "").strip()
        points = request.form.get("max_points", type=sql_int) or 0
        if not title or points < 1:
            flash("A criterion needs a name and at least 1 point.", "error")
        else:
            pos = query("SELECT COALESCE(MAX(position), 0) + 1 p FROM rubric_criteria WHERE assignment_id = ?",
                        (assignment_id,), one=True)["p"]
            execute("INSERT INTO rubric_criteria (assignment_id, position, title, description, max_points) VALUES (?, ?, ?, ?, ?)",
                    (assignment_id, pos, title[:150], request.form.get("description", "").strip()[:500], points))
            flash("Criterion added.", "success")
        return redirect(url_for("grading_tools.rubric", assignment_id=assignment_id))
    criteria = rubric_for(assignment_id)
    return render_template("admin/rubric.html", a=a, criteria=criteria, total=sum(c["max_points"] for c in criteria))


@bp.post("/rubric/<int:criterion_id>/delete")
@admin_required
def rubric_delete(criterion_id):
    c = _get_or_404("SELECT rc.*, a.course_id FROM rubric_criteria rc JOIN assignments a ON a.id = rc.assignment_id "
                    "WHERE rc.id = ?", (criterion_id,))
    require_course_scope(c["course_id"])
    execute("DELETE FROM rubric_criteria WHERE id = ?", (criterion_id,))
    return redirect(url_for("grading_tools.rubric", assignment_id=c["assignment_id"]))


def save_rubric_scores(submission_id: int, assignment_id: int, form) -> tuple[int | None, str | None]:
    """Store per-criterion points from the grading form. Returns (total, error); (None, None) if no rubric."""
    criteria = rubric_for(assignment_id)
    if not criteria:
        return None, None
    scores = {}
    for c in criteria:
        value = form.get(f"criterion_{c['id']}", type=sql_int)
        if value is None or not 0 <= value <= c["max_points"]:
            return None, f"Score “{c['title']}” from 0 to {c['max_points']}."
        scores[c["id"]] = value
    for cid, value in scores.items():
        execute("INSERT INTO rubric_scores (submission_id, criterion_id, points) VALUES (?, ?, ?) "
                "ON CONFLICT(submission_id, criterion_id) DO UPDATE SET points = excluded.points", (submission_id, cid, value))
    return sum(scores.values()), None


# --- Feedback files ----------------------------------------------------------------------------------

def save_feedback_file(sub, upload) -> str | None:
    from .uploads import remove, save
    stored, original, error = save(upload, "feedback", FEEDBACK_EXTS, max_mb=25)
    if error:
        return error
    remove("feedback", sub["feedback_file"])
    execute("UPDATE submissions SET feedback_file = ?, feedback_file_name = ? WHERE id = ?", (stored, original, sub["id"]))
    return None


@bp.get("/submissions/<int:submission_id>/feedback-file")
@admin_required
def feedback_download(submission_id):
    sub = _get_or_404("SELECT s.*, a.course_id FROM submissions s JOIN assignments a ON a.id = s.assignment_id WHERE s.id = ?",
                      (submission_id,))
    require_course_scope(sub["course_id"])
    return send_private("feedback", sub["feedback_file"], sub["feedback_file_name"])


# --- Bulk download -----------------------------------------------------------------------------------

@bp.get("/courses/<int:course_id>/submissions.zip")
@admin_required
def submissions_zip(course_id):
    course = _get_or_404("SELECT * FROM courses WHERE id = ?", (course_id,))
    require_course_scope(course_id)
    where, params, _ = submission_filters(course_id, request.args)
    rows = query("SELECT s.*, a.title AS assignment_title, u.first_name, u.last_name FROM submissions s "
                 "JOIN assignments a ON a.id = s.assignment_id JOIN users u ON u.id = s.user_id WHERE " + where +
                 " ORDER BY a.id, u.last_name", params)
    folder = Path(current_app.config["UPLOAD_FOLDER"]) / "submissions"
    buf = io.BytesIO()
    added = 0
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for r in rows:
            path = folder / Path(r["stored_name"]).name
            if not path.is_file():
                continue
            name = secure_filename(f"{r['last_name']}_{r['first_name']}_{r['original_name']}") or f"submission_{r['id']}"
            zf.write(path, f"{secure_filename(r['assignment_title']) or 'assignment'}/{name}")
            added += 1
    if not added:
        flash("No submitted files match those filters.", "info")
        return redirect(url_for("admin_lms.submissions", course_id=course_id, **request.args))
    buf.seek(0)
    return send_file(buf, mimetype="application/zip", as_attachment=True,
                     download_name=f"{course['slug']}-submissions.zip", max_age=0)


# --- Quiz attempts -----------------------------------------------------------------------------------

@bp.route("/quiz-attempts/<int:attempt_id>", methods=["GET", "POST"])
@admin_required
def attempt_detail(attempt_id):
    attempt = _get_or_404("SELECT a.*, q.title AS quiz_title, q.course_id, q.pass_percent, u.first_name, u.last_name, u.email, "
                          "c.slug FROM quiz_attempts a JOIN quizzes q ON q.id = a.quiz_id JOIN users u ON u.id = a.user_id "
                          "JOIN courses c ON c.id = q.course_id WHERE a.id = ?", (attempt_id,))
    require_course_scope(attempt["course_id"])
    questions = query("SELECT * FROM quiz_questions WHERE quiz_id = ? ORDER BY position, id", (attempt["quiz_id"],))
    answers = json.loads(attempt["answers"])
    _, _, results = grade_quiz(questions, answers)
    if request.method == "POST":
        score = request.form.get("score", type=sql_int)
        note = request.form.get("note", "").strip()[:300]
        if score is None or not 0 <= score <= attempt["max_score"]:
            flash(f"Score must be between 0 and {attempt['max_score']}.", "error")
        elif not note:
            flash("Add a short note explaining the change (the student sees it).", "error")
        else:
            passed = attempt["max_score"] > 0 and score * 100 >= attempt["pass_percent"] * attempt["max_score"]
            execute("UPDATE quiz_attempts SET auto_score = COALESCE(auto_score, score), score = ?, passed = ?, override_note = ? "
                    "WHERE id = ?", (score, int(passed), note, attempt_id))
            notify(attempt["user_id"], "grade", f"Quiz score updated: {attempt['quiz_title']}",
                   f"Your score is now {score}/{attempt['max_score']}. {note}",
                   url_for("learn.quiz_attempt", slug=attempt["slug"], quiz_id=attempt["quiz_id"], attempt_id=attempt_id))
            flash("Score updated and the student notified.", "success")
        return redirect(url_for("grading_tools.attempt_detail", attempt_id=attempt_id))
    return render_template("admin/attempt_detail.html", attempt=attempt, questions=questions, answers=answers,
                           results=results, options_of=question_options, answer_of=correct_answer_text,
                           blank_parts=blank_parts)
