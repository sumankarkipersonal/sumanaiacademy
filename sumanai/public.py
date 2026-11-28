"""Public-facing pages: home, about, courses, course landing page, contact."""
import os

from flask import Blueprint, abort, flash, g, redirect, render_template, request, url_for

from . import content
from .db import execute, is_enrolled, query
from .blog import latest_posts
from .enrollment import cohort_availability
from .lms import active_enrollments, course_outline, video_embed_url
from .security import EMAIL_RE
from .timeutil import utcnow, utcnow_iso

bp = Blueprint("public", __name__)


def _upcoming_cohorts(course_id: int | None = None):
    sql = (
        "SELECT ch.*, c.slug, c.title AS course_title, c.summary AS course_summary, c.skill_level "
        "FROM cohorts ch JOIN courses c ON c.id = ch.course_id "
        "WHERE c.is_published = 1 AND ch.status != 'draft' AND ch.end_date >= ?"
    )
    params = [utcnow().date().isoformat()]
    if course_id is not None:
        sql += " AND ch.course_id = ?"
        params.append(course_id)
    return query(sql + " ORDER BY ch.start_date", params)


def social_links():
    return {label: os.environ.get(key, "") for label, key in content.SOCIAL_ENV_KEYS.items() if os.environ.get(key)}


@bp.get("/")
def home():
    cohorts = [(c, cohort_availability(c)) for c in _upcoming_cohorts()[:3]]
    self_paced = query("SELECT * FROM courses WHERE is_published = 1 AND course_type = 'self_paced' "
                       "ORDER BY created_at DESC LIMIT ?", (max(4 - len(cohorts), 1),))
    return render_template("public/home.html", cohorts=cohorts, self_paced=self_paced, content=content,
                           posts=latest_posts(3))


@bp.get("/about")
def about():
    return render_template("public/about.html", content=content, social=social_links())


@bp.get("/courses")
def courses():
    q = request.args.get("q", "").strip()
    level = request.args.get("level", "")
    ctype = request.args.get("type", "")
    topic = request.args.get("topic", "")
    sql = "SELECT * FROM courses WHERE is_published = 1"
    params: list = []
    if ctype in {"cohort", "self_paced"}:
        sql += " AND course_type = ?"
        params.append(ctype)
    if topic:
        sql += " AND topic = ?"
        params.append(topic)
    if q:
        sql += " AND (title LIKE ? OR summary LIKE ? OR topic LIKE ?)"
        params += [f"%{q}%"] * 3
    if level in {"Beginner", "Intermediate", "Advanced"}:
        sql += " AND skill_level = ?"
        params.append(level)
    rows = query(sql + " ORDER BY title", params)
    next_cohort = {}
    for cohort in _upcoming_cohorts():  # one query for all courses, earliest first
        next_cohort.setdefault(cohort["course_id"], cohort)
    listing = [(course, next_cohort.get(course["id"])) for course in rows]
    topics = [r["topic"] for r in query("SELECT DISTINCT topic FROM courses WHERE is_published = 1 AND topic != '' ORDER BY topic")]
    return render_template("public/courses.html", listing=listing, q=q, level=level, ctype=ctype, topic=topic, topics=topics)


@bp.get("/courses/<slug>")
def course_detail(slug):
    course = query("SELECT * FROM courses WHERE slug = ?", (slug,), one=True)
    if course is None or (not course["is_published"] and not (g.user and g.user["role"] == "admin")):
        abort(404)
    outline = course_outline(course["id"])
    enrolled_self_paced = bool(g.user) and course["course_type"] == "self_paced" and any(
        e["cohort_id"] is None for e in active_enrollments(g.user["id"], course["id"]))
    lesson_count = sum(len(ch["lessons"]) for ch in outline)
    cohorts = []
    for cohort in _upcoming_cohorts(course["id"]):
        sessions = query(
            "SELECT * FROM live_sessions WHERE cohort_id = ? AND status = 'scheduled' ORDER BY starts_at",
            (cohort["id"],),
        )
        enrolled = bool(g.user) and is_enrolled(g.user["id"], cohort["id"])
        cohorts.append({"cohort": cohort, "availability": cohort_availability(cohort),
                        "sessions": sessions, "enrolled": enrolled})
    return render_template("public/course_detail.html", course=course, outline=outline, cohorts=cohorts,
                           content=content, enrolled_self_paced=enrolled_self_paced, lesson_count=lesson_count,
                           preview_embed=video_embed_url(course["preview_video_url"]))


@bp.route("/contact", methods=["GET", "POST"])
def contact():
    errors, form = {}, request.form
    if request.method == "POST":
        # Honeypot: real users never see or fill this field.
        if form.get("website"):
            return redirect(url_for("public.contact"))
        name, email = form.get("name", "").strip(), form.get("email", "").strip()
        subject, message = form.get("subject", "").strip(), form.get("message", "").strip()
        if not name:
            errors["name"] = "Please enter your name."
        if not EMAIL_RE.match(email):
            errors["email"] = "Please enter a valid email address."
        if not subject:
            errors["subject"] = "Please add a subject."
        if len(message) < 10:
            errors["message"] = "Please write a little more (at least 10 characters)."
        if len(message) > 5000:
            errors["message"] = "Please keep your message under 5,000 characters."
        if not errors:
            execute(
                "INSERT INTO contact_messages (name, email, subject, message, created_at) VALUES (?, ?, ?, ?, ?)",
                (name, email, subject[:200], message, utcnow_iso()),
            )
            flash("Thanks! Your message has been sent — I'll reply by email.", "success")
            return redirect(url_for("public.contact"))
    return render_template("public/contact.html", errors=errors, form=form, content=content, social=social_links())
