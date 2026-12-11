"""Stabilization pass: regression tests for defects found by fuzzing every form as every role
(see docs/DEFECT_REGISTER.md). Each test reproduces the original failure scenario."""
import csv
import io
import re
from datetime import timedelta
from urllib.parse import urlparse

import pytest
from werkzeug.exceptions import HTTPException

from sumanai import db
from sumanai.permissions import ROLE_PERMISSIONS, permission_for
from sumanai.timeutil import utcnow, utcnow_iso

from .conftest import Client, make_user

HUGE = "99999999999999999999999"  # beyond SQLite's 64-bit integers


def _q(app, sql, params=(), one=False):
    with app.app_context():
        return db.query(sql, params, one=one)


def _x(app, sql, params=()):
    with app.app_context():
        return db.execute(sql, params)


def _as(app, role, email=None):
    email = email or f"{role}@stab.test"
    make_user(app, email, role)
    c = Client(app)
    c.login(email)
    return c


def _course(app, kind):
    return _q(app, "SELECT * FROM courses WHERE course_type = ? ORDER BY id", (kind,), one=True)


# --- D-01: numbers beyond SQLite's range crashed pages and forms (500) ---------------------------

def test_out_of_range_numbers_are_handled_not_server_errors(app):
    c = Client(app)
    sp = _course(app, "self_paced")
    assert c.get(f"/blog/?page={HUGE}").status_code == 200           # was 500, public and unauthenticated
    assert c.get("/blog/?page=9223372036854775000").status_code == 200  # in range, but OFFSET arithmetic overflowed
    assert c.get(f"/learn/{sp['slug']}/lessons/{HUGE}").status_code == 404  # path ids: was 500
    assert c.get(f"/events/{HUGE}").status_code == 404
    boss = _as(app, "admin")
    r = boss.post("/admin/testimonials", {"quote": "Great", "name": "Ann", "position": HUGE})
    assert r.status_code < 500
    assert _q(app, "SELECT position FROM testimonials WHERE name = 'Ann'", one=True)["position"] == 0
    assert boss.get(f"/admin/orders/{HUGE}/x").status_code == 404


# --- D-02: invalid date-times crashed three admin forms (500) ------------------------------------

def test_invalid_dates_are_form_errors_not_server_errors(app):
    boss = _as(app, "admin")
    cohort = _q(app, "SELECT * FROM cohorts ORDER BY id", one=True)
    before = _q(app, "SELECT COUNT(*) n FROM live_sessions", one=True)["n"]
    r = boss.post(f"/admin/cohorts/{cohort['id']}/sessions", {"title": "S", "starts_at": "yesterday", "ends_at": "2026-02-31T25:99"})
    assert r.status_code < 500
    assert _q(app, "SELECT COUNT(*) n FROM live_sessions", one=True)["n"] == before

    r = boss.post(f"/admin/cohorts/{cohort['id']}/edit", {
        "name": cohort["name"], "start_date": cohort["start_date"], "end_date": cohort["end_date"], "capacity": "20",
        "price": "249", "status": "open", "enrollment_deadline": "not-a-date"})
    assert r.status_code == 200 and "Enter a valid date and time" in r.get_data(as_text=True)
    assert _q(app, "SELECT enrollment_deadline FROM cohorts WHERE id = ?", (cohort["id"],), one=True)["enrollment_deadline"] \
        == cohort["enrollment_deadline"]

    course = _course(app, "self_paced")
    r = boss.post(f"/admin/courses/{course['id']}/assignments/new", {
        "title": "Bad date", "due_mode": "fixed", "due_at": "yesterday", "max_points": "10", "allowed_types": "pdf"})
    assert r.status_code == 200 and "Enter a valid date and time" in r.get_data(as_text=True)
    assert _q(app, "SELECT COUNT(*) n FROM assignments WHERE title = 'Bad date'", one=True)["n"] == 0


# --- D-03 / D-04: the Orders page and the finance export skipped every non-course order ----------

