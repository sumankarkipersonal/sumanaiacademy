"""Student course player: lessons, progress, quizzes, assignments and grades."""
import json
import uuid
from pathlib import Path

from flask import Blueprint, abort, current_app, flash, g, redirect, render_template, request, send_from_directory, url_for
from werkzeug.utils import secure_filename

from .db import execute, query, sql_int
from .gamification import award_badges
from .lms import (
    access_start,
    active_enrollments,
    assignment_due,
    blank_parts,
    can_access_course,
    correct_answer_text,
    course_outline,
    course_progress,
    first_enrollment_date,
    grade_quiz,
    lesson_unlock_at,
    ordered_lessons,
    question_options,
    render_markdown,
    submission_status,
    video_embed_url,
)
from .permissions import is_learner
from .security import can_teach, learner_required, login_required, refuse_staff_participation
from .timeutil import parse_utc, utcnow, utcnow_iso
from .uploads import send_private

bp = Blueprint("learn", __name__, url_prefix="/learn")
QUIZ_GRACE_SECONDS = 60          # network slack after a timed quiz's clock runs out
HEARTBEAT_MAX_SECONDS = 120      # one heartbeat can't claim more than this


def _lock_time(lesson_row, course):
    """When this lesson unlocks for the current student, or None if it's available now."""
    if g.user is None or can_teach(g.user, course["id"]):
        return None
    chapter = query("SELECT * FROM chapters WHERE id = ?", (lesson_row["chapter_id"],), one=True)
    opens = lesson_unlock_at(lesson_row, chapter, access_start(g.user["id"], course["id"]))
    return opens if opens and opens > utcnow() else None


def _lesson_for(course, lesson_id):
    les = query("SELECT l.* FROM lessons l JOIN chapters c ON c.id = l.chapter_id WHERE l.id = ? AND c.course_id = ?",
                (lesson_id, course["id"]), one=True)
    if les is None:
        abort(404)
    return les


def _course_or_404(slug: str):
    course = query("SELECT * FROM courses WHERE slug = ?", (slug,), one=True)
    if course is None:
        abort(404)
    return course


def _require_access(course):
    if not can_access_course(g.user, course["id"]):
        flash("Enroll in this course to access its content.", "info")
        abort(403)


def _player_context(course):
    """Sidebar + header data shared by every player page."""
    enrollments = active_enrollments(g.user["id"], course["id"]) if g.user else []
    return {
        "course": course,
        "outline": course_outline(course["id"], g.user["id"] if g.user else None),
        "progress": course_progress(course["id"], g.user["id"]) if g.user else (0, 0, 0),
        "cohort_ids": [e["cohort_id"] for e in enrollments if e["cohort_id"]],
        "staff_preview": bool(g.user) and not is_learner(g.user),
    }


@bp.get("/<slug>/")
@login_required
def overview(slug):
    course = _course_or_404(slug)
    _require_access(course)
    ctx = _player_context(course)
    done_ids = {l["lesson"]["id"] for ch in ctx["outline"] for l in ch["lessons"] if l["done"]}
    next_lesson = next((l for l in ordered_lessons(course["id"]) if l["id"] not in done_ids), None)
    next_session = None
    if ctx["cohort_ids"]:
        marks = ",".join("?" * len(ctx["cohort_ids"]))
        next_session = query(f"SELECT * FROM live_sessions WHERE cohort_id IN ({marks}) AND status = 'scheduled' "
                             "AND ends_at >= ? ORDER BY starts_at LIMIT 1", (*ctx["cohort_ids"], utcnow_iso()), one=True)
    from .certificates import certificate_for, completion  # local import: certificates imports lms helpers
    return render_template("learn/overview.html", next_lesson=next_lesson, next_session=next_session,
                           completion=completion(g.user["id"], course["id"]),
                           certificate=certificate_for(g.user["id"], course["id"]), **ctx)


