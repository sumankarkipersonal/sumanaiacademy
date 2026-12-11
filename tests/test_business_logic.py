"""Business-logic audit: role boundaries, ownership, workflow transitions and financial
integrity (see docs/BUSINESS_LOGIC_AUDIT.md). Each test names the defect it guards (BL-nn)
and checks both the allowed path and the refused one."""
from datetime import timedelta

import pytest
from flask import g
from werkzeug.exceptions import Forbidden

from sumanai import db
from sumanai.enrollment import apply_refund
from sumanai.timeutil import utcnow, utcnow_iso

from .conftest import Client, make_user

STAFF = ("admin", "instructor", "ta", "content_manager", "support")


def _q(app, sql, params=(), one=False):
    with app.app_context():
        return db.query(sql, params, one=one)


def _x(app, sql, params=()):
    with app.app_context():
        return db.execute(sql, params)


def _uid(app, email):
    return _q(app, "SELECT id FROM users WHERE email = ?", (email,), one=True)["id"]


def _as(app, role, email=None, courses=()):
    email = email or f"{role}@bl.test"
    uid = make_user(app, email, role)
    for cid in courses:
        _x(app, "INSERT INTO staff_courses (user_id, course_id) VALUES (?, ?)", (uid, cid))
    c = Client(app)
    c.login(email)
    return c


def _self_paced(app):
    return _q(app, "SELECT * FROM courses WHERE course_type = 'self_paced' ORDER BY id", one=True)


def _cohort(app):
    return _q(app, "SELECT * FROM cohorts ORDER BY id", one=True)


def _first_lesson(app, course_id):
    return _q(app, "SELECT l.* FROM lessons l JOIN chapters c ON c.id = l.chapter_id WHERE c.course_id = ? "
                   "ORDER BY c.position, l.position LIMIT 1", (course_id,), one=True)


def _pay_latest(app, client, email):
    """Complete the newest pending order of this user through the test gateway."""
    o = _q(app, "SELECT * FROM orders WHERE user_id = ? ORDER BY id DESC LIMIT 1", (_uid(app, email),), one=True)
    if o and o["status"] == "pending":
        client.post(f"/checkout/test/{o['id']}", {"action": "pay"})
    return _q(app, "SELECT * FROM orders WHERE id = ?", (o["id"],), one=True) if o else None


def _enroll(app, email, course_id, cohort_id=None, order_id=None, source="manual"):
    return _x(app, "INSERT INTO enrollments (user_id, course_id, cohort_id, order_id, source, created_at) VALUES (?, ?, ?, ?, ?, ?)",
              (_uid(app, email), course_id, cohort_id, order_id, source, utcnow_iso()))


def _paid_order(app, email, kind, **cols):
    cols = {"course_id": None, "cohort_id": None, "bundle_id": None, "event_id": None, "slot_id": None, "plan": "", **cols}
    return _x(app, "INSERT INTO orders (user_id, kind, course_id, cohort_id, bundle_id, event_id, slot_id, plan, amount_pence, "
                   "currency, gateway, status, created_at, paid_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 1000, 'GBP', 'test', 'paid', ?, ?)",
              (_uid(app, email), kind, cols["course_id"], cols["cohort_id"], cols["bundle_id"], cols["event_id"],
               cols["slot_id"], cols["plan"], utcnow_iso(), utcnow_iso()))


def _event(app, slug="ev", price=0, status="published"):
    start = utcnow() + timedelta(days=5)
    return _x(app, "INSERT INTO events (slug, title, starts_at, ends_at, price_pence, status, created_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
              (slug, "Webinar", start.isoformat(timespec="seconds"), (start + timedelta(hours=1)).isoformat(timespec="seconds"),
               price, status, utcnow_iso()))


def _slot(app, price=0):
    oid = _x(app, "INSERT INTO coaching_offerings (slug, title, duration_minutes, price_pence, created_at) VALUES ('c1', 'Coaching', 30, ?, ?)",
             (price, utcnow_iso()))
    start = utcnow() + timedelta(days=4)
    return oid, _x(app, "INSERT INTO coaching_slots (offering_id, starts_at, ends_at, created_at) VALUES (?, ?, ?, ?)",
                   (oid, start.isoformat(timespec="seconds"), (start + timedelta(minutes=30)).isoformat(timespec="seconds"),
                    utcnow_iso()))


