"""Checkout, payment gateways and refunds.

Gateways share one interface (start_checkout → redirect URL, refund):
  * TestGateway   - built-in sandbox page, no money moves. Default for development.
  * StripeGateway - Stripe Checkout (one-off payments and the All-Access subscription)
                    plus a signed webhook; refunds via the Refunds API.
  * PayPalGateway - PayPal Orders v2: approve on PayPal, capture on return; refunds via
                    the Captures API. One-off payments only.
All gateways are called over HTTPS with the standard library (no SDKs). Several can be
enabled at once (PAYMENT_GATEWAY=stripe,paypal) and the student picks at checkout.
"""
import base64
import hashlib
import hmac
import json
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone

from flask import Blueprint, abort, current_app, flash, g, redirect, render_template, request, url_for

from .affiliates import referrer_for
from .coupons import PENDING_HOLD, check_coupon
from .db import execute, get_db, is_enrolled, query, transaction
from .enrollment import apply_refund, cohort_availability, describe_order, find_enrollment, fulfil_order
from .permissions import is_learner
from .security import admin_required, learner_required, login_required
from .timeutil import utcnow, utcnow_iso
from .tracking import current_utm

bp = Blueprint("payments", __name__)

STRIPE_API = "https://api.stripe.com/v1"
PAYPAL_API = {"sandbox": "https://api-m.sandbox.paypal.com", "live": "https://api-m.paypal.com"}
WEBHOOK_TOLERANCE_SECONDS = 300
REFUND_CLAIM = "refunding:"              # orders.refund_ref while a refund call is in flight
REFUND_CLAIM_TTL = timedelta(minutes=10)
RECONCILE_AFTER = timedelta(minutes=10)  # give the return page and the webhook time first
RECONCILE_WINDOW = timedelta(days=2)
SETTLED = {"paid", "refund_required"}
GATEWAY_LABELS = {"test": "Test payment", "stripe": "Card (Stripe)", "paypal": "PayPal"}


class TestGateway:
    name = "test"

    def start_checkout(self, order, item_name, user) -> str:
        return url_for("payments.test_checkout", order_id=order["id"])

    def refund(self, order) -> str:
        return f"test_refund_{order['id']}"