@bp.get("/<slug>/lessons/<int:lesson_id>")
def lesson(slug, lesson_id):
    course = _course_or_404(slug)
    les = query("SELECT l.*, c.course_id, c.title AS chapter_title FROM lessons l JOIN chapters c ON c.id = l.chapter_id "
                "WHERE l.id = ?", (lesson_id,), one=True)
    if les is None or les["course_id"] != course["id"]:
        abort(404)
    has_access = can_access_course(g.user, course["id"])
    if not has_access:
        if not (les["is_preview"] and course["is_published"]):
            if g.user is None:
                return redirect(url_for("auth.login", next=request.path))
            abort(403)
    ctx = _player_context(course) if has_access else {"course": course, "outline": [], "progress": (0, 0, 0), "cohort_ids": []}
    seq = [l["id"] for l in ordered_lessons(course["id"])]
    i = seq.index(lesson_id)
    done = bool(g.user) and query("SELECT 1 FROM lesson_progress WHERE user_id = ? AND lesson_id = ?",
                                  (g.user["id"], lesson_id), one=True) is not None
    locked_until = _lock_time(les, course) if has_access else None
    resources = query("SELECT * FROM lesson_resources WHERE lesson_id = ? ORDER BY id", (lesson_id,)) if has_access else []
    quizzes = query("SELECT * FROM quizzes WHERE lesson_id = ? AND is_published = 1 ORDER BY id", (lesson_id,)) if has_access else []
    return render_template("learn/lesson.html", lesson=les, body=render_markdown(les["body"]),
                           embed=video_embed_url(les["video_url"]), done=done, preview_only=not has_access,
                           locked_until=locked_until, resources=resources, lesson_quizzes=quizzes,
                           video_src=url_for("learn.video", slug=slug, lesson_id=lesson_id) if les["video_file"] else None,
                           prev_id=seq[i - 1] if i > 0 else None, next_id=seq[i + 1] if i + 1 < len(seq) else None, **ctx)


@bp.get("/<slug>/lessons/<int:lesson_id>/video")
def video(slug, lesson_id):
    """Stream a self-hosted lesson video (range requests, so seeking works)."""
    course = _course_or_404(slug)
    les = _lesson_for(course, lesson_id)
    preview = les["is_preview"] and course["is_published"]
    if not (preview or can_access_course(g.user, course["id"])) or (not preview and _lock_time(les, course)):
        abort(403)
    return send_private("videos", les["video_file"], as_attachment=False)


@bp.get("/<slug>/resources/<int:resource_id>")
@login_required
def resource_download(slug, resource_id):
    course = _course_or_404(slug)
    _require_access(course)
    res = query("SELECT r.*, l.chapter_id, l.release_days, l.release_at FROM lesson_resources r "
                "JOIN lessons l ON l.id = r.lesson_id JOIN chapters c ON c.id = l.chapter_id "
                "WHERE r.id = ? AND c.course_id = ?", (resource_id, course["id"]), one=True)
    if res is None:
        abort(404)
    if _lock_time(res, course):
        abort(403)
    return send_private("resources", res["stored_name"], res["original_name"])


@bp.post("/<slug>/lessons/<int:lesson_id>/time")
@login_required
def lesson_time(slug, lesson_id):
    """Heartbeat from the lesson page while it's visible: adds learning time for analytics."""
    course = _course_or_404(slug)
    if not can_access_course(g.user, course["id"]):
        abort(403)
    _lesson_for(course, lesson_id)
    if not is_learner(g.user):  # staff preview: time isn't learning time
        return "", 204
    seconds = max(0, min(request.form.get("seconds", type=sql_int) or 0, HEARTBEAT_MAX_SECONDS))
    if seconds:
        execute("INSERT INTO lesson_time (user_id, lesson_id, day, seconds) VALUES (?, ?, ?, ?) "
                "ON CONFLICT(user_id, lesson_id, day) DO UPDATE SET seconds = seconds + excluded.seconds",
                (g.user["id"], lesson_id, utcnow().date().isoformat(), seconds))
    return "", 204


