"""Public instructor blog: listing with category/tag/search filters and post pages."""
from flask import Blueprint, abort, g, render_template, request

from .db import query
from .lms import render_markdown

bp = Blueprint("blog", __name__, url_prefix="/blog")
PAGE_SIZE = 10


def latest_posts(limit: int = 3):
    return query("SELECT * FROM blog_posts WHERE status = 'published' ORDER BY published_at DESC LIMIT ?", (limit,))


@bp.get("/")
def index():
    q, category, tag = request.args.get("q", "").strip(), request.args.get("category", ""), request.args.get("tag", "").strip()
    page = max(request.args.get("page", 1, type=int), 1)
    sql, params = "SELECT * FROM blog_posts WHERE status = 'published'", []
    if q:
        sql += " AND (title LIKE ? OR excerpt LIKE ? OR body LIKE ?)"
        params += [f"%{q}%"] * 3
    if category:
        sql += " AND category = ?"
        params.append(category)
    if tag:
        # Tags are stored as "a, b, c"; pad with separators so "py" doesn't match "python".
        sql += " AND (', ' || tags || ',') LIKE ?"
        params.append(f"%, {tag},%")
    posts = query(sql + " ORDER BY published_at DESC LIMIT ? OFFSET ?", (*params, PAGE_SIZE + 1, (page - 1) * PAGE_SIZE))
    categories = [r["category"] for r in query(
        "SELECT DISTINCT category FROM blog_posts WHERE status = 'published' AND category != '' ORDER BY category")]
    return render_template("blog/index.html", posts=posts[:PAGE_SIZE], has_more=len(posts) > PAGE_SIZE, page=page,
                           q=q, category=category, tag=tag, categories=categories)


@bp.get("/<slug>")
def post(slug):
    p = query("SELECT b.*, u.first_name, u.last_name FROM blog_posts b JOIN users u ON u.id = b.author_id WHERE slug = ?",
              (slug,), one=True)
    if p is None or (p["status"] != "published" and not (g.user and g.user["role"] == "admin")):
        abort(404)
    more = query("SELECT * FROM blog_posts WHERE status = 'published' AND id != ? ORDER BY published_at DESC LIMIT 3", (p["id"],))
    tags = [t.strip() for t in p["tags"].split(",") if t.strip()]
    return render_template("blog/post.html", post=p, body=render_markdown(p["body"]), tags=tags, more=more)
