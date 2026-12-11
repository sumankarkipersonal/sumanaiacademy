import hashlib
import hmac
import io
import json
import time
from datetime import timedelta

from sumanai import db
from sumanai.enrollment import cohort_availability, fulfil_order
from sumanai.payments import verify_stripe_signature
from sumanai.student import session_state
from sumanai.timeutil import utcnow

from .conftest import PASSWORD, make_user

# --- Public pages ---------------------------------------------------------------

def test_public_pages_render(client):
    for url in ["/", "/about", "/courses", "/contact", "/courses/ai-foundations-live",
                "/account/login", "/account/register", "/account/forgot-password"]:
        r = client.get(url)
        assert r.status_code == 200, url
    home = client.get("/").get_data(as_text=True)
    assert "AI Foundations with Python" in home and "seats left" in home


def test_security_headers(client):
    r = client.get("/")
    assert r.headers["X-Frame-Options"] == "DENY"
    assert "default-src 'self'" in r.headers["Content-Security-Policy"]


def test_course_search_and_filter(client):
    assert "AI Foundations" in client.get("/courses?q=machine").get_data(as_text=True)
    assert "No courses match" in client.get("/courses?q=zzzz").get_data(as_text=True)
    assert "No courses match" in client.get("/courses?level=Advanced").get_data(as_text=True)
    page = client.get("/courses?type=self_paced").get_data(as_text=True)
    assert "Python Essentials" in page and "AI Foundations" not in page


def test_contact_form_saves_message_and_validates(client, app):
    r = client.post("/contact", {"name": "Ana", "email": "ana@example.com", "subject": "Hi", "message": "When is the next cohort?"},
                    follow_redirects=True)
    assert "Thanks!" in r.get_data(as_text=True)
    r = client.post("/contact", {"name": "", "email": "bad", "subject": "", "message": "x"})
    assert "valid email" in r.get_data(as_text=True)
    with app.app_context():
        assert db.query("SELECT COUNT(*) n FROM contact_messages", one=True)["n"] == 1


def test_csrf_required(client):
    r = client.post("/contact", {"name": "A", "email": "a@b.co", "subject": "s", "message": "long enough"}, csrf=False)
    assert r.status_code == 400


# --- Auth ---------------------------------------------------------------------------

def test_register_login_logout(client, app):
    r = client.post("/account/register", {"first_name": "Mina", "last_name": "Rai", "email": "Mina@Example.com",
                                          "password": PASSWORD, "password_confirm": PASSWORD, "timezone": "Asia/Kathmandu"})
    assert r.status_code == 302
    with app.app_context():
        user = db.query("SELECT * FROM users WHERE email = 'mina@example.com'", one=True)
        assert user["timezone"] == "Asia/Kathmandu" and user["password_hash"] != PASSWORD
    client.post("/account/logout")
    assert client.get("/dashboard/").status_code == 302
    assert client.login("mina@example.com").status_code == 302
    assert client.get("/dashboard/").status_code == 200


def test_register_rejects_weak_password_and_duplicate(client):
    make_user(client.app, "taken@example.com")
    body = client.post("/account/register", {"first_name": "A", "last_name": "B", "email": "taken@example.com",
                                             "password": "short", "password_confirm": "short"}).get_data(as_text=True)
    assert "already exists" in body and "at least 10 characters" in body


def test_login_wrong_password(client):
    make_user(client.app, "s@example.com")
    assert "Incorrect email or password" in client.login("s@example.com", "nope").get_data(as_text=True)
    assert "Incorrect email or password" in client.login("ghost@example.com", "nope").get_data(as_text=True)


def test_open_redirect_blocked(client):
    make_user(client.app, "s@example.com")
    r = client.post("/account/login?next=//evil.com", {"email": "s@example.com", "password": PASSWORD})
    assert "evil.com" not in r.headers["Location"]


