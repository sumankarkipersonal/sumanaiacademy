import hashlib
import hmac
import json
import re
import sqlite3
from datetime import date, timedelta

from flask import g

from sumanai import cache, create_app, db
from sumanai.affiliates import approve_due_commissions
from sumanai.config import TestConfig
from sumanai.gamification import award_badges, streaks
from sumanai.jobs import run_all
from sumanai.marketing import deliver_events, send_cart_reminders, sync_mailchimp
from sumanai.timeutil import utcnow

from .conftest import make_user


def _q(app, sql, params=(), one=False):
    with app.app_context():
        return db.query(sql, params, one=one)


def _x(app, sql, params=()):
    with app.app_context():
        return db.execute(sql, params)


def _course(app, slug):
    return _q(app, "SELECT * FROM courses WHERE slug = ?", (slug,), one=True)


def _enroll(app, uid, course_id, cohort_id=None, created_at=None):
    _x(app, "INSERT INTO enrollments (user_id, course_id, cohort_id, source, created_at) VALUES (?, ?, ?, 'manual', ?)",
       (uid, course_id, cohort_id, created_at or utcnow().isoformat(timespec="seconds")))


def _switch(client, email):
    client.post("/account/logout")
    client.login(email)


def _count_queries(app):
    """Record SQL query counts per request (call before the app's first request)."""
    app.config["COUNT_QUERIES"] = True
    counts = []

    @app.after_request
    def _rec(resp):
        counts.append(g.get("query_count", 0))
        return resp
    return counts


# --- Migration & performance ---------------------------------------------------------------------

def test_phase3_database_upgrades_in_place(tmp_path):
    path = tmp_path / "phase3.sqlite3"
    conn = sqlite3.connect(path)
    for name in ("0001_initial", "0002_phase2", "0003_phase3"):
        conn.executescript((db.MIGRATIONS_DIR / f"{name}.sql").read_text())
    conn.executescript("""
        CREATE TABLE schema_migrations (name TEXT PRIMARY KEY, applied_at TEXT NOT NULL);
        INSERT INTO schema_migrations VALUES ('0001_initial', 'now'), ('0002_phase2', 'now'), ('0003_phase3', 'now');
        INSERT INTO users (id, first_name, last_name, email, password_hash, created_at) VALUES (1, 'A', 'B', 'a@b.co', 'x', 'now');
        INSERT INTO outbox (to_email, subject, body, created_at) VALUES ('a@b.co', 's', 'b', 'now');
    """)
    conn.commit()
    conn.close()
    app = create_app(TestConfig, DATABASE=str(path))
    with app.app_context():
        assert db.init_db() == ["0004_phase4", "0005_phase5", "0006_phase6", "0007_hardening", "0008_account_erasure"]
        u = db.query("SELECT * FROM users WHERE id = 1", one=True)
        assert (u["marketing_opt_in"], u["show_on_leaderboard"], u["utm_source"]) == (0, 0, "")
        assert db.query("SELECT headers FROM outbox", one=True)["headers"] == ""
        assert db.query("PRAGMA journal_mode", one=True)[0] == "wal"


def test_course_outline_queries_do_not_grow_with_course_size(client, app):
    counts = _count_queries(app)
    course = _course(app, "python-essentials")
    uid = make_user(app, "big@example.com")
    _enroll(app, uid, course["id"])
    client.login("big@example.com")
    lesson = _q(app, "SELECT l.id FROM lessons l JOIN chapters c ON c.id = l.chapter_id WHERE c.course_id = ? LIMIT 1",
                (course["id"],), one=True)["id"]
    client.get(f"/learn/python-essentials/lessons/{lesson}")
    small = counts[-1]
    with app.app_context():  # add 20 chapters with 5 lessons, a quiz and an assignment each
        for i in range(20):
            ch = db.execute("INSERT INTO chapters (course_id, position, title) VALUES (?, ?, ?)", (course["id"], 10 + i, f"C{i}"))
            for j in range(5):
                db.execute("INSERT INTO lessons (chapter_id, position, title, created_at, updated_at) VALUES (?, ?, 'L', 'now', 'now')", (ch, j))
            db.execute("INSERT INTO quizzes (course_id, chapter_id, title, is_published, created_at) VALUES (?, ?, 'Q', 1, 'now')", (course["id"], ch))
            db.execute("INSERT INTO assignments (course_id, chapter_id, title, is_published, created_at) VALUES (?, ?, 'A', 1, 'now')", (course["id"], ch))
    client.get(f"/learn/python-essentials/lessons/{lesson}")
    assert counts[-1] == small  # no per-chapter queries
    client.get("/learn/python-essentials/grades")
    grades_q = counts[-1]
    assert grades_q < 25  # no per-quiz / per-assignment queries (was ~3 per item)


