"""Phase 5: RBAC, student directory, account self-service, site settings & CMS, reviews,
waitlists, events, bundles, All-Access, paid certificates, drip content, timed quizzes,
fill-in-the-blank, rubrics & feedback files, attendance & recordings, growth tools."""
import io
import re
import zipfile
from datetime import timedelta

from sumanai import db
from sumanai.lms import grade_quiz, video_embed_url
from sumanai.permissions import has_permission, permission_for
from sumanai.timeutil import utcnow

from .conftest import make_user

PDF = b"%PDF-1.4\n% test file\n"
PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 32
MP4 = b"\x00\x00\x00\x18ftypmp42" + b"\x00" * 64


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


def _admin(client, app, email="boss@example.com"):
    make_user(app, email, role="admin")
    _switch(client, email)


def _pay(client, response):
    """Follow a test-gateway checkout through to payment."""
    loc = response.headers["Location"]
    assert "/checkout/test/" in loc, loc
    return client.post(loc, {"action": "pay"}, follow_redirects=True)


def _last_email(app, to):
    return _q(app, "SELECT * FROM outbox WHERE to_email = ? ORDER BY id DESC LIMIT 1", (to,), one=True)


def _jobs(app, fn, *args):
    with app.test_request_context(base_url="http://localhost"):
        return fn(*args)


# --- Roles & permissions ----------------------------------------------------------------------------

def test_permission_mapping():
    assert permission_for("admin.index") == "dashboard"
    assert permission_for("content_tools.lesson_extras") == "content"
    assert permission_for("grading_tools.rubric") == "grading"
    assert permission_for("events.admin_list") == "live"
    assert permission_for("students.change_role") == "settings"
    assert permission_for("site.admin_email_template") == "comms"
    assert permission_for("site.admin_settings") == "settings"
    assert permission_for("something.new") == "settings"  # unknown pages are locked down
    assert has_permission({"role": "admin"}, "finance") and not has_permission({"role": "instructor"}, "finance")


def test_staff_roles_and_ta_scope(client, app):
    sp, cohort_course = _course(app, "python-essentials"), _course(app, "ai-foundations-live")
    ta = make_user(app, "ta@example.com", role="ta")
    _x(app, "INSERT INTO staff_courses (user_id, course_id) VALUES (?, ?)", (ta, sp["id"]))
    make_user(app, "support@example.com", role="support")
    make_user(app, "writer@example.com", role="content_manager")
    make_user(app, "inst@example.com", role="instructor")

    _switch(client, "ta@example.com")
    assert client.get("/admin/").status_code == 200
    assert client.get(f"/admin/courses/{sp['id']}/submissions").status_code == 200
    assert client.get(f"/admin/courses/{cohort_course['id']}/submissions").status_code == 403
    assert client.get("/admin/orders").status_code == 403
    assert client.get(f"/learn/{sp['slug']}/").status_code == 200   # can see the course they teach
    assert client.get(f"/learn/{cohort_course['slug']}/").status_code == 403

    _switch(client, "support@example.com")
    assert client.get("/admin/students/").status_code == 200
    assert client.get("/admin/orders").status_code == 200
    assert client.get("/admin/site").status_code == 403
    assert client.get(f"/admin/courses/{sp['id']}/extras").status_code == 403

    _switch(client, "writer@example.com")
    assert client.get(f"/admin/courses/{sp['id']}/extras").status_code == 200
    assert client.get("/admin/orders").status_code == 403

    _switch(client, "inst@example.com")
    assert client.get("/admin/events").status_code == 200
    assert client.get("/admin/site").status_code == 403
    assert client.get("/admin/bundles").status_code == 403


def test_role_change_rules(client, app):
    stu = make_user(app, "stu@example.com")
    boss = make_user(app, "boss@example.com", role="admin")
    _switch(client, "boss@example.com")
    sp = _course(app, "python-essentials")
    r = client.post(f"/admin/students/{stu}/role", {"role": "ta", "courses": str(sp["id"])})
    assert r.status_code == 302
    assert _q(app, "SELECT role FROM users WHERE id = ?", (stu,), one=True)["role"] == "ta"
    assert _q(app, "SELECT course_id FROM staff_courses WHERE user_id = ?", (stu,), one=True)["course_id"] == sp["id"]
    assert client.post(f"/admin/students/{boss}/role", {"role": "student"}).status_code == 403  # not on yourself


# --- Student directory ------------------------------------------------------------------------------

def test_student_directory_detail_and_notes(client, app):
    uid = make_user(app, "learner@example.com")
    sp = _course(app, "python-essentials")
    _enroll(app, uid, sp["id"])
    client.login("learner@example.com")  # creates a login record
    _admin(client, app)
    page = client.get("/admin/students/?q=learner").get_data(as_text=True)
    assert "learner@example.com" in page
    client.post(f"/admin/students/{uid}/notes", {"body": "Prefers evening sessions"})
    detail = client.get(f"/admin/students/{uid}").get_data(as_text=True)
    assert "Prefers evening sessions" in detail and "Python Essentials" in detail and "Logged in" in detail


