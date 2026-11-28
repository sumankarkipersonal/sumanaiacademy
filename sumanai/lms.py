"""LMS domain logic shared by the student and admin areas: access control, content
rendering, progress, quiz grading and assignment deadlines."""
import json
import re
from datetime import timedelta
from urllib.parse import parse_qs, urlparse

import markdown as md
from markupsafe import Markup

from .db import query
from .timeutil import parse_utc, utcnow


# --- Access ---------------------------------------------------------------------

def active_enrollments(user_id: int, course_id: int):
    return query(
        "SELECT e.*, ch.name AS cohort_name FROM enrollments e LEFT JOIN cohorts ch ON ch.id = e.cohort_id "
        "WHERE e.user_id = ? AND e.course_id = ? AND e.status = 'active' ORDER BY e.created_at",
        (user_id, course_id),
    )


def can_access_course(user, course_id: int) -> bool:
    if user is None:
        return False
    return user["role"] == "admin" or bool(active_enrollments(user["id"], course_id))


# --- Content rendering --------------------------------------------------------------

def render_markdown(text: str) -> Markup:
    """Markdown with fenced code and tables. Raw HTML is disabled (escaped), and
    javascript:/data: links are neutralised, so content can't inject script."""
    converter = md.Markdown(extensions=["fenced_code", "tables", "sane_lists"])
    converter.preprocessors.deregister("html_block")
    converter.inlinePatterns.deregister("html")
    html = converter.convert(text or "")
    html = re.sub(r'(href|src)="\s*(javascript|data|vbscript):[^"]*"', r'\1="#"', html, flags=re.I)
    return Markup(html)


def render_inline_markdown(text: str) -> Markup:
    """Markdown for one-line text (quiz prompts, options): `code`, **bold**, no wrapping <p>."""
    html = str(render_markdown(text)).strip()
    if html.startswith("<p>") and html.endswith("</p>") and html.count("<p>") == 1:
        html = html[3:-4]
    return Markup(html)


def video_embed_url(url: str) -> str | None:
    """Turn a YouTube/Vimeo page link into its privacy-friendly embed URL."""
    if not url:
        return None
    u = urlparse(url)
    host = (u.hostname or "").lower().removeprefix("www.").removeprefix("m.")
    vid = None
    if host == "youtu.be":
        vid = u.path.strip("/").split("/")[0]
    elif host in {"youtube.com", "youtube-nocookie.com"}:
        if u.path == "/watch":
            vid = parse_qs(u.query).get("v", [None])[0]
        elif u.path.startswith(("/embed/", "/shorts/", "/live/")):
            vid = u.path.split("/")[2]
    if vid and re.fullmatch(r"[\w-]{6,20}", vid):
        return f"https://www.youtube-nocookie.com/embed/{vid}"
    if host in {"vimeo.com", "player.vimeo.com"}:
        m = re.search(r"/(\d{6,12})", u.path)
        if m:
            return f"https://player.vimeo.com/video/{m.group(1)}"
    return None


# --- Curriculum & progress ------------------------------------------------------------

def course_outline(course_id: int, user_id: int | None = None):
    """Chapters with their lessons and published quizzes/assignments, plus completion flags.
    A fixed number of queries however large the course is (no per-chapter queries)."""
    done = set()
    if user_id:
        done = {r["lesson_id"] for r in query(
            "SELECT lp.lesson_id FROM lesson_progress lp JOIN lessons l ON l.id = lp.lesson_id "
            "JOIN chapters c ON c.id = l.chapter_id WHERE lp.user_id = ? AND c.course_id = ?", (user_id, course_id))}
    chapters = query("SELECT * FROM chapters WHERE course_id = ? ORDER BY position, id", (course_id,))
    by_chapter = {ch["id"]: {"chapter": ch, "lessons": [], "quizzes": [], "assignments": []} for ch in chapters}
    for l in query("SELECT l.* FROM lessons l JOIN chapters c ON c.id = l.chapter_id WHERE c.course_id = ? "
                   "ORDER BY l.position, l.id", (course_id,)):
        by_chapter[l["chapter_id"]]["lessons"].append({"lesson": l, "done": l["id"] in done})
    for table, key in (("quizzes", "quizzes"), ("assignments", "assignments")):
        for row in query(f"SELECT * FROM {table} WHERE course_id = ? AND is_published = 1 ORDER BY id", (course_id,)):
            if row["chapter_id"] in by_chapter:
                by_chapter[row["chapter_id"]][key].append(row)
    return list(by_chapter.values())


