"""Admin (Phase 3): student-post moderation, comment moderation, site-wide notices,
targeted announcements, coupons and site settings."""
import re

from flask import Blueprint, abort, flash, g, redirect, render_template, request, url_for

from .admin import _get_or_404, _int, _pounds_to_pence
from .blog import _notify_comment
from .db import execute, query, sql_int
from .gamification import award_badges
from .notifications import audience_user_ids, notify
from .security import admin_required
from .settings import DEFAULTS, LABELS, get_setting, set_setting
from .timeutil import local_input_to_utc_iso, utc_iso_to_local_input, utcnow_iso

bp = Blueprint("admin_community", __name__, url_prefix="/admin")


# --- Blog moderation -------------------------------------------------------------------

@bp.post("/blog/<int:post_id>/review")
@admin_required
def blog_review(post_id):
    post = _get_or_404("SELECT * FROM blog_posts WHERE id = ?", (post_id,))
    decision = request.form.get("decision")
    feedback = request.form.get("feedback", "").strip()[:2000]
    link = url_for("myblog.index")
    now = utcnow_iso()
    if decision == "approve":
        execute("UPDATE blog_posts SET status = 'published', published_at = COALESCE(published_at, ?), "
                "review_feedback = ?, updated_at = ? WHERE id = ?", (now, feedback, now, post_id))
        notify(post["author_id"], "blog_review", f"Your post is live: {post['title']}",
               "Your blog post was approved and published." + (f"\n\nNote from Suman: {feedback}" if feedback else ""),
               url_for("blog.post", slug=post["slug"]), email=True)
        award_badges(post["author_id"])
        flash("Post approved and published.", "success")
    elif decision == "reject":
        if not feedback:
            flash("Add a short note so the student knows what to change.", "error")
            return redirect(url_for("admin_lms.blog_form", post_id=post_id))
        execute("UPDATE blog_posts SET status = 'rejected', review_feedback = ?, updated_at = ? WHERE id = ?",
                (feedback, now, post_id))
        notify(post["author_id"], "blog_review", f"Changes requested: {post['title']}",
               f"Suman reviewed your post and asked for changes:\n\n{feedback}", link, email=True)
        flash("Feedback sent to the student.", "info")
    elif decision == "unpublish":
        execute("UPDATE blog_posts SET status = 'draft', is_featured = 0, updated_at = ? WHERE id = ?", (now, post_id))
        flash("Post unpublished.", "info")
    else:
        abort(400)
    return redirect(url_for("admin_lms.blog_list", status="pending" if decision != "unpublish" else ""))


@bp.post("/blog/<int:post_id>/feature")
@admin_required
def blog_feature(post_id):
    post = _get_or_404("SELECT * FROM blog_posts WHERE id = ?", (post_id,))
    if post["status"] != "published":
        flash("Only published posts can be featured.", "warning")
    else:
        execute("UPDATE blog_posts SET is_featured = 1 - is_featured WHERE id = ?", (post_id,))
    return redirect(request.referrer if request.referrer and request.referrer.startswith(request.host_url)
                    else url_for("admin_lms.blog_list"))


# --- Comment moderation ------------------------------------------------------------------

@bp.get("/comments")
@admin_required
def comments():
    status = request.args.get("status", "pending")
    if status not in {"pending", "approved", "spam"}:
        status = "pending"
    rows = query("SELECT c.*, u.first_name, u.last_name, u.email, b.title AS post_title, b.slug FROM blog_comments c "
                 "JOIN users u ON u.id = c.user_id JOIN blog_posts b ON b.id = c.post_id WHERE c.status = ? "
                 "ORDER BY c.id DESC LIMIT 300", (status,))
    counts = {r["status"]: r["n"] for r in query("SELECT status, COUNT(*) n FROM blog_comments GROUP BY status")}
    return render_template("admin/comments.html", rows=rows, status=status, counts=counts)