def test_password_reset_flow_is_single_use(client, app):
    make_user(app, "reset@example.com")
    client.post("/account/forgot-password", {"email": "reset@example.com"})
    with app.app_context():
        body = db.query("SELECT body FROM outbox WHERE subject = 'Reset your password'", one=True)["body"]
    path = "/" + body.split("http://localhost/", 1)[1].split()[0]
    new = "BrandNewPass99"
    assert client.post(path, {"password": new, "password_confirm": new}).status_code == 302
    assert client.login("reset@example.com", new).status_code == 302
    # Token can't be reused after the password changed.
    assert client.get(path).status_code == 302
    assert "invalid or has expired" in client.get(path, follow_redirects=True).get_data(as_text=True)


def test_forgot_password_does_not_reveal_accounts(client):
    r = client.post("/account/forgot-password", {"email": "nobody@example.com"}, follow_redirects=True)
    assert "If an account exists" in r.get_data(as_text=True)


# --- Enrollment & payments -----------------------------------------------------------------

def test_enroll_requires_login(client, cohort_id):
    r = client.post(f"/cohorts/{cohort_id}/enroll")
    assert r.status_code == 302 and "/account/login" in r.headers["Location"]


def test_full_test_checkout_flow(client, app, cohort_id):
    make_user(app, "buyer@example.com")
    client.login("buyer@example.com")
    r = client.post(f"/cohorts/{cohort_id}/enroll")
    assert r.status_code == 303 and "/checkout/test/" in r.headers["Location"]
    checkout = r.headers["Location"]
    r = client.post(checkout, {"action": "pay"}, follow_redirects=True)
    assert "You're in!" in r.get_data(as_text=True)
    with app.app_context():
        assert db.query("SELECT status FROM orders", one=True)["status"] == "paid"
        assert db.is_enrolled(db.query("SELECT id FROM users WHERE email='buyer@example.com'", one=True)["id"], cohort_id)
        assert db.query("SELECT COUNT(*) n FROM outbox WHERE subject LIKE 'You''re enrolled%'", one=True)["n"] == 1
    # Course area is now accessible and shows the schedule.
    page = client.get(f"/dashboard/cohorts/{cohort_id}").get_data(as_text=True)
    assert "Week 1 · Class 1" in page
    # Enrolling again doesn't create a second order.
    client.post(f"/cohorts/{cohort_id}/enroll")
    with app.app_context():
        assert db.query("SELECT COUNT(*) n FROM orders", one=True)["n"] == 1


def test_cancelled_checkout_marks_failed(client, app, cohort_id):
    make_user(app, "c@example.com")
    client.login("c@example.com")
    checkout = client.post(f"/cohorts/{cohort_id}/enroll").headers["Location"]
    client.post(checkout, {"action": "cancel"})
    with app.app_context():
        assert db.query("SELECT status FROM orders", one=True)["status"] == "failed"
        assert db.query("SELECT COUNT(*) n FROM enrollments", one=True)["n"] == 0


def test_cannot_view_another_users_order(client, app, cohort_id):
    make_user(app, "a@example.com")
    make_user(app, "b@example.com")
    client.login("a@example.com")
    checkout = client.post(f"/cohorts/{cohort_id}/enroll").headers["Location"]
    client.post("/account/logout")
    client.login("b@example.com")
    assert client.get(checkout).status_code == 404


def test_capacity_sold_out_and_refund_required(app, cohort_id):
    with app.app_context():
        db.execute("UPDATE cohorts SET capacity = 1 WHERE id = ?", (cohort_id,))
        u1, u2 = make_user(app, "one@example.com"), make_user(app, "two@example.com")
        o1 = db.execute("INSERT INTO orders (user_id, course_id, cohort_id, amount_pence, currency, gateway, created_at) VALUES (?, 1, ?, 100, 'GBP', 'test', 'x')", (u1, cohort_id))
        o2 = db.execute("INSERT INTO orders (user_id, course_id, cohort_id, amount_pence, currency, gateway, created_at) VALUES (?, 1, ?, 100, 'GBP', 'test', 'x')", (u2, cohort_id))
        assert fulfil_order(o1) == "paid"
        assert fulfil_order(o1) == "paid"  # idempotent
        assert fulfil_order(o2) == "refund_required"  # paid after last seat went
        cohort = db.query("SELECT * FROM cohorts WHERE id = ?", (cohort_id,), one=True)
        av = cohort_availability(cohort)
        assert av.state == "full" and av.cta_label == "Sold Out"
        assert db.seats_taken(cohort_id) == 1