@bp.post("/<slug>/lessons/<int:lesson_id>/complete")
@learner_required
def lesson_complete(slug, lesson_id):
    course = _course_or_404(slug)
    _require_access(course)
    les = _lesson_for(course, lesson_id)
    if _lock_time(les, course):
        abort(403)
    if request.form.get("done") == "0":
        execute("DELETE FROM lesson_progress WHERE user_id = ? AND lesson_id = ?", (g.user["id"], lesson_id))
        return redirect(url_for("learn.lesson", slug=slug, lesson_id=lesson_id))
    execute("INSERT OR IGNORE INTO lesson_progress (user_id, lesson_id, completed_at) VALUES (?, ?, ?)",
            (g.user["id"], lesson_id, utcnow_iso()))
    award_badges(g.user["id"])
    nxt = request.form.get("next_id", type=sql_int)
    return redirect(url_for("learn.lesson", slug=slug, lesson_id=nxt) if nxt else url_for("learn.overview", slug=slug))


# --- Quizzes -------------------------------------------------------------------------------

def _quiz_or_404(course, quiz_id):
    quiz = query("SELECT * FROM quizzes WHERE id = ? AND course_id = ?", (quiz_id, course["id"]), one=True)
    if quiz is None or (not quiz["is_published"] and not can_teach(g.user, course["id"])):
        abort(404)
    # A quiz attached to a lesson follows that lesson's drip schedule.
    if quiz["lesson_id"]:
        les = query("SELECT * FROM lessons WHERE id = ?", (quiz["lesson_id"],), one=True)
        if les is not None and _lock_time(les, course):
            abort(403)
    return quiz


def _attempt_rows(quiz_id):
    return query("SELECT * FROM quiz_attempts WHERE quiz_id = ? AND user_id = ? ORDER BY created_at DESC",
                 (quiz_id, g.user["id"]))


@bp.route("/<slug>/quizzes/<int:quiz_id>", methods=["GET", "POST"])
@login_required
def quiz(slug, quiz_id):
    course = _course_or_404(slug)
    _require_access(course)
    qz = _quiz_or_404(course, quiz_id)
    questions = query("SELECT * FROM quiz_questions WHERE quiz_id = ? ORDER BY position, id", (quiz_id,))
    attempts = _attempt_rows(quiz_id)
    remaining = None if qz["max_attempts"] == 0 else max(qz["max_attempts"] - len(attempts), 0)
    timed = qz["time_limit_minutes"] > 0
    started = query("SELECT * FROM quiz_sessions WHERE quiz_id = ? AND user_id = ?", (quiz_id, g.user["id"]), one=True)
    if request.method == "POST":
        if refused := refuse_staff_participation():
            return refused
        if request.form.get("start"):
            if timed and remaining != 0 and started is None:
                execute("INSERT OR IGNORE INTO quiz_sessions (quiz_id, user_id, started_at) VALUES (?, ?, ?)",
                        (quiz_id, g.user["id"], utcnow_iso()))
            return redirect(url_for("learn.quiz", slug=slug, quiz_id=quiz_id))
        if remaining == 0:
            flash("You've used all attempts for this quiz.", "warning")
            return redirect(url_for("learn.quiz", slug=slug, quiz_id=quiz_id))
        if not questions:
            abort(400)
        timed_out = False
        if timed:
            if started is None:
                flash("Start the quiz first: the timer begins when you press Start.", "warning")
                return redirect(url_for("learn.quiz", slug=slug, quiz_id=quiz_id))
            used = (utcnow() - parse_utc(started["started_at"])).total_seconds()
            timed_out = used > qz["time_limit_minutes"] * 60 + QUIZ_GRACE_SECONDS
            execute("DELETE FROM quiz_sessions WHERE quiz_id = ? AND user_id = ?", (quiz_id, g.user["id"]))
        answers = {str(q["id"]): request.form.get(f"q{q['id']}", "")[:500] for q in questions}
        score, max_score, _ = grade_quiz(questions, answers)
        if timed_out:  # answers that arrive long after the clock ran out don't count
            score = 0
        passed = max_score > 0 and score * 100 >= qz["pass_percent"] * max_score
        attempt_id = execute("INSERT INTO quiz_attempts (quiz_id, user_id, answers, score, max_score, passed, timed_out, "
                             "created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                             (quiz_id, g.user["id"], json.dumps(answers), score, max_score, int(passed), int(timed_out),
                              utcnow_iso()))
        award_badges(g.user["id"])
        if timed_out:
            flash("Time ran out before your answers arrived, so this attempt scored 0.", "warning")
        return redirect(url_for("learn.quiz_attempt", slug=slug, quiz_id=quiz_id, attempt_id=attempt_id))
    deadline = parse_utc(started["started_at"]).timestamp() + qz["time_limit_minutes"] * 60 if timed and started else None
    return render_template("learn/quiz.html", quiz=qz, questions=questions, attempts=attempts, remaining=remaining,
                           options_of=question_options, blank_parts=blank_parts, timed=timed, started=started is not None,
                           seconds_left=max(int(deadline - utcnow().timestamp()), 0) if deadline else None,
                           **_player_context(course))