def _counts(app, uid):
    tables = ("lesson_progress", "quiz_attempts", "submissions", "lesson_time", "certificates", "orders", "enrollments",
              "event_registrations", "bookings", "waitlist", "course_reviews", "subscriptions")
    return {t: _q(app, f"SELECT COUNT(*) n FROM {t} WHERE user_id = ?", (uid,), one=True)["n"] for t in tables}  # noqa: S608


# --- BL-01: staff took part as learners (progress, quiz attempts, uploads, certificates) ---------

@pytest.mark.parametrize("role", ["admin", "instructor", "ta", "content_manager"])
def test_staff_preview_the_course_player_but_record_no_learning_activity(app, role):
    sp = _self_paced(app)
    live = _q(app, "SELECT * FROM courses WHERE course_type = 'cohort'", one=True)
    c = _as(app, role, courses=(sp["id"], live["id"]))
    uid = _uid(app, f"{role}@bl.test")
    lesson = _first_lesson(app, sp["id"])
    page = c.get(f"/learn/{sp['slug']}/lessons/{lesson['id']}")
    assert page.status_code == 200 and b"Staff preview" in page.data    # the preview still works
    assert b"Mark complete" not in page.data
    assert b"Admin: courses" in c.get(f"/learn/{sp['slug']}/").data
    c.post(f"/learn/{sp['slug']}/lessons/{lesson['id']}/complete", {})
    c.post(f"/learn/{sp['slug']}/lessons/{lesson['id']}/time", {"seconds": "60"})
    quiz = _q(app, "SELECT * FROM quizzes WHERE course_id = ?", (sp["id"],), one=True)
    assert c.get(f"/learn/{sp['slug']}/quizzes/{quiz['id']}").status_code == 200
    answers = {f"q{q['id']}": "0" for q in _q(app, "SELECT id FROM quiz_questions WHERE quiz_id = ?", (quiz["id"],))}
    r = c.post(f"/learn/{sp['slug']}/quizzes/{quiz['id']}", answers)
    assert r.status_code == 303
    a = _q(app, "SELECT * FROM assignments WHERE course_id = ?", (live["id"],), one=True)
    from io import BytesIO
    c.c.post(f"/learn/{live['slug']}/assignments/{a['id']}", data={"_csrf": c.token(), "file": (BytesIO(b"print(1)"), "x.py")},
             content_type="multipart/form-data")
    c.post(f"/learn/{sp['slug']}/certificate", {})
    assert _counts(app, uid) == dict.fromkeys(_counts(app, uid), 0)


def test_students_record_learning_activity(app):
    sp = _self_paced(app)
    c = _as(app, "student")
    _enroll(app, "student@bl.test", sp["id"])
    lesson = _first_lesson(app, sp["id"])
    page = c.get(f"/learn/{sp['slug']}/lessons/{lesson['id']}")
    assert b"Mark complete" in page.data and b"Staff preview" not in page.data
    c.post(f"/learn/{sp['slug']}/lessons/{lesson['id']}/complete", {})
    assert _counts(app, _uid(app, "student@bl.test"))["lesson_progress"] == 1


# --- BL-02: staff could buy, enroll, register, book, subscribe, wait-list and review ------------

