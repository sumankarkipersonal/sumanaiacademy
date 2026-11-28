"""Checkout flow and payment gateways.

Two gateways share one interface:
  * TestGateway   - built-in sandbox page, no money moves. Default for development.
  * StripeGateway - Stripe Checkout (hosted page, so card data never touches our
                    servers and PCI scope stays minimal) plus a signed webhook.
Stripe is called over its REST API with the standard library, so the MVP has no
SDK dependency.
"""
import hashlib
import hmac
import json
import time
import urllib.error
import urllib.parse
import urllib.request

from flask import Blueprint, abort, current_app, flash, g, redirect, render_template, request, url_for

from .affiliates import referrer_for
from .coupons import check_coupon
from .tracking import current_utm
from .db import execute, is_enrolled, query, transaction
from .enrollment import cohort_availability, find_enrollment, fulfil_order
from .security import login_required
from .timeutil import utcnow_iso

bp = Blueprint("payments", __name__)

STRIPE_API = "https://api.stripe.com/v1"
WEBHOOK_TOLERANCE_SECONDS = 300


class TestGateway:
    name = "test"

    def start_checkout(self, order, item_name, user) -> str:
        return url_for("payments.test_checkout", order_id=order["id"])


class StripeGateway:
    name = "stripe"

    def _call(self, method: str, path: str, data: dict | None = None) -> dict:
        key = current_app.config["STRIPE_SECRET_KEY"]
        if not key:
            raise RuntimeError("STRIPE_SECRET_KEY is not configured")
        body = urllib.parse.urlencode(data).encode() if data else None
        req = urllib.request.Request(f"{STRIPE_API}{path}", data=body, method=method)
        req.add_header("Authorization", f"Bearer {key}")
        try:
            with urllib.request.urlopen(req, timeout=20) as resp:
                return json.load(resp)
        except urllib.error.HTTPError as exc:
            current_app.logger.error("Stripe error %s: %s", exc.code, exc.read()[:500])
            raise

    def start_checkout(self, order, item_name, user) -> str:
        session = self._call("POST", "/checkout/sessions", {
            "mode": "payment",
            "customer_email": user["email"],
            "client_reference_id": str(order["id"]),
            "metadata[order_id]": str(order["id"]),
            "line_items[0][quantity]": "1",
            "line_items[0][price_data][currency]": order["currency"].lower(),
            "line_items[0][price_data][unit_amount]": str(order["amount_pence"]),
            "line_items[0][price_data][product_data][name]": item_name,
            "success_url": url_for("payments.checkout_success", order_id=order["id"], _external=True),
            "cancel_url": url_for("payments.checkout_cancelled", order_id=order["id"], _external=True),
        })
        execute("UPDATE orders SET gateway_ref = ? WHERE id = ?", (session["id"], order["id"]))
        return session["url"]

    def confirm(self, order) -> bool:
        if not order["gateway_ref"]:
            return False
        session = self._call("GET", f"/checkout/sessions/{urllib.parse.quote(order['gateway_ref'])}")
        return session.get("payment_status") == "paid"


def get_gateway():
    return StripeGateway() if current_app.config["PAYMENT_GATEWAY"] == "stripe" else TestGateway()


def verify_stripe_signature(payload: bytes, header: str, secret: str, now: float | None = None) -> bool:
    try:
        parts = dict(item.split("=", 1) for item in header.split(","))
        timestamp = int(parts["t"])
    except (ValueError, KeyError):
        return False
    if abs((now or time.time()) - timestamp) > WEBHOOK_TOLERANCE_SECONDS:
        return False
    signed = f"{timestamp}.".encode() + payload
    expected = hmac.new(secret.encode(), signed, hashlib.sha256).hexdigest()
    candidates = [v for k, v in (i.split("=", 1) for i in header.split(",")) if k == "v1"]
    return any(hmac.compare_digest(expected, c) for c in candidates)


def _own_order(order_id: int):
    order = query("SELECT * FROM orders WHERE id = ?", (order_id,), one=True)
    if order is None or order["user_id"] != g.user["id"]:
        abort(404)
    return order


# --- Routes -------------------------------------------------------------------

def _item_name(order) -> str:
    if order["cohort_id"]:
        return query("SELECT name FROM cohorts WHERE id = ?", (order["cohort_id"],), one=True)["name"]
    return query("SELECT title FROM courses WHERE id = ?", (order["course_id"],), one=True)["title"]


def order_destination(order) -> str:
    """Where a student should go after a successful purchase."""
    if order["cohort_id"]:
        return url_for("student.course", cohort_id=order["cohort_id"])
    slug = query("SELECT slug FROM courses WHERE id = ?", (order["course_id"],), one=True)["slug"]
    return url_for("learn.overview", slug=slug)