@bp.post("/comments/<int:comment_id>/<any(approve, spam, delete):action>")
@admin_required
def comment_action(comment_id, action):
    c = _get_or_404("SELECT * FROM blog_comments WHERE id = ?", (comment_id,))
    if action == "delete":
        execute("DELETE FROM blog_comments WHERE id = ?", (comment_id,))
    else:
        execute("UPDATE blog_comments SET status = ? WHERE id = ?", ("approved" if action == "approve" else "spam", comment_id))
        if action == "approve" and c["status"] == "pending":
            post = query("SELECT * FROM blog_posts WHERE id = ?", (c["post_id"],), one=True)
            parent = query("SELECT * FROM blog_comments WHERE id = ?", (c["parent_id"],), one=True) if c["parent_id"] else None
            _notify_comment(post, parent, comment_id)
    flash({"delete": "Comment deleted.", "approve": "Comment approved.", "spam": "Comment marked as spam."}[action], "info")
    return redirect(url_for("admin_community.comments", status=request.form.get("back", c["status"])))


# --- Site-wide notices -------------------------------------------------------------------

def _valid_link(url: str) -> bool:
    return url == "" or url.startswith(("https://", "http://", "/")) and not url.startswith("//")


@bp.route("/notices", methods=["GET", "POST"])
@bp.route("/notices/<int:notice_id>/edit", methods=["GET", "POST"])
@admin_required
def notices(notice_id=None):
    notice = _get_or_404("SELECT * FROM site_notices WHERE id = ?", (notice_id,)) if notice_id else None
    errors = {}
    if request.method == "POST":
        f = request.form
        message, link_url = f.get("message", "").strip(), f.get("link_url", "").strip()
        style = f.get("style", "info")
        try:
            starts = local_input_to_utc_iso(f["starts_at"]) if f.get("starts_at") else None
            ends = local_input_to_utc_iso(f["ends_at"]) if f.get("ends_at") else None
        except ValueError:
            starts = ends = None
            errors["starts_at"] = "Enter valid dates."
        if not message or len(message) > 300:
            errors["message"] = "Write a message (up to 300 characters)."
        if not _valid_link(link_url):
            errors["link_url"] = "Links must start with https:// or /"
        if style not in {"info", "success", "warning"}:
            errors["style"] = "Choose a style."
        if starts and ends and ends <= starts:
            errors["ends_at"] = "The end must be after the start."
        if not errors:
            display = "modal" if f.get("display") == "modal" else "banner"
            values = (message, link_url, f.get("link_text", "").strip()[:40], style, starts, ends, 1 if f.get("is_active") else 0,
                      display)
            if notice:
                execute("UPDATE site_notices SET message=?, link_url=?, link_text=?, style=?, starts_at=?, ends_at=?, is_active=?, "
                        "display=? WHERE id = ?", (*values, notice_id))
            else:
                execute("INSERT INTO site_notices (message, link_url, link_text, style, starts_at, ends_at, is_active, display, "
                        "created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)", (*values, utcnow_iso()))
            flash("Notice saved.", "success")
            return redirect(url_for("admin_community.notices"))
        form = f
    elif notice:
        form = dict(notice)
        form["starts_at"] = utc_iso_to_local_input(notice["starts_at"]) if notice["starts_at"] else ""
        form["ends_at"] = utc_iso_to_local_input(notice["ends_at"]) if notice["ends_at"] else ""
    else:
        form = {"style": "info", "is_active": 1}
    rows = query("SELECT * FROM site_notices ORDER BY id DESC")
    now = utcnow_iso()
    return render_template("admin/notices.html", rows=rows, form=form, errors=errors, notice=notice, now=now)


@bp.post("/notices/<int:notice_id>/delete")
@admin_required
def notice_delete(notice_id):
    execute("DELETE FROM site_notices WHERE id = ?", (notice_id,))
    flash("Notice deleted.", "info")
    return redirect(url_for("admin_community.notices"))


# --- Targeted announcements --------------------------------------------------------------

