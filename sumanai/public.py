"""Public-facing pages: home, about, courses, course landing page, contact."""
import json
from datetime import timedelta

from flask import Blueprint, abort, current_app, flash, g, redirect, render_template, request, url_for
from markupsafe import Markup

from . import content
from .blog import latest_posts
from .db import execute, is_enrolled, query
from .enrollment import cohort_availability
from .lms import active_enrollments, can_access_course, course_outline, video_embed_url
from .permissions import has_permission, is_learner, is_staff
from .security import EMAIL_RE, ip_prefix, rate_limited
from .timeutil import utcnow, utcnow_iso

bp = Blueprint("public", __name__)


def _upcoming_cohorts(course_id: int | None = None):
    sql = (
        "SELECT ch.*, c.slug, c.title AS course_title, c.summary AS course_summary, c.skill_level, "
        "c.thumbnail AS course_thumbnail "
        "FROM cohorts ch JOIN courses c ON c.id = ch.course_id "
        "WHERE c.is_published = 1 AND ch.status != 'draft' AND ch.end_date >= ?"
    )
    params = [utcnow().date().isoformat()]
    if course_id is not None:
        sql += " AND ch.course_id = ?"
        params.append(course_id)
    return query(sql + " ORDER BY ch.start_date", params)


def social_links():
    """Social profiles from Admin → Settings (falling back to the .env values)."""
    from .site import social_links as configured
    return dict(configured())


def _course_json_ld(course, rating) -> Markup:
    data = {"@context": "https://schema.org", "@type": "Course", "name": course["title"],
            "description": course["meta_description"] or course["summary"] or course["title"],
            "provider": {"@type": "Organization", "name": current_app.config["SITE_NAME"],
                         "sameAs": url_for("public.home", _external=True)},
            "url": url_for("public.course_detail", slug=course["slug"], _external=True)}
    if course["thumbnail"]:
        data["image"] = url_for("site.media", name=course["thumbnail"], _external=True)
    if rating["count"]:
        data["aggregateRating"] = {"@type": "AggregateRating", "ratingValue": rating["avg"], "ratingCount": rating["count"]}
    return Markup(json.dumps(data).replace("<", "\\u003c"))  # noqa: S704 (JSON-LD; "<" escaped)


@bp.get("/")
def home():
    cohorts = [(c, cohort_availability(c)) for c in _upcoming_cohorts()[:3]]
    self_paced = query("SELECT * FROM courses WHERE is_published = 1 AND course_type = 'self_paced' "
                       "ORDER BY created_at DESC LIMIT ?", (max(4 - len(cohorts), 1),))
    from .events import upcoming_events
    from .reviews import testimonials
    return render_template("public/home.html", cohorts=cohorts, self_paced=self_paced, content=content,
                           posts=latest_posts(3), events=upcoming_events(3),
                           testimonials=testimonials() or content.TESTIMONIALS)


@bp.get("/about")
def about():
    return render_template("public/about.html", content=content, social=social_links())


SORTS = {"": "A–Z", "newest": "Newest first", "price_low": "Price: low to high", "price_high": "Price: high to low",
         "starting": "Starting soonest", "level": "Skill level"}
LEVEL_ORDER = {"Beginner": 0, "Intermediate": 1, "Advanced": 2}


def sort_listing(listing, sort: str):
    """Sort (course, next_cohort) pairs. A cohort course's price/start is its next cohort's;
    courses with no upcoming cohort go last when sorting by price or date."""
    def price(item):
        course, cohort = item
        if course["course_type"] == "self_paced":
            return course["price_pence"]
        return cohort["price_pence"] if cohort else None

    def start(item):
        course, cohort = item
        return "0000" if course["course_type"] == "self_paced" else (cohort["start_date"] if cohort else None)

    title = lambda item: item[0]["title"].lower()  # noqa: E731
    if sort == "newest":
        return sorted(listing, key=lambda i: i[0]["created_at"], reverse=True)
    if sort in {"price_low", "price_high"}:
        priced = sorted((i for i in listing if price(i) is not None), key=lambda i: (price(i), title(i)),
                        reverse=sort == "price_high")
        return priced + [i for i in listing if price(i) is None]
    if sort == "starting":
        dated = sorted((i for i in listing if start(i) is not None), key=lambda i: (start(i), title(i)))
        return dated + [i for i in listing if start(i) is None]
    if sort == "level":
        return sorted(listing, key=lambda i: (LEVEL_ORDER.get(i[0]["skill_level"], 9), title(i)))
    return sorted(listing, key=title)


