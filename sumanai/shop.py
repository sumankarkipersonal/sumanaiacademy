"""Shop: course bundles (several courses for one price), the All-Access subscription
sign-up, and paid certificates. All of them go through the shared checkout in payments."""
from flask import Blueprint, abort, flash, g, redirect, render_template, request, url_for

from .admin import _pounds_to_pence, slugify
from .db import execute, query, sql_int
from .enrollment import cohort_availability, find_enrollment
from .security import admin_required, learner_required
from .subscriptions import active_subscription, plans
from .timeutil import utcnow_iso

bp = Blueprint("shop", __name__)


def bundle_items(bundle_id: int):
    return query("SELECT bi.*, c.title, c.slug, c.course_type, c.price_pence AS course_price, ch.name AS cohort_name, "
                 "ch.price_pence AS cohort_price, ch.start_date FROM bundle_items bi JOIN courses c ON c.id = bi.course_id "
                 "LEFT JOIN cohorts ch ON ch.id = bi.cohort_id WHERE bi.bundle_id = ? ORDER BY c.title", (bundle_id,))


def bundle_value(items) -> int:
    """What the items would cost bought one by one (to show the saving)."""
    return sum((it["cohort_price"] if it["cohort_id"] else it["course_price"]) or 0 for it in items)


def bundle_problem(items) -> str | None:
    """Why a bundle can't be bought right now, or None."""
    for it in items:
        if it["cohort_id"]:
            cohort = query("SELECT * FROM cohorts WHERE id = ?", (it["cohort_id"],), one=True)
            if not cohort_availability(cohort).can_enroll:
                return f"{it['cohort_name']} isn't open for enrollment right now."
    return None


def owned_items(items, user_id: int) -> set[int]:
    """Course ids in the bundle the student already has an active place in."""
    return {it["course_id"] for it in items
            if (e := find_enrollment(user_id, it["course_id"], it["cohort_id"])) and e["status"] == "active"}


def bundles_for_course(course_id: int):
    return query("SELECT b.* FROM bundles b JOIN bundle_items bi ON bi.bundle_id = b.id WHERE bi.course_id = ? "
                 "AND b.is_published = 1 ORDER BY b.price_pence", (course_id,))


# --- Public ---------------------------------------------------------------------------------------

@bp.get("/bundles")
def bundles():
    rows = []
    for b in query("SELECT * FROM bundles WHERE is_published = 1 ORDER BY created_at DESC"):
        items = bundle_items(b["id"])
        rows.append({"bundle": b, "items": items, "value": bundle_value(items)})
    return render_template("shop/bundles.html", rows=rows)


@bp.get("/bundles/<slug>")
def bundle(slug):
    b = query("SELECT * FROM bundles WHERE slug = ?", (slug,), one=True)
    if b is None or (not b["is_published"] and not (g.user and g.user["role"] == "admin")):
        abort(404)
    items = bundle_items(b["id"])
    owned = owned_items(items, g.user["id"]) if g.user else set()
    return render_template("shop/bundle.html", bundle=b, items=items, value=bundle_value(items), problem=bundle_problem(items),
                           owned=owned)


@bp.post("/bundles/<slug>/buy")
@learner_required
def buy_bundle(slug):
    b = query("SELECT * FROM bundles WHERE slug = ? AND is_published = 1", (slug,), one=True)
    if b is None:
        abort(404)
    back = url_for("shop.bundle", slug=slug)
    items = bundle_items(b["id"])
    if not items:
        abort(404)
    if problem := bundle_problem(items):
        flash(problem, "warning")
        return redirect(back)
    if len(owned_items(items, g.user["id"])) == len(items):
        flash("You already have everything in this bundle.", "info")
        return redirect(url_for("student.dashboard"))
    from .payments import checkout
    return checkout("bundle", b["price_pence"], back, bundle=b, allow_coupon=False)


@bp.post("/all-access/subscribe")
@learner_required
def subscribe():
    plan = request.form.get("plan", "")
    available = plans()
    if plan not in available:
        abort(404)
    if active_subscription(g.user["id"]):
        flash("You already have All-Access.", "info")
        return redirect(url_for("subscriptions.pricing"))
    from .payments import checkout
    return checkout("subscription", available[plan], url_for("subscriptions.pricing"), plan=plan,
                    allow_coupon=False)


def buy_certificate(course):
    """Called from certificates.claim when the course charges for its certificate."""
    from .payments import checkout
    return checkout("certificate", course["certificate_price_pence"], url_for("learn.overview", slug=course["slug"]),
                    course=course, allow_coupon=False)