# --- Account self-service ---------------------------------------------------------------------------

def test_change_password_email_and_photo(client, app):
    uid = make_user(app, "me@example.com")
    client.login("me@example.com")
    r = client.post("/dashboard/account/password", {"current_password": "wrong", "new_password": "N3wPassword!x",
                                                     "confirm_password": "N3wPassword!x"}, follow_redirects=True)
    assert "current password isn" in r.get_data(as_text=True)
    client.post("/dashboard/account/password", {"current_password": "Str0ngPassword", "new_password": "N3wPassword!x",
                                                 "confirm_password": "N3wPassword!x"})
    client.post("/account/logout")
    assert client.login("me@example.com", "N3wPassword!x").status_code == 302

    client.post("/dashboard/account/email", {"new_email": "new@example.com", "password": "N3wPassword!x"})
    mail = _last_email(app, "new@example.com")
    link = re.search(r"http://\S+/dashboard/account/email/confirm/\S+", mail["body"]).group(0)
    client.get(link.replace("http://localhost", ""))
    assert _q(app, "SELECT email FROM users WHERE id = ?", (uid,), one=True)["email"] == "new@example.com"

    client.post("/dashboard/account/photo", {"photo": (io.BytesIO(b"not an image"), "me.png")})
    assert _q(app, "SELECT avatar FROM users WHERE id = ?", (uid,), one=True)["avatar"] == ""
    client.post("/dashboard/account/photo", {"photo": (io.BytesIO(PNG), "me.png")})
    avatar = _q(app, "SELECT avatar FROM users WHERE id = ?", (uid,), one=True)["avatar"]
    assert avatar and client.get(f"/media/{avatar}").status_code == 200

    r = client.post("/dashboard/profile", {"first_name": "Me", "last_name": "Too", "timezone": "Asia/Kathmandu",
                                           "country": "NP", "interests": "Foundations of AI", "bio": "Hello"})
    row = _q(app, "SELECT * FROM users WHERE id = ?", (uid,), one=True)
    assert row["country"] == "NP" and row["interests"] == "Foundations of AI" and row["bio"] == "Hello"


# --- Site settings, pages, email templates -------------------------------------------------------------

def test_site_settings_pages_and_email_templates(client, app):
    _admin(client, app)
    r = client.post("/admin/site", {"site_name": "Suman Academy", "support_email": "help@example.com",
                                    "instructor_name": "Suman", "currency": "USD", "default_timezone": "Asia/Kathmandu",
                                    "sub_price_monthly": "19", "sub_price_annual": "0",
                                    "social_github": "https://github.com/example", "ga_measurement_id": "G-ABC123"})
    assert r.status_code == 302
    home = client.get("/").get_data(as_text=True)
    assert "Suman Academy" in home and "https://github.com/example" in home
    assert "$" in client.get("/courses/python-essentials").get_data(as_text=True)
    assert "googletagmanager" not in client.get("/").headers["Content-Security-Policy"]  # no consent yet

    for url in ("/privacy", "/terms", "/cookies", "/robots.txt", "/sitemap.xml", "/admin/integrations",
                "/admin/pages", "/admin/email-templates", "/admin/email-templates/welcome"):
        assert client.get(url).status_code == 200, url
    assert "Privacy Policy" in client.get("/privacy").get_data(as_text=True)
    client.post("/admin/pages/new", {"title": "Refund policy", "body": "# Refunds\nWithin 14 days."})
    assert "Within 14 days" in client.get("/p/refund-policy").get_data(as_text=True)

    client.post("/admin/email-templates/welcome", {"subject": "Hey {first_name}, welcome to {site_name}", "body": "Custom!"})
    client.post("/account/logout")
    client.post("/account/register", {"first_name": "Ana", "last_name": "B", "email": "ana@example.com",
                                      "password": "Str0ngPassword", "password_confirm": "Str0ngPassword",
                                      "timezone": "Europe/London"})
    mail = _last_email(app, "ana@example.com")
    assert mail["subject"] == "Hey Ana, welcome to Suman Academy" and mail["body"].startswith("Custom!")


# --- Reviews & testimonials ----------------------------------------------------------------------