class StripeGateway:
    name = "stripe"

    def _call(self, method: str, path: str, data: dict | None = None, idempotency_key: str | None = None) -> dict:
        key = current_app.config["STRIPE_SECRET_KEY"]
        if not key:
            raise RuntimeError("STRIPE_SECRET_KEY is not configured")
        body = urllib.parse.urlencode(data).encode() if data else None
        req = urllib.request.Request(f"{STRIPE_API}{path}", data=body, method=method)
        req.add_header("Authorization", f"Bearer {key}")
        if idempotency_key:  # a retried request (double click, timeout) is not applied twice by Stripe
            req.add_header("Idempotency-Key", idempotency_key)
        try:
            with urllib.request.urlopen(req, timeout=20) as resp:
                return json.load(resp)
        except urllib.error.HTTPError as exc:
            current_app.logger.error("Stripe error %s: %s", exc.code, exc.read()[:500])
            raise

    def start_checkout(self, order, item_name, user) -> str:
        data = {
            "customer_email": user["email"],
            "client_reference_id": str(order["id"]),
            "metadata[order_id]": str(order["id"]),
            "line_items[0][quantity]": "1",
            "line_items[0][price_data][currency]": order["currency"].lower(),
            "line_items[0][price_data][unit_amount]": str(order["amount_pence"]),
            "line_items[0][price_data][product_data][name]": item_name,
            "success_url": url_for("payments.checkout_success", order_id=order["id"], _external=True),
            "cancel_url": url_for("payments.checkout_cancelled", order_id=order["id"], _external=True),
            # Expire with the coupon hold, so an old tab can't redeem a code that was released meanwhile.
            "expires_at": str(int(time.time() + PENDING_HOLD.total_seconds())),
        }
        if order["kind"] == "subscription":
            data["mode"] = "subscription"
            data["line_items[0][price_data][recurring][interval]"] = "month" if order["plan"] == "monthly" else "year"
            data["subscription_data[metadata][order_id]"] = str(order["id"])
        else:
            data["mode"] = "payment"
        session = self._call("POST", "/checkout/sessions", data)
        execute("UPDATE orders SET gateway_ref = ? WHERE id = ?", (session["id"], order["id"]))
        return session["url"]

    def confirm(self, order):
        """(paid?, payment_intent, subscription id) for the order's Checkout Session."""
        if not order["gateway_ref"]:
            return False, None, None
        s = self._call("GET", f"/checkout/sessions/{urllib.parse.quote(order['gateway_ref'])}")
        paid = s.get("payment_status") == "paid" and stripe_session_matches(order, s)
        return paid, s.get("payment_intent"), s.get("subscription")

    def refund(self, order) -> str:
        intent = order["payment_ref"]
        if not intent and order["gateway_ref"]:
            s = self._call("GET", f"/checkout/sessions/{urllib.parse.quote(order['gateway_ref'])}")
            intent = s.get("payment_intent")
            if not intent and s.get("invoice"):  # subscription: refund the first invoice's payment
                intent = self._call("GET", f"/invoices/{urllib.parse.quote(s['invoice'])}").get("payment_intent")
            if order["kind"] == "subscription" and s.get("subscription"):
                self._call("DELETE", f"/subscriptions/{urllib.parse.quote(s['subscription'])}",
                           idempotency_key=f"cancel-order-{order['id']}")
        if not intent:
            raise RuntimeError("No Stripe payment found for this order")
        return self._call("POST", "/refunds", {"payment_intent": intent, "metadata[order_id]": str(order["id"])},
                          idempotency_key=f"refund-order-{order['id']}")["id"]


