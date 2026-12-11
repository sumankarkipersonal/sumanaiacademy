"""All-Access subscription: monthly or annual access to every self-paced course in the plan.

Billing: Stripe Checkout in subscription mode (renewals arrive via the `invoice.paid`
webhook and cancellations via `customer.subscription.deleted`), or the test gateway,
which grants one paid period at a time. Students can cancel any time; access runs to
the end of the period they've paid for.
"""
from datetime import timedelta

from flask import Blueprint, abort, current_app, flash, g, redirect, render_template, url_for

from .db import execute, query
from .notifications import path_for
from .security import admin_required, login_required
from .settings import get_setting
from .timeutil import parse_utc, utcnow, utcnow_iso

bp = Blueprint("subscriptions", __name__)
PERIOD = {"monthly": timedelta(days=31), "annual": timedelta(days=366)}


def plans() -> dict:
    """Prices come from Admin → Settings; a plan priced at 0 is switched off."""
    out = {}
    for plan in ("monthly", "annual"):
        try:
            price = int(get_setting(f"sub_price_{plan}") or 0)
        except ValueError:
            price = 0
        if price > 0:
            out[plan] = price
    return out


def active_subscription(user_id: int):
    return query("SELECT * FROM subscriptions WHERE user_id = ? AND status IN ('active', 'cancelled') "
                 "AND current_period_end > ? ORDER BY current_period_end DESC LIMIT 1",
                 (user_id, utcnow_iso()), one=True)


def subscription_covers(user_id: int, course_id: int) -> bool:
    course = query("SELECT course_type, in_subscription FROM courses WHERE id = ?", (course_id,), one=True)
    if course is None or course["course_type"] != "self_paced" or not course["in_subscription"]:
        return False
    return active_subscription(user_id) is not None


def grant_period(user_id: int, plan: str, gateway: str, gateway_ref: str | None = None, period_end: str | None = None) -> None:
    """Start a subscription or extend the current one by one paid period."""
    current = query("SELECT * FROM subscriptions WHERE user_id = ? AND status IN ('active', 'cancelled') "
                    "ORDER BY id DESC LIMIT 1", (user_id,), one=True)
    if period_end is None:
        base = max(utcnow(), parse_utc(current["current_period_end"])) if current else utcnow()
        period_end = (base + PERIOD[plan]).isoformat(timespec="seconds")
    if current and (gateway_ref is None or current["gateway_ref"] == gateway_ref or current["gateway"] == "test"):
        execute("UPDATE subscriptions SET status = 'active', plan = ?, current_period_end = ?, cancel_at_period_end = 0, "
                "cancelled_at = NULL, gateway_ref = COALESCE(?, gateway_ref) WHERE id = ?",
                (plan, period_end, gateway_ref, current["id"]))
    else:
        execute("INSERT INTO subscriptions (user_id, plan, gateway, gateway_ref, current_period_end, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?)", (user_id, plan, gateway, gateway_ref, period_end, utcnow_iso()))


def extend_by_ref(gateway_ref: str, period_end: str) -> bool:
    """Stripe invoice.paid → move the period end forward."""
    sub = query("SELECT * FROM subscriptions WHERE gateway_ref = ?", (gateway_ref,), one=True)
    if sub is None:
        return False
    execute("UPDATE subscriptions SET current_period_end = ?, status = CASE WHEN cancel_at_period_end THEN status "
            "ELSE 'active' END WHERE id = ?", (period_end, sub["id"]))
    return True


def end_by_ref(gateway_ref: str) -> None:
    """Stripe customer.subscription.deleted → access ends now."""
    execute("UPDATE subscriptions SET status = 'expired', current_period_end = ? WHERE gateway_ref = ?",
            (utcnow_iso(), gateway_ref))


def expire_lapsed() -> int:
    """run-jobs: mark subscriptions whose paid period has ended."""
    rows = query("SELECT id FROM subscriptions WHERE status IN ('active', 'cancelled') AND current_period_end <= ?", (utcnow_iso(),))
    for r in rows:
        execute("UPDATE subscriptions SET status = 'expired' WHERE id = ?", (r["id"],))
    return len(rows)


# --- Pages -------------------------------------------------------------------------------------

@bp.get("/all-access")
def pricing():
    courses = query("SELECT * FROM courses WHERE is_published = 1 AND course_type = 'self_paced' AND in_subscription = 1 "
                    "ORDER BY title")
    sub = active_subscription(g.user["id"]) if g.user else None
    return render_template("subscriptions/pricing.html", plans=plans(), courses=courses, sub=sub)


@bp.post("/all-access/cancel")
@login_required
def cancel():
    sub = active_subscription(g.user["id"])
    if sub is None or sub["status"] != "active":
        abort(404)
    if sub["gateway"] == "stripe" and sub["gateway_ref"]:
        from .payments import StripeGateway
        try:
            StripeGateway()._call("POST", f"/subscriptions/{sub['gateway_ref']}", {"cancel_at_period_end": "true"})
        except Exception:
            current_app.logger.exception("Stripe cancel failed for subscription %s", sub["id"])
            flash("We couldn't reach the payment provider. Please try again shortly.", "error")
            return redirect(url_for("subscriptions.pricing"))
    execute("UPDATE subscriptions SET status = 'cancelled', cancel_at_period_end = 1, cancelled_at = ? WHERE id = ?",
            (utcnow_iso(), sub["id"]))
    flash("Your All-Access plan is cancelled. You keep access until the end of the period you've paid for.", "info")
    return redirect(url_for("subscriptions.pricing"))


@bp.get("/admin/subscriptions")
@admin_required
def admin_list():
    rows = query("SELECT s.*, u.first_name, u.last_name, u.email FROM subscriptions s JOIN users u ON u.id = s.user_id "
                 "ORDER BY s.status = 'active' DESC, s.current_period_end DESC LIMIT 500")
    counts = {r["status"]: r["n"] for r in query(
        "SELECT status, COUNT(*) n FROM subscriptions WHERE current_period_end > ? OR status = 'expired' GROUP BY status",
        (utcnow_iso(),))}
    return render_template("admin/subscriptions.html", rows=rows, counts=counts, plans=plans(), now=utcnow_iso())


def describe_link() -> str:
    return path_for("subscriptions.pricing")