@pytest.fixture
def mixed_orders(app):
    """One paid order of every kind."""
    uid = make_user(app, "buyer@stab.test")
    now = utcnow_iso()
    sp, cohort = _course(app, "self_paced"), _q(app, "SELECT * FROM cohorts ORDER BY id", one=True)
    bundle = _x(app, "INSERT INTO bundles (slug, title, summary, description, price_pence, is_published, created_at) "
                     "VALUES ('b', 'Starter bundle', '', '', 9900, 1, ?)", (now,))
    event = _x(app, "INSERT INTO events (slug, title, kind, summary, description, starts_at, ends_at, price_pence, capacity, "
                    "status, created_at) VALUES ('e', 'Live webinar', 'webinar', '', '', ?, ?, 1500, 10, 'published', ?)",
               (now, now, now))
    offering = _x(app, "INSERT INTO coaching_offerings (slug, title, description, duration_minutes, price_pence, capacity, "
                       "created_at) VALUES ('c1', '1-on-1 coaching', '', 60, 8000, 1, ?)", (now,))
    slot = _x(app, "INSERT INTO coaching_slots (offering_id, starts_at, ends_at, created_at) VALUES (?, '2026-12-01T18:00:00+00:00', "
                   "'2026-12-01T19:00:00+00:00', ?)", (offering, now))
    rows = [("course", sp["id"], None, None, None, None, ""), ("course", cohort["course_id"], cohort["id"], None, None, None, ""),
            ("bundle", None, None, bundle, None, None, ""), ("event", None, None, None, event, None, ""),
            ("booking", None, None, None, None, slot, ""), ("subscription", None, None, None, None, None, "monthly"),
            ("certificate", sp["id"], None, None, None, None, "")]
    ids = []
    for kind, course_id, cohort_id, bundle_id, event_id, slot_id, plan in rows:
        ids.append(_x(app, "INSERT INTO orders (user_id, kind, course_id, cohort_id, bundle_id, event_id, slot_id, plan, "
                           "amount_pence, currency, gateway, status, created_at, paid_at) "
                           "VALUES (?, ?, ?, ?, ?, ?, ?, ?, 1000, 'GBP', 'test', 'paid', ?, ?)",
                      (uid, kind, course_id, cohort_id, bundle_id, event_id, slot_id, plan, now, now)))
    return ids


def test_orders_page_lists_every_kind_of_order(app, mixed_orders):
    page = _as(app, "admin").get("/admin/orders").get_data(as_text=True)
    listed = {int(n) for n in re.findall(r"<tr><td>(\d+)</td>", page)}
    assert set(mixed_orders) <= listed  # subscriptions, bundles, events and bookings used to be missing
    for name in ("Starter bundle", "Live webinar", "1-on-1 coaching (2026-12-01)", "All-Access (monthly)", "Certificate: "):
        assert name in page, name


def test_transactions_export_covers_every_order_and_keeps_its_columns(app, mixed_orders):
    boss = _as(app, "admin")
    start = (utcnow() - timedelta(days=1)).date().isoformat()
    end = (utcnow() + timedelta(days=1)).date().isoformat()
    body = boss.get(f"/admin/reports/transactions.csv?range=custom&from={start}&to={end}").get_data(as_text=True)
    rows = list(csv.reader(io.StringIO(body)))
    assert rows[0] == ["order_id", "created_at_utc", "paid_at_utc", "student", "email", "course", "cohort", "type",
                       "list_price", "discount", "coupon", "amount_paid", "currency", "gateway", "transaction_id", "status"]
    by_id = {int(r[0]): r for r in rows[1:]}
    assert set(mixed_orders) <= set(by_id)
    types = {by_id[i][7] for i in mixed_orders}
    assert types == {"self-paced", "cohort", "bundle", "event", "booking", "subscription", "certificate"}
    assert sum(float(by_id[i][11]) for i in mixed_orders) == 70.0


# --- D-05: gateway refunds existed but no page offered them ----------------------------------------

def test_finance_staff_can_refund_from_the_orders_page_and_others_cannot_see_it(app, mixed_orders):
    boss = _as(app, "admin")
    page = boss.get("/admin/orders").get_data(as_text=True)
    action = f"/admin/orders/{mixed_orders[0]}/refund"
    assert f'action="{action}"' in page
    boss.post(action)
    assert _q(app, "SELECT status FROM orders WHERE id = ?", (mixed_orders[0],), one=True)["status"] == "refunded"
    for role in ("instructor", "support"):  # can view orders, but not refund them
        page = _as(app, role).get("/admin/orders").get_data(as_text=True)
        assert "/refund" not in page and "mark-refunded" not in page, role


# --- D-06: staff pages offered actions the role could not use (dead ends ending in 403) ------------

def _offered(html):
    # Keep links with #fragments or ?queries: strip the fragment, never skip the link.
    found = [(h.split("#")[0], "GET") for h in re.findall(r'<a [^>]*href="(/admin[^"]*)"', html)]
    found += [(a, "POST") for a in re.findall(r'<form [^>]*method="post"[^>]*action="(/admin[^"]*)"', html)]
    found += [(a, "POST") for a in re.findall(r'<form [^>]*action="(/admin[^"]*)"[^>]*method="post"', html)]
    return [(u.replace("&amp;", "&"), m) for u, m in found]