def test_reviews_and_testimonials(client, app):
    sp = _course(app, "python-essentials")
    uid = make_user(app, "rev@example.com")
    make_user(app, "outsider@example.com")
    client.login("outsider@example.com")
    client.post("/courses/python-essentials/review", {"rating": "5", "body": "Spam"})
    assert _q(app, "SELECT COUNT(*) n FROM course_reviews", one=True)["n"] == 0

    _enroll(app, uid, sp["id"])
    _switch(client, "rev@example.com")
    client.post("/courses/python-essentials/review", {"rating": "4", "body": "Clear and practical"})
    page = client.get("/courses/python-essentials").get_data(as_text=True)
    assert "Clear and practical" in page and "4.0 out of 5" in page and '"aggregateRating"' in page

    _admin(client, app)
    client.post("/admin/testimonials", {"quote": "Best course I've taken", "name": "Priya", "role": "Analyst",
                                        "is_published": "1"})
    assert "Best course I&#39;ve taken" in client.get("/").get_data(as_text=True)
    review = _q(app, "SELECT id FROM course_reviews", one=True)
    client.post(f"/admin/reviews/{review['id']}/hide")
    assert "Clear and practical" not in client.get("/courses/python-essentials").get_data(as_text=True)


# --- Waitlists -----------------------------------------------------------------------------------

def test_waitlist_and_notify_me(client, app, cohort_id):
    cohort = _q(app, "SELECT * FROM cohorts WHERE id = ?", (cohort_id,), one=True)
    _x(app, "UPDATE cohorts SET capacity = 1 WHERE id = ?", (cohort_id,))
    first = make_user(app, "first@example.com")
    _enroll(app, first, cohort["course_id"], cohort_id)
    make_user(app, "waiting@example.com")
    client.login("waiting@example.com")
    assert "Join the waitlist" in client.get("/courses/ai-foundations-live").get_data(as_text=True)
    client.post(f"/cohorts/{cohort_id}/waitlist")
    assert _q(app, "SELECT COUNT(*) n FROM waitlist WHERE cohort_id = ?", (cohort_id,), one=True)["n"] == 1
    assert _jobs(app, __import__("sumanai.waitlist", fromlist=["x"]).notify_open_seats) == 0  # still full

    _x(app, "UPDATE enrollments SET status = 'cancelled' WHERE user_id = ?", (first,))
    from sumanai.waitlist import notify_open_seats
    assert _jobs(app, notify_open_seats) == 1
    assert "seat just opened" in _last_email(app, "waiting@example.com")["subject"]
    assert _jobs(app, notify_open_seats) == 0  # only once

    # Course with no upcoming cohort: "notify me", then a new cohort is announced.
    sp = _course(app, "python-essentials")
    client.post(f"/courses/{cohort['course_id']}/notify-me")
    _admin(client, app)
    r = client.post(f"/admin/courses/{cohort['course_id']}/cohorts/new", {
        "name": "Autumn cohort", "start_date": (utcnow() + timedelta(days=40)).date().isoformat(),
        "end_date": (utcnow() + timedelta(days=80)).date().isoformat(), "capacity": "20", "price": "100", "status": "open"})
    assert r.status_code == 302, r.get_data(as_text=True)[:500]
    assert "New dates" in _q(app, "SELECT title FROM notifications ORDER BY id DESC LIMIT 1", one=True)["title"]
    assert sp  # (self-paced course untouched)


# --- Events ------------------------------------------------------------------------------------

def _event(client, **over):
    start = utcnow() + timedelta(days=3)
    data = {"title": "Intro to LLMs webinar", "kind": "webinar", "summary": "Live demo", "description": "All welcome",
            "starts_at": start.strftime("%Y-%m-%dT%H:%M"), "ends_at": (start + timedelta(hours=1)).strftime("%Y-%m-%dT%H:%M"),
            "price": "0", "capacity": "", "zoom_url": "https://zoom.us/j/123", "status": "published"}
    data.update(over)
    return client.post("/admin/events/new", data)


def test_free_event_registration_ics_and_reminders(client, app):
    _admin(client, app)
    assert _event(client).status_code == 302
    event = _q(app, "SELECT * FROM events", one=True)
    make_user(app, "att@example.com")
    _switch(client, "att@example.com")
    page = client.get(f"/events/{event['slug']}").get_data(as_text=True)
    assert '"@type": "Event"' in page and "zoom.us/j/123" not in page  # link hidden until registered
    client.post(f"/events/{event['slug']}/register")
    assert "zoom.us/j/123" in client.get(f"/events/{event['slug']}").get_data(as_text=True)
    assert "registered" in _last_email(app, "att@example.com")["subject"]
    ics = client.get(f"/events/{event['slug']}/calendar.ics")
    assert ics.mimetype == "text/calendar" and b"BEGIN:VEVENT" in ics.data

    from sumanai.events import send_event_reminders
    assert _jobs(app, send_event_reminders, utcnow() + timedelta(days=2, hours=1)) == 1   # 24h window
    assert _jobs(app, send_event_reminders, utcnow() + timedelta(days=2, hours=1)) == 0   # once
    assert "Starting soon" in _last_email(app, "att@example.com")["subject"]
    _admin(client, app, "boss2@example.com")
    assert "att@example.com" in client.get(f"/admin/events/{event['id']}/attendees").get_data(as_text=True)
    assert client.get(f"/admin/events/{event['id']}/attendees?format=csv").mimetype == "text/csv"


