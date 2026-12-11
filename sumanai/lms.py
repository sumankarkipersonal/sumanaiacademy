"""LMS domain logic shared by the student and admin areas: access control, content
rendering, progress, quiz grading and assignment deadlines."""
import html
import json
import re
from datetime import timedelta
from urllib.parse import parse_qs, urlparse

import markdown as md
from markdown.treeprocessors import Treeprocessor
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
    """Enrolled students, All-Access subscribers (self-paced courses in the plan) and
    teaching staff for the course."""
    if user is None:
        return False
    from .security import can_teach
    from .subscriptions import subscription_covers
    if can_teach(user, course_id) or active_enrollments(user["id"], course_id):
        return True
    return subscription_covers(user["id"], course_id)


# --- Content rendering --------------------------------------------------------------

SAFE_URL_SCHEMES = {"http", "https", "mailto", "tel"}
_SCHEME = re.compile(r"^([a-z][a-z0-9+.-]*):", re.I)
_IGNORED_URL_CHARS = re.compile(r"[\x00-\x20\x7f]+")  # browsers drop these while reading a scheme


def safe_url(value: str) -> bool:
    """Allow relative links and http(s)/mailto/tel only. The value is decoded first, as a
    browser would, so `&#106;avascript:` or `java&#x09;script:` don't slip through."""
    decoded = _IGNORED_URL_CHARS.sub("", html.unescape(value or ""))
    scheme = _SCHEME.match(decoded)
    return scheme is None or scheme.group(1).lower() in SAFE_URL_SCHEMES


class _SafeUrls(Treeprocessor):
    """Neutralise unsafe link and image URLs on the element tree, so code samples that
    merely mention such URLs are left exactly as written."""

    def run(self, root):
        for el in root.iter():
            for attr in ("href", "src"):
                if attr in el.attrib and not safe_url(el.attrib[attr]):
                    el.set(attr, "#")


def render_markdown(text: str) -> Markup:
    """Markdown with fenced code and tables. Raw HTML is disabled (escaped), and every link
    and image URL must pass an allow-list of schemes, so content can't inject script."""
    converter = md.Markdown(extensions=["fenced_code", "tables", "sane_lists"])
    converter.preprocessors.deregister("html_block")
    converter.inlinePatterns.deregister("html")
    converter.treeprocessors.register(_SafeUrls(converter), "safe_urls", 0)  # after inline links exist
    return Markup(converter.convert(text or ""))  # noqa: S704 (raw HTML disabled, URLs allow-listed)


def render_inline_markdown(text: str) -> Markup:
    """Markdown for one-line text (quiz prompts, options): `code`, **bold**, no wrapping <p>."""
    html = str(render_markdown(text)).strip()
    if html.startswith("<p>") and html.endswith("</p>") and html.count("<p>") == 1:
        html = html[3:-4]
    return Markup(html)  # noqa: S704 (output of render_markdown)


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
        # Public: vimeo.com/123456789 · Private/unlisted: vimeo.com/123456789/abcdef1234 or ...?h=abcdef1234
        m = re.search(r"/(\d{6,12})(?:/([0-9a-f]{6,20}))?", u.path)
        if m:
            private = m.group(2) or parse_qs(u.query).get("h", [""])[0]
            suffix = f"?h={private}" if re.fullmatch(r"[0-9a-f]{6,20}", private or "") else ""
            return f"https://player.vimeo.com/video/{m.group(1)}{suffix}"
    if host == "fast.wistia.net" or host.endswith(".wistia.com") or host == "wistia.com":
        m = re.search(r"/(?:medias|iframe|embed/iframe)/([a-z0-9]{6,20})", u.path)
        if m:
            return f"https://fast.wistia.net/embed/iframe/{m.group(1)}"
    return None


# --- Drip release ------------------------------------------------------------------

def access_start(user_id: int, course_id: int) -> str | None:
    """When the student's access began (first active enrollment, else their All-Access plan)."""
    started = first_enrollment_date(user_id, course_id)
    if started:
        return started
    row = query("SELECT MIN(created_at) AS t FROM subscriptions WHERE user_id = ? AND status IN ('active', 'cancelled')",
                (user_id,), one=True)
    return row["t"] if row else None


def unlock_at(item, started: str | None):
    """When a chapter or lesson unlocks for one student (aware datetime), or None if it's open."""
    when = []
    if item["release_at"]:
        when.append(parse_utc(item["release_at"]))
    if item["release_days"] and started:
        when.append(parse_utc(started) + timedelta(days=item["release_days"]))
    return max(when) if when else None


def lesson_unlock_at(lesson, chapter, started: str | None):
    times = [t for t in (unlock_at(chapter, started), unlock_at(lesson, started)) if t]
    return max(times) if times else None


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
    started = access_start(user_id, course_id) if user_id else None
    now = utcnow()
    by_chapter = {ch["id"]: {"chapter": ch, "lessons": [], "quizzes": [], "assignments": [], "materials": [],
                             "unlock_at": unlock_at(ch, started)} for ch in chapters}
    for l in query("SELECT l.* FROM lessons l JOIN chapters c ON c.id = l.chapter_id WHERE c.course_id = ? "
                   "ORDER BY l.position, l.id", (course_id,)):
        ch = by_chapter[l["chapter_id"]]
        opens = lesson_unlock_at(l, ch["chapter"], started)
        by_chapter[l["chapter_id"]]["lessons"].append({"lesson": l, "done": l["id"] in done, "unlock_at": opens,
                                                       "locked": bool(opens and opens > now)})
    for m in query("SELECT m.* FROM materials m JOIN chapters c ON c.id = m.chapter_id WHERE c.course_id = ? ORDER BY m.id",
                   (course_id,)):
        by_chapter[m["chapter_id"]]["materials"].append(m)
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
        if q["kind"] in {"short_answer", "fill_blank"}:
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


def blank_parts(prompt: str) -> tuple[str, str] | None:
    """Split a fill-in-the-blank prompt at its blank (three or more underscores)."""
    m = re.search(r"_{3,}", prompt or "")
    return (prompt[:m.start()], prompt[m.end():]) if m else None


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
