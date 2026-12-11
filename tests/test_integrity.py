"""Second-pass review: payment integrity, refund safety, reconciliation, Markdown URL
sanitising and drip-locked quizzes. Each test pins a concrete failure scenario."""
import hashlib
import hmac
import io
import json
import time
from datetime import timedelta

import pytest

from sumanai import create_app, db, payments
from sumanai.lms import render_markdown, safe_url
from sumanai.timeutil import utcnow

from .conftest import Client, make_user


def _q(app, sql, params=(), one=False):
    with app.app_context():
        return db.query(sql, params, one=one)


def _x(app, sql, params=()):
    with app.app_context():
        return db.execute(sql, params)


def _ago(**kw) -> str:
    return (utcnow() - timedelta(**kw)).isoformat(timespec="seconds")


def _self_paced(app):
    return _q(app, "SELECT * FROM courses WHERE course_type = 'self_paced' ORDER BY id", one=True)


def _order(app, uid, *, gateway="stripe", status="pending", ref="cs_1", amount=4900, created_at=None, payment_ref=None):
    course = _self_paced(app)
    return _x(app, "INSERT INTO orders (user_id, kind, course_id, amount_pence, currency, gateway, gateway_ref, payment_ref, "
                   "status, created_at) VALUES (?, 'course', ?, ?, 'GBP', ?, ?, ?, ?, ?)",
              (uid, course["id"], amount, gateway, ref, payment_ref, status, created_at or _ago(minutes=30)))


def _status(app, oid):
    return _q(app, "SELECT status FROM orders WHERE id = ?", (oid,), one=True)["status"]


def _enrolled(app, uid):
    return _q(app, "SELECT COUNT(*) n FROM enrollments WHERE user_id = ? AND status = 'active'", (uid,), one=True)["n"] > 0


def _jobs(app, fn, *args):
    with app.test_request_context(base_url="http://localhost"):
        return fn(*args)


@pytest.fixture
def live(app):
    app.config.update(PAYMENT_GATEWAY="stripe,paypal", STRIPE_SECRET_KEY="sk_test_x", STRIPE_WEBHOOK_SECRET="whsec_test",
                      PAYPAL_CLIENT_ID="id", PAYPAL_CLIENT_SECRET="secret")
    return app


# --- Production configuration -------------------------------------------------------------------

def _prod_app(tmp_path, **overrides):
    from sumanai.config import Config

    class Prod(Config):
        APP_ENV = "production"
        DATABASE = str(tmp_path / "p.sqlite3")
    settings = {"SECRET_KEY": "x" * 40, "SESSION_COOKIE_SECURE": True, "PAYMENT_GATEWAY": "stripe",
                "STRIPE_SECRET_KEY": "sk_live_x", "STRIPE_WEBHOOK_SECRET": "whsec_x"}
    settings.update(overrides)
    return create_app(Prod, **settings)


def test_production_refuses_the_free_test_gateway_and_incomplete_gateway_setup(tmp_path):
    assert _prod_app(tmp_path)  # a complete production setup starts
    with pytest.raises(RuntimeError, match="test"):
        _prod_app(tmp_path, PAYMENT_GATEWAY="test")
    with pytest.raises(RuntimeError, match="test"):
        _prod_app(tmp_path, PAYMENT_GATEWAY="stripe,test")
    with pytest.raises(RuntimeError, match="STRIPE_WEBHOOK_SECRET"):
        _prod_app(tmp_path, STRIPE_WEBHOOK_SECRET="")
    with pytest.raises(RuntimeError, match="PAYPAL_CLIENT_ID"):
        _prod_app(tmp_path, PAYMENT_GATEWAY="paypal")


def test_misspelt_gateway_no_longer_falls_back_to_the_free_sandbox(tmp_path):
    from sumanai.config import Config
    with pytest.raises(RuntimeError, match="unknown gateway"):
        create_app(Config, DATABASE=str(tmp_path / "d.sqlite3"), PAYMENT_GATEWAY="strpe")


# --- Stripe webhook: the session must be this order's payment -----------------------------------