def test_paid_event_and_capacity(client, app):
    _admin(client, app)
    _event(client, title="Bootcamp", kind="bootcamp", price="50", capacity="1")
    event = _q(app, "SELECT * FROM events", one=True)
    make_user(app, "buyer@example.com")
    _switch(client, "buyer@example.com")
    r = _pay(client, client.post(f"/events/{event['slug']}/register"))
    assert r.status_code == 200
    assert _q(app, "SELECT COUNT(*) n FROM event_registrations WHERE status = 'active'", one=True)["n"] == 1
    assert _q(app, "SELECT kind, status FROM orders", one=True)["kind"] == "event"
    make_user(app, "late@example.com")
    _switch(client, "late@example.com")
    r = client.post(f"/events/{event['slug']}/register", follow_redirects=True)
    assert "full" in r.get_data(as_text=True)


# --- Bundles, All-Access, paid certificates ---------------------------------------------------------

def test_bundle_purchase_and_refund(client, app, cohort_id):
    sp, live = _course(app, "python-essentials"), _course(app, "ai-foundations-live")
    _admin(client, app)
    r = client.post("/admin/bundles/new", {"title": "AI starter path", "price": "150", f"course_{sp['id']}": "1",
                                           f"course_{live['id']}": "1", f"cohort_{live['id']}": str(cohort_id),
                                           "is_published": "1"})
    assert r.status_code == 302
    assert "AI starter path" in client.get("/courses/python-essentials").get_data(as_text=True)
    uid = make_user(app, "bundle@example.com")
    _switch(client, "bundle@example.com")
    _pay(client, client.post("/bundles/ai-starter-path/buy"))
    rows = _q(app, "SELECT course_id, cohort_id, status FROM enrollments WHERE user_id = ? ORDER BY course_id", (uid,))
    assert {(r["course_id"], r["cohort_id"]) for r in rows} == {(sp["id"], None), (live["id"], cohort_id)}

    order = _q(app, "SELECT * FROM orders WHERE kind = 'bundle'", one=True)
    _admin(client, app, "boss2@example.com")
    client.post(f"/admin/orders/{order['id']}/refund")
    assert all(r["status"] == "cancelled" for r in _q(app, "SELECT status FROM enrollments WHERE user_id = ?", (uid,)))


def test_all_access_subscription(client, app):
    _x(app, "INSERT INTO site_settings (key, value) VALUES ('sub_price_monthly', '1900')")
    sp = _course(app, "python-essentials")
    uid = make_user(app, "sub@example.com")
    client.login("sub@example.com")
    assert client.get(f"/learn/{sp['slug']}/").status_code == 403
    assert "£19" in client.get("/all-access").get_data(as_text=True)
    _pay(client, client.post("/all-access/subscribe", {"plan": "monthly"}))
    sub = _q(app, "SELECT * FROM subscriptions WHERE user_id = ?", (uid,), one=True)
    assert sub["status"] == "active"
    assert client.get(f"/learn/{sp['slug']}/").status_code == 200
    assert client.get("/learn/ai-foundations-live/").status_code == 403   # live cohorts aren't included

    client.post("/all-access/cancel")
    assert client.get(f"/learn/{sp['slug']}/").status_code == 200      # until the period ends
    _x(app, "UPDATE subscriptions SET current_period_end = ? WHERE id = ?",
       ((utcnow() - timedelta(days=1)).isoformat(timespec="seconds"), sub["id"]))
    from sumanai.subscriptions import expire_lapsed
    assert _jobs(app, expire_lapsed) == 1
    assert client.get(f"/learn/{sp['slug']}/").status_code == 403


def test_paid_certificate(client, app, monkeypatch):
    sp = _course(app, "python-essentials")
    _x(app, "UPDATE courses SET certificate_price_pence = 1500 WHERE id = ?", (sp["id"],))
    uid = make_user(app, "cert@example.com")
    _enroll(app, uid, sp["id"])
    from sumanai import certificates
    monkeypatch.setattr(certificates, "completion", lambda u, c: {"eligible": True})
    client.login("cert@example.com")
    r = client.post(f"/learn/{sp['slug']}/certificate")
    assert "/checkout/test/" in r.headers["Location"]
    assert _q(app, "SELECT COUNT(*) n FROM certificates", one=True)["n"] == 0
    _pay(client, r)
    cert = _q(app, "SELECT * FROM certificates WHERE user_id = ?", (uid,), one=True)
    assert cert and cert["order_id"]
    r = client.post(f"/learn/{sp['slug']}/certificate")   # already earned: no second charge
    assert r.headers["Location"].endswith(f"/certificates/{cert['code']}")


# --- Content: drip, resources, video, reorder ---------------------------------------------------------