class PayPalGateway:
    name = "paypal"

    def _base(self) -> str:
        return PAYPAL_API["live" if current_app.config.get("PAYPAL_MODE") == "live" else "sandbox"]

    def _token(self) -> str:
        cfg = current_app.config
        if not (cfg.get("PAYPAL_CLIENT_ID") and cfg.get("PAYPAL_CLIENT_SECRET")):
            raise RuntimeError("PayPal is not configured")
        basic = base64.b64encode(f"{cfg['PAYPAL_CLIENT_ID']}:{cfg['PAYPAL_CLIENT_SECRET']}".encode()).decode()
        req = urllib.request.Request(f"{self._base()}/v1/oauth2/token", data=b"grant_type=client_credentials", method="POST",
                                     headers={"Authorization": f"Basic {basic}", "Content-Type": "application/x-www-form-urlencoded"})
        with urllib.request.urlopen(req, timeout=20) as resp:
            return json.load(resp)["access_token"]

    def _call(self, method: str, path: str, body: dict | None = None, request_id: str | None = None) -> dict:
        headers = {"Authorization": f"Bearer {self._token()}", "Content-Type": "application/json"}
        if request_id:  # PayPal replays the first result for a repeated request id instead of acting twice
            headers["PayPal-Request-Id"] = request_id
        req = urllib.request.Request(f"{self._base()}{path}", data=json.dumps(body or {}).encode() if body is not None else None,
                                     method=method, headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=20) as resp:
                raw = resp.read()
                return json.loads(raw) if raw else {}
        except urllib.error.HTTPError as exc:
            current_app.logger.error("PayPal error %s: %s", exc.code, exc.read()[:500])
            raise

    def start_checkout(self, order, item_name, user) -> str:
        if order["kind"] == "subscription":
            raise RuntimeError("Subscriptions are billed through Stripe")
        created = self._call("POST", "/v2/checkout/orders", {
            "intent": "CAPTURE",
            "purchase_units": [{"reference_id": str(order["id"]), "custom_id": str(order["id"]), "description": item_name[:127],
                                "amount": {"currency_code": order["currency"], "value": f"{order['amount_pence'] / 100:.2f}"}}],
            "payment_source": {"paypal": {"experience_context": {
                "brand_name": current_app.config["SITE_NAME"][:127], "user_action": "PAY_NOW", "shipping_preference": "NO_SHIPPING",
                "return_url": url_for("payments.paypal_return", order_id=order["id"], _external=True),
                "cancel_url": url_for("payments.checkout_cancelled", order_id=order["id"], _external=True)}}},
        })
        execute("UPDATE orders SET gateway_ref = ? WHERE id = ?", (created["id"], order["id"]))
        return next(link["href"] for link in created["links"] if link["rel"] in {"payer-action", "approve"})

    def capture(self, order):
        """Capture an approved PayPal order: (completed and for the right amount?, capture id)."""
        result = self._call("POST", f"/v2/checkout/orders/{urllib.parse.quote(order['gateway_ref'])}/capture", {},
                            request_id=f"capture-order-{order['id']}")
        return self._completed(order, result)

    def settle(self, order):
        """For reconciliation: look the order up and capture it if the buyer approved it but
        the return to our site never happened. (completed?, capture id)."""
        found = self._call("GET", f"/v2/checkout/orders/{urllib.parse.quote(order['gateway_ref'])}")
        if found.get("status") == "APPROVED":
            return self.capture(order)
        return self._completed(order, found)

    @staticmethod
    def _completed(order, result):
        captures = [c for pu in result.get("purchase_units", []) for c in pu.get("payments", {}).get("captures", [])]
        capture = captures[0] if captures else {}
        amount = capture.get("amount") or {}
        right_amount = (amount.get("currency_code") == order["currency"]
                        and amount.get("value") == f"{order['amount_pence'] / 100:.2f}")
        done = result.get("status") == "COMPLETED" and capture.get("status") == "COMPLETED"
        if done and not right_amount:
            current_app.logger.error("PayPal capture for order %s doesn't match its amount (%s)", order["id"], amount)
        return bool(done and right_amount), capture.get("id")

    def refund(self, order) -> str:
        if not order["payment_ref"]:
            raise RuntimeError("No PayPal capture recorded for this order")
        return self._call("POST", f"/v2/payments/captures/{urllib.parse.quote(order['payment_ref'])}/refund", {},
                          request_id=f"refund-order-{order['id']}")["id"]


GATEWAYS = {"test": TestGateway, "stripe": StripeGateway, "paypal": PayPalGateway}


def enabled_gateways() -> list[str]:
    names = [n.strip() for n in current_app.config["PAYMENT_GATEWAY"].split(",") if n.strip() in GATEWAYS]
    return names or ["test"]


def get_gateway(name: str | None = None):
    names = enabled_gateways()
    return GATEWAYS[name if name in names else names[0]]()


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


def stripe_session_matches(order, session: dict) -> bool:
    """Is this Checkout Session the payment for this order? Guards against a webhook for a
    session that merely carries the same order_id metadata (e.g. another shop on a shared
    Stripe account) and against amount or currency mismatches."""
    if order["gateway"] != "stripe":
        return False
    if order["gateway_ref"] and order["gateway_ref"] != session.get("id"):
        return False
    return (session.get("amount_total") == order["amount_pence"]
            and (session.get("currency") or "").lower() == order["currency"].lower())


def _own_order(order_id: int):
    order = query("SELECT * FROM orders WHERE id = ?", (order_id,), one=True)
    if order is None or order["user_id"] != g.user["id"]:
        abort(404)
    return order


def order_destination(order) -> str:
    return describe_order(order)[1] or url_for("student.dashboard")


# --- Generic checkout -----------------------------------------------------------------------------