def test_admin_students_page_queries_constant(client, app):
    counts = _count_queries(app)
    course = _course(app, "python-essentials")
    make_user(app, "suman@example.com", role="admin")
    client.login("suman@example.com")
    for i in range(3):
        _enroll(app, make_user(app, f"s{i}@example.com"), course["id"])
    client.get(f"/admin/courses/{course['id']}/students")
    few = counts[-1]
    for i in range(3, 40):
        _enroll(app, make_user(app, f"s{i}@example.com"), course["id"])
    client.get(f"/admin/courses/{course['id']}/students")
    assert counts[-1] == few


def test_http_caching_headers(client, app):
    home = client.get("/").get_data(as_text=True)
    css = re.search(r'href="(/static/css/site\.css\?v=[0-9a-f]{10})"', home).group(1)
    r = client.get(css)
    assert "immutable" in r.headers["Cache-Control"] and "max-age=31536000" in r.headers["Cache-Control"]
    assert "immutable" not in (client.get("/static/css/site.css").headers.get("Cache-Control") or "")
    assert "Cache-Control" not in client.get("/").headers or "private" not in client.get("/").headers["Cache-Control"]
    make_user(app, "c@example.com")
    client.login("c@example.com")
    assert client.get("/dashboard/").headers["Cache-Control"] == "private, no-cache"


def test_analytics_cache_and_refresh(client, app):
    cache.clear()
    counts = _count_queries(app)
    make_user(app, "suman@example.com", role="admin")
    client.login("suman@example.com")
    client.get("/admin/analytics")
    first = counts[-1]
    page = client.get("/admin/analytics").get_data(as_text=True)
    assert counts[-1] < first / 3 and "Refresh now" in page  # served from cache
    client.get("/admin/analytics?fresh=1")
    assert counts[-1] >= first - 2


# --- Gamification ----------------------------------------------------------------------------------

def test_streaks():
    d = date(2027, 1, 10)
    assert streaks(set(), d) == (0, 0)
    days = {d - timedelta(days=i) for i in (0, 1, 2)} | {d - timedelta(days=i) for i in (10, 11, 12, 13, 14)}
    assert streaks(days, d) == (3, 5)
    assert streaks({d - timedelta(days=1), d - timedelta(days=2)}, d) == (2, 2)  # not yet today: still alive
    assert streaks({d - timedelta(days=2)}, d) == (0, 1)


def test_badges_xp_and_leaderboard(client, app):
    course = _course(app, "python-essentials")
    uid, other = make_user(app, "g@example.com"), make_user(app, "h@example.com")
    _enroll(app, uid, course["id"])
    _enroll(app, other, course["id"])
    lesson = _q(app, "SELECT l.id FROM lessons l JOIN chapters c ON c.id = l.chapter_id WHERE c.course_id = ? LIMIT 1",
                (course["id"],), one=True)["id"]
    client.login("g@example.com")
    client.post(f"/learn/python-essentials/lessons/{lesson}/complete", {})
    badges = {r["badge_key"] for r in _q(app, "SELECT badge_key FROM user_badges WHERE user_id = ?", (uid,))}
    assert badges == {"first_steps"}
    assert _q(app, "SELECT COUNT(*) n FROM notifications WHERE user_id = ? AND kind = 'badge'", (uid,), one=True)["n"] == 1
    client.post(f"/learn/python-essentials/lessons/{lesson}/complete", {})  # idempotent
    assert _q(app, "SELECT COUNT(*) n FROM notifications WHERE user_id = ? AND kind = 'badge'", (uid,), one=True)["n"] == 1

    page = client.get("/dashboard/achievements/").get_data(as_text=True)
    assert "First steps" in page and "10 / 100 XP" in page and "1 day" in page
    assert "10 XP" in client.get("/dashboard/").get_data(as_text=True)
    # Leaderboard is opt-in only.
    assert "Test U." not in page.split("How to earn XP")[0].split("Leaderboard")[1]
    client.post("/dashboard/achievements/leaderboard", {"show": "1"})
    board = client.get("/dashboard/achievements/").get_data(as_text=True).split("Leaderboard")[1]
    assert board.count("Test U.") == 1 and "You" in board
    # Admins never collect badges.
    admin = make_user(app, "suman@example.com", role="admin")
    with app.app_context():
        assert award_badges(admin) == []