def test_drip_release_and_notices(client, app):
    sp = _course(app, "python-essentials")
    lessons = _q(app, "SELECT l.* FROM lessons l JOIN chapters c ON c.id = l.chapter_id WHERE c.course_id = ? "
                      "ORDER BY c.position, l.position", (sp["id"],))
    locked = lessons[1]
    _x(app, "UPDATE lessons SET release_days = 3 WHERE id = ?", (locked["id"],))
    uid = make_user(app, "drip@example.com")
    _enroll(app, uid, sp["id"])
    client.login("drip@example.com")
    page = client.get(f"/learn/{sp['slug']}/lessons/{locked['id']}").get_data(as_text=True)
    assert "This lesson unlocks" in page
    assert client.post(f"/learn/{sp['slug']}/lessons/{locked['id']}/complete").status_code == 403

    _x(app, "UPDATE enrollments SET created_at = ? WHERE user_id = ?",
       ((utcnow() - timedelta(days=4)).isoformat(timespec="seconds"), uid))
    assert "This lesson unlocks" not in client.get(f"/learn/{sp['slug']}/lessons/{locked['id']}").get_data(as_text=True)
    from sumanai.jobs import send_drip_notices
    assert _jobs(app, send_drip_notices) == 1
    assert _jobs(app, send_drip_notices) == 0


def test_lesson_resources_video_and_reorder(client, app):
    sp = _course(app, "python-essentials")
    lesson = _q(app, "SELECT l.* FROM lessons l JOIN chapters c ON c.id = l.chapter_id WHERE c.course_id = ? LIMIT 1",
                (sp["id"],), one=True)
    _admin(client, app)
    client.post(f"/admin/lessons/{lesson['id']}/extras", {"action": "resource", "title": "Slides",
                                                           "file": (io.BytesIO(PDF), "slides.pdf")})
    client.post(f"/admin/lessons/{lesson['id']}/extras", {"action": "video", "video": (io.BytesIO(MP4), "intro.mp4")})
    res = _q(app, "SELECT * FROM lesson_resources", one=True)
    assert res["title"] == "Slides"
    assert _q(app, "SELECT video_file FROM lessons WHERE id = ?", (lesson["id"],), one=True)["video_file"]

    uid = make_user(app, "res@example.com")
    _switch(client, "res@example.com")
    assert client.get(f"/learn/{sp['slug']}/resources/{res['id']}").status_code == 403  # not enrolled yet
    _enroll(app, uid, sp["id"])
    page = client.get(f"/learn/{sp['slug']}/lessons/{lesson['id']}").get_data(as_text=True)
    assert "Slides" in page and "<video" in page and "data-heartbeat" in page
    assert client.get(f"/learn/{sp['slug']}/resources/{res['id']}").data == PDF
    video = client.get(f"/learn/{sp['slug']}/lessons/{lesson['id']}/video", headers={"Range": "bytes=0-9"})
    assert video.status_code == 206 and len(video.data) == 10
    client.post(f"/learn/{sp['slug']}/lessons/{lesson['id']}/time", {"seconds": "45"})
    client.post(f"/learn/{sp['slug']}/lessons/{lesson['id']}/time", {"seconds": "9999"})  # capped
    assert _q(app, "SELECT seconds FROM lesson_time WHERE user_id = ?", (uid,), one=True)["seconds"] == 45 + 120

    _admin(client, app, "boss2@example.com")
    chapters = [r["id"] for r in _q(app, "SELECT id FROM chapters WHERE course_id = ? ORDER BY position, id", (sp["id"],))]
    r = client.post(f"/admin/courses/{sp['id']}/reorder?kind=chapters", {"order": ",".join(map(str, reversed(chapters)))})
    assert r.get_json()["ok"]
    assert [r["id"] for r in _q(app, "SELECT id FROM chapters WHERE course_id = ? ORDER BY position", (sp["id"],))] == chapters[::-1]
    assert client.post(f"/admin/courses/{sp['id']}/reorder?kind=chapters", {"order": str(chapters[0])}).status_code == 409


def test_video_embeds():
    assert video_embed_url("https://vimeo.com/123456789/abcdef1234") == "https://player.vimeo.com/video/123456789?h=abcdef1234"
    assert video_embed_url("https://player.vimeo.com/video/123456789?h=abc123ff") == "https://player.vimeo.com/video/123456789?h=abc123ff"
    assert video_embed_url("https://acme.wistia.com/medias/abc123xyz") == "https://fast.wistia.net/embed/iframe/abc123xyz"
    assert video_embed_url("https://example.com/video") is None


# --- Quizzes: fill in the blank, timer, override --------------------------------------------------------

def test_fill_blank_grading():
    q = {"id": 1, "kind": "fill_blank", "answer": "mutable|changeable", "points": 2}
    assert grade_quiz([q], {"1": "  Mutable "})[0] == 2
    assert grade_quiz([q], {"1": "immutable"})[0] == 0


