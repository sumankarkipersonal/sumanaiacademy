"""Security & quality audit: access control, authentication hardening, audit log,
health check, error handling and the separation of the admin and student areas."""
import re

import pytest

from sumanai import create_app, db
from sumanai.config import TestConfig
from sumanai.permissions import ROLE_PERMISSIONS, STAFF_ROLES, permission_for

from .conftest import PASSWORD, Client, make_user

ROLES = ["student", *STAFF_ROLES]


def _url_for_rule(rule, ids):
    def sub(m):
        inner = m.group(1)
        if inner.startswith("any("):
            return inner[4:].split(",")[0].strip()
        name = inner.split(":")[-1]
        return {"direction": "up", "slug": "x", "key": "x"}.get(name, str(ids.get(name, 1)))
    return re.sub(r"<([^>]+)>", sub, rule)


# --- Function-level access control ---------------------------------------------------------

def test_every_admin_route_enforces_role_permissions(app):
    """Every /admin URL: anonymous → login, students → 403, staff → 403 unless their role has the
    endpoint's permission. Allowed roles are only sent safe GETs (no writes)."""
    for role in ROLES:
        make_user(app, f"{role}@rbac.test", role)
    with app.app_context():
        ids = {"course_id": db.query("SELECT id FROM courses ORDER BY id", one=True)["id"],
               "cohort_id": db.query("SELECT id FROM cohorts", one=True)["id"]}
    rules = [r for r in app.url_map.iter_rules() if r.rule.startswith("/admin")]
    assert len(rules) > 100
    failures = []
    for role in [None, *ROLES]:
        c = Client(app)
        if role:
            c.login(f"{role}@rbac.test")
        perms = ROLE_PERMISSIONS.get(role, set())
        for rule in rules:
            url = _url_for_rule(rule.rule, ids)
            allowed = role is not None and permission_for(rule.endpoint) in perms
            for method in sorted(rule.methods - {"HEAD", "OPTIONS"}):
                if allowed and method != "GET":
                    continue
                r = c.get(url) if method == "GET" else c.post(url, {})
                if role is None:
                    ok = r.status_code == 302 and "/account/login" in r.headers["Location"]
                elif not allowed:
                    ok = r.status_code == 403
                else:  # allowed (TAs may still get 403 for courses they aren't assigned to)
                    ok = r.status_code in (200, 302, 400, 404) or (role == "ta" and r.status_code == 403)
                if not ok:
                    failures.append((role, method, url, r.status_code))
    assert failures == []


def test_admin_area_guard_protects_views_missing_their_decorator(tmp_path):
    """Defence in depth: an /admin view without @admin_required is still staff-only."""
    app = create_app(TestConfig, DATABASE=str(tmp_path / "t.sqlite3"), UPLOAD_FOLDER=str(tmp_path / "up"))

    @app.get("/admin/forgotten-decorator")
    def forgotten():
        return "secret"

    with app.app_context():
        db.init_db()
    make_user(app, "s@x.test", "student")
    make_user(app, "sup@x.test", "support")
    make_user(app, "boss@x.test", "admin")
    anon = Client(app)
    assert anon.get("/admin/forgotten-decorator").status_code == 302
    for email, code in (("s@x.test", 403), ("sup@x.test", 403), ("boss@x.test", 200)):  # unknown endpoint → super admin only
        c = Client(app)
        c.login(email)
        assert c.get("/admin/forgotten-decorator").status_code == code


# --- Object-level access control (TAs are limited to their assigned courses) -----------------

@pytest.fixture
def ta_client(app):
    make_user(app, "ta@x.test", "ta")
    with app.app_context():
        other = db.execute("INSERT INTO courses (slug, title, course_type, created_at, updated_at) "
                           "VALUES ('ta-course', 'TA course', 'self_paced', 'now', 'now')")
        uid = db.query("SELECT id FROM users WHERE email = 'ta@x.test'", one=True)["id"]
        db.execute("INSERT INTO staff_courses (user_id, course_id) VALUES (?, ?)", (uid, other))
    c = Client(app)
    c.login("ta@x.test")
    return c


def test_ta_cannot_enroll_or_unenroll_outside_assigned_courses(app, ta_client, cohort_id):
    make_user(app, "victim@x.test")
    r = ta_client.post(f"/admin/cohorts/{cohort_id}/enrollments", {"email": "victim@x.test"})
    assert r.status_code == 403
    with app.app_context():
        assert db.query("SELECT 1 FROM enrollments e JOIN users u ON u.id = e.user_id WHERE u.email = 'victim@x.test'",
                        one=True) is None
        sp = db.query("SELECT id FROM courses WHERE slug = 'python-essentials'", one=True)["id"]
        uid = db.query("SELECT id FROM users WHERE email = 'victim@x.test'", one=True)["id"]
        eid = db.execute("INSERT INTO enrollments (user_id, course_id, source, created_at) VALUES (?, ?, 'manual', 'now')", (uid, sp))
    assert ta_client.post(f"/admin/courses/{sp}/enrollments", {"email": "victim@x.test"}).status_code == 403
    assert ta_client.post(f"/admin/enrollments/{eid}/toggle").status_code == 403
    with app.app_context():
        assert db.query("SELECT status FROM enrollments WHERE id = ?", (eid,), one=True)["status"] == "active"