# --- Affiliates ------------------------------------------------------------------------------------

def _approved_affiliate(client, app, email="aff@example.com", code="FRIEND"):
    uid = make_user(app, email)
    if not _q(app, "SELECT 1 FROM users WHERE email = 'suman@example.com'", one=True):
        make_user(app, "suman@example.com", role="admin")
    client.login(email)
    r = client.post("/affiliate/", {"code": code, "pitch": "My YouTube channel", "agree": "1"})
    assert r.status_code == 302
    aff = _q(app, "SELECT * FROM affiliates WHERE user_id = ?", (uid,), one=True)
    _switch(client, "suman@example.com")
    client.post(f"/admin/affiliates/{aff['id']}", {"action": "approve"})
    client.post("/account/logout")
    return uid, _q(app, "SELECT * FROM affiliates WHERE id = ?", (aff["id"],), one=True)


def test_affiliate_application_and_validation(client, app):
    make_user(app, "suman@example.com", role="admin")
    make_user(app, "x@example.com")
    client.login("x@example.com")
    assert "Become an affiliate" in client.get("/affiliate/").get_data(as_text=True)
    r = client.post("/affiliate/", {"code": "no spaces!", "pitch": ""}).get_data(as_text=True)
    assert "3–24 letters" in r and "accept the programme terms" in r
    client.post("/affiliate/", {"code": "XCODE", "pitch": "Blog", "agree": "1"})
    assert "being reviewed" in client.get("/affiliate/").get_data(as_text=True)
    admin = _q(app, "SELECT id FROM users WHERE email = 'suman@example.com'", one=True)["id"]
    assert _q(app, "SELECT COUNT(*) n FROM notifications WHERE user_id = ? AND kind = 'affiliate'", (admin,), one=True)["n"] == 1
    # Pending codes don't track.
    client.post("/account/logout")
    client.get("/?ref=XCODE")
    assert _q(app, "SELECT COUNT(*) n FROM affiliate_clicks", one=True)["n"] == 0


def test_referral_purchase_commission_lifecycle(client, app):
    aff_uid, aff = _approved_affiliate(client, app)
    course = _course(app, "python-essentials")
    assert "Accept" in client.get("/courses/python-essentials?ref=friend").get_data(as_text=True)  # consent banner
    client.get("/courses?ref=FRIEND")  # same visit: one click
    assert _q(app, "SELECT clicks FROM affiliate_clicks", one=True)["clicks"] == 1
    buyer = make_user(app, "buyer@example.com")
    client.login("buyer@example.com")  # the referral survives login
    checkout = client.post(f"/courses/{course['id']}/enroll").headers["Location"]
    client.post(checkout, {"action": "pay"})
    order = _q(app, "SELECT * FROM orders WHERE user_id = ?", (buyer,), one=True)
    assert order["affiliate_id"] == aff["id"]
    c = _q(app, "SELECT * FROM commissions WHERE order_id = ?", (order["id"],), one=True)
    assert (c["amount_pence"], c["status"]) == (980, "pending")  # 20% of £49
    assert _q(app, "SELECT COUNT(*) n FROM notifications WHERE user_id = ? AND kind = 'affiliate'", (aff_uid,), one=True)["n"] >= 2

    with app.test_request_context():
        assert approve_due_commissions() == 0                      # still in the refund window
        assert approve_due_commissions(utcnow() + timedelta(days=15)) == 1
    _switch(client, "aff@example.com")
    dash = client.get("/affiliate/").get_data(as_text=True)
    assert "?ref=FRIEND" in dash and "£9.80" in dash
    _switch(client, "suman@example.com")
    client.post(f"/admin/affiliates/{aff['id']}", {"action": "payout"})
    assert _q(app, "SELECT status FROM commissions WHERE id = ?", (c["id"],), one=True)["status"] == "paid"
    assert "Affiliate: FRIEND" in client.get("/admin/analytics?fresh=1").get_data(as_text=True)