def test_started_cohort_cannot_be_enrolled(app, cohort_id):
    with app.app_context():
        db.execute("UPDATE cohorts SET start_date = '2020-01-01' WHERE id = ?", (cohort_id,))
        cohort = db.query("SELECT * FROM cohorts WHERE id = ?", (cohort_id,), one=True)
        assert cohort_availability(cohort).state == "started"


def test_stripe_webhook_signature():
    secret, payload = "whsec_test", b'{"type":"x"}'
    t = int(time.time())
    sig = hmac.new(secret.encode(), f"{t}.".encode() + payload, hashlib.sha256).hexdigest()
    assert verify_stripe_signature(payload, f"t={t},v1={sig}", secret)
    assert not verify_stripe_signature(payload, f"t={t},v1=deadbeef", secret)
    assert not verify_stripe_signature(payload, f"t={t - 1000},v1={sig}", secret)  # replayed/old
    assert not verify_stripe_signature(payload, "garbage", secret)


def test_stripe_webhook_fulfils_order(client, app, cohort_id):
    app.config["STRIPE_WEBHOOK_SECRET"] = "whsec_test"
    with app.app_context():
        uid = make_user(app, "w@example.com")
        oid = db.execute("INSERT INTO orders (user_id, course_id, cohort_id, amount_pence, currency, gateway, created_at) VALUES (?, 1, ?, 24900, 'GBP', 'stripe', 'x')", (uid, cohort_id))
    payload = json.dumps({"type": "checkout.session.completed", "data": {"object": {
        "id": "cs_test_1", "payment_status": "paid", "amount_total": 24900, "currency": "gbp",
        "metadata": {"order_id": str(oid)}}}}).encode()
    t = int(time.time())
    sig = hmac.new(b"whsec_test", f"{t}.".encode() + payload, hashlib.sha256).hexdigest()
    r = client.c.post("/webhooks/stripe", data=payload, headers={"Stripe-Signature": f"t={t},v1={sig}"},
                      content_type="application/json")
    assert r.status_code == 200
    assert client.c.post("/webhooks/stripe", data=payload, headers={"Stripe-Signature": "t=1,v1=x"}).status_code == 400
    with app.app_context():
        assert db.query("SELECT status, gateway_ref FROM orders WHERE id = ?", (oid,), one=True)["gateway_ref"] == "cs_test_1"
        assert db.is_enrolled(uid, cohort_id)


# --- Student area ------------------------------------------------------------------------------

def test_course_area_requires_enrollment(client, app, cohort_id):
    make_user(app, "s@example.com")
    client.login("s@example.com")
    assert client.get(f"/dashboard/cohorts/{cohort_id}").status_code == 403


def test_join_button_window(app):
    now = utcnow()
    with app.app_context():
        def s(start_delta, end_delta, status="scheduled"):
            return {"status": status, "starts_at": (now + start_delta).isoformat(), "ends_at": (now + end_delta).isoformat()}
        assert session_state(s(timedelta(hours=2), timedelta(hours=4))) == "upcoming"
        assert session_state(s(timedelta(minutes=10), timedelta(hours=2))) == "joinable"
        assert session_state(s(timedelta(minutes=-10), timedelta(hours=1))) == "live"
        assert session_state(s(timedelta(hours=-3), timedelta(hours=-1))) == "past"
        assert session_state(s(timedelta(hours=1), timedelta(hours=2), "cancelled")) == "cancelled"


def test_schedule_shown_in_student_timezone(client, app, cohort_id):
    uid = make_user(app, "np@example.com", tz="Asia/Kathmandu")
    with app.app_context():
        db.execute("INSERT INTO enrollments (user_id, course_id, cohort_id, source, created_at) VALUES (?, 1, ?, 'manual', 'x')", (uid, cohort_id))
    client.login("np@example.com")
    page = client.get(f"/dashboard/cohorts/{cohort_id}").get_data(as_text=True)
    assert "+0545" in page  # Nepal time abbreviation; 7pm UK class shows as 00:45 / 01:45 next day


