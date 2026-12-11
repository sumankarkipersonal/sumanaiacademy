"""Student blogging: enrolled students write posts, save drafts and submit them for the
instructor's review. Statuses: draft -> pending -> published | rejected (with feedback).
Published posts are locked for the student; the instructor can unpublish or edit them."""
from flask import Blueprint, abort, flash, g, redirect, render_template, request, url_for

from .admin import slugify
from .db import execute, query
from .lms import render_markdown
from .notifications import admin_ids, notify
from .permissions import is_staff
from .security import login_required
from .settings import setting_on
from .timeutil import utcnow_iso

MAX_POST_BODY = 50_000
bp = Blueprint("myblog", __name__, url_prefix="/dashboard/posts")


def unique_slug(text: str, exclude_id: int | None = None) -> str:
    base = slugify(text)
    slug, n = base, 2
    while query("SELECT 1 FROM blog_posts WHERE slug = ? AND id != ?", (slug, exclude_id or 0), one=True):
        slug, n = f"{base}-{n}", n + 1
    return slug


def can_blog(user) -> bool:
    if user is None:
        return False
    if is_staff(user):
        return True
    return setting_on("student_blogging") and bool(
        query("SELECT 1 FROM enrollments WHERE user_id = ? AND status = 'active'", (user["id"],), one=True))


def _own_post(post_id):
    post = query("SELECT * FROM blog_posts WHERE id = ? AND author_id = ?", (post_id, g.user["id"]), one=True)
    if post is None:
        abort(404)
    return post


@bp.get("/")
@login_required
def index():
    posts = query("SELECT b.*, (SELECT COUNT(*) FROM blog_comments c WHERE c.post_id = b.id AND c.status = 'approved') "
                  "AS n_comments FROM blog_posts b WHERE author_id = ? ORDER BY updated_at DESC", (g.user["id"],))
    return render_template("myblog/index.html", posts=posts, can_write=can_blog(g.user))


@bp.route("/new", methods=["GET", "POST"])
@bp.route("/<int:post_id>/edit", methods=["GET", "POST"])
@login_required
def form(post_id=None):
    if not can_blog(g.user):
        flash("Student blogging is open to enrolled students while it's switched on.", "info")
        return redirect(url_for("myblog.index"))
    post = _own_post(post_id) if post_id else None
    if post and post["status"] == "published":
        flash("Published posts are locked. Contact the instructor if something needs changing.", "info")
        return redirect(url_for("myblog.index"))
    errors = {}
    if request.method == "POST":
        f = request.form
        title, body = f.get("title", "").strip(), f.get("body", "")
        submit = f.get("action") == "submit"
        if not title or len(title) > 200:
            errors["title"] = "Give your post a title (up to 200 characters)."
        if len(body) > MAX_POST_BODY:
            errors["body"] = f"Posts can be up to {MAX_POST_BODY:,} characters."
        elif submit and len(body.strip()) < 100:
            errors["body"] = "Write at least a short paragraph (100+ characters) before submitting for review."
        if not errors:
            now = utcnow_iso()
            status = "pending" if submit else "draft"
            tags = ", ".join(t.strip() for t in f.get("tags", "").split(",") if t.strip())[:300]
            values = (title, unique_slug(title, post_id), f.get("excerpt", "").strip()[:300], body,
                      f.get("category", "").strip()[:60], tags, status, now if submit else None, now)
            if post:
                execute("UPDATE blog_posts SET title=?, slug=?, excerpt=?, body=?, category=?, tags=?, status=?, "
                        "submitted_at=?, updated_at=?, review_feedback = CASE WHEN ? THEN '' ELSE review_feedback END "
                        "WHERE id = ?", (*values, int(submit), post_id))
            else:
                post_id = execute("INSERT INTO blog_posts (title, slug, excerpt, body, category, tags, status, submitted_at, "
                                  "updated_at, author_id, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                                  (*values, g.user["id"], now))
            if submit:
                others = [uid for uid in admin_ids() if uid != g.user["id"]]
                if others:
                    notify(others, "blog_review", "Student post to review",
                           f"{g.user['first_name']} {g.user['last_name']} submitted \"{title}\".",
                           url_for("admin_lms.blog_form", post_id=post_id))
                flash("Submitted for review. You'll get a notification when it's approved.", "success")
                return redirect(url_for("myblog.index"))
            flash("Draft saved.", "success")
            return redirect(url_for("myblog.form", post_id=post_id))
        form_data = f
    else:
        form_data = dict(post) if post else {}
    return render_template("myblog/form.html", post=post, form=form_data, errors=errors,
                           preview=render_markdown(form_data.get("body", "")))


@bp.post("/<int:post_id>/delete")
@login_required
def delete(post_id):
    post = _own_post(post_id)
    if post["status"] == "published":
        flash("Published posts can only be removed by the instructor.", "warning")
    else:
        execute("DELETE FROM blog_posts WHERE id = ?", (post_id,))
        flash("Post deleted.", "info")
    return redirect(url_for("myblog.index"))