@pytest.mark.parametrize("role", ["instructor", "ta", "content_manager", "support"])
def test_staff_pages_only_offer_actions_the_role_can_use(app, mixed_orders, role):
    student = make_user(app, "learner@stab.test")
    sp = _course(app, "self_paced")
    _x(app, "INSERT INTO enrollments (user_id, course_id, source, created_at) VALUES (?, ?, 'manual', ?)",
       (student, sp["id"], utcnow_iso()))
    if role == "ta":
        ta = _as(app, role)
        _x(app, "INSERT INTO staff_courses (user_id, course_id) SELECT id, ? FROM users WHERE email = 'ta@stab.test'", (sp["id"],))
        c = ta
    else:
        c = _as(app, role)
    adapter = app.url_map.bind("localhost")
    perms = ROLE_PERMISSIONS[role]
    seen, queue, dead = set(), ["/admin/", "/admin/orders", f"/admin/students/{student}", f"/admin/courses/{sp['id']}",
                                f"/admin/courses/{sp['id']}/students"], set()
    while queue and len(seen) < 300:
        url = queue.pop(0)
        if url in seen:
            continue
        seen.add(url)
        r = c.get(url)
        if r.status_code != 200 or r.mimetype != "text/html":
            continue
        for target, method in _offered(r.get_data(as_text=True)):
            try:
                endpoint = adapter.match(urlparse(target).path, method=method)[0]
            except HTTPException:
                continue
            if permission_for(endpoint) not in perms:
                dead.add((endpoint, url))
            elif method == "GET" and target not in seen and not target.endswith((".csv", ".zip")):
                queue.append(target)
    assert not dead, sorted(dead)
    assert len(seen) > 5  # the crawl really ran


# --- D-08 / D-09: text limits differed between equivalent forms ------------------------------------

def test_profile_names_have_the_same_limit_as_registration(app):
    c = _as(app, "student", "longname@stab.test")
    r = c.post("/dashboard/profile", {"first_name": "A" * 61, "last_name": "B", "timezone": "Europe/London"},
               follow_redirects=True)
    assert "up to 60 characters" in r.get_data(as_text=True)
    assert _q(app, "SELECT first_name FROM users WHERE email = 'longname@stab.test'", one=True)["first_name"] == "Test"
    c.post("/dashboard/profile", {"first_name": "A" * 60, "last_name": "B", "timezone": "Europe/London"})
    assert _q(app, "SELECT first_name FROM users WHERE email = 'longname@stab.test'", one=True)["first_name"] == "A" * 60


def test_student_blog_posts_have_a_maximum_length(app):
    _as(app, "admin").post("/admin/settings", {"student_blogging": "1"})
    c = _as(app, "student", "writer@stab.test")
    _x(app, "INSERT INTO enrollments (user_id, course_id, source, created_at) "
            "SELECT id, ?, 'manual', ? FROM users WHERE email = 'writer@stab.test'", (_course(app, "self_paced")["id"], utcnow_iso()))
    assert c.get("/dashboard/posts/new").status_code == 200  # the form is really open to this student
    r = c.post("/dashboard/posts/new", {"title": "Huge", "body": "x" * 50_001, "action": "draft"})
    assert r.status_code == 200 and "Posts can be up to 50,000 characters" in r.get_data(as_text=True)
    assert _q(app, "SELECT COUNT(*) n FROM blog_posts WHERE title = 'Huge'", one=True)["n"] == 0


# --- D-11 / D-12: ids for records that no longer exist --------------------------------------------

def test_testimonial_for_a_missing_course_is_an_error_not_a_crash(app):
    boss = _as(app, "admin")
    r = boss.post("/admin/testimonials", {"quote": "Loved it", "name": "Ravi", "course_id": "999999"}, follow_redirects=True)
    assert r.status_code == 200 and "That course no longer exists" in r.get_data(as_text=True)
    assert _q(app, "SELECT COUNT(*) n FROM testimonials WHERE name = 'Ravi'", one=True)["n"] == 0


def test_course_coupon_never_silently_becomes_site_wide(app):
    boss = _as(app, "admin")
    r = boss.post("/admin/coupons/new", {"code": "ONECOURSE", "discount_type": "percent", "discount_value": "20",
                                          "course_id": "999999"})
    assert r.status_code == 200 and "That course no longer exists" in r.get_data(as_text=True)
    assert _q(app, "SELECT COUNT(*) n FROM coupons WHERE code = 'ONECOURSE'", one=True)["n"] == 0