def test_timed_quiz_and_score_override(client, app):
    sp = _course(app, "python-essentials")
    quiz = _q(app, "SELECT * FROM quizzes WHERE course_id = ? LIMIT 1", (sp["id"],), one=True)
    _admin(client, app)
    client.post(f"/admin/quizzes/{quiz['id']}/questions", {"kind": "fill_blank", "prompt": "Lists are ___ in Python.",
                                                            "accepted_blank": "mutable", "points": "1"})
    client.post(f"/admin/quizzes/{quiz['id']}/settings", {"time_limit_minutes": "5", "lesson_id": ""})
    assert _q(app, "SELECT COUNT(*) n FROM quiz_questions WHERE quiz_id = ? AND kind = 'fill_blank'", (quiz["id"],), one=True)["n"] == 1

    uid = make_user(app, "quiz@example.com")
    _enroll(app, uid, sp["id"])
    _switch(client, "quiz@example.com")
    url = f"/learn/{sp['slug']}/quizzes/{quiz['id']}"
    assert "Start the quiz" in client.get(url).get_data(as_text=True)
    client.post(url, {"q1": "x"})  # submitting without starting is refused
    assert _q(app, "SELECT COUNT(*) n FROM quiz_attempts", one=True)["n"] == 0
    client.post(url, {"start": "1"})
    assert "Time left" in client.get(url).get_data(as_text=True)
    _x(app, "UPDATE quiz_sessions SET started_at = ?", ((utcnow() - timedelta(minutes=30)).isoformat(timespec="seconds"),))
    questions = _q(app, "SELECT * FROM quiz_questions WHERE quiz_id = ?", (quiz["id"],))
    client.post(url, {f"q{q['id']}": "mutable" for q in questions})
    attempt = _q(app, "SELECT * FROM quiz_attempts", one=True)
    assert attempt["timed_out"] == 1 and attempt["score"] == 0

    _admin(client, app, "boss2@example.com")
    assert client.get(f"/admin/quiz-attempts/{attempt['id']}").status_code == 200
    client.post(f"/admin/quiz-attempts/{attempt['id']}", {"score": str(attempt["max_score"]), "note": "Network issue"})
    after = _q(app, "SELECT * FROM quiz_attempts WHERE id = ?", (attempt["id"],), one=True)
    assert after["score"] == attempt["max_score"] and after["auto_score"] == 0 and after["passed"] == 1


# --- Grading: rubric, feedback file, ZIP -----------------------------------------------------------

def test_rubric_feedback_file_and_zip(client, app):
    live = _course(app, "ai-foundations-live")
    a = _q(app, "SELECT * FROM assignments WHERE course_id = ? LIMIT 1", (live["id"],), one=True)
    uid = make_user(app, "sub2@example.com")
    _enroll(app, uid, live["id"], _q(app, "SELECT id FROM cohorts LIMIT 1", one=True)["id"])
    client.login("sub2@example.com")
    ext = a["allowed_types"].split(",")[0]
    client.post(f"/learn/{live['slug']}/assignments/{a['id']}", {"file": (io.BytesIO(PDF), f"work.{ext}")})
    sub = _q(app, "SELECT * FROM submissions", one=True)

    _admin(client, app)
    client.post(f"/admin/assignments/{a['id']}/rubric", {"title": "Correctness", "max_points": "6"})
    client.post(f"/admin/assignments/{a['id']}/rubric", {"title": "Clarity", "max_points": "4"})
    crit = _q(app, "SELECT * FROM rubric_criteria ORDER BY id")
    r = client.post(f"/admin/submissions/{sub['id']}", {"grade": "0", f"criterion_{crit[0]['id']}": "5",
                                                        f"criterion_{crit[1]['id']}": "3", "feedback": "Nice",
                                                        "feedback_file": (io.BytesIO(PDF), "notes.pdf")})
    assert r.status_code == 302
    graded = _q(app, "SELECT * FROM submissions WHERE id = ?", (sub["id"],), one=True)
    assert graded["grade"] == 8 and graded["feedback_file_name"] == "notes.pdf"
    z = client.get(f"/admin/courses/{live['id']}/submissions.zip?status=all")
    assert z.mimetype == "application/zip" and len(zipfile.ZipFile(io.BytesIO(z.data)).namelist()) == 1
    assert client.get(f"/admin/courses/{live['id']}/submissions?status=all&student=sub2").status_code == 200

    _switch(client, "sub2@example.com")
    page = client.get(f"/learn/{live['slug']}/assignments/{a['id']}").get_data(as_text=True)
    assert "Correctness" in page and "notes.pdf" in page
    assert client.get(f"/learn/{live['slug']}/assignments/{a['id']}/feedback-file").data == PDF


# --- Live: attendance, Zoom import, recordings, calendar ------------------------------------------------

