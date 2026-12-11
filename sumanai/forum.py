"""Course discussion forums: threads (optionally tied to a lesson), replies,
instructor moderation (pin, lock, delete) and reply notifications."""
from flask import Blueprint, abort, flash, g, redirect, render_template, request, url_for

from .db import execute, query, sql_int, transaction
from .gamification import award_badges
from .learn import _player_context
from .lms import can_access_course, render_markdown
from .notifications import admin_ids, notify
from .security import can_teach, login_required
from .timeutil import utcnow_iso

bp = Blueprint("forum", __name__, url_prefix="/learn/<slug>/forum")

MAX_TITLE, MAX_BODY = 200, 20000


def _course(slug):
    course = query("SELECT * FROM courses WHERE slug = ?", (slug,), one=True)
    if course is None:
        abort(404)
    if not can_access_course(g.user, course["id"]):
        abort(403)
    g.forum_course_id = course["id"]
    return course


def _thread(course, thread_id):
    t = query("SELECT t.*, l.title AS lesson_title FROM forum_threads t LEFT JOIN lessons l ON l.id = t.lesson_id "
              "WHERE t.id = ? AND t.course_id = ?", (thread_id, course["id"]), one=True)
    if t is None:
        abort(404)
    return t


def _course_lessons(course_id):
    return query("SELECT l.id, l.title FROM lessons l JOIN chapters c ON c.id = l.chapter_id WHERE c.course_id = ? "
                 "ORDER BY c.position, c.id, l.position, l.id", (course_id,))


def _is_admin(course=None):
    """Course staff (instructor/admin, or a TA assigned to this course) moderate the forum."""
    course_id = course["id"] if course else g.get("forum_course_id")
    return course_id is not None and can_teach(g.user, course_id)


@bp.get("/")
@login_required
def index(slug):
    course = _course(slug)
    return _render_index(course, request.args.get("lesson", type=sql_int), request.args.get("q", "").strip())


def _render_index(course, lesson_id, q, form=None, errors=None):
    sql = ("SELECT t.*, u.first_name, u.last_name, u.role, l.title AS lesson_title, "
           "(SELECT COUNT(*) - 1 FROM forum_posts p WHERE p.thread_id = t.id) AS replies "
           "FROM forum_threads t JOIN users u ON u.id = t.user_id LEFT JOIN lessons l ON l.id = t.lesson_id "
           "WHERE t.course_id = ?")
    params: list = [course["id"]]
    if lesson_id:
        sql += " AND t.lesson_id = ?"
        params.append(lesson_id)
    if q:
        sql += " AND (t.title LIKE ? OR EXISTS (SELECT 1 FROM forum_posts p WHERE p.thread_id = t.id AND p.body LIKE ?))"
        params += [f"%{q}%"] * 2
    threads = query(sql + " ORDER BY t.is_pinned DESC, t.last_post_at DESC LIMIT 200", params)
    return render_template("forum/index.html", threads=threads, lessons=_course_lessons(course["id"]),
                           lesson_id=lesson_id, q=q, form=form or {}, errors=errors or {}, forum_page=True,
                           **_player_context(course))


@bp.post("/new")
@login_required
def new_thread(slug):
    course = _course(slug)
    f = request.form
    title, body = f.get("title", "").strip(), f.get("body", "").strip()
    lesson_id = f.get("lesson_id", type=sql_int)
    if lesson_id and lesson_id not in {l["id"] for l in _course_lessons(course["id"])}:
        lesson_id = None
    errors = {}
    if not title or len(title) > MAX_TITLE:
        errors["title"] = f"Give your question a title (up to {MAX_TITLE} characters)."
    if not body or len(body) > MAX_BODY:
        errors["body"] = "Write your message."
    if errors:
        return _render_index(course, None, "", form=f, errors=errors), 400
    now = utcnow_iso()
    with transaction():
        thread_id = execute("INSERT INTO forum_threads (course_id, lesson_id, user_id, title, created_at, last_post_at) "
                            "VALUES (?, ?, ?, ?, ?, ?)", (course["id"], lesson_id, g.user["id"], title, now, now))
        execute("INSERT INTO forum_posts (thread_id, user_id, body, created_at) VALUES (?, ?, ?, ?)",
                (thread_id, g.user["id"], body, now))
    link = url_for("forum.thread", slug=slug, thread_id=thread_id)
    others = [uid for uid in admin_ids() if uid != g.user["id"]]
    if others:
        notify(others, "forum", f"New discussion in {course['title']}", f"{g.user['first_name']} asked: {title}", link)
    award_badges(g.user["id"])
    flash("Discussion started.", "success")
    return redirect(link)