@bp.get("/<slug>/quizzes/<int:quiz_id>/attempts/<int:attempt_id>")
@login_required
def quiz_attempt(slug, quiz_id, attempt_id):
    course = _course_or_404(slug)
    _require_access(course)
    qz = _quiz_or_404(course, quiz_id)
    attempt = query("SELECT * FROM quiz_attempts WHERE id = ? AND quiz_id = ? AND user_id = ?",
                    (attempt_id, quiz_id, g.user["id"]), one=True)
    if attempt is None:
        abort(404)
    questions = query("SELECT * FROM quiz_questions WHERE quiz_id = ? ORDER BY position, id", (quiz_id,))
    answers = json.loads(attempt["answers"])
    _, _, results = grade_quiz(questions, answers)
    attempts = _attempt_rows(quiz_id)
    out_of_attempts = qz["max_attempts"] and len(attempts) >= qz["max_attempts"]
    # Reveal correct answers once the student has passed or has no attempts left,
    # so the quiz can't be brute-forced by retaking it.
    reveal = bool(attempt["passed"] or out_of_attempts)
    return render_template("learn/quiz_result.html", quiz=qz, attempt=attempt, questions=questions, answers=answers,
                           results=results, reveal=reveal, can_retry=not out_of_attempts and not attempt["passed"],
                           options_of=question_options, answer_of=correct_answer_text, blank_parts=blank_parts,
                           **_player_context(course))


# --- Assignments ---------------------------------------------------------------------------

@bp.route("/<slug>/assignments/<int:assignment_id>", methods=["GET", "POST"])
@login_required
def assignment(slug, assignment_id):
    course = _course_or_404(slug)
    _require_access(course)
    a = query("SELECT * FROM assignments WHERE id = ? AND course_id = ?", (assignment_id, course["id"]), one=True)
    if a is None or (not a["is_published"] and not can_teach(g.user, course["id"])):
        abort(404)
    due = assignment_due(a, first_enrollment_date(g.user["id"], course["id"]))
    sub = query("SELECT * FROM submissions WHERE assignment_id = ? AND user_id = ?", (assignment_id, g.user["id"]), one=True)
    allowed = [t for t in a["allowed_types"].split(",") if t]
    if request.method == "POST":
        if refused := refuse_staff_participation():
            return refused
        upload = request.files.get("file")
        if sub and sub["grade"] is not None:
            flash("This assignment has already been graded.", "warning")
        elif not upload or not upload.filename:
            flash("Choose a file to upload.", "error")
        else:
            original = secure_filename(upload.filename) or "submission"
            ext = original.rsplit(".", 1)[-1].lower() if "." in original else ""
            if ext not in allowed:
                flash(f"Please upload one of: {', '.join('.' + t for t in allowed)}", "error")
            else:
                folder = Path(current_app.config["UPLOAD_FOLDER"]) / "submissions"
                folder.mkdir(parents=True, exist_ok=True)
                stored = f"{uuid.uuid4().hex}.{ext}"
                upload.save(folder / stored)
                late = int(bool(due and utcnow() > due))
                now = utcnow_iso()
                if sub:
                    (folder / sub["stored_name"]).unlink(missing_ok=True)
                    execute("UPDATE submissions SET stored_name=?, original_name=?, submitted_at=?, is_late=? WHERE id = ?",
                            (stored, original, now, late, sub["id"]))
                else:
                    execute("INSERT INTO submissions (assignment_id, user_id, stored_name, original_name, submitted_at, is_late) "
                            "VALUES (?, ?, ?, ?, ?, ?)", (assignment_id, g.user["id"], stored, original, now, late))
                award_badges(g.user["id"])
                flash("Submitted late — it's been recorded with the time." if late else "Submitted. Nice work!",
                      "warning" if late else "success")
        return redirect(url_for("learn.assignment", slug=slug, assignment_id=assignment_id))
    rubric = query("SELECT c.*, rs.points FROM rubric_criteria c LEFT JOIN rubric_scores rs ON rs.criterion_id = c.id "
                   "AND rs.submission_id = ? WHERE c.assignment_id = ? ORDER BY c.position, c.id",
                   (sub["id"] if sub else 0, assignment_id))
    return render_template("learn/assignment.html", a=a, a_current=a["id"], due=due, sub=sub, allowed=allowed, rubric=rubric,
                           status=submission_status(sub, due), instructions=render_markdown(a["instructions"]),
                           **_player_context(course))