@pytest.mark.parametrize("role", STAFF)
def test_staff_cannot_purchase_or_join_as_learners(app, role):
    _x(app, "INSERT INTO site_settings (key, value) VALUES ('sub_price_monthly', '1500')")
    sp, cohort = _self_paced(app), _cohort(app)
    c = _as(app, role)
    uid = _uid(app, f"{role}@bl.test")
    bid = _x(app, "INSERT INTO bundles (slug, title, price_pence, is_published, created_at) VALUES ('b', 'B', 500, 1, ?)", (utcnow_iso(),))
    _x(app, "INSERT INTO bundle_items (bundle_id, course_id) VALUES (?, ?)", (bid, sp["id"]))
    _event(app)
    _, slot = _slot(app)
    _x(app, "UPDATE cohorts SET status = 'waitlist' WHERE id = ?", (cohort["id"],))
    attempts = [
        c.post(f"/courses/{sp['id']}/enroll", {}), c.post("/bundles/b/buy", {}), c.post("/all-access/subscribe", {"plan": "monthly"}),
        c.post("/events/ev/register", {}), c.post("/coaching/c1/book", {"slot_id": str(slot)}),
        c.post(f"/cohorts/{cohort['id']}/waitlist", {}), c.post(f"/courses/{sp['slug']}/review", {"rating": "5"}),
    ]
    _x(app, "UPDATE cohorts SET status = 'open' WHERE id = ?", (cohort["id"],))
    attempts.append(c.post(f"/cohorts/{cohort['id']}/enroll", {}))
    assert all(r.status_code == 303 for r in attempts)  # refused with an explanation, not a crash
    assert _counts(app, uid) == dict.fromkeys(_counts(app, uid), 0)
    with c.c.session_transaction() as s:
        assert any("Staff accounts can't" in m for _, m in s.get("_flashes", []))


def test_students_can_purchase_and_join(app):
    sp = _self_paced(app)
    c = _as(app, "student")
    c.post(f"/courses/{sp['id']}/enroll", {})
    assert _pay_latest(app, c, "student@bl.test")["status"] == "paid"
    _event(app)
    c.post("/events/ev/register", {})
    counts = _counts(app, _uid(app, "student@bl.test"))
    assert counts["enrollments"] == 1 and counts["event_registrations"] == 1


def test_checkout_itself_refuses_staff_so_a_new_view_cannot_bypass_the_rule(app):
    from sumanai.payments import checkout
    uid = make_user(app, "boss@bl.test", "admin")
    with app.test_request_context("/x", method="POST"):
        g.user = _q(app, "SELECT * FROM users WHERE id = ?", (uid,), one=True)
        with pytest.raises(Forbidden):
            checkout("course", 100, "/", course=_self_paced(app))


# --- BL-03: staff accounts could be enrolled as students ------------------------------------------

def test_manual_enrollment_accepts_students_and_refuses_staff_accounts(app):
    sp, cohort = _self_paced(app), _cohort(app)
    boss = _as(app, "admin")
    make_user(app, "teacher@bl.test", "instructor")
    make_user(app, "learner@bl.test")
    for email in ("teacher@bl.test", "learner@bl.test"):
        boss.post(f"/admin/courses/{sp['id']}/enrollments", {"email": email})
        boss.post(f"/admin/cohorts/{cohort['id']}/enrollments", {"email": email})
    assert _counts(app, _uid(app, "teacher@bl.test"))["enrollments"] == 0
    assert _counts(app, _uid(app, "learner@bl.test"))["enrollments"] == 2


# --- BL-01 (UI): staff navigation offered the learner area ----------------------------------------

def test_staff_have_no_learner_area_and_students_keep_theirs(app):
    sp = _self_paced(app)
    boss = _as(app, "admin")
    assert b"My learning" not in boss.get("/admin/").data
    assert boss.get("/dashboard/").headers["Location"].endswith("/admin/")
    profile = boss.get("/dashboard/profile").data
    assert b"Profile &amp; security" in profile and b"My courses" not in profile and b"Achievements" not in profile
    detail = boss.get(f"/courses/{sp['slug']}").data
    assert b"Preview course content" in detail and f"/courses/{sp['id']}/enroll".encode() not in detail
    helpdesk = _as(app, "support")   # support can't open the player, so it isn't offered (BL-16)
    detail = helpdesk.get(f"/courses/{sp['slug']}").data
    assert b"Staff view" in detail and b"Preview course content" not in detail
    assert helpdesk.get(f"/learn/{sp['slug']}/").status_code == 403
    stu = _as(app, "student")
    assert b"My learning" in stu.get("/").data
    assert f"/courses/{sp['id']}/enroll".encode() in stu.get(f"/courses/{sp['slug']}").data


# --- BL-04: a refund took away access that another paid order still covered ----------------------

