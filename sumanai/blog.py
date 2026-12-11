"""Public blog (instructor + approved student posts): listing with category/tag/search
filters, featured posts, post pages with author attribution, and comments."""
from flask import Blueprint, abort, flash, g, redirect, render_template, request, url_for

from .db import execute, page_arg, query, sql_int
from .lms import render_markdown
from .notifications import notify
from .permissions import has_permission, is_staff
from .security import login_required
from .settings import setting_on
from .timeutil import utcnow_iso

bp = Blueprint("blog", __name__, url_prefix="/blog")
PAGE_SIZE = 10
MAX_COMMENT = 3000

_LIST_SQL = ("SELECT b.*, u.first_name, u.last_name, u.role AS author_role FROM blog_posts b "
             "JOIN users u ON u.id = b.author_id WHERE b.status = 'published'")


def latest_posts(limit: int = 3):
    """Homepage snippets: featured posts first, then the newest."""
    return query(_LIST_SQL + " ORDER BY b.is_featured DESC, b.published_at DESC LIMIT ?", (limit,))


@bp.get("/")
def index():
    q, category, tag = request.args.get("q", "").strip(), request.args.get("category", ""), request.args.get("tag", "").strip()
    by = request.args.get("by", "")
    page = page_arg()
    sql, params = _LIST_SQL, []
    if q:
        sql += " AND (b.title LIKE ? OR b.excerpt LIKE ? OR b.body LIKE ?)"
        params += [f"%{q}%"] * 3
    if category:
        sql += " AND b.category = ?"
        params.append(category)
    if tag:
        # Tags are stored as "a, b, c"; pad with separators so "py" doesn't match "python".
        sql += " AND (', ' || b.tags || ',') LIKE ?"
        params.append(f"%, {tag},%")
    if by in {"students", "instructor"}:
        sql += " AND u.role = ?" if by == "students" else " AND u.role != ?"
        params.append("student")
    posts = query(sql + " ORDER BY b.published_at DESC LIMIT ? OFFSET ?", (*params, PAGE_SIZE + 1, (page - 1) * PAGE_SIZE))
    unfiltered = not (q or category or tag or by) and page == 1
    featured = query(_LIST_SQL + " AND b.is_featured = 1 ORDER BY b.published_at DESC LIMIT 3") if unfiltered else []
    categories = [r["category"] for r in query(
        "SELECT DISTINCT category FROM blog_posts WHERE status = 'published' AND category != '' ORDER BY category")]
    return render_template("blog/index.html", posts=posts[:PAGE_SIZE], has_more=len(posts) > PAGE_SIZE, page=page,
                           q=q, category=category, tag=tag, by=by, categories=categories, featured=featured)


def _visible_post(slug):
    p = query("SELECT b.*, u.first_name, u.last_name, u.role AS author_role FROM blog_posts b "
              "JOIN users u ON u.id = b.author_id WHERE slug = ?", (slug,), one=True)
    if p is None:
        abort(404)
    is_admin = has_permission(g.user, "community") or has_permission(g.user, "content")
    is_author = bool(g.user) and g.user["id"] == p["author_id"]
    if p["status"] != "published" and not (is_admin or is_author):
        abort(404)
    return p


@bp.get("/<slug>")
def post(slug):
    p = _visible_post(slug)
    more = query("SELECT * FROM blog_posts WHERE status = 'published' AND id != ? ORDER BY published_at DESC LIMIT 3", (p["id"],))
    tags = [t.strip() for t in p["tags"].split(",") if t.strip()]
    # Approved comments, plus the viewer's own comments still awaiting moderation.
    viewer = g.user["id"] if g.user else 0
    rows = query("SELECT c.*, u.first_name, u.last_name, u.role FROM blog_comments c JOIN users u ON u.id = c.user_id "
                 "WHERE c.post_id = ? AND (c.status = 'approved' OR (c.status = 'pending' AND c.user_id = ?)) "
                 "ORDER BY c.id", (p["id"], viewer))
    top = [{"c": c, "replies": []} for c in rows if c["parent_id"] is None]
    by_id = {t["c"]["id"]: t for t in top}
    for c in rows:
        if c["parent_id"] in by_id:
            by_id[c["parent_id"]]["replies"].append(c)
    return render_template("blog/post.html", post=p, body=render_markdown(p["body"]), tags=tags, more=more,
                           comments=top, comment_count=sum(1 + len(t["replies"]) for t in top),
                           comments_enabled=setting_on("comments_enabled"))


@bp.post("/<slug>/comments")
@login_required
def comment(slug):
    p = _visible_post(slug)
    back = url_for("blog.post", slug=slug) + "#comments"
    if p["status"] != "published" or not setting_on("comments_enabled"):
        abort(403)
    body = request.form.get("body", "").strip()
    if not body or len(body) > MAX_COMMENT:
        flash(f"Comments need some text (up to {MAX_COMMENT} characters).", "error")
        return redirect(back)
    parent_id = request.form.get("parent_id", type=sql_int)
    parent = None
    if parent_id:
        parent = query("SELECT * FROM blog_comments WHERE id = ? AND post_id = ? AND status = 'approved'",
                       (parent_id, p["id"]), one=True)
        if parent is None:
            abort(400)
        if parent["parent_id"]:  # keep threads one level deep
            parent = query("SELECT * FROM blog_comments WHERE id = ?", (parent["parent_id"],), one=True)
    held = setting_on("comments_require_approval") and not is_staff(g.user)
    cid = execute("INSERT INTO blog_comments (post_id, user_id, parent_id, body, status, created_at) VALUES (?, ?, ?, ?, ?, ?)",
                  (p["id"], g.user["id"], parent["id"] if parent else None, body, "pending" if held else "approved", utcnow_iso()))
    if held:
        flash("Thanks! Your comment will appear once it's approved.", "info")
    else:
        _notify_comment(p, parent, cid)
    return redirect(back)


def _notify_comment(p, parent, comment_id):
    """Tell the post author and (for replies) the parent comment's author."""
    link = url_for("blog.post", slug=p["slug"]) + f"#comment-{comment_id}"
    commenter = query("SELECT user_id FROM blog_comments WHERE id = ?", (comment_id,), one=True)["user_id"]
    who = query("SELECT first_name FROM users WHERE id = ?", (commenter,), one=True)["first_name"]
    if p["author_id"] != commenter:
        notify(p["author_id"], "blog_comment", f"New comment on \"{p['title']}\"", f"{who} commented on your post.", link)
    if parent and parent["user_id"] not in {commenter, p["author_id"]}:
        notify(parent["user_id"], "blog_comment", f"Reply to your comment on \"{p['title']}\"", f"{who} replied to you.", link)


@bp.post("/comments/<int:comment_id>/delete")
@login_required
def delete_comment(comment_id):
    c = query("SELECT c.*, b.slug FROM blog_comments c JOIN blog_posts b ON b.id = c.post_id WHERE c.id = ?",
              (comment_id,), one=True)
    if c is None:
        abort(404)
    if c["user_id"] != g.user["id"] and not has_permission(g.user, "community"):
        abort(403)
    execute("DELETE FROM blog_comments WHERE id = ?", (comment_id,))
    flash("Comment deleted.", "info")
    return redirect(url_for("blog.post", slug=c["slug"]) + "#comments")