def test_ta_only_moderates_reviews_of_assigned_courses(app, ta_client):
    make_user(app, "rev@x.test")
    with app.app_context():
        uid = db.query("SELECT id FROM users WHERE email = 'rev@x.test'", one=True)["id"]
        sp = db.query("SELECT id FROM courses WHERE slug = 'python-essentials'", one=True)["id"]
        rid = db.execute("INSERT INTO course_reviews (course_id, user_id, rating, body, status, created_at, updated_at) "
                         "VALUES (?, ?, 5, 'Outside the TA scope', 'pending', 'now', 'now')", (sp, uid))
    page = ta_client.get("/admin/reviews").get_data(as_text=True)
    assert "Outside the TA scope" not in page
    assert ta_client.post(f"/admin/reviews/{rid}/delete").status_code == 403
    with app.app_context():
        assert db.query("SELECT 1 FROM course_reviews WHERE id = ?", (rid,), one=True) is not None


# --- Authentication -------------------------------------------------------------------------

def test_login_locks_after_repeated_failures_even_for_the_right_password(app):
    make_user(app, "lock@x.test")
    c = Client(app)
    for _ in range(5):
        r = c.login("lock@x.test", "wrong-password")
        assert b"Incorrect email or password" in r.data
    r = c.login("lock@x.test")  # correct password, but the account is temporarily locked
    assert r.status_code == 200 and b"Too many failed attempts" in r.data
    # Other accounts are unaffected.
    make_user(app, "other@x.test")
    assert Client(app).login("other@x.test").status_code == 302


def test_unknown_emails_are_rate_limited_too(app):
    c = Client(app)
    for _ in range(5):
        c.login("nobody@x.test", "guess")
    assert b"Too many failed attempts" in c.login("nobody@x.test", "guess").data


def test_password_reset_emails_are_capped_per_address(app):
    make_user(app, "reset@x.test")
    c = Client(app)
    for _ in range(5):
        r = c.post("/account/forgot-password", {"email": "reset@x.test"})
        assert r.status_code == 302  # same response every time (no account enumeration)
    with app.app_context():
        sent = db.query("SELECT COUNT(*) n FROM outbox WHERE to_email = 'reset@x.test'", one=True)["n"]
    assert sent == 3


def test_changing_password_signs_out_other_sessions_but_keeps_this_one(app):
    make_user(app, "pw@x.test")
    here, elsewhere = Client(app), Client(app)
    here.login("pw@x.test")
    elsewhere.login("pw@x.test")
    assert elsewhere.get("/dashboard/").status_code == 200
    r = here.post("/dashboard/account/password", {"current_password": PASSWORD, "new_password": "N3wPassword99",
                                                  "confirm_password": "N3wPassword99"})
    assert r.status_code == 302
    assert here.get("/dashboard/").status_code == 200
    r = elsewhere.get("/dashboard/")
    assert r.status_code == 302 and "/account/login" in r.headers["Location"]


def test_reset_token_carries_no_part_of_the_password_hash_and_is_single_use(app):
    import base64
    import json

    from sumanai.security import make_reset_token
    make_user(app, "tok@x.test")
    with app.test_request_context():
        user = db.query("SELECT * FROM users WHERE email = 'tok@x.test'", one=True)
        token = make_reset_token(user)
    payload = token.split(".")[0]
    data = json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))
    assert user["password_hash"][-12:] not in data["fp"]
    c = Client(app)
    r = c.post(f"/account/reset-password/{token}", {"password": "Reset3dPassword", "password_confirm": "Reset3dPassword"})
    assert r.status_code == 302 and r.headers["Location"].endswith("/account/login")
    r = c.post(f"/account/reset-password/{token}", {"password": "Another1Password", "password_confirm": "Another1Password"})
    assert "/forgot-password" in r.headers["Location"]


def test_registration_rejects_oversized_fields(client):
    r = client.post("/account/register", {"first_name": "A" * 61, "last_name": "B", "email": "big@x.test",
                                          "password": "Str0ngPassword", "password_confirm": "Str0ngPassword"})
    assert r.status_code == 200 and b"60 characters or fewer" in r.data


# --- Headers, errors, health ---------------------------------------------------------------

def test_security_headers(client):
    h = client.get("/").headers
    csp = h["Content-Security-Policy"]
    for directive in ("frame-ancestors 'none'", "object-src 'none'", "base-uri 'self'", "script-src 'self'"):
        assert directive in csp
    assert h["X-Frame-Options"] == "DENY" and h["X-Content-Type-Options"] == "nosniff"
    assert "camera=()" in h["Permissions-Policy"]
    assert "Strict-Transport-Security" not in h  # only on HTTPS deployments


def test_hsts_when_cookies_are_secure(tmp_path):
    app = create_app(TestConfig, DATABASE=str(tmp_path / "t.sqlite3"), SESSION_COOKIE_SECURE=True)
    with app.app_context():
        db.init_db()
    assert "max-age=31536000" in app.test_client().get("/").headers["Strict-Transport-Security"]