def test_refund_keeps_access_that_another_paid_order_covers(app):
    sp = _self_paced(app)
    other = _q(app, "SELECT * FROM courses WHERE course_type = 'cohort'", one=True)
    cohort = _cohort(app)
    make_user(app, "s@bl.test")
    course_order = _paid_order(app, "s@bl.test", "course", course_id=sp["id"])
    bid = _x(app, "INSERT INTO bundles (slug, title, price_pence, is_published, created_at) VALUES ('b', 'B', 500, 1, ?)", (utcnow_iso(),))
    _x(app, "INSERT INTO bundle_items (bundle_id, course_id) VALUES (?, ?)", (bid, sp["id"]))
    _x(app, "INSERT INTO bundle_items (bundle_id, course_id, cohort_id) VALUES (?, ?, ?)", (bid, other["id"], cohort["id"]))
    bundle_order = _paid_order(app, "s@bl.test", "bundle", bundle_id=bid)
    # The bundle was bought second, so both enrollments now record the bundle order.
    _enroll(app, "s@bl.test", sp["id"], order_id=bundle_order, source="purchase")
    _enroll(app, "s@bl.test", other["id"], cohort["id"], order_id=bundle_order, source="purchase")
    with app.test_request_context():
        note = apply_refund(_q(app, "SELECT * FROM orders WHERE id = ?", (bundle_order,), one=True))
    kept = _q(app, "SELECT * FROM enrollments WHERE course_id = ?", (sp["id"],), one=True)
    assert kept["status"] == "active" and kept["order_id"] == course_order      # still paid for separately
    assert _q(app, "SELECT status FROM enrollments WHERE cohort_id = ?", (cohort["id"],), one=True)["status"] == "cancelled"
    assert "stayed enrolled" in note
    with app.test_request_context():  # refunding the remaining order does take it away
        apply_refund(_q(app, "SELECT * FROM orders WHERE id = ?", (course_order,), one=True))
    assert _q(app, "SELECT status FROM enrollments WHERE id = ?", (kept["id"],), one=True)["status"] == "cancelled"


# --- BL-05 / BL-11: paying for something you already have ---------------------------------------

def test_a_bundle_you_already_fully_own_cannot_be_bought(app):
    sp = _self_paced(app)
    c = _as(app, "student")
    bid = _x(app, "INSERT INTO bundles (slug, title, price_pence, is_published, created_at) VALUES ('b', 'B', 500, 1, ?)", (utcnow_iso(),))
    _x(app, "INSERT INTO bundle_items (bundle_id, course_id) VALUES (?, ?)", (bid, sp["id"]))
    _enroll(app, "student@bl.test", sp["id"])
    c.post("/bundles/b/buy", {})
    assert _counts(app, _uid(app, "student@bl.test"))["orders"] == 0
    other = _q(app, "SELECT * FROM courses WHERE course_type = 'cohort'", one=True)
    _x(app, "INSERT INTO bundle_items (bundle_id, course_id, cohort_id) VALUES (?, ?, ?)", (bid, other["id"], _cohort(app)["id"]))
    c.post("/bundles/b/buy", {})   # partly owned: allowed, as the bundle page says
    assert _counts(app, _uid(app, "student@bl.test"))["orders"] == 1


def test_a_second_payment_for_the_same_thing_is_flagged_for_refund_not_kept(app):
    """Two checkouts opened in two tabs, both paid: the second must not silently keep the money."""
    sp = _self_paced(app)
    c = _as(app, "student")
    c.post(f"/courses/{sp['id']}/enroll", {})
    first = _q(app, "SELECT * FROM orders ORDER BY id DESC LIMIT 1", one=True)
    c.post(f"/courses/{sp['id']}/enroll", {})   # second tab, before the first was paid
    second = _q(app, "SELECT * FROM orders ORDER BY id DESC LIMIT 1", one=True)
    assert first["id"] != second["id"]
    c.post(f"/checkout/test/{first['id']}", {"action": "pay"})
    c.post(f"/checkout/test/{second['id']}", {"action": "pay"})
    statuses = [r["status"] for r in _q(app, "SELECT status FROM orders ORDER BY id")]
    assert statuses == ["paid", "refund_required"]
    e = _q(app, "SELECT * FROM enrollments", one=True)
    assert e["status"] == "active" and e["order_id"] == first["id"]
    outbox = _q(app, "SELECT body FROM outbox WHERE subject LIKE 'Refund required%' ORDER BY id DESC LIMIT 1", one=True)
    assert outbox is not None and "already had it" in outbox["body"]