def course_progress(course_id: int, user_id: int) -> tuple[int, int, int]:
    """(completed lessons, total lessons, percent)."""
    row = query(
        "SELECT COUNT(l.id) AS total, COUNT(lp.lesson_id) AS done FROM lessons l "
        "JOIN chapters c ON c.id = l.chapter_id "
        "LEFT JOIN lesson_progress lp ON lp.lesson_id = l.id AND lp.user_id = ? WHERE c.course_id = ?",
        (user_id, course_id), one=True,
    )
    total, done = row["total"], row["done"]
    return done, total, (round(done * 100 / total) if total else 0)


def progress_map(course_id: int) -> tuple[int, dict]:
    """Lesson progress for every student in a course in two queries:
    (total lessons, {user_id: (done, total, percent)}). Users with no progress are absent."""
    total = query("SELECT COUNT(*) n FROM lessons l JOIN chapters c ON c.id = l.chapter_id WHERE c.course_id = ?",
                  (course_id,), one=True)["n"]
    rows = query("SELECT lp.user_id, COUNT(*) done FROM lesson_progress lp JOIN lessons l ON l.id = lp.lesson_id "
                 "JOIN chapters c ON c.id = l.chapter_id WHERE c.course_id = ? GROUP BY lp.user_id", (course_id,))
    return total, {r["user_id"]: (r["done"], total, round(r["done"] * 100 / total) if total else 0) for r in rows}


def progress_of(pmap: tuple[int, dict], user_id: int) -> tuple[int, int, int]:
    total, by_user = pmap
    return by_user.get(user_id, (0, total, 0))


def ordered_lessons(course_id: int):
    return query(
        "SELECT l.* FROM lessons l JOIN chapters c ON c.id = l.chapter_id WHERE c.course_id = ? "
        "ORDER BY c.position, c.id, l.position, l.id", (course_id,),
    )


# --- Quizzes ----------------------------------------------------------------------------

def _norm(text: str) -> str:
    return " ".join((text or "").lower().split())


def grade_quiz(questions, answers: dict) -> tuple[int, int, dict]:
    """Auto-grade. `answers` maps str(question_id) -> submitted value.
    Returns (score, max_score, {question_id: is_correct})."""
    score = max_score = 0
    results = {}
    for q in questions:
        given = (answers.get(str(q["id"])) or "").strip()
        if q["kind"] == "short_answer":
            correct = _norm(given) in {_norm(a) for a in q["answer"].split("|") if a.strip()}
        else:
            correct = given != "" and given.lower() == q["answer"].lower()
        max_score += q["points"]
        score += q["points"] if correct else 0
        results[q["id"]] = correct
    return score, max_score, results


def question_options(q) -> list[str]:
    if q["kind"] == "true_false":
        return ["True", "False"]
    try:
        return json.loads(q["options"])
    except (TypeError, ValueError):
        return []


def correct_answer_text(q) -> str:
    if q["kind"] == "mcq":
        opts = question_options(q)
        i = int(q["answer"]) if q["answer"].isdigit() else -1
        return opts[i] if 0 <= i < len(opts) else "?"
    if q["kind"] == "true_false":
        return q["answer"].capitalize()
    return q["answer"].split("|")[0]


# --- Assignments ------------------------------------------------------------------------

def assignment_due(assignment, enrollment_created_at: str | None):
    """Effective deadline (aware datetime) for one student, or None."""
    if assignment["due_at"]:
        return parse_utc(assignment["due_at"])
    if assignment["due_days"] is not None and enrollment_created_at:
        return parse_utc(enrollment_created_at) + timedelta(days=assignment["due_days"])
    return None


def first_enrollment_date(user_id: int, course_id: int) -> str | None:
    rows = active_enrollments(user_id, course_id)
    return rows[0]["created_at"] if rows else None


def submission_status(sub, due) -> str:
    if sub is None:
        return "overdue" if due and utcnow() > due else "not_submitted"
    if sub["grade"] is not None:
        return "graded"
    return "late" if sub["is_late"] else "submitted"