def _checkout(course, cohort, price_pence: int, back_url: str):
    gateway = get_gateway()
    code = request.form.get("coupon", "").strip()
    # The coupon check and the order insert share one write transaction, so two
    # checkouts can't both take a coupon's last remaining use.
    with transaction():
        coupon, discount = None, 0
        if code:
            coupon, discount, error = check_coupon(code, g.user["id"], course["id"], price_pence)
            if error:
                flash(error, "error")
                return redirect(back_url)
        affiliate = referrer_for(g.user["id"])
        utm_source = current_utm()[0] or g.user["utm_source"]
        order_id = execute(
            "INSERT INTO orders (user_id, course_id, cohort_id, amount_pence, currency, gateway, coupon_id, discount_pence, "
            "affiliate_id, utm_source, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (g.user["id"], course["id"], cohort["id"] if cohort else None, price_pence - discount,
             current_app.config["CURRENCY"], gateway.name, coupon["id"] if coupon else None, discount,
             affiliate["id"] if affiliate else None, utm_source, utcnow_iso()),
        )
    order = query("SELECT * FROM orders WHERE id = ?", (order_id,), one=True)
    if order["amount_pence"] == 0:  # free (or 100% off): no gateway round-trip
        fulfil_order(order_id)
        flash("You're enrolled!", "success")
        return redirect(order_destination(order))
    try:
        return redirect(gateway.start_checkout(order, _item_name(order), g.user), code=303)
    except Exception:
        current_app.logger.exception("Could not start checkout for order %s", order_id)
        execute("UPDATE orders SET status = 'failed' WHERE id = ?", (order_id,))
        flash("We couldn't reach the payment provider. Please try again in a moment.", "error")
        return redirect(back_url)


@bp.post("/cohorts/<int:cohort_id>/enroll")
@login_required
def enroll(cohort_id):
    cohort = query("SELECT * FROM cohorts WHERE id = ?", (cohort_id,), one=True)
    course = query("SELECT * FROM courses WHERE id = ?", (cohort["course_id"],), one=True) if cohort else None
    if cohort is None or not course["is_published"] or cohort["status"] == "draft":
        abort(404)
    if is_enrolled(g.user["id"], cohort_id):
        flash("You're already enrolled in this cohort.", "info")
        return redirect(url_for("student.course", cohort_id=cohort_id))
    availability = cohort_availability(cohort)
    if not availability.can_enroll:
        flash(f"Sorry, this cohort can't take new enrollments ({availability.cta_label}).", "warning")
        return redirect(url_for("public.course_detail", slug=course["slug"]))
    return _checkout(course, cohort, cohort["price_pence"], url_for("public.course_detail", slug=course["slug"]))


@bp.post("/courses/<int:course_id>/enroll")
@login_required
def enroll_self_paced(course_id):
    course = query("SELECT * FROM courses WHERE id = ?", (course_id,), one=True)
    if course is None or not course["is_published"] or course["course_type"] != "self_paced":
        abort(404)
    existing = find_enrollment(g.user["id"], course_id, None)
    if existing and existing["status"] == "active":
        flash("You're already enrolled in this course.", "info")
        return redirect(url_for("learn.overview", slug=course["slug"]))
    return _checkout(course, None, course["price_pence"], url_for("public.course_detail", slug=course["slug"]))


@bp.route("/checkout/test/<int:order_id>", methods=["GET", "POST"])
@login_required
def test_checkout(order_id):
    if current_app.config["PAYMENT_GATEWAY"] != "test":
        abort(404)
    order = _own_order(order_id)
    if request.method == "POST":
        if request.form.get("action") == "pay" and order["status"] == "pending":
            fulfil_order(order_id, gateway_ref=f"test_{order_id}")
            return redirect(url_for("payments.checkout_success", order_id=order_id))
        if order["status"] == "pending":
            execute("UPDATE orders SET status = 'failed' WHERE id = ?", (order_id,))
        return redirect(url_for("payments.checkout_cancelled", order_id=order_id))
    return render_template("payments/test_checkout.html", order=order, item_name=_item_name(order))


@bp.get("/checkout/success/<int:order_id>")
@login_required
def checkout_success(order_id):
    order = _own_order(order_id)
    if order["status"] == "pending" and order["gateway"] == "stripe":
        # The webhook is the source of truth; this is a fast path so students
        # don't wait for it. fulfil_order is idempotent, so both may run.
        try:
            if StripeGateway().confirm(order):
                fulfil_order(order_id)
        except Exception:
            current_app.logger.exception("Stripe confirm failed for order %s", order_id)
        order = _own_order(order_id)
    return render_template("payments/result.html", order=order, destination=order_destination(order))


@bp.get("/checkout/cancelled/<int:order_id>")
@login_required
def checkout_cancelled(order_id):
    order = _own_order(order_id)
    return render_template("payments/result.html", order=order, cancelled=True, destination=None)


@bp.post("/webhooks/stripe")
def stripe_webhook():
    secret = current_app.config["STRIPE_WEBHOOK_SECRET"]
    payload = request.get_data()
    if not secret or not verify_stripe_signature(payload, request.headers.get("Stripe-Signature", ""), secret):
        abort(400)
    event = json.loads(payload)
    if event.get("type") == "checkout.session.completed":
        obj = event["data"]["object"]
        order_id = int(obj.get("metadata", {}).get("order_id") or obj.get("client_reference_id") or 0)
        if order_id and obj.get("payment_status") == "paid":
            try:
                fulfil_order(order_id, gateway_ref=obj.get("id"))
            except LookupError:
                current_app.logger.warning("Webhook for unknown order %s", order_id)
    return {"received": True}
