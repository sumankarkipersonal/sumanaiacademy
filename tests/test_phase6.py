"""Phase 6: coaching bookings, editor image uploads, course thumbnails, catalog sorting,
and time spent / attendance on the student's progress page."""
import io
import re
from datetime import timedelta

from sumanai import db
from sumanai.timeutil import utcnow

from .conftest import make_user

PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 32


def _q(app, sql, params=(), one=False):
    with app.app_context():
        return db.query(sql, params, one=one)


def _x(app, sql, params=()):
    with app.app_context():
        return db.execute(sql, params)


def _switch(client, email):
    client.post("/account/logout")
    client.login(email)


def _admin(client, app, email="boss@example.com"):
    make_user(app, email, role="admin")
    _switch(client, email)


def _jobs(app, fn, *args):
    with app.test_request_context(base_url="http://localhost"):
        return fn(*args)


def _offering(client, app, price="0", capacity="1", title="1-on-1 coaching"):
    client.post("/admin/coaching/offerings/new", {"title": title, "duration_minutes": "60", "price": price,
                                                  "capacity": capacity, "is_active": "1"})
    o = _q(app, "SELECT * FROM coaching_offerings WHERE title = ?", (title,), one=True)
    day = (utcnow() + timedelta(days=3)).date().isoformat()
    client.post(f"/admin/coaching/offerings/{o['id']}/slots", {"first_day": day, "start_time": "10:00", "end_time": "12:00"})
    return o


def test_admin_creates_offering_and_slots(client, app):
    _admin(client, app)
    o = _offering(client, app)
    slots = _q(app, "SELECT * FROM coaching_slots WHERE offering_id = ? ORDER BY starts_at", (o["id"],))
    assert len(slots) == 2  # a 2-hour window split into two 60-minute slots
    # The same window again is skipped as overlapping.
    day = (utcnow() + timedelta(days=3)).date().isoformat()
    r = client.post(f"/admin/coaching/offerings/{o['id']}/slots", {"first_day": day, "start_time": "10:00", "end_time": "12:00"},
                    follow_redirects=True)
    assert "Skipped 2" in r.get_data(as_text=True)
    # Weekly repeat over two weeks on two weekdays.
    first = (utcnow() + timedelta(days=10)).date()
    client.post(f"/admin/coaching/offerings/{o['id']}/slots", {"first_day": first.isoformat(),
                "last_day": (first + timedelta(days=13)).isoformat(), "weekdays": ["0", "3"],
                "start_time": "18:00", "end_time": "19:00"})
    assert _q(app, "SELECT COUNT(*) n FROM coaching_slots WHERE offering_id = ?", (o["id"],), one=True)["n"] == 6
    for url in ("/admin/coaching", f"/admin/coaching/offerings/{o['id']}/edit", f"/admin/coaching/offerings/{o['id']}/slots",
                "/coaching", f"/coaching/{o['slug']}"):
        assert client.get(url).status_code == 200, url


def test_free_booking_flow_reminders_and_cancel(client, app):
    _admin(client, app)
    o = _offering(client, app)
    slot = _q(app, "SELECT * FROM coaching_slots ORDER BY starts_at LIMIT 1", one=True)
    uid = make_user(app, "learner@example.com")
    _switch(client, "learner@example.com")
    page = client.get(f"/coaching/{o['slug']}").get_data(as_text=True)
    assert f'value="{slot["id"]}"' in page
    r = client.post(f"/coaching/{o['slug']}/book", {"slot_id": slot["id"], "notes": "Review my project"})
    assert r.headers["Location"].endswith("/dashboard/bookings")
    booking = _q(app, "SELECT * FROM bookings WHERE user_id = ?", (uid,), one=True)
    assert booking["status"] == "active" and booking["notes"] == "Review my project"
    mail = _q(app, "SELECT * FROM outbox WHERE to_email = 'learner@example.com' ORDER BY id DESC", one=True)
    assert mail["subject"].startswith("Booked: 1-on-1 coaching")
    assert "1-on-1 coaching" in client.get("/dashboard/bookings").get_data(as_text=True)
    assert "1-on-1 coaching" in client.get("/dashboard/").get_data(as_text=True)
    assert b"BEGIN:VEVENT" in client.get(f"/dashboard/bookings/{booking['id']}/calendar.ics").data

    # The slot is now full (1-on-1): nobody else can book it.
    make_user(app, "second@example.com")
    _switch(client, "second@example.com")
    assert f'value="{slot["id"]}"' not in client.get(f"/coaching/{o['slug']}").get_data(as_text=True)
    client.post(f"/coaching/{o['slug']}/book", {"slot_id": slot["id"]})
    assert _q(app, "SELECT COUNT(*) n FROM bookings WHERE slot_id = ?", (slot["id"],), one=True)["n"] == 1

    from sumanai.coaching import send_booking_reminders
    from sumanai.timeutil import parse_utc
    when = parse_utc(slot["starts_at"]) - timedelta(hours=23)  # inside the 24-hour window
    assert _jobs(app, send_booking_reminders, when) == 1 and _jobs(app, send_booking_reminders, when) == 0

    _switch(client, "learner@example.com")
    client.post(f"/dashboard/bookings/{booking['id']}/cancel")
    assert _q(app, "SELECT status FROM bookings WHERE id = ?", (booking["id"],), one=True)["status"] == "cancelled"