def test_a_second_all_access_payment_is_flagged_for_refund(app):
    _x(app, "INSERT INTO site_settings (key, value) VALUES ('sub_price_monthly', '1500')")
    c = _as(app, "student")
    c.post("/all-access/subscribe", {"plan": "monthly"})
    c.post("/all-access/subscribe", {"plan": "monthly"})
    a, b = _q(app, "SELECT * FROM orders ORDER BY id")
    c.post(f"/checkout/test/{a['id']}", {"action": "pay"})
    c.post(f"/checkout/test/{b['id']}", {"action": "pay"})
    assert [r["status"] for r in _q(app, "SELECT status FROM orders ORDER BY id")] == ["paid", "refund_required"]
    assert _q(app, "SELECT COUNT(*) n FROM subscriptions", one=True)["n"] == 1


# --- BL-06 / BL-07: unenroll / re-enroll ------------------------------------------------------------

def test_self_paced_enrollments_can_be_unenrolled_and_re_enrolled(app):
    sp = _self_paced(app)
    boss = _as(app, "admin")
    make_user(app, "s@bl.test")
    eid = _enroll(app, "s@bl.test", sp["id"])
    page = boss.get(f"/admin/courses/{sp['id']}/students").data
    assert f"/admin/enrollments/{eid}/toggle".encode() in page           # the action is offered
    r = boss.post(f"/admin/enrollments/{eid}/toggle", {})
    assert r.status_code == 302 and r.headers["Location"].endswith(f"/admin/courses/{sp['id']}/students")  # was a 500
    assert _q(app, "SELECT status FROM enrollments WHERE id = ?", (eid,), one=True)["status"] == "cancelled"
    boss.post(f"/admin/enrollments/{eid}/toggle", {})
    assert _q(app, "SELECT status FROM enrollments WHERE id = ?", (eid,), one=True)["status"] == "active"


def test_re_enrolling_respects_capacity_and_becomes_complimentary(app):
    cohort = _cohort(app)
    boss = _as(app, "admin")
    _x(app, "UPDATE cohorts SET capacity = 1 WHERE id = ?", (cohort["id"],))
    make_user(app, "a@bl.test")
    make_user(app, "b@bl.test")
    refunded = _paid_order(app, "a@bl.test", "course", course_id=cohort["course_id"], cohort_id=cohort["id"])
    _x(app, "UPDATE orders SET status = 'refunded' WHERE id = ?", (refunded,))
    eid = _enroll(app, "a@bl.test", cohort["course_id"], cohort["id"], order_id=refunded, source="purchase")
    _x(app, "UPDATE enrollments SET status = 'cancelled' WHERE id = ?", (eid,))
    taker = _enroll(app, "b@bl.test", cohort["course_id"], cohort["id"])
    boss.post(f"/admin/enrollments/{eid}/toggle", {})
    assert _q(app, "SELECT status FROM enrollments WHERE id = ?", (eid,), one=True)["status"] == "cancelled"  # full stays full
    _x(app, "UPDATE enrollments SET status = 'cancelled' WHERE id = ?", (taker,))
    boss.post(f"/admin/enrollments/{eid}/toggle", {})
    e = _q(app, "SELECT * FROM enrollments WHERE id = ?", (eid,), one=True)
    assert e["status"] == "active" and e["source"] == "manual"


# --- BL-08: deleting events / bundles / slots destroyed financial records -------------------------

@pytest.mark.parametrize("status", ["pending", "failed", "refund_required", "refunded"])
def test_records_with_orders_are_kept(app, status):
    boss = _as(app, "admin")
    make_user(app, "s@bl.test")
    ev = _event(app, price=1000)
    bid = _x(app, "INSERT INTO bundles (slug, title, price_pence, is_published, created_at) VALUES ('b', 'B', 500, 1, ?)", (utcnow_iso(),))
    _, slot = _slot(app, price=1000)
    orders = [_paid_order(app, "s@bl.test", "event", event_id=ev), _paid_order(app, "s@bl.test", "bundle", bundle_id=bid),
              _paid_order(app, "s@bl.test", "booking", slot_id=slot)]
    _x(app, "UPDATE orders SET status = ?", (status,))
    assert boss.post(f"/admin/events/{ev}/delete", {}).status_code == 302
    assert boss.post(f"/admin/bundles/{bid}/delete", {}).status_code == 302
    assert boss.post(f"/admin/coaching/slots/{slot}/delete", {}).status_code < 500
    assert _q(app, "SELECT COUNT(*) n FROM orders", one=True)["n"] == len(orders)
    assert _q(app, "SELECT 1 FROM events WHERE id = ?", (ev,), one=True) and _q(app, "SELECT 1 FROM coaching_slots", one=True)
    assert _q(app, "SELECT is_published FROM bundles WHERE id = ?", (bid,), one=True)["is_published"] == 0