def test_internal_errors_show_a_reference_not_details(tmp_path, caplog):
    app = create_app(TestConfig, DATABASE=str(tmp_path / "t.sqlite3"), PROPAGATE_EXCEPTIONS=False)

    @app.get("/boom")
    def boom():
        raise RuntimeError("database password is hunter2")

    with app.app_context():
        db.init_db()
    r = app.test_client().get("/boom")
    assert r.status_code == 500
    body = r.get_data(as_text=True)
    assert "hunter2" not in body and "Traceback" not in body and "Reference:" in body
    assert "hunter2" in caplog.text  # …but the details are in the server log
    r = app.test_client().get("/boom", headers={"X-Requested-With": "fetch"})
    assert r.is_json and r.json["ok"] is False and "hunter2" not in r.get_data(as_text=True)


def test_healthz(client):
    r = client.get("/healthz")
    assert r.status_code == 200 and r.json == {"status": "ok", "database": "ok", "pending_migrations": []}


def test_production_refuses_weak_secret_and_insecure_cookies(tmp_path, monkeypatch):
    from sumanai.config import Config

    class Prod(Config):
        APP_ENV = "production"
        DATABASE = str(tmp_path / "p.sqlite3")
    with pytest.raises(RuntimeError, match="SECRET_KEY"):
        create_app(Prod, SECRET_KEY="dev-insecure-change-me")
    with pytest.raises(RuntimeError, match="SESSION_COOKIE_SECURE"):
        create_app(Prod, SECRET_KEY="x" * 40)
    assert create_app(Prod, SECRET_KEY="x" * 40, SESSION_COOKIE_SECURE=True, PAYMENT_GATEWAY="stripe",
                      STRIPE_SECRET_KEY="sk_live_x", STRIPE_WEBHOOK_SECRET="whsec_x")


# --- Audit log --------------------------------------------------------------------------------

def test_admin_writes_are_audited_and_only_super_admins_can_read_the_log(app):
    make_user(app, "boss@x.test", "admin")
    make_user(app, "inst@x.test", "instructor")
    boss = Client(app)
    boss.login("boss@x.test")
    with app.app_context():
        cid = db.query("SELECT id FROM courses ORDER BY id", one=True)["id"]
    boss.get("/admin/")  # reads are not audited
    boss.post(f"/admin/courses/{cid}/chapters", {"title": "Audited chapter"})
    with app.app_context():
        rows = db.query("SELECT * FROM audit_log")
    assert [r["action"] for r in rows] == ["admin.chapter_create"]
    assert rows[0]["target"] == f"course_id={cid}" and rows[0]["role"] == "admin"
    assert "admin.chapter_create" in boss.get("/admin/audit-log").get_data(as_text=True)
    inst = Client(app)
    inst.login("inst@x.test")
    assert inst.get("/admin/audit-log").status_code == 403


# --- Separate admin and student experiences ---------------------------------------------------

def test_admin_area_has_its_own_shell_without_public_chrome(app):
    make_user(app, "boss@x.test", "admin")
    c = Client(app)
    c.login("boss@x.test")
    page = c.get("/admin/").get_data(as_text=True)
    assert 'class="area-admin"' in page and 'aria-label="Admin"' in page
    for public_only in ('id="site-menu"', 'class="site-footer"', 'class="newsletter"', "cookie-banner"):
        assert public_only not in page


def test_admin_menu_only_lists_what_the_role_can_open(app):
    make_user(app, "sup@x.test", "support")
    c = Client(app)
    c.login("sup@x.test")
    page = c.get("/admin/").get_data(as_text=True)
    nav = page[page.index('aria-label="Admin"'):page.index("</nav>", page.index('aria-label="Admin"'))]
    for visible in ("Students", "Messages", "Orders"):
        assert f">{visible}<" in nav
    for hidden in ("Site settings", "Coupons", "Audit log", "Analytics", "Instructor blog"):
        assert hidden not in nav
    # …and every link the menu offers actually opens.
    for href in re.findall(r'href="(/admin[^"]*)"', nav):
        assert c.get(href).status_code == 200, href


def test_student_area_navigation_and_no_admin_links(app):
    make_user(app, "kid@x.test")
    c = Client(app)
    c.login("kid@x.test")
    for url in ("/dashboard/", "/dashboard/progress", "/dashboard/profile", "/dashboard/bookings", "/notifications/"):
        page = c.get(url).get_data(as_text=True)
        assert 'aria-label="My learning"' in page and 'aria-current="page"' in page, url
        assert "/admin" not in page, url
    assert c.get("/admin/").status_code == 403


def test_backup_db_command_writes_a_verified_copy(app, tmp_path):
    import sqlite3
    dest = tmp_path / "backup.sqlite3"
    result = app.test_cli_runner().invoke(args=["backup-db", str(dest)])
    assert result.exit_code == 0 and "integrity check passed" in result.output
    with sqlite3.connect(dest) as conn:
        assert conn.execute("SELECT COUNT(*) FROM courses").fetchone()[0] >= 2