def test_refund_voids_commission_and_no_self_referral(client, app):
    aff_uid, aff = _approved_affiliate(client, app)
    course = _course(app, "python-essentials")
    client.get("/?ref=FRIEND")
    make_user(app, "b2@example.com")
    client.login("b2@example.com")
    checkout = client.post(f"/courses/{course['id']}/enroll").headers["Location"]
    client.post(checkout, {"action": "pay"})
    order = _q(app, "SELECT * FROM orders WHERE affiliate_id = ?", (aff["id"],), one=True)
    _switch(client, "suman@example.com")
    client.post(f"/admin/orders/{order['id']}/mark-refunded")
    assert _q(app, "SELECT status FROM commissions WHERE order_id = ?", (order["id"],), one=True)["status"] == "void"
    # The affiliate buying through their own link earns nothing.
    client.post("/account/logout")
    client.login("aff@example.com")
    client.get("/?ref=FRIEND")
    checkout = client.post(f"/courses/{course['id']}/enroll").headers["Location"]
    client.post(checkout, {"action": "pay"})
    own = _q(app, "SELECT * FROM orders WHERE user_id = ?", (aff_uid,), one=True)
    assert own["affiliate_id"] is None


def test_cookie_consent_persists_attribution(client, app):
    _approved_affiliate(client, app)
    client.get("/?ref=FRIEND&utm_source=newsletter&utm_campaign=spring")
    r = client.post("/privacy/cookies", {"choice": "accept", "next": "/"})
    cookies = " ".join(r.headers.getlist("Set-Cookie"))
    assert "sa_consent=yes" in cookies and "sa_ref=FRIEND" in cookies and "sa_utm=" in cookies
    assert "Accept" not in client.get("/").get_data(as_text=True).split("cookie-banner")[0][-50:]
    r = client.post("/privacy/cookies", {"choice": "decline", "next": "/"})
    assert "sa_consent=no" in " ".join(r.headers.getlist("Set-Cookie"))


# --- Marketing -------------------------------------------------------------------------------------

def test_newsletter_subscribe_and_unsubscribe(client, app):
    client.post("/newsletter/subscribe", {"email": "Fan@Example.com", "next": "/blog/"})
    s = _q(app, "SELECT * FROM subscribers", one=True)
    assert (s["email"], s["status"], s["source"]) == ("fan@example.com", "subscribed", "website") and s["consent_at"]
    mail = _q(app, "SELECT * FROM outbox WHERE to_email = 'fan@example.com'", one=True)
    headers = json.loads(mail["headers"])
    assert headers["List-Unsubscribe-Post"] == "List-Unsubscribe=One-Click" and "/newsletter/unsubscribe/" in mail["body"]
    r = client.post("/newsletter/subscribe", {"email": "fan@example.com"}, follow_redirects=True)
    assert "on the list" in r.get_data(as_text=True)  # same response for existing subscribers
    assert _q(app, "SELECT COUNT(*) n FROM outbox WHERE to_email = 'fan@example.com'", one=True)["n"] == 1
    client.post("/newsletter/subscribe", {"email": "bot@example.com", "website": "spam"})
    assert _q(app, "SELECT COUNT(*) n FROM subscribers", one=True)["n"] == 1  # honeypot

    url = re.search(r"(/newsletter/unsubscribe/\S+)", mail["body"]).group(1)
    assert "Unsubscribe?" in client.get(url).get_data(as_text=True)  # GET never unsubscribes (link scanners)
    assert _q(app, "SELECT status FROM subscribers", one=True)["status"] == "subscribed"
    assert client.post(url, {"List-Unsubscribe": "One-Click"}, csrf=False).status_code == 204  # RFC 8058
    assert _q(app, "SELECT status FROM subscribers", one=True)["status"] == "unsubscribed"
    assert client.get("/newsletter/unsubscribe/forged-token").status_code == 404