def test_records_without_orders_can_still_be_deleted(app):
    boss = _as(app, "admin")
    ev = _event(app)
    bid = _x(app, "INSERT INTO bundles (slug, title, price_pence, is_published, created_at) VALUES ('b', 'B', 500, 1, ?)", (utcnow_iso(),))
    boss.post(f"/admin/events/{ev}/delete", {})
    boss.post(f"/admin/bundles/{bid}/delete", {})
    assert _q(app, "SELECT 1 FROM events", one=True) is None and _q(app, "SELECT 1 FROM bundles", one=True) is None


# --- BL-09: deleting a quiz erased students' results ----------------------------------------------

def test_a_quiz_students_have_taken_cannot_be_deleted_but_an_unused_one_can(app):
    sp = _self_paced(app)
    boss = _as(app, "admin")
    make_user(app, "s@bl.test")
    used, unused = (r["id"] for r in _q(app, "SELECT id FROM quizzes ORDER BY id"))
    _x(app, "INSERT INTO quiz_attempts (quiz_id, user_id, answers, score, max_score, passed, created_at) VALUES (?, ?, '{}', 1, 2, 0, ?)",
       (used, _uid(app, "s@bl.test"), utcnow_iso()))
    boss.post(f"/admin/quizzes/{used}/delete", {})
    boss.post(f"/admin/quizzes/{unused}/delete", {})
    assert _q(app, "SELECT id FROM quizzes", one=True)["id"] == used
    assert _q(app, "SELECT COUNT(*) n FROM quiz_attempts", one=True)["n"] == 1
    assert sp  # (fixture sanity)


# --- BL-10: waitlist ---------------------------------------------------------------------------------

def test_waitlist_is_for_published_courses_and_students_without_a_seat(app):
    cohort = _cohort(app)
    _x(app, "UPDATE cohorts SET status = 'waitlist' WHERE id = ?", (cohort["id"],))
    seated = _as(app, "student", "seated@bl.test")
    _enroll(app, "seated@bl.test", cohort["course_id"], cohort["id"])
    seated.post(f"/cohorts/{cohort['id']}/waitlist", {})
    waiting = _as(app, "student", "waiting@bl.test")
    waiting.post(f"/cohorts/{cohort['id']}/waitlist", {})
    assert [r["user_id"] for r in _q(app, "SELECT user_id FROM waitlist")] == [_uid(app, "waiting@bl.test")]
    _x(app, "UPDATE courses SET is_published = 0 WHERE id = ?", (cohort["course_id"],))
    assert _as(app, "student", "late@bl.test").post(f"/cohorts/{cohort['id']}/waitlist", {}).status_code == 404


# --- BL-12: certificate eligibility listed former students --------------------------------------------

def test_only_current_students_are_listed_as_certificate_eligible(app):
    from sumanai.certificates import eligible_users
    sp = _self_paced(app)
    make_user(app, "done@bl.test")
    make_user(app, "gone@bl.test")
    lessons = _q(app, "SELECT l.id FROM lessons l JOIN chapters c ON c.id = l.chapter_id WHERE c.course_id = ?", (sp["id"],))
    for email in ("done@bl.test", "gone@bl.test"):
        uid = _uid(app, email)
        _enroll(app, email, sp["id"])
        for les in lessons:
            _x(app, "INSERT INTO lesson_progress (user_id, lesson_id, completed_at) VALUES (?, ?, ?)", (uid, les["id"], utcnow_iso()))
        for qz in _q(app, "SELECT id FROM quizzes WHERE course_id = ?", (sp["id"],)):
            _x(app, "INSERT INTO quiz_attempts (quiz_id, user_id, answers, score, max_score, passed, created_at) "
                    "VALUES (?, ?, '{}', 2, 2, 1, ?)", (qz["id"], uid, utcnow_iso()))
    _x(app, "UPDATE enrollments SET status = 'cancelled' WHERE user_id = ?", (_uid(app, "gone@bl.test"),))
    with app.app_context():
        assert eligible_users(sp["id"]) == {_uid(app, "done@bl.test")}