def checkout(kind: str, price_pence: int, back_url: str, *, course=None, cohort=None, bundle=None, event=None,
             slot=None, booking_notes: str = "", plan: str = "", allow_coupon: bool = True):
    """Create an order for any product and send the student to pay (or fulfil it at once if free)."""
    if not is_learner(g.user):  # views refuse first; this keeps the rule if a new view forgets
        abort(403)
    gateway = get_gateway(request.form.get("gateway"))
    if kind == "subscription" and gateway.name == "paypal":
        gateway = get_gateway("stripe") if "stripe" in enabled_gateways() else get_gateway("test")
    code = request.form.get("coupon", "").strip() if allow_coupon else ""
    # Coupon check + order insert share one write transaction, so two checkouts can't
    # both take a coupon's last remaining use.
    with transaction():
        coupon, discount = None, 0
        if code:
            coupon, discount, error = check_coupon(code, g.user["id"], course["id"] if course else None, price_pence,
                                                   cohort_id=cohort["id"] if cohort else None)
            if error:
                flash(error, "error")
                return redirect(back_url)
        affiliate = referrer_for(g.user["id"])
        order_id = execute(
            "INSERT INTO orders (user_id, kind, course_id, cohort_id, bundle_id, event_id, slot_id, booking_notes, plan, "
            "amount_pence, currency, gateway, coupon_id, discount_pence, affiliate_id, utm_source, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (g.user["id"], kind, course["id"] if course else None, cohort["id"] if cohort else None,
             bundle["id"] if bundle else None, event["id"] if event else None, slot["id"] if slot else None,
             booking_notes[:1000], plan, price_pence - discount,
             current_app.config["CURRENCY"], gateway.name, coupon["id"] if coupon else None, discount,
             affiliate["id"] if affiliate else None, current_utm()[0] or g.user["utm_source"], utcnow_iso()))
    order = query("SELECT * FROM orders WHERE id = ?", (order_id,), one=True)
    if order["amount_pence"] == 0:  # free (or 100% off): no gateway round-trip
        status = fulfil_order(order_id)
        if status == "paid":
            flash("You're enrolled!" if kind in {"course", "bundle"} else "You're all set!", "success")
            return redirect(order_destination(order))
        flash("Sorry, the last place was just taken.", "warning")
        return redirect(back_url)
    try:
        return redirect(gateway.start_checkout(order, describe_order(order)[0], g.user), code=303)
    except Exception:
        current_app.logger.exception("Could not start checkout for order %s", order_id)
        execute("UPDATE orders SET status = 'failed' WHERE id = ?", (order_id,))
        flash("We couldn't reach the payment provider. Please try again in a moment.", "error")
        return redirect(back_url)


@bp.app_context_processor
def gateway_context():
    return {"payment_gateways": [(n, GATEWAY_LABELS[n]) for n in enabled_gateways()]}


# --- Course & cohort enrollment -----------------------------------------------------------------

@bp.post("/cohorts/<int:cohort_id>/enroll")
@learner_required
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
    return checkout("course", cohort["price_pence"], url_for("public.course_detail", slug=course["slug"]),
                    course=course, cohort=cohort)


@bp.post("/courses/<int:course_id>/enroll")
@learner_required
def enroll_self_paced(course_id):
    course = query("SELECT * FROM courses WHERE id = ?", (course_id,), one=True)
    if course is None or not course["is_published"] or course["course_type"] != "self_paced":
        abort(404)
    existing = find_enrollment(g.user["id"], course_id, None)
    if existing and existing["status"] == "active":
        flash("You're already enrolled in this course.", "info")
        return redirect(url_for("learn.overview", slug=course["slug"]))
    return checkout("course", course["price_pence"], url_for("public.course_detail", slug=course["slug"]), course=course)


# --- Gateway return pages & webhooks -----------------------------------------------------------