def _webhook(app, client, obj, kind="checkout.session.completed"):
    payload = json.dumps({"type": kind, "data": {"object": obj}}).encode()
    t = int(time.time())
    sig = hmac.new(b"whsec_test", f"{t}.".encode() + payload, hashlib.sha256).hexdigest()
    return client.c.post("/webhooks/stripe", data=payload, headers={"Stripe-Signature": f"t={t},v1={sig}"},
                         content_type="application/json")


def _session(oid, **kw):
    obj = {"id": "cs_1", "payment_status": "paid", "amount_total": 4900, "currency": "gbp",
           "payment_intent": "pi_1", "metadata": {"order_id": str(oid)}}
    obj.update(kw)
    return obj


def test_webhook_ignores_sessions_that_are_not_this_orders_payment(live, client):
    uid = make_user(live, "buyer@x.test")
    oid = _order(live, uid)
    # Another shop on the same Stripe account, reusing "order_id" metadata.
    assert _webhook(live, client, _session(oid, id="cs_someone_else")).status_code == 200
    # Right session, wrong amount or currency.
    assert _webhook(live, client, _session(oid, amount_total=100)).status_code == 200
    assert _webhook(live, client, _session(oid, currency="usd")).status_code == 200
    assert _status(live, oid) == "pending" and not _enrolled(live, uid)
    # A PayPal order can't be fulfilled by a Stripe event either.
    paypal = _order(live, make_user(live, "pp@x.test"), gateway="paypal", ref="PP1")
    assert _webhook(live, client, _session(paypal, id="PP1")).status_code == 200
    assert _status(live, paypal) == "pending"
    # Junk order ids are ignored, not a 500.
    assert _webhook(live, client, _session("abc")).status_code == 200
    # The genuine session fulfils the order.
    assert _webhook(live, client, _session(oid)).status_code == 200
    assert _status(live, oid) == "paid" and _enrolled(live, uid)


def test_delayed_payment_methods_are_fulfilled_when_they_succeed(live, client):
    uid = make_user(live, "bacs@x.test")
    oid = _order(live, uid)
    _webhook(live, client, _session(oid, payment_status="unpaid"))
    assert _status(live, oid) == "pending"
    _webhook(live, client, _session(oid), kind="checkout.session.async_payment_succeeded")
    assert _status(live, oid) == "paid"


# --- Reconciliation: payments whose confirmation never arrived ----------------------------------

def test_reconciliation_settles_paid_stripe_orders_and_leaves_the_rest(live, monkeypatch):
    sessions = {"cs_paid": _session(0, id="cs_paid"), "cs_open": _session(0, id="cs_open", payment_status="unpaid"),
                "cs_short": _session(0, id="cs_short", amount_total=1), "cs_failed": _session(0, id="cs_failed")}
    monkeypatch.setattr(payments.StripeGateway, "_call",
                        lambda self, method, path, data=None, idempotency_key=None: sessions[path.rsplit("/", 1)[1]])
    u = [make_user(live, f"r{i}@x.test") for i in range(5)]
    paid = _order(live, u[0], ref="cs_paid")
    unpaid = _order(live, u[1], ref="cs_open")
    short = _order(live, u[2], ref="cs_short")
    failed = _order(live, u[3], ref="cs_failed", status="failed")   # checkout marked failed, but the money arrived
    fresh = _order(live, u[4], ref="cs_paid", created_at=_ago(minutes=2))  # still within the return/webhook window
    assert _jobs(live, payments.reconcile_pending_orders) == 2
    assert [_status(live, o) for o in (paid, unpaid, short, failed, fresh)] == ["paid", "pending", "pending", "paid", "pending"]
    assert _enrolled(live, u[0]) and _enrolled(live, u[3]) and not _enrolled(live, u[2])
    assert _jobs(live, payments.reconcile_pending_orders) == 0  # idempotent