def test_registration_opt_in_and_attribution(client, app):
    client.get("/?utm_source=youtube&utm_medium=video&utm_campaign=launch")
    client.post("/account/register", {"first_name": "Ana", "last_name": "Lee", "email": "ana@example.com",
                                      "password": "Str0ngPassword", "password_confirm": "Str0ngPassword",
                                      "timezone": "Europe/London", "marketing_opt_in": "1"})
    u = _q(app, "SELECT * FROM users WHERE email = 'ana@example.com'", one=True)
    assert (u["utm_source"], u["utm_medium"], u["utm_campaign"], u["marketing_opt_in"]) == ("youtube", "video", "launch", 1)
    assert _q(app, "SELECT source FROM subscribers WHERE email = 'ana@example.com'", one=True)["source"] == "registration"
    # Turning it off in the profile unsubscribes.
    client.post("/dashboard/profile", {"first_name": "Ana", "last_name": "Lee", "timezone": "Europe/London"})
    assert _q(app, "SELECT status FROM subscribers WHERE email = 'ana@example.com'", one=True)["status"] == "unsubscribed"
    # Opt-in is never pre-ticked.
    client.post("/account/logout")
    assert re.search(r'name="marketing_opt_in" value="1"\s*>', client.get("/account/register").get_data(as_text=True))


def test_crm_webhook_events(client, app):
    client.post("/newsletter/subscribe", {"email": "nocrm@example.com"})
    assert _q(app, "SELECT COUNT(*) n FROM integration_events", one=True)["n"] == 0  # not configured → nothing stored
    sent = []

    def fake_post(url, body, headers):
        sent.append((url, body, headers))
        return 200 if len(sent) > 1 else 500
    app.config.update(CRM_WEBHOOK_URL="https://hooks.example.com/x", CRM_WEBHOOK_SECRET="s3cret", CRM_POST=fake_post)
    course = _course(app, "python-essentials")
    make_user(app, "crm@example.com")
    client.login("crm@example.com")
    checkout = client.post(f"/courses/{course['id']}/enroll").headers["Location"]
    client.post(checkout, {"action": "pay"})
    with app.app_context():
        assert deliver_events() == (0, 1)  # first attempt fails → retried later
        assert deliver_events() == (1, 0)
    url, body, headers = sent[-1]
    event = json.loads(body)
    assert event["type"] == "order.paid" and event["data"]["email"] == "crm@example.com"
    assert headers["X-SumanAI-Signature"] == "sha256=" + hmac.new(b"s3cret", body, hashlib.sha256).hexdigest()


def test_mailchimp_sync(app):
    class FakeMC:
        def __init__(self):
            self.calls = []

        def upsert(self, email, first_name, subscribed, tags):
            self.calls.append((email, subscribed, tags))
    fake = FakeMC()
    course = _course(app, "python-essentials")
    uid = make_user(app, "m@example.com")
    _enroll(app, uid, course["id"])
    with app.test_request_context():
        from sumanai.marketing import subscribe, unsubscribe_email
        subscribe("m@example.com", "Mo", uid, "registration")
        subscribe("public@example.com", "", None, "website")
        assert sync_mailchimp() == 0  # not configured
        app.config["MAILCHIMP_CLIENT"] = fake
        assert sync_mailchimp() == 2 and sync_mailchimp() == 0
        assert ("m@example.com", True, ["student", "python-essentials"]) in fake.calls
        unsubscribe_email("public@example.com")
        assert sync_mailchimp() == 1 and fake.calls[-1] == ("public@example.com", False, [])