@bp.route("/checkout/test/<int:order_id>", methods=["GET", "POST"])
@login_required
def test_checkout(order_id):
    if "test" not in enabled_gateways():
        abort(404)
    order = _own_order(order_id)
    if order["gateway"] != "test":
        abort(404)
    if request.method == "POST":
        if request.form.get("action") == "pay" and order["status"] == "pending":
            fulfil_order(order_id, gateway_ref=f"test_{order_id}", payment_ref=f"test_pay_{order_id}")
            return redirect(url_for("payments.checkout_success", order_id=order_id))
        if order["status"] == "pending":
            execute("UPDATE orders SET status = 'failed' WHERE id = ?", (order_id,))
        return redirect(url_for("payments.checkout_cancelled", order_id=order_id))
    return render_template("payments/test_checkout.html", order=order, item_name=describe_order(order)[0])


@bp.get("/checkout/paypal/return/<int:order_id>")
@login_required
def paypal_return(order_id):
    order = _own_order(order_id)
    if order["gateway"] != "paypal":
        abort(404)
    if order["status"] in {"pending", "failed"}:
        try:
            done, capture_id = PayPalGateway().capture(order)
            if done:
                fulfil_order(order_id, payment_ref=capture_id)
        except Exception:
            current_app.logger.exception("PayPal capture failed for order %s", order_id)
    return redirect(url_for("payments.checkout_success", order_id=order_id))


@bp.get("/checkout/success/<int:order_id>")
@login_required
def checkout_success(order_id):
    order = _own_order(order_id)
    if order["status"] == "pending" and order["gateway"] == "stripe":
        # The webhook is the source of truth; this is a fast path so students don't
        # wait for it. fulfil_order is idempotent, so both may run.
        try:
            paid, intent, sub_id = StripeGateway().confirm(order)
            if paid:
                fulfil_order(order_id, payment_ref=intent, subscription_ref=sub_id)
        except Exception:
            current_app.logger.exception("Stripe confirm failed for order %s", order_id)
        order = _own_order(order_id)
    return render_template("payments/result.html", order=order, destination=order_destination(order),
                           item_name=describe_order(order)[0])


@bp.get("/checkout/cancelled/<int:order_id>")
@login_required
def checkout_cancelled(order_id):
    order = _own_order(order_id)
    return render_template("payments/result.html", order=order, cancelled=True, destination=None,
                           item_name=describe_order(order)[0])


def _epoch_iso(ts) -> str:
    return datetime.fromtimestamp(int(ts), tz=timezone.utc).isoformat(timespec="seconds")


@bp.post("/webhooks/stripe")
def stripe_webhook():
    secret = current_app.config["STRIPE_WEBHOOK_SECRET"]
    payload = request.get_data()
    if not secret or not verify_stripe_signature(payload, request.headers.get("Stripe-Signature", ""), secret):
        abort(400)
    event = json.loads(payload)
    obj = event.get("data", {}).get("object", {})
    kind = event.get("type")
    if kind in {"checkout.session.completed", "checkout.session.async_payment_succeeded"}:
        ref = str(obj.get("metadata", {}).get("order_id") or obj.get("client_reference_id") or "")
        order = query("SELECT * FROM orders WHERE id = ?", (int(ref),), one=True) if ref.isdigit() else None
        if order is None:
            current_app.logger.warning("Stripe webhook for unknown order %r (session %s)", ref, obj.get("id"))
        elif not stripe_session_matches(order, obj):
            current_app.logger.error("Stripe session %s doesn't match order %s (gateway, session or amount): ignored",
                                     obj.get("id"), order["id"])
        elif obj.get("payment_status") == "paid":
            fulfil_order(order["id"], gateway_ref=obj.get("id"), payment_ref=obj.get("payment_intent"),
                         subscription_ref=obj.get("subscription"))
    elif kind == "invoice.paid" and obj.get("subscription"):
        from .subscriptions import extend_by_ref
        lines = obj.get("lines", {}).get("data", [])
        if lines and lines[0].get("period", {}).get("end"):
            extend_by_ref(obj["subscription"], _epoch_iso(lines[0]["period"]["end"]))
    elif kind == "customer.subscription.deleted":
        from .subscriptions import end_by_ref
        end_by_ref(obj.get("id", ""))
    return {"received": True}