@bp.route("/announcements", methods=["GET", "POST"])
@admin_required
def announcements():
    courses = query("SELECT id, title FROM courses ORDER BY title")
    cohorts = query("SELECT ch.id, ch.name, c.title AS course_title FROM cohorts ch JOIN courses c ON c.id = ch.course_id "
                    "ORDER BY ch.start_date DESC")
    errors = {}
    form = request.form
    if request.method == "POST":
        title, body = form.get("title", "").strip(), form.get("body", "").strip()
        audience = form.get("audience", "all")
        target = {"course": form.get("course_id", type=sql_int), "cohort": form.get("cohort_id", type=sql_int),
                  "user": form.get("email", "").strip().lower(), "all": None}.get(audience)
        link = form.get("link", "").strip()
        if not title or len(title) > 200:
            errors["title"] = "Add a title (up to 200 characters)."
        if not body:
            errors["body"] = "Write the message."
        if audience not in {"all", "course", "cohort", "user"}:
            errors["audience"] = "Choose who should receive it."
        if link and not (link.startswith("/") and not link.startswith("//")):
            errors["link"] = "Use a site link starting with / (e.g. /courses)."
        recipients = [] if errors else audience_user_ids(audience, target)
        if not errors and not recipients:
            errors["audience"] = "Nobody matches that audience yet."
        if not errors:
            label = {"all": "All students",
                     "course": next((c["title"] for c in courses if c["id"] == target), ""),
                     "cohort": next((c["name"] for c in cohorts if c["id"] == target), ""),
                     "user": target}[audience]
            send_email = bool(form.get("send_email"))
            n = notify(recipients, "announcement", title, body, link, email=send_email)
            execute("INSERT INTO announcements (title, body, audience, audience_label, send_email, recipients, created_by, created_at) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?)", (title, body, audience, label, int(send_email), n, g.user["id"], utcnow_iso()))
            flash(f"Announcement sent to {n} student(s){' by notification and email' if send_email else ''}.", "success")
            return redirect(url_for("admin_community.announcements"))
    history = query("SELECT * FROM announcements ORDER BY id DESC LIMIT 100")
    return render_template("admin/announcements.html", courses=courses, cohorts=cohorts, history=history,
                           form=form if request.method == "POST" else {"audience": "all"}, errors=errors)


# --- Coupons ------------------------------------------------------------------------------

CODE_RE = re.compile(r"^[A-Z0-9_-]{3,32}$")


@bp.get("/coupons")
@admin_required
def coupons():
    rows = query("SELECT cp.*, c.title AS course_title, "
                 "(SELECT COUNT(*) FROM orders o WHERE o.coupon_id = cp.id AND o.status IN ('paid', 'refund_required')) AS used, "
                 "(SELECT COALESCE(SUM(o.discount_pence), 0) FROM orders o WHERE o.coupon_id = cp.id AND o.status = 'paid') AS discounted "
                 "FROM coupons cp LEFT JOIN courses c ON c.id = cp.course_id ORDER BY cp.is_active DESC, cp.id DESC")
    return render_template("admin/coupons.html", rows=rows, now=utcnow_iso())