# --- Scenario 5: role changes take effect immediately; nobody grants themselves a role -----------------

def test_role_changes_apply_on_the_next_request_and_cannot_be_self_assigned(app):
    sp = _self_paced(app)
    boss = _as(app, "admin")
    user = _as(app, "student", "rising@bl.test")
    uid = _uid(app, "rising@bl.test")
    assert user.get("/admin/").status_code == 403
    assert user.post(f"/admin/students/{uid}/role", {"role": "admin"}).status_code == 403      # no self-promotion
    user.post("/dashboard/profile", {"first_name": "R", "last_name": "S", "timezone": "Europe/London", "role": "admin"})
    assert _q(app, "SELECT role FROM users WHERE id = ?", (uid,), one=True)["role"] == "student"
    boss.post(f"/admin/students/{uid}/role", {"role": "instructor"})
    assert user.get("/admin/").status_code == 200                                              # same session, new rights
    _enroll(app, "rising@bl.test", sp["id"])
    lesson = _first_lesson(app, sp["id"])
    user.post(f"/learn/{sp['slug']}/lessons/{lesson['id']}/complete", {})
    assert _counts(app, uid)["lesson_progress"] == 0                                            # staff now: preview only
    boss.post(f"/admin/students/{uid}/role", {"role": "student"})
    assert user.get("/admin/").status_code == 403                                              # revoked at once
    user.post(f"/learn/{sp['slug']}/lessons/{lesson['id']}/complete", {})
    assert _counts(app, uid)["lesson_progress"] == 1                                            # a learner again


# --- Scenario 3: learners are isolated from each other ----------------------------------------------------

def test_a_learner_cannot_see_or_change_another_learners_records(app):
    sp = _self_paced(app)
    quiz = _q(app, "SELECT * FROM quizzes WHERE course_id = ?", (sp["id"],), one=True)
    make_user(app, "victim@bl.test")
    _enroll(app, "victim@bl.test", sp["id"])
    attempt = _x(app, "INSERT INTO quiz_attempts (quiz_id, user_id, answers, score, max_score, passed, created_at) "
                      "VALUES (?, ?, '{}', 1, 2, 0, ?)", (quiz["id"], _uid(app, "victim@bl.test"), utcnow_iso()))
    order = _paid_order(app, "victim@bl.test", "course", course_id=sp["id"])
    snoop = _as(app, "student", "snoop@bl.test")
    _enroll(app, "snoop@bl.test", sp["id"])
    assert snoop.get(f"/learn/{sp['slug']}/quizzes/{quiz['id']}/attempts/{attempt}").status_code == 404
    assert snoop.get(f"/checkout/success/{order}").status_code == 404
    assert snoop.get(f"/admin/students/{_uid(app, 'victim@bl.test')}").status_code == 403
    lesson = _first_lesson(app, sp["id"])
    snoop.post(f"/learn/{sp['slug']}/lessons/{lesson['id']}/complete", {"user_id": str(_uid(app, "victim@bl.test"))})
    assert _counts(app, _uid(app, "victim@bl.test"))["lesson_progress"] == 0   # progress is always the caller's own


# --- Audit: sensitive staff reads are recorded -------------------------------------------------------------

def test_viewing_a_learner_record_and_exports_are_audited(app):
    boss = _as(app, "admin")
    make_user(app, "s@bl.test")
    boss.get(f"/admin/students/{_uid(app, 's@bl.test')}")
    boss.get("/admin/reports/transactions.csv")
    boss.get("/admin/students/")   # an ordinary list view isn't
    actions = [r["action"] for r in _q(app, "SELECT action FROM audit_log WHERE method = 'GET' ORDER BY id")]
    assert actions == ["students.detail", "analytics.transactions_csv"]