def test_paid_booking_refund_and_admin_cancel(client, app):
    _admin(client, app)
    o = _offering(client, app, price="80")
    slot = _q(app, "SELECT * FROM coaching_slots ORDER BY starts_at LIMIT 1", one=True)
    uid = make_user(app, "payer@example.com")
    _switch(client, "payer@example.com")
    r = client.post(f"/coaching/{o['slug']}/book", {"slot_id": slot["id"], "notes": "Career chat"})
    assert "/checkout/test/" in r.headers["Location"]
    assert _q(app, "SELECT COUNT(*) n FROM bookings", one=True)["n"] == 0  # not until paid
    client.post(r.headers["Location"], {"action": "pay"})
    order = _q(app, "SELECT * FROM orders WHERE kind = 'booking'", one=True)
    booking = _q(app, "SELECT * FROM bookings WHERE user_id = ?", (uid,), one=True)
    assert order["status"] == "paid" and order["amount_pence"] == 8000
    assert booking["order_id"] == order["id"] and booking["notes"] == "Career chat"

    # Instructor cancels the slot: the student is told and the order flagged for refund.
    _admin(client, app, "boss2@example.com")
    client.post(f"/admin/coaching/slots/{slot['id']}/cancel", {"reason": "I'm unwell."})
    assert _q(app, "SELECT status FROM bookings WHERE id = ?", (booking["id"],), one=True)["status"] == "cancelled"
    assert _q(app, "SELECT status FROM orders WHERE id = ?", (order["id"],), one=True)["status"] == "refund_required"
    mail = _q(app, "SELECT * FROM outbox WHERE to_email = 'payer@example.com' ORDER BY id DESC", one=True)
    assert mail["subject"].startswith("Cancelled:") and "full refund" in mail["body"]
    client.post(f"/admin/orders/{order['id']}/refund")
    assert _q(app, "SELECT status FROM orders WHERE id = ?", (order["id"],), one=True)["status"] == "refunded"


def test_booking_rules(client, app):
    _admin(client, app)
    o = _offering(client, app, capacity="2", title="Group clinic")
    soon = (utcnow() + timedelta(hours=2)).isoformat(timespec="seconds")
    late = _x(app, "INSERT INTO coaching_slots (offering_id, starts_at, ends_at, created_at) VALUES (?, ?, ?, ?)",
              (o["id"], soon, (utcnow() + timedelta(hours=3)).isoformat(timespec="seconds"), soon))
    slot = _q(app, "SELECT * FROM coaching_slots WHERE offering_id = ? AND id != ? ORDER BY starts_at LIMIT 1",
              (o["id"], late), one=True)
    for email in ("g1@example.com", "g2@example.com", "g3@example.com"):
        make_user(app, email)
        _switch(client, email)
        client.post(f"/coaching/{o['slug']}/book", {"slot_id": slot["id"]})
    assert _q(app, "SELECT COUNT(*) n FROM bookings WHERE slot_id = ? AND status = 'active'", (slot["id"],), one=True)["n"] == 2
    client.post(f"/coaching/{o['slug']}/book", {"slot_id": late})  # less than 12 hours' notice
    assert _q(app, "SELECT COUNT(*) n FROM bookings WHERE slot_id = ?", (late,), one=True)["n"] == 0

    # Can't cancel within 24 hours.
    _switch(client, "g1@example.com")
    b = _q(app, "SELECT b.id FROM bookings b JOIN users u ON u.id = b.user_id WHERE u.email = 'g1@example.com'", one=True)
    _x(app, "UPDATE coaching_slots SET starts_at = ? WHERE id = ?", ((utcnow() + timedelta(hours=5)).isoformat(timespec="seconds"),
                                                                       slot["id"]))
    client.post(f"/dashboard/bookings/{b['id']}/cancel")
    assert _q(app, "SELECT status FROM bookings WHERE id = ?", (b["id"],), one=True)["status"] == "active"
    # Other people's bookings are off limits.
    _switch(client, "g3@example.com")
    assert client.post(f"/dashboard/bookings/{b['id']}/cancel").status_code == 404
    assert client.get("/admin/coaching").status_code == 403