# --- Refunds (admin) ---------------------------------------------------------------------------

@bp.post("/admin/orders/<int:order_id>/refund")
@admin_required
def admin_refund(order_id):
    order = query("SELECT * FROM orders WHERE id = ?", (order_id,), one=True)
    if order is None:
        abort(404)
    if order["status"] not in {"paid", "refund_required"}:
        flash("Only paid orders can be refunded.", "warning")
        return redirect(url_for("admin.orders"))
    # Claim the order before calling the gateway, so a double click or a second admin
    # can't send a second refund. A claim left behind by a crashed request expires.
    stale = f"{REFUND_CLAIM}{(utcnow() - REFUND_CLAIM_TTL).isoformat(timespec='seconds')}"
    claimed = get_db().execute(
        "UPDATE orders SET refund_ref = ? WHERE id = ? AND status IN ('paid', 'refund_required') "
        "AND (refund_ref IS NULL OR refund_ref = '' OR (refund_ref LIKE ? AND refund_ref < ?))",
        (f"{REFUND_CLAIM}{utcnow_iso()}", order_id, f"{REFUND_CLAIM}%", stale)).rowcount
    if not claimed:
        flash("This order is already being refunded. Refresh in a moment.", "warning")
        return redirect(url_for("admin.orders"))
    try:
        refund_ref = GATEWAYS[order["gateway"]]().refund(order)
    except Exception as exc:
        current_app.logger.exception("Refund failed for order %s", order_id)
        execute("UPDATE orders SET refund_ref = NULL WHERE id = ? AND refund_ref LIKE ?", (order_id, f"{REFUND_CLAIM}%"))
        flash(f"The refund didn't go through: {exc}. Nothing was changed.", "error")
        return redirect(url_for("admin.orders"))
    note = apply_refund(order, refund_ref)
    flash(f"Refunded via {GATEWAY_LABELS.get(order['gateway'], order['gateway'])} and access removed." + note, "success")
    return redirect(url_for("admin.orders"))


# --- Reconciliation (run-jobs) ---------------------------------------------------------------

def reconcile_pending_orders(now=None) -> int:
    """Settle orders whose payment went through but whose confirmation never reached us
    (browser closed before the PayPal return, a capture that timed out, a missed webhook).
    Asks the gateway about recent unpaid Stripe and PayPal orders. Returns how many were settled."""
    now = now or utcnow()
    enabled = [n for n in enabled_gateways() if n in {"stripe", "paypal"}]
    if not enabled:
        return 0
    placeholders = ", ".join("?" * len(enabled))
    rows = query(f"SELECT * FROM orders WHERE status IN ('pending', 'failed') AND gateway IN ({placeholders}) "  # noqa: S608 (placeholders only)
                 "AND COALESCE(gateway_ref, '') != '' AND created_at BETWEEN ? AND ? ORDER BY id",
                 (*enabled, (now - RECONCILE_WINDOW).isoformat(timespec="seconds"),
                  (now - RECONCILE_AFTER).isoformat(timespec="seconds")))
    settled = 0
    for order in rows:
        try:
            if order["gateway"] == "stripe":
                paid, intent, sub_id = StripeGateway().confirm(order)
                if paid and fulfil_order(order["id"], payment_ref=intent, subscription_ref=sub_id) in SETTLED:
                    settled += 1
            else:
                done, capture_id = PayPalGateway().settle(order)
                if done and fulfil_order(order["id"], payment_ref=capture_id) in SETTLED:
                    settled += 1
        except Exception:
            current_app.logger.exception("Could not reconcile order %s", order["id"])
    return settled