class FakeZoom:
    def __init__(self):
        self.created = []

    def create_meeting(self, topic, starts_at, minutes, agenda=""):
        self.created.append(topic)
        return {"id": "999", "join_url": "https://zoom.us/j/999"}

    def participants(self, meeting_id):
        return [{"email": "zoomer@example.com", "name": "Z", "minutes": 55}]

    def start_url(self, meeting_id):
        return "https://zoom.us/s/999?zak=host"


def test_attendance_zoom_import_recording_and_calendar(client, app, cohort_id):
    app.config["ZOOM_CLIENT"] = FakeZoom()
    session = _q(app, "SELECT * FROM live_sessions WHERE cohort_id = ? ORDER BY starts_at LIMIT 1", (cohort_id,), one=True)
    _x(app, "UPDATE live_sessions SET zoom_meeting_id = '999', starts_at = ?, ends_at = ? WHERE id = ?",
       ((utcnow() - timedelta(hours=2)).isoformat(timespec="seconds"),
        (utcnow() - timedelta(hours=1)).isoformat(timespec="seconds"), session["id"]))
    course_id = _q(app, "SELECT course_id FROM cohorts WHERE id = ?", (cohort_id,), one=True)["course_id"]
    zoomer, absent = make_user(app, "zoomer@example.com"), make_user(app, "absent@example.com")
    _enroll(app, zoomer, course_id, cohort_id)
    _enroll(app, absent, course_id, cohort_id)
    _admin(client, app)
    client.post(f"/admin/sessions/{session['id']}/attendance/zoom")
    att = {r["user_id"]: r["status"] for r in _q(app, "SELECT * FROM attendance")}
    assert att == {zoomer: "present", absent: "absent"}
    client.post(f"/admin/sessions/{session['id']}/attendance", {f"status_{absent}": "late", f"status_{zoomer}": "present"})
    assert _q(app, "SELECT status FROM attendance WHERE user_id = ?", (absent,), one=True)["status"] == "late"
    assert client.post(f"/admin/sessions/{session['id']}/start").headers["Location"].startswith("https://zoom.us/s/999")

    client.post(f"/admin/sessions/{session['id']}/recording", {"action": "upload", "recording": (io.BytesIO(MP4), "rec.mp4")})
    assert client.get("/admin/calendar").status_code == 200
    _switch(client, "zoomer@example.com")
    assert client.get(f"/dashboard/sessions/{session['id']}/recording").status_code == 200
    assert f"/dashboard/sessions/{session['id']}/recording" in client.get(f"/dashboard/cohorts/{cohort_id}").get_data(as_text=True)
    _admin(client, app, "boss2@example.com")
    client.post(f"/admin/sessions/{session['id']}/recording", {"action": "toggle"})
    _switch(client, "zoomer@example.com")
    assert client.get(f"/dashboard/sessions/{session['id']}/recording").status_code == 404
    make_user(app, "stranger@example.com")
    _switch(client, "stranger@example.com")
    assert client.get(f"/dashboard/sessions/{session['id']}/recording").status_code == 403


# --- Growth: lead magnets, sequences, segments, interest alerts ----------------------------------------

def test_lead_magnet_flow(client, app):
    _admin(client, app)
    client.post("/admin/lead-magnets", {"title": "Python cheat sheet", "description": "One page",
                                        "file": (io.BytesIO(PDF), "cheatsheet.pdf")})
    client.post("/account/logout")
    assert "Python cheat sheet" in client.get("/free").get_data(as_text=True)
    client.post("/free/python-cheat-sheet", {"email": "lead@example.com", "first_name": "Lee", "subscribe": "1"})
    mail = _last_email(app, "lead@example.com")
    link = re.search(r"http://\S+/free/download/\S+", mail["body"]).group(0)
    assert client.get(link.replace("http://localhost", "")).data == PDF
    sub = _q(app, "SELECT * FROM subscribers WHERE email = 'lead@example.com'", one=True)
    assert sub["source"] == "lead:python-cheat-sheet"
    assert client.get("/free/download/bogus").status_code == 302