# --- Admin ----------------------------------------------------------------------------------------

@bp.get("/admin/bundles")
@admin_required
def admin_bundles():
    rows = query("SELECT b.*, (SELECT COUNT(*) FROM bundle_items bi WHERE bi.bundle_id = b.id) AS n_items, "
                 "(SELECT COUNT(*) FROM orders o WHERE o.bundle_id = b.id AND o.status = 'paid') AS sold FROM bundles b "
                 "ORDER BY b.created_at DESC")
    return render_template("admin/bundles.html", rows=rows)


@bp.route("/admin/bundles/new", methods=["GET", "POST"])
@bp.route("/admin/bundles/<int:bundle_id>/edit", methods=["GET", "POST"])
@admin_required
def admin_bundle_form(bundle_id=None):
    b = query("SELECT * FROM bundles WHERE id = ?", (bundle_id,), one=True) if bundle_id else None
    if bundle_id and b is None:
        abort(404)
    courses = query("SELECT * FROM courses ORDER BY title")
    cohorts = query("SELECT ch.*, c.title AS course_title FROM cohorts ch JOIN courses c ON c.id = ch.course_id "
                    "WHERE ch.status != 'draft' ORDER BY ch.start_date DESC")
    errors = {}
    if request.method == "POST":
        f = request.form
        title = f.get("title", "").strip()
        price = _pounds_to_pence(f.get("price", ""))
        picked = []
        for c in courses:
            if not f.get(f"course_{c['id']}"):
                continue
            cohort_id = f.get(f"cohort_{c['id']}", type=sql_int) if c["course_type"] == "cohort" else None
            if c["course_type"] == "cohort" and not any(ch["id"] == cohort_id and ch["course_id"] == c["id"] for ch in cohorts):
                errors["items"] = f"Pick which cohort of {c['title']} the bundle includes."
            picked.append((c["id"], cohort_id))
        if not title:
            errors["title"] = "Give the bundle a name."
        if price is None:
            errors["price"] = "Enter a price, e.g. 199."
        if len(picked) < 2:
            errors.setdefault("items", "A bundle needs at least two courses.")
        slug = slugify(f.get("slug") or title)
        if not errors and query("SELECT 1 FROM bundles WHERE slug = ? AND id != ?", (slug, bundle_id or 0), one=True):
            errors["slug"] = "Another bundle already uses this web address."
        if not errors:
            vals = (slug, title[:200], f.get("summary", "").strip()[:300], f.get("description", "").strip(), price,
                    1 if f.get("is_published") else 0)
            if b:
                execute("UPDATE bundles SET slug=?, title=?, summary=?, description=?, price_pence=?, is_published=? WHERE id = ?",
                        (*vals, bundle_id))
                execute("DELETE FROM bundle_items WHERE bundle_id = ?", (bundle_id,))
            else:
                bundle_id = execute("INSERT INTO bundles (slug, title, summary, description, price_pence, is_published, created_at) "
                                    "VALUES (?, ?, ?, ?, ?, ?, ?)", (*vals, utcnow_iso()))
            for course_id, cohort_id in picked:
                execute("INSERT INTO bundle_items (bundle_id, course_id, cohort_id) VALUES (?, ?, ?)", (bundle_id, course_id, cohort_id))
            flash("Bundle saved.", "success")
            return redirect(url_for("shop.admin_bundles"))
        form, chosen = f, {cid: coh for cid, coh in picked}
    elif b:
        form = dict(b)
        form["price"] = f"{b['price_pence'] / 100:g}"
        chosen = {it["course_id"]: it["cohort_id"] for it in query("SELECT * FROM bundle_items WHERE bundle_id = ?", (bundle_id,))}
    else:
        form, chosen = {}, {}
    return render_template("admin/bundle_form.html", bundle=b, form=form, errors=errors, courses=courses, cohorts=cohorts,
                           chosen=chosen)


@bp.post("/admin/bundles/<int:bundle_id>/delete")
@admin_required
def admin_bundle_delete(bundle_id):
    # Any order keeps the bundle: orders are financial records, and a pending or failed checkout
    # can still be paid (fulfil_order honours confirmed payments for them).
    if query("SELECT 1 FROM orders WHERE bundle_id = ?", (bundle_id,), one=True):
        execute("UPDATE bundles SET is_published = 0 WHERE id = ?", (bundle_id,))
        flash("This bundle has orders, so it was unpublished instead of deleted.", "info")
    else:
        execute("DELETE FROM bundles WHERE id = ?", (bundle_id,))
        flash("Bundle deleted.", "info")
    return redirect(url_for("shop.admin_bundles"))