@bp.get("/<slug>/assignments/<int:assignment_id>/my-submission")
@login_required
def my_submission(slug, assignment_id):
    course = _course_or_404(slug)
    _require_access(course)
    sub = query("SELECT s.* FROM submissions s JOIN assignments a ON a.id = s.assignment_id "
                "WHERE s.assignment_id = ? AND s.user_id = ? AND a.course_id = ?",
                (assignment_id, g.user["id"], course["id"]), one=True)
    if sub is None:
        abort(404)
    return send_from_directory(Path(current_app.config["UPLOAD_FOLDER"]) / "submissions", sub["stored_name"],
                               as_attachment=True, download_name=sub["original_name"])


@bp.get("/<slug>/assignments/<int:assignment_id>/feedback-file")
@login_required
def feedback_file(slug, assignment_id):
    """The annotated file the instructor attached when grading."""
    course = _course_or_404(slug)
    _require_access(course)
    sub = query("SELECT s.* FROM submissions s JOIN assignments a ON a.id = s.assignment_id "
                "WHERE s.assignment_id = ? AND s.user_id = ? AND a.course_id = ? AND s.grade IS NOT NULL",
                (assignment_id, g.user["id"], course["id"]), one=True)
    if sub is None or not sub["feedback_file"]:
        abort(404)
    return send_private("feedback", sub["feedback_file"], sub["feedback_file_name"])


# --- Grades --------------------------------------------------------------------------------

@bp.get("/<slug>/grades")
@login_required
def grades(slug):
    course = _course_or_404(slug)
    _require_access(course)
    # Two queries for all attempts/submissions instead of a few per quiz and assignment.
    attempts: dict = {}
    for a in query("SELECT a.* FROM quiz_attempts a JOIN quizzes q ON q.id = a.quiz_id WHERE q.course_id = ? AND a.user_id = ? "
                   "ORDER BY a.created_at", (course["id"], g.user["id"])):
        attempts.setdefault(a["quiz_id"], []).append(a)
    quizzes = []
    for qz in query("SELECT * FROM quizzes WHERE course_id = ? AND is_published = 1 ORDER BY id", (course["id"],)):
        mine = attempts.get(qz["id"], [])
        best = max(mine, key=lambda a: a["score"] / a["max_score"] if a["max_score"] else 0, default=None)
        quizzes.append({"quiz": qz, "best": best, "attempts": len(mine)})
    enrolled_at = first_enrollment_date(g.user["id"], course["id"])
    subs = {s["assignment_id"]: s for s in query(
        "SELECT s.* FROM submissions s JOIN assignments a ON a.id = s.assignment_id WHERE a.course_id = ? AND s.user_id = ?",
        (course["id"], g.user["id"]))}
    assignments = []
    for a in query("SELECT * FROM assignments WHERE course_id = ? AND is_published = 1 ORDER BY id", (course["id"],)):
        sub = subs.get(a["id"])
        due = assignment_due(a, enrolled_at)
        assignments.append({"a": a, "sub": sub, "due": due, "status": submission_status(sub, due),
                            "feedback": render_markdown(sub["feedback"]) if sub and sub["feedback"] else None})
    return render_template("learn/grades.html", quizzes=quizzes, assignments=assignments, **_player_context(course))