@bp.route("/coupons/new", methods=["GET", "POST"])
@bp.route("/coupons/<int:coupon_id>/edit", methods=["GET", "POST"])
@admin_required
def coupon_form(coupon_id=None):
    coupon = _get_or_404("SELECT * FROM coupons WHERE id = ?", (coupon_id,)) if coupon_id else None
    courses = query("SELECT id, title FROM courses ORDER BY title")
    errors = {}
    if request.method == "POST":
        f = request.form
        code = f.get("code", "").strip().upper()
        dtype = f.get("discount_type")
        if dtype == "percent":
            value = _int(f.get("discount_value"), 0)
            if not 1 <= value <= 100:
                errors["discount_value"] = "Percent off must be 1–100."
        else:
            value = _pounds_to_pence(f.get("discount_value") or "")
            if not value:
                errors["discount_value"] = "Enter an amount like 20 or 19.99."
        if dtype not in {"percent", "fixed"}:
            errors["discount_type"] = "Choose a discount type."
        if not CODE_RE.match(code):
            errors["code"] = "3–32 letters, numbers, - or _."
        elif query("SELECT 1 FROM coupons WHERE code = ? AND id != ?", (code, coupon_id or 0), one=True):
            errors["code"] = "That code already exists."
        course_id = f.get("course_id", type=sql_int) or None
        if course_id and not any(c["id"] == course_id for c in courses):
            # Never fall back to "all courses": that would silently widen the discount.
            errors["course_id"] = "That course no longer exists. Choose one from the list."
        min_amount = _pounds_to_pence(f.get("min_amount") or "0")
        if min_amount is None:
            errors["min_amount"] = "Enter an amount like 50."
        max_uses = _int(f.get("max_uses")) if f.get("max_uses") else None
        per_user = _int(f.get("per_user_limit")) if f.get("per_user_limit") else None
        if (max_uses is not None and max_uses < 1) or (f.get("max_uses") and max_uses is None):
            errors["max_uses"] = "A whole number of 1 or more, or blank for unlimited."
        if (per_user is not None and per_user < 1) or (f.get("per_user_limit") and per_user is None):
            errors["per_user_limit"] = "A whole number of 1 or more, or blank for unlimited."
        try:
            starts = local_input_to_utc_iso(f["starts_at"]) if f.get("starts_at") else None
            expires = local_input_to_utc_iso(f["expires_at"]) if f.get("expires_at") else None
        except ValueError:
            starts = expires = None
            errors["expires_at"] = "Enter valid dates."
        if starts and expires and expires <= starts:
            errors["expires_at"] = "Expiry must be after the start."
        if not errors:
            values = (code, f.get("description", "").strip()[:200], dtype, value, course_id, min_amount, max_uses, per_user,
                      starts, expires, 1 if f.get("is_active") else 0)
            if coupon:
                execute("UPDATE coupons SET code=?, description=?, discount_type=?, discount_value=?, course_id=?, "
                        "min_amount_pence=?, max_uses=?, per_user_limit=?, starts_at=?, expires_at=?, is_active=? WHERE id = ?",
                        (*values, coupon_id))
            else:
                execute("INSERT INTO coupons (code, description, discount_type, discount_value, course_id, min_amount_pence, "
                        "max_uses, per_user_limit, starts_at, expires_at, is_active, created_at) "
                        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)", (*values, utcnow_iso()))
            flash(f"Coupon {code} saved.", "success")
            return redirect(url_for("admin_community.coupons"))
        form = f.to_dict()
    elif coupon:
        form = dict(coupon)
        form["discount_value"] = (coupon["discount_value"] if coupon["discount_type"] == "percent"
                                  else f"{coupon['discount_value'] / 100:.2f}")
        form["min_amount"] = f"{coupon['min_amount_pence'] / 100:.2f}" if coupon["min_amount_pence"] else ""
        form["starts_at"] = utc_iso_to_local_input(coupon["starts_at"]) if coupon["starts_at"] else ""
        form["expires_at"] = utc_iso_to_local_input(coupon["expires_at"]) if coupon["expires_at"] else ""
        for k in ("max_uses", "per_user_limit"):
            form[k] = "" if coupon[k] is None else coupon[k]
    else:
        form = {"discount_type": "percent", "per_user_limit": 1, "is_active": 1}
    return render_template("admin/coupon_form.html", coupon=coupon, form=form, errors=errors, courses=courses)


@bp.post("/coupons/<int:coupon_id>/toggle")
@admin_required
def coupon_toggle(coupon_id):
    _get_or_404("SELECT id FROM coupons WHERE id = ?", (coupon_id,))
    execute("UPDATE coupons SET is_active = 1 - is_active WHERE id = ?", (coupon_id,))
    return redirect(url_for("admin_community.coupons"))


@bp.post("/coupons/<int:coupon_id>/delete")
@admin_required
def coupon_delete(coupon_id):
    _get_or_404("SELECT id FROM coupons WHERE id = ?", (coupon_id,))
    if query("SELECT 1 FROM orders WHERE coupon_id = ?", (coupon_id,), one=True):
        flash("This coupon has been used on orders, so it's kept for your records. Deactivate it instead.", "warning")
    else:
        execute("DELETE FROM coupons WHERE id = ?", (coupon_id,))
        flash("Coupon deleted.", "info")
    return redirect(url_for("admin_community.coupons"))


# --- Settings -----------------------------------------------------------------------------

@bp.route("/settings", methods=["GET", "POST"])
@admin_required
def settings():
    if request.method == "POST":
        for key in DEFAULTS:
            set_setting(key, "1" if request.form.get(key) else "0")
        flash("Settings saved.", "success")
        return redirect(url_for("admin_community.settings"))
    values = {k: get_setting(k) == "1" for k in DEFAULTS}
    return render_template("admin/settings.html", values=values, labels=LABELS)