def test_sequences_segments_and_course_alerts(client, app):
    _admin(client, app)
    client.post("/admin/sequences", {"audience": "subscriber", "day_offset": "0", "subject": "Welcome aboard",
                                     "body": "Hi {first_name}!", "is_active": "1"})
    with app.app_context():
        from sumanai.marketing import subscribe
        subscribe("seq@example.com", "Sam", None, "footer")
    from sumanai.growth import announce_courses, run_sequences, segment_emails
    assert _jobs(app, run_sequences) == 1 and _jobs(app, run_sequences) == 0
    mail = _last_email(app, "seq@example.com")
    assert mail["subject"] == "Welcome aboard" and "Hi Sam!" in mail["body"] and "Unsubscribe" in mail["body"]

    uid = make_user(app, "fan@example.com")
    _x(app, "UPDATE users SET interests = 'Robotics' WHERE id = ?", (uid,))
    with app.app_context():
        from sumanai.marketing import subscribe
        subscribe("fan@example.com", "Fan", uid, "profile")
        assert segment_emails("interest:Robotics") == ["fan@example.com"]
        assert set(segment_emails("all")) == {"seq@example.com", "fan@example.com"}
        assert segment_emails("students") == []
    now = utcnow().isoformat(timespec="seconds")
    _x(app, "INSERT INTO courses (slug, title, summary, topic, course_type, is_published, created_at, updated_at) "
            "VALUES ('robots', 'Build a robot', 'Hands on', 'Robotics', 'self_paced', 1, ?, ?)", (now, now))
    assert _jobs(app, announce_courses) == 1 and _jobs(app, announce_courses) == 0
    assert "New course: Build a robot" == _last_email(app, "fan@example.com")["subject"]


def test_newsletter_segment_send(client, app):
    with app.app_context():
        from sumanai.marketing import subscribe
        subscribe("a@example.com", "A", None, "footer")
        subscribe("b@example.com", "B", None, "footer")
    sp = _course(app, "python-essentials")
    uid = make_user(app, "a@example.com")
    _x(app, "UPDATE subscribers SET user_id = ? WHERE email = 'a@example.com'", (uid,))
    _enroll(app, uid, sp["id"])
    _admin(client, app)
    client.post("/admin/newsletter", {"subject": "Students only", "body": "Hello", "action": "send",
                                      "segment": f"course:{sp['id']}"})
    sent = [r["to_email"] for r in _q(app, "SELECT to_email FROM outbox WHERE subject = 'Students only'")]
    assert sent == ["a@example.com"]


# --- Security headers, consent-gated analytics, modal notices, pages render -----------------------------

def test_csp_and_consent_gated_analytics(client, app):
    _x(app, "INSERT INTO site_settings (key, value) VALUES ('ga_measurement_id', 'G-TEST123')")
    r = client.get("/")
    assert "fast.wistia.net" in r.headers["Content-Security-Policy"]
    assert "data-ga-id" not in r.get_data(as_text=True) and "cookie-banner" in r.get_data(as_text=True)
    client.post("/privacy/cookies", {"choice": "accept", "next": "/"})
    r = client.get("/")
    assert 'data-ga-id="G-TEST123"' in r.get_data(as_text=True)
    assert "googletagmanager.com" in r.headers["Content-Security-Policy"]


def test_modal_notice(client, app):
    _admin(client, app)
    client.post("/admin/notices", {"message": "Spring sale!", "style": "info", "display": "modal", "is_active": "1"})
    page = client.get("/").get_data(as_text=True)
    assert "data-notice-modal" in page and "Spring sale!" in page


def test_phase5_admin_pages_render(client, app, cohort_id):
    sp, live = _course(app, "python-essentials"), _course(app, "ai-foundations-live")
    lesson = _q(app, "SELECT l.id FROM lessons l JOIN chapters c ON c.id = l.chapter_id WHERE c.course_id = ? LIMIT 1",
                (sp["id"],), one=True)
    assignment = _q(app, "SELECT id FROM assignments LIMIT 1", one=True)
    session = _q(app, "SELECT id FROM live_sessions LIMIT 1", one=True)
    _admin(client, app)
    _event(client)
    urls = ["/admin/", "/admin/students/", "/admin/site", "/admin/integrations", "/admin/pages", "/admin/pages/privacy",
            "/admin/email-templates", "/admin/email-templates/enrollment", "/admin/reviews", "/admin/testimonials",
            "/admin/events", "/admin/events/new", "/admin/bundles", "/admin/bundles/new", "/admin/subscriptions",
            "/admin/lead-magnets", "/admin/sequences", "/admin/calendar", "/admin/calendar?month=2030-1",
            f"/admin/courses/{sp['id']}/extras", f"/admin/lessons/{lesson['id']}/extras",
            f"/admin/assignments/{assignment['id']}/rubric", f"/admin/sessions/{session['id']}/attendance",
            f"/admin/courses/{sp['id']}", f"/admin/cohorts/{cohort_id}", "/admin/newsletter", "/admin/analytics",
            "/admin/notices", "/events", "/all-access", "/bundles", "/free", "/about", "/contact", "/courses/ai-foundations-live",
            "/dashboard/profile", f"/admin/quizzes/{_q(app, 'SELECT id FROM quizzes LIMIT 1', one=True)['id']}"]
    for url in urls:
        r = client.get(url)
        assert r.status_code == 200, (url, r.status_code)
    event = _q(app, "SELECT * FROM events", one=True)
    assert client.get(f"/admin/events/{event['id']}/edit").status_code == 200
    assert client.get(f"/events/{event['slug']}").status_code == 200
    assert live