def test_abandoned_checkout_reminder(client, app):
    course = _course(app, "python-essentials")
    yes, no = make_user(app, "yes@example.com"), make_user(app, "no@example.com")
    _x(app, "UPDATE users SET marketing_opt_in = 1 WHERE id = ?", (yes,))
    old = (utcnow() - timedelta(hours=5)).isoformat(timespec="seconds")
    for uid in (yes, no):
        _x(app, "INSERT INTO orders (user_id, course_id, amount_pence, currency, gateway, status, created_at) "
                "VALUES (?, ?, 4900, 'GBP', 'stripe', 'pending', ?)", (uid, course["id"], old))
    _x(app, "INSERT INTO orders (user_id, course_id, amount_pence, currency, gateway, status, created_at) "
            "VALUES (?, ?, 4900, 'GBP', 'stripe', 'pending', ?)", (yes, course["id"], utcnow().isoformat(timespec="seconds")))
    with app.test_request_context():
        assert send_cart_reminders() == 1 and send_cart_reminders() == 0
    mail = _q(app, "SELECT * FROM outbox WHERE subject LIKE 'Still thinking%'", one=True)
    assert mail["to_email"] == "yes@example.com" and "/courses/python-essentials" in mail["body"]


def test_newsletter_broadcast(client, app):
    make_user(app, "suman@example.com", role="admin")
    with app.test_request_context():
        from sumanai.marketing import subscribe, unsubscribe_email
        subscribe("a@example.com"), subscribe("b@example.com"), subscribe("gone@example.com")
        unsubscribe_email("gone@example.com")
    client.login("suman@example.com")
    client.post("/admin/newsletter", {"subject": "Spring cohorts", "body": "Hello!", "action": "test"})
    assert _q(app, "SELECT COUNT(*) n FROM outbox WHERE subject = '[TEST] Spring cohorts'", one=True)["n"] == 1
    client.post("/admin/newsletter", {"subject": "Spring cohorts", "body": "Hello!", "action": "send"})
    to = {r["to_email"] for r in _q(app, "SELECT to_email FROM outbox WHERE subject = 'Spring cohorts'")}
    assert to == {"a@example.com", "b@example.com"}
    csv_text = client.get("/admin/newsletter/subscribers.csv").get_data(as_text=True)
    assert "gone@example.com,,unsubscribed" in csv_text


# --- PWA & jobs -----------------------------------------------------------------------------------

def test_pwa_assets(client, app):
    m = client.get("/manifest.webmanifest")
    assert m.mimetype == "application/manifest+json"
    data = json.loads(m.data)
    assert data["display"] == "standalone" and any(i.get("purpose") == "maskable" for i in data["icons"])
    for icon in data["icons"]:
        assert client.get(icon["src"]).status_code == 200
    sw = client.get("/sw.js")
    assert sw.mimetype == "application/javascript" and sw.headers["Cache-Control"] == "no-cache"
    assert "/static/css/site.css?v=" in sw.get_data(as_text=True) and '"/offline"' in sw.get_data(as_text=True)
    make_user(app, "private@example.com")
    client.login("private@example.com")
    offline = client.get("/offline").get_data(as_text=True)
    assert "Test" not in offline and "Log out" not in offline  # cached on devices → nothing personal


def test_run_all_jobs(app):
    with app.test_request_context(base_url="https://sumanai.academy"):
        result = run_all()
    assert set(result) >= {"reminders_queued", "deadline_alerts", "cart_reminders", "commissions_approved",
                           "mailchimp_synced", "crm_delivered", "emails_sent"}


def test_phase4_pages_render_and_are_protected(client, app):
    make_user(app, "st@example.com")
    client.login("st@example.com")
    for url in ["/dashboard/achievements/", "/affiliate/", "/offline", "/dashboard/"]:
        assert client.get(url).status_code == 200, url
    for url in ["/admin/affiliates", "/admin/newsletter", "/admin/newsletter/subscribers.csv"]:
        assert client.get(url).status_code == 403, url
    make_user(app, "suman@example.com", role="admin")
    _switch(client, "suman@example.com")
    for url in ["/admin/affiliates", "/admin/affiliates?status=pending", "/admin/newsletter", "/admin/analytics"]:
        assert client.get(url).status_code == 200, url
