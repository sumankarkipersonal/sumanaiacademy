"""Course reviews (star rating + text from enrolled students, with moderation) and
instructor-managed testimonials for the homepage and course pages."""
from flask import Blueprint, abort, flash, g, redirect, render_template, request, url_for

from .db import execute, query, sql_int
from .lms import active_enrollments
from .notifications import admin_ids, notify
from .security import admin_required, learner_required, require_course_scope, staff_courses
from .settings import setting_on
from .timeutil import utcnow_iso

bp = Blueprint("reviews", __name__)


def course_rating(course_id: int) -> dict:
    row = query("SELECT COUNT(*) n, AVG(rating) avg FROM course_reviews WHERE course_id = ? AND status = 'approved'",
                (course_id,), one=True)
    return {"count": row["n"], "avg": round(row["avg"], 1) if row["avg"] else None}


def approved_reviews(course_id: int, limit: int = 10):
    return query("SELECT r.*, u.first_name, u.last_name, u.avatar FROM course_reviews r JOIN users u ON u.id = r.user_id "
                 "WHERE r.course_id = ? AND r.status = 'approved' ORDER BY r.updated_at DESC LIMIT ?", (course_id, limit))


def testimonials(course_id: int | None = None, limit: int = 6):
    if course_id is None:
        return query("SELECT * FROM testimonials WHERE is_published = 1 ORDER BY position, id DESC LIMIT ?", (limit,))
    return query("SELECT * FROM testimonials WHERE is_published = 1 AND course_id = ? ORDER BY position, id DESC LIMIT ?",
                 (course_id, limit))


@bp.post("/courses/<slug>/review")
@learner_required
def submit(slug):
    course = query("SELECT * FROM courses WHERE slug = ?", (slug,), one=True)
    if course is None:
        abort(404)
    back = url_for("public.course_detail", slug=slug) + "#reviews"
    if not active_enrollments(g.user["id"], course["id"]):
        flash("Only students enrolled in this course can review it.", "warning")
        return redirect(back)
    rating = request.form.get("rating", type=sql_int)
    body = request.form.get("body", "").strip()[:2000]
    if rating not in range(1, 6):
        flash("Choose a rating from 1 to 5 stars.", "error")
        return redirect(back)
    status = "pending" if setting_on("reviews_require_approval") else "approved"
    now = utcnow_iso()
    execute("INSERT INTO course_reviews (course_id, user_id, rating, body, status, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?) "
            "ON CONFLICT(course_id, user_id) DO UPDATE SET rating = excluded.rating, body = excluded.body, "
            "status = CASE WHEN course_reviews.status = 'hidden' THEN 'hidden' ELSE excluded.status END, updated_at = excluded.updated_at",
            (course["id"], g.user["id"], rating, body, status, now, now))
    notify(admin_ids(), "review", f"New {rating}★ review: {course['title']}", body[:200],
           url_for("reviews.admin_reviews", status="pending" if status == "pending" else ""))
    flash("Thanks for your review!" + (" It will appear once approved." if status == "pending" else ""), "success")
    return redirect(back)


# --- Admin ------------------------------------------------------------------------------------

@bp.get("/admin/reviews")
@admin_required
def admin_reviews():
    status = request.args.get("status", "")
    sql = ("SELECT r.*, u.first_name, u.last_name, u.email, c.title AS course_title, c.slug FROM course_reviews r "
           "JOIN users u ON u.id = r.user_id JOIN courses c ON c.id = r.course_id WHERE 1 = 1")
    params: list = []
    scope_sql = ""
    allowed = staff_courses(g.user)  # TAs only see reviews of their own courses
    if allowed is not None:
        scope_sql = f" AND course_id IN ({','.join('?' * len(allowed)) or 'NULL'})"
        params.extend(allowed)
    sql += scope_sql.replace("course_id", "r.course_id")
    scope_params = list(params)
    if status in {"pending", "approved", "hidden"}:
        sql += " AND r.status = ?"
        params.append(status)
    rows = query(sql + " ORDER BY r.updated_at DESC LIMIT 300", params)
    counts = {r["status"]: r["n"] for r in query(
        "SELECT status, COUNT(*) n FROM course_reviews WHERE 1 = 1" + scope_sql + " GROUP BY status", scope_params)}
    return render_template("admin/reviews.html", rows=rows, status=status, counts=counts)


@bp.post("/admin/reviews/<int:review_id>/<any(approve, hide, delete):action>")
@admin_required
def admin_review_action(review_id, action):
    review = query("SELECT course_id FROM course_reviews WHERE id = ?", (review_id,), one=True)
    if review is None:
        abort(404)
    require_course_scope(review["course_id"])
    if action == "delete":
        execute("DELETE FROM course_reviews WHERE id = ?", (review_id,))
    else:
        execute("UPDATE course_reviews SET status = ? WHERE id = ?", ("approved" if action == "approve" else "hidden", review_id))
    return redirect(request.referrer if request.referrer and request.referrer.startswith(request.host_url)
                    else url_for("reviews.admin_reviews"))


@bp.route("/admin/testimonials", methods=["GET", "POST"])
@bp.route("/admin/testimonials/<int:t_id>", methods=["GET", "POST"])
@admin_required
def admin_testimonials(t_id=None):
    current = query("SELECT * FROM testimonials WHERE id = ?", (t_id,), one=True) if t_id else None
    if t_id and current is None:
        abort(404)
    if request.method == "POST":
        f = request.form
        quote, name = f.get("quote", "").strip(), f.get("name", "").strip()
        course_id = f.get("course_id", type=sql_int) or None
        if not quote or not name:
            flash("A testimonial needs the quote and the person's name.", "error")
        elif course_id and not query("SELECT 1 FROM courses WHERE id = ?", (course_id,), one=True):
            flash("That course no longer exists. Choose another, or none.", "error")
        else:
            values = (quote[:1500], name[:100], f.get("role", "").strip()[:150], course_id, 1 if f.get("mentions_live") else 0,
                      1 if f.get("is_published") else 0, f.get("position", type=sql_int) or 0)
            if current:
                execute("UPDATE testimonials SET quote=?, name=?, role=?, course_id=?, mentions_live=?, is_published=?, position=? "
                        "WHERE id = ?", (*values, t_id))
            else:
                execute("INSERT INTO testimonials (quote, name, role, course_id, mentions_live, is_published, position, created_at) "
                        "VALUES (?, ?, ?, ?, ?, ?, ?, ?)", (*values, utcnow_iso()))
            flash("Testimonial saved. Only publish real feedback, with the person's permission.", "success")
            return redirect(url_for("reviews.admin_testimonials"))
    rows = query("SELECT t.*, c.title AS course_title FROM testimonials t LEFT JOIN courses c ON c.id = t.course_id "
                 "ORDER BY t.position, t.id DESC")
    courses = query("SELECT id, title FROM courses ORDER BY title")
    return render_template("admin/testimonials.html", rows=rows, current=current, courses=courses)


@bp.post("/admin/testimonials/<int:t_id>/delete")
@admin_required
def admin_testimonial_delete(t_id):
    execute("DELETE FROM testimonials WHERE id = ?", (t_id,))
    flash("Testimonial deleted.", "info")
    return redirect(url_for("reviews.admin_testimonials"))