def test_reconciliation_captures_approved_paypal_orders_once(live, monkeypatch):
    calls = []

    def fake(self, method, path, body=None, request_id=None):
        calls.append((method, path, request_id))
        completed = {"status": "COMPLETED", "purchase_units": [{"payments": {"captures": [
            {"id": "CAP1", "status": "COMPLETED", "amount": {"currency_code": "GBP", "value": "49.00"}}]}}]}
        if method == "GET":
            return {"status": "APPROVED"} if path.endswith("PP_APPROVED") else completed
        return completed
    monkeypatch.setattr(payments.PayPalGateway, "_call", fake)
    a, b = make_user(live, "pa@x.test"), make_user(live, "pb@x.test")
    approved = _order(live, a, gateway="paypal", ref="PP_APPROVED")
    captured = _order(live, b, gateway="paypal", ref="PP_DONE")   # captured, but the capture response was lost
    assert _jobs(live, payments.reconcile_pending_orders) == 2
    assert _status(live, approved) == "paid" and _status(live, captured) == "paid"
    assert ("POST", "/v2/checkout/orders/PP_APPROVED/capture", f"capture-order-{approved}") in calls
    assert not any(m == "POST" and "PP_DONE" in p for m, p, _ in calls)  # no second capture
    assert _q(live, "SELECT payment_ref FROM orders WHERE id = ?", (captured,), one=True)["payment_ref"] == "CAP1"


def test_paypal_capture_for_a_different_amount_is_not_honoured(live, monkeypatch):
    monkeypatch.setattr(payments.PayPalGateway, "_call", lambda self, *a, **k: {
        "status": "COMPLETED", "purchase_units": [{"payments": {"captures": [
            {"id": "CAPX", "status": "COMPLETED", "amount": {"currency_code": "GBP", "value": "0.01"}}]}}]})
    uid = make_user(live, "cheap@x.test")
    oid = _order(live, uid, gateway="paypal", ref="PP_CHEAP")
    assert _jobs(live, payments.reconcile_pending_orders) == 0
    assert _status(live, oid) == "pending" and not _enrolled(live, uid)


# --- Refunds: one refund per order --------------------------------------------------------------

def _admin(app):
    make_user(app, "boss@x.test", "admin")
    c = Client(app)
    c.login("boss@x.test")
    return c


def test_refund_is_claimed_so_a_second_submit_cannot_refund_twice(live, monkeypatch):
    calls = []
    monkeypatch.setattr(payments.StripeGateway, "refund", lambda self, order: calls.append(order["id"]) or "re_1")
    boss = _admin(live)
    uid = make_user(live, "refund@x.test")
    oid = _order(live, uid, status="paid", payment_ref="pi_1")
    # Another request is mid-refund (claimed a minute ago): no second gateway call.
    _x(live, "UPDATE orders SET refund_ref = ? WHERE id = ?", (f"{payments.REFUND_CLAIM}{_ago(minutes=1)}", oid))
    boss.post(f"/admin/orders/{oid}/refund")
    assert calls == [] and _status(live, oid) == "paid"
    # A claim abandoned by a crashed request expires.
    _x(live, "UPDATE orders SET refund_ref = ? WHERE id = ?", (f"{payments.REFUND_CLAIM}{_ago(minutes=30)}", oid))
    boss.post(f"/admin/orders/{oid}/refund")
    boss.post(f"/admin/orders/{oid}/refund")  # double click
    assert calls == [oid]
    row = _q(live, "SELECT status, refund_ref FROM orders WHERE id = ?", (oid,), one=True)
    assert row["status"] == "refunded" and row["refund_ref"] == "re_1"


def test_failed_refund_releases_its_claim(live, monkeypatch):
    def boom(self, order):
        raise RuntimeError("card network down")
    monkeypatch.setattr(payments.StripeGateway, "refund", boom)
    boss = _admin(live)
    oid = _order(live, make_user(live, "f@x.test"), status="paid", payment_ref="pi_1")
    boss.post(f"/admin/orders/{oid}/refund")
    row = _q(live, "SELECT status, refund_ref FROM orders WHERE id = ?", (oid,), one=True)
    assert row["status"] == "paid" and row["refund_ref"] is None  # can be retried at once