# --- Admin ---------------------------------------------------------------------------------

def test_admin_requires_admin_role(client, app):
    make_user(app, "s@example.com")
    client.login("s@example.com")
    assert client.get("/admin/").status_code == 403


def test_admin_end_to_end(client, app):
    make_user(app, "suman@example.com", role="admin")
    client.login("suman@example.com")
    assert client.get("/admin/").status_code == 200

    r = client.post("/admin/courses/new", {"title": "Python for Data Science", "skill_level": "Intermediate", "is_published": "1",
                                           "course_type": "cohort", "tpl_weekdays": ["0"], "tpl_start_time": "19:00",
                                           "tpl_duration_minutes": "90", "tpl_weeks": "4", "default_capacity": "20"})
    assert r.status_code == 302
    with app.app_context():
        course = db.query("SELECT * FROM courses WHERE slug = 'python-for-data-science'", one=True)
    assert client.get(f"/admin/courses/{course['id']}").status_code == 200

    client.post(f"/admin/courses/{course['id']}/chapters", {"title": "Pandas basics", "delivery": "live"})
    with app.app_context():
        chapter = db.query("SELECT * FROM chapters WHERE course_id = ?", (course["id"],), one=True)

    # File upload: allowed type is stored under a random name; disallowed type rejected.
    client.post(f"/admin/chapters/{chapter['id']}/materials",
                {"title": "Slides", "file": (io.BytesIO(b"%PDF-1.4"), "week1.pdf")}, content_type="multipart/form-data")
    client.post(f"/admin/chapters/{chapter['id']}/materials",
                {"title": "Bad", "file": (io.BytesIO(b"MZ"), "virus.exe")}, content_type="multipart/form-data")
    with app.app_context():
        mats = db.query("SELECT * FROM materials WHERE chapter_id = ?", (chapter["id"],))
    assert len(mats) == 1 and mats[0]["original_name"] == "week1.pdf" and mats[0]["stored_name"] != "week1.pdf"

    r = client.post(f"/admin/courses/{course['id']}/cohorts/new", {
        "name": "PDS Feb Cohort", "start_date": "2099-02-02", "end_date": "2099-03-15",
        "capacity": "20", "price": "199.50", "status": "open"})  # no "generate" → manual schedule
    assert r.status_code == 302
    with app.app_context():
        cohort = db.query("SELECT * FROM cohorts WHERE name = 'PDS Feb Cohort'", one=True)
    assert cohort["price_pence"] == 19950

    client.post(f"/admin/cohorts/{cohort['id']}/sessions", {
        "title": "Kick-off", "starts_at": "2099-02-02T19:00", "ends_at": "2099-02-02T21:00",
        "zoom_url": "https://zoom.us/j/123"})
    with app.app_context():
        sess = db.query("SELECT * FROM live_sessions WHERE cohort_id = ?", (cohort["id"],), one=True)
    assert sess["starts_at"] == "2099-02-02T19:00:00+00:00"  # GMT in February

    # Manual enrollment, then the student can download materials.
    make_user(app, "student@example.com")
    client.post(f"/admin/cohorts/{cohort['id']}/enrollments", {"email": "student@example.com"})
    client.post("/account/logout")
    client.login("student@example.com")
    r = client.get(f"/dashboard/materials/{mats[0]['id']}/download")
    assert r.status_code == 200 and r.data == b"%PDF-1.4"
    assert "Kick-off" in client.get(f"/dashboard/cohorts/{cohort['id']}").get_data(as_text=True)


def test_admin_cohort_validation(client, app):
    make_user(app, "suman@example.com", role="admin")
    client.login("suman@example.com")
    with app.app_context():
        course_id = db.query("SELECT id FROM courses LIMIT 1", one=True)["id"]
    body = client.post(f"/admin/courses/{course_id}/cohorts/new", {
        "name": "", "start_date": "2099-03-01", "end_date": "2099-02-01", "capacity": "0", "price": "abc"}).get_data(as_text=True)
    assert "Cohort name is required" in body and "End date must be" in body and "Capacity must be" in body
