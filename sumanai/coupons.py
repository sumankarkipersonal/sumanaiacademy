"""Discount codes: validation and discount calculation used at checkout.

Usage limits count paid orders plus orders still pending payment from the last
PENDING_HOLD (so a code with one use left can't be started by two people at once,
while an abandoned checkout releases it again).
"""
from datetime import timedelta

from .db import query
from .timeutil import utcnow

PENDING_HOLD = timedelta(hours=2)


def discount_for(coupon, price_pence: int) -> int:
    if coupon["discount_type"] == "percent":
        return min(price_pence, round(price_pence * coupon["discount_value"] / 100))
    return min(price_pence, coupon["discount_value"])


def uses(coupon_id: int, user_id: int | None = None) -> int:
    since = (utcnow() - PENDING_HOLD).isoformat(timespec="seconds")
    sql = ("SELECT COUNT(*) n FROM orders WHERE coupon_id = ? AND (status IN ('paid', 'refund_required') "
           "OR (status = 'pending' AND created_at > ?))")
    params = [coupon_id, since]
    if user_id is not None:
        sql += " AND user_id = ?"
        params.append(user_id)
    return query(sql, params, one=True)["n"]


def check_coupon(code: str, user_id: int, course_id: int | None, price_pence: int, cohort_id: int | None = None):
    """Return (coupon, discount_pence, error). Call inside the checkout transaction.
    course_id is None for bundles and events: only site-wide codes apply to those."""
    code = (code or "").strip()
    coupon = query("SELECT * FROM coupons WHERE code = ?", (code,), one=True)
    now = utcnow().isoformat(timespec="seconds")
    if coupon is None or not coupon["is_active"]:
        return None, 0, "That coupon code isn't valid."
    if coupon["starts_at"] and coupon["starts_at"] > now:
        return None, 0, "That coupon isn't active yet."
    if coupon["expires_at"] and coupon["expires_at"] <= now:
        return None, 0, "That coupon has expired."
    if coupon["course_id"] and coupon["course_id"] != course_id:
        return None, 0, "That coupon doesn't apply to this course."
    if coupon["cohort_id"] and coupon["cohort_id"] != cohort_id:
        return None, 0, "That coupon is for a different cohort."
    if price_pence <= 0:
        return None, 0, "This course is already free."
    if price_pence < coupon["min_amount_pence"]:
        return None, 0, "Your order doesn't reach this coupon's minimum spend."
    if coupon["max_uses"] is not None and uses(coupon["id"]) >= coupon["max_uses"]:
        return None, 0, "That coupon has been fully redeemed."
    if coupon["per_user_limit"] is not None and uses(coupon["id"], user_id) >= coupon["per_user_limit"]:
        return None, 0, "You've already used this coupon."
    return coupon, discount_for(coupon, price_pence), None