def test_gateway_refunds_carry_idempotency_keys(live, monkeypatch):
    seen = []

    def urlopen(req, timeout=None):
        seen.append(req)
        return io.BytesIO(json.dumps({"id": "re_9", "access_token": "tok"}).encode())
    monkeypatch.setattr(payments.urllib.request, "urlopen", urlopen)
    with live.test_request_context():
        stripe_order = {"id": 7, "payment_ref": "pi_7", "gateway_ref": "cs_7", "kind": "course"}
        assert payments.StripeGateway().refund(stripe_order) == "re_9"
        assert seen[-1].get_header("Idempotency-key") == "refund-order-7"
        payments.PayPalGateway().refund({"id": 8, "payment_ref": "CAP8"})
        assert seen[-1].get_header("Paypal-request-id") == "refund-order-8"


# --- Markdown: link and image URLs ----------------------------------------------------------------

@pytest.mark.parametrize("url", ["javascript:alert(1)", "&#106;avascript:alert(1)", "java&#x09;script:alert(1)",
                                 "javascript&colon;alert(1)", " JaVaScRiPt:alert(1)", "data:text/html,x",
                                 "vbscript:x", "&#x6A;&#x61;vascript:x"])
def test_markdown_neutralises_encoded_script_urls(url):
    assert not safe_url(url)
    out = str(render_markdown(f"[a]({url}) ![i]({url})\n\n[r][x]\n\n[x]: {url}"))
    assert "script:" not in out.lower().replace("&#x09;", "") and "&#106;" not in out
    assert out.count('href="#"') == 2 and 'src="#"' in out


def test_markdown_keeps_safe_links_and_code_samples_intact():
    for url in ["https://example.com/a?b=1", "/courses/x", "#top", "mailto:a@b.c", "/a:b", "page.html"]:
        assert safe_url(url), url
    out = str(render_markdown('[ok](https://example.com) `<a href="javascript:void(0)">`'))
    assert 'href="https://example.com"' in out
    assert "&lt;a href=\"javascript:void(0)\"&gt;" in out  # the code sample is shown exactly as written


def test_student_forum_post_cannot_carry_a_script_link(client, app):
    course = _self_paced(app)
    uid = make_user(app, "xss@x.test")
    _x(app, "INSERT INTO enrollments (user_id, course_id, source, created_at) VALUES (?, ?, 'manual', ?)",
       (uid, course["id"], _ago(days=1)))
    client.login("xss@x.test")
    r = client.post(f"/learn/{course['slug']}/forum/new", {"title": "Help", "body": "[click](&#106;avascript:alert(1))"})
    page = client.get(r.headers["Location"]).get_data(as_text=True)
    assert '<a href="#">click</a>' in page and "avascript:alert" not in page


# --- Drip schedule applies to lesson quizzes --------------------------------------------------------

def test_quiz_on_a_locked_lesson_cannot_be_opened_early(client, app):
    course = _self_paced(app)
    lesson = _q(app, "SELECT l.* FROM lessons l JOIN chapters c ON c.id = l.chapter_id WHERE c.course_id = ? "
                     "ORDER BY c.position, l.position LIMIT 1 OFFSET 1", (course["id"],), one=True)
    _x(app, "UPDATE lessons SET release_days = 3 WHERE id = ?", (lesson["id"],))
    qid = _x(app, "INSERT INTO quizzes (course_id, chapter_id, lesson_id, title, is_published, created_at) "
                  "VALUES (?, ?, ?, 'Locked quiz', 1, 'now')", (course["id"], lesson["chapter_id"], lesson["id"]))
    _x(app, "INSERT INTO quiz_questions (quiz_id, prompt, kind, options, answer, points, position) "
            "VALUES (?, 'Q?', 'mcq', '[\"a\", \"b\"]', '0', 1, 0)", (qid,))
    uid = make_user(app, "early@x.test")
    _x(app, "INSERT INTO enrollments (user_id, course_id, source, created_at) VALUES (?, ?, 'manual', ?)",
       (uid, course["id"], _ago(minutes=5)))
    client.login("early@x.test")
    url = f"/learn/{course['slug']}/quizzes/{qid}"
    assert client.get(url).status_code == 403
    assert client.post(url, {"q1": "0"}).status_code == 403
    assert _q(app, "SELECT COUNT(*) n FROM quiz_attempts", one=True)["n"] == 0
    _x(app, "UPDATE enrollments SET created_at = ? WHERE user_id = ?", (_ago(days=4), uid))
    assert client.get(url).status_code == 200