def test_editor_image_upload(client, app):
    _admin(client, app)
    r = client.post("/admin/upload-image", {"image": (io.BytesIO(PNG), "diagram.png")},
                    headers={"X-Requested-With": "fetch", "Accept": "application/json"})
    data = r.get_json()
    assert data["ok"] and data["markdown"].startswith("![diagram](/media/") and client.get(data["url"]).status_code == 200
    bad = client.post("/admin/upload-image", {"image": (io.BytesIO(b"nope"), "x.png")}, headers={"X-Requested-With": "fetch"})
    assert bad.status_code == 400
    lesson = _q(app, "SELECT id FROM lessons LIMIT 1", one=True)
    assert "data-image-upload" in client.get(f"/admin/lessons/{lesson['id']}/edit").get_data(as_text=True)

    # Students may upload for their blog only when they can blog (enrolled + blogging on).
    uid = make_user(app, "writer@example.com")
    _switch(client, "writer@example.com")
    assert client.post("/dashboard/upload-image", {"image": (io.BytesIO(PNG), "a.png")}).status_code == 403
    sp = _q(app, "SELECT id FROM courses WHERE slug = 'python-essentials'", one=True)
    _x(app, "INSERT INTO enrollments (user_id, course_id, source, created_at) VALUES (?, ?, 'manual', ?)",
       (uid, sp["id"], utcnow().isoformat(timespec="seconds")))
    r = client.post("/dashboard/upload-image", {"image": (io.BytesIO(PNG), "a.png")}, headers={"X-Requested-With": "fetch"})
    assert r.get_json()["ok"]
    assert "data-image-upload" in client.get("/dashboard/posts/new").get_data(as_text=True)


def test_thumbnails_and_catalog_sorting(client, app):
    sp = _q(app, "SELECT * FROM courses WHERE slug = 'python-essentials'", one=True)
    page = client.get("/courses").get_data(as_text=True)
    assert "card-thumb placeholder" in page  # no thumbnail uploaded yet
    _x(app, "UPDATE courses SET thumbnail = 'thumb123.png' WHERE id = ?", (sp["id"],))
    assert "/media/thumb123.png" in client.get("/courses").get_data(as_text=True)
    assert "/media/thumb123.png" in client.get("/").get_data(as_text=True)
    uid = make_user(app, "dash@example.com")
    _x(app, "INSERT INTO enrollments (user_id, course_id, source, created_at) VALUES (?, ?, 'manual', ?)",
       (uid, sp["id"], utcnow().isoformat(timespec="seconds")))
    client.login("dash@example.com")
    assert "/media/thumb123.png" in client.get("/dashboard/").get_data(as_text=True)

    now = (utcnow() + timedelta(minutes=5)).isoformat(timespec="seconds")  # clearly the newest
    _x(app, "INSERT INTO courses (slug, title, summary, course_type, price_pence, skill_level, is_published, created_at, updated_at) "
            "VALUES ('cheap', 'Zebra basics', 's', 'self_paced', 100, 'Advanced', 1, ?, ?)", (now, now))

    def titles(sort):
        html = client.get(f"/courses?sort={sort}").get_data(as_text=True)
        return re.findall(r'<h3><a href="/courses/[^"]+">([^<]+)</a></h3>', html)
    assert titles("")[-1] == "Zebra basics"                      # A–Z
    assert titles("price_low")[0] == "Zebra basics"
    assert titles("price_high")[0] != "Zebra basics"
    assert titles("newest")[0] == "Zebra basics"
    assert titles("level")[-1] == "Zebra basics"
    assert titles("bogus") == titles("")


def test_student_progress_time_and_attendance(client, app, cohort_id):
    uid = make_user(app, "prog@example.com")
    sp = _q(app, "SELECT id FROM courses WHERE slug = 'python-essentials'", one=True)
    lesson = _q(app, "SELECT l.id FROM lessons l JOIN chapters c ON c.id = l.chapter_id WHERE c.course_id = ? LIMIT 1",
                (sp["id"],), one=True)
    today = utcnow().date().isoformat()
    _x(app, "INSERT INTO lesson_time (user_id, lesson_id, day, seconds) VALUES (?, ?, ?, 5400)", (uid, lesson["id"], today))
    session = _q(app, "SELECT id FROM live_sessions WHERE cohort_id = ? LIMIT 1", (cohort_id,), one=True)
    _x(app, "INSERT INTO attendance (session_id, user_id, status) VALUES (?, ?, 'present')", (session["id"], uid))
    client.login("prog@example.com")
    page = client.get("/dashboard/progress").get_data(as_text=True)
    assert "1.5h" in page and "90 min in the last 7 days" in page
    assert "100%" in page and "1 of 1 sessions" in page and "Attended" in page