@bp.get("/<int:thread_id>")
@login_required
def thread(slug, thread_id):
    course = _course(slug)
    t = _thread(course, thread_id)
    posts = query("SELECT p.*, u.first_name, u.last_name, u.role, u.avatar FROM forum_posts p JOIN users u ON u.id = p.user_id "
                  "WHERE p.thread_id = ? ORDER BY p.id", (thread_id,))
    rendered = [{"p": p, "html": render_markdown(p["body"])} for p in posts]
    return render_template("forum/thread.html", thread=t, posts=rendered, forum_page=True, moderator=_is_admin(course),
                           first_post_id=posts[0]["id"] if posts else None, **_player_context(course))


@bp.post("/<int:thread_id>/reply")
@login_required
def reply(slug, thread_id):
    course = _course(slug)
    t = _thread(course, thread_id)
    body = request.form.get("body", "").strip()
    back = url_for("forum.thread", slug=slug, thread_id=thread_id)
    if t["is_locked"] and not _is_admin():
        flash("This discussion is locked.", "warning")
        return redirect(back)
    if not body or len(body) > MAX_BODY:
        flash("Write a reply first.", "error")
        return redirect(back)
    now = utcnow_iso()
    with transaction():
        post_id = execute("INSERT INTO forum_posts (thread_id, user_id, body, created_at) VALUES (?, ?, ?, ?)",
                          (thread_id, g.user["id"], body, now))
        execute("UPDATE forum_threads SET last_post_at = ? WHERE id = ?", (now, thread_id))
    award_badges(g.user["id"])
    participants = {r["user_id"] for r in query("SELECT DISTINCT user_id FROM forum_posts WHERE thread_id = ?", (thread_id,))}
    participants.add(t["user_id"])
    participants.discard(g.user["id"])
    if participants:
        who = "Suman" if _is_admin() else g.user["first_name"]
        notify(sorted(participants), "forum_reply", f"New reply: {t['title']}",
               f"{who} replied in {course['title']}.", f"{back}#post-{post_id}")
    return redirect(f"{back}#post-{post_id}")


@bp.post("/posts/<int:post_id>/delete")
@login_required
def delete_post(slug, post_id):
    course = _course(slug)
    p = query("SELECT p.*, t.course_id, t.user_id AS thread_author FROM forum_posts p "
              "JOIN forum_threads t ON t.id = p.thread_id WHERE p.id = ?", (post_id,), one=True)
    if p is None or p["course_id"] != course["id"]:
        abort(404)
    if p["user_id"] != g.user["id"] and not _is_admin():
        abort(403)
    first = query("SELECT MIN(id) m FROM forum_posts WHERE thread_id = ?", (p["thread_id"],), one=True)["m"]
    if post_id == first:
        replies = query("SELECT COUNT(*) n FROM forum_posts WHERE thread_id = ?", (p["thread_id"],), one=True)["n"] - 1
        if replies and not _is_admin():
            flash("This discussion has replies, so it can't be deleted. Ask the instructor if it needs removing.", "warning")
            return redirect(url_for("forum.thread", slug=slug, thread_id=p["thread_id"]))
        execute("DELETE FROM forum_threads WHERE id = ?", (p["thread_id"],))
        flash("Discussion deleted.", "info")
        return redirect(url_for("forum.index", slug=slug))
    execute("DELETE FROM forum_posts WHERE id = ?", (post_id,))
    flash("Reply deleted.", "info")
    return redirect(url_for("forum.thread", slug=slug, thread_id=p["thread_id"]))


@bp.post("/<int:thread_id>/<any(pin, lock):action>")
@login_required
def moderate(slug, thread_id, action):
    course = _course(slug)
    if not _is_admin(course):
        abort(403)
    t = _thread(course, thread_id)
    column = "is_pinned" if action == "pin" else "is_locked"
    execute(f"UPDATE forum_threads SET {column} = 1 - {column} WHERE id = ?", (t["id"],))
    return redirect(url_for("forum.thread", slug=slug, thread_id=thread_id))