@bp.get("/courses")
def courses():
    q = request.args.get("q", "").strip()
    level = request.args.get("level", "")
    ctype = request.args.get("type", "")
    topic = request.args.get("topic", "")
    sort = request.args.get("sort", "") if request.args.get("sort", "") in SORTS else ""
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
    listing = sort_listing([(course, next_cohort.get(course["id"])) for course in rows], sort)
    topics = [r["topic"] for r in query("SELECT DISTINCT topic FROM courses WHERE is_published = 1 AND topic != '' ORDER BY topic")]
    return render_template("public/courses.html", listing=listing, q=q, level=level, ctype=ctype, topic=topic, topics=topics,
                           sort=sort, sorts=SORTS)


@bp.get("/courses/<slug>")
def course_detail(slug):
    course = query("SELECT * FROM courses WHERE slug = ?", (slug,), one=True)
    if course is None or (not course["is_published"] and not has_permission(g.user, "content")):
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
        waiting = bool(g.user) and query("SELECT 1 FROM waitlist WHERE user_id = ? AND cohort_id = ?",
                                         (g.user["id"], cohort["id"]), one=True) is not None
        cohorts.append({"cohort": cohort, "availability": cohort_availability(cohort),
                        "sessions": sessions, "enrolled": enrolled, "waiting": waiting})
    from .reviews import approved_reviews, course_rating, testimonials
    from .shop import bundles_for_course
    from .subscriptions import active_subscription, plans
    rating = course_rating(course["id"])
    my_review = query("SELECT * FROM course_reviews WHERE course_id = ? AND user_id = ?", (course["id"], g.user["id"]),
                      one=True) if g.user else None
    can_review = is_learner(g.user) and bool(active_enrollments(g.user["id"], course["id"]))
    notify_me = bool(g.user) and query("SELECT 1 FROM waitlist WHERE user_id = ? AND course_id = ? AND cohort_id IS NULL",
                                       (g.user["id"], course["id"]), one=True) is not None
    in_plan = course["course_type"] == "self_paced" and course["in_subscription"] and bool(plans())
    has_plan = bool(g.user) and in_plan and active_subscription(g.user["id"]) is not None
    return render_template("public/course_detail.html", course=course, outline=outline, cohorts=cohorts,
                           content=content, enrolled_self_paced=enrolled_self_paced, lesson_count=lesson_count,
                           preview_embed=video_embed_url(course["preview_video_url"]), rating=rating,
                           reviews=approved_reviews(course["id"]), my_review=my_review, can_review=can_review,
                           can_preview=is_staff(g.user) and can_access_course(g.user, course["id"]),
                           course_testimonials=testimonials(course["id"]), notify_me=notify_me,
                           bundles=bundles_for_course(course["id"]), in_plan=in_plan, has_plan=has_plan,
                           json_ld=_course_json_ld(course, rating))


@bp.route("/contact", methods=["GET", "POST"])
def contact():
    errors, form = {}, request.form
    if request.method == "POST":
        # Honeypot: real users never see or fill this field.
        if form.get("website"):
            return redirect(url_for("public.contact"))
        if rate_limited(f"contact-ip:{ip_prefix()}", 5, timedelta(hours=1)):
            flash("You've sent several messages already. Please wait an hour, or email us directly.", "warning")
            return redirect(url_for("public.contact"))
        name, email = form.get("name", "").strip()[:100], form.get("email", "").strip()[:254]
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
