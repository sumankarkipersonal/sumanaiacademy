import io
import sqlite3
from datetime import date, timedelta

from sumanai import create_app, db
from sumanai.config import TestConfig
from sumanai.jobs import send_live_class_reminders
from sumanai.lms import grade_quiz, render_markdown, video_embed_url
from sumanai.mailer import deliver_pending
from sumanai.scheduling import generate_occurrences
from sumanai.timeutil import utcnow

from .conftest import make_user


def _course(app, slug):
    with app.app_context():
        return db.query("SELECT * FROM courses WHERE slug = ?", (slug,), one=True)


def _enroll(app, uid, course_id, cohort_id=None):
    with app.app_context():
        db.execute("INSERT INTO enrollments (user_id, course_id, cohort_id, source, created_at) VALUES (?, ?, ?, 'manual', ?)",
                   (uid, course_id, cohort_id, utcnow().isoformat(timespec="seconds")))


# --- Migrations -----------------------------------------------------------------------

def test_phase1_database_upgrades_in_place(tmp_path):
    path = tmp_path / "phase1.sqlite3"
    conn = sqlite3.connect(path)
    conn.executescript((db.MIGRATIONS_DIR / "0001_initial.sql").read_text())
    conn.executescript("""
        INSERT INTO users (id, first_name, last_name, email, password_hash, created_at) VALUES (1, 'A', 'B', 'a@b.co', 'x', 'now');
        INSERT INTO courses (id, slug, title, created_at, updated_at) VALUES (1, 'c', 'C', 'now', 'now');
        INSERT INTO cohorts (id, course_id, name, start_date, end_date, capacity, price_pence, created_at) VALUES (1, 1, 'K', '2030-01-01', '2030-02-01', 5, 100, 'now');
        INSERT INTO orders (id, user_id, cohort_id, amount_pence, currency, gateway, status, created_at) VALUES (1, 1, 1, 100, 'GBP', 'test', 'paid', 'now');
        INSERT INTO enrollments (id, user_id, cohort_id, order_id, created_at) VALUES (1, 1, 1, 1, 'now');
        INSERT INTO outbox (to_email, subject, body, created_at) VALUES ('a@b.co', 's', 'b', 'now');
    """)
    conn.commit()
    conn.close()
    app = create_app(TestConfig, DATABASE=str(path))
    with app.app_context():
        assert db.init_db() == ["0002_phase2", "0003_phase3", "0004_phase4", "0005_phase5", "0006_phase6", "0007_hardening", "0008_account_erasure"]
        assert db.init_db() == []  # idempotent
        e = db.query("SELECT * FROM enrollments", one=True)
        o = db.query("SELECT * FROM orders", one=True)
        assert (e["course_id"], e["cohort_id"], e["order_id"]) == (1, 1, 1)
        assert (o["course_id"], o["status"]) == (1, "paid")
        # Old log-only emails must never be sent retroactively.
        assert db.query("SELECT COUNT(*) n FROM outbox WHERE sent_at IS NULL", one=True)["n"] == 0


# --- Self-paced purchase & player -------------------------------------------------------------

def test_self_paced_purchase_and_learning(client, app):
    course = _course(app, "python-essentials")
    make_user(app, "sp@example.com")
    client.login("sp@example.com")
    page = client.get("/courses/python-essentials").get_data(as_text=True)
    assert "Self-Paced Learning" in page and "About 8 hours" in page and "£49" in page

    checkout = client.post(f"/courses/{course['id']}/enroll").headers["Location"]
    r = client.post(checkout, {"action": "pay"}, follow_redirects=True)
    assert "You're in!" in r.get_data(as_text=True) and "/learn/python-essentials/" in r.get_data(as_text=True)
    with app.app_context():
        e = db.query("SELECT * FROM enrollments WHERE course_id = ?", (course["id"],), one=True)
        assert e["cohort_id"] is None and e["status"] == "active"
        lessons = db.query("SELECT l.id FROM lessons l JOIN chapters c ON c.id = l.chapter_id WHERE c.course_id = ? "
                           "ORDER BY c.position, l.position", (course["id"],))

    overview = client.get("/learn/python-essentials/").get_data(as_text=True)
    assert "Start first lesson" in overview and "0%" in overview
    first, second = lessons[0]["id"], lessons[1]["id"]
    lesson_page = client.get(f"/learn/python-essentials/lessons/{first}").get_data(as_text=True)
    assert "<pre><code" in lesson_page  # markdown code block rendered
    r = client.post(f"/learn/python-essentials/lessons/{first}/complete", {"next_id": second})
    assert r.headers["Location"].endswith(f"/lessons/{second}")
    client.post(f"/learn/python-essentials/lessons/{first}/complete", {})  # idempotent
    dash = client.get("/dashboard/").get_data(as_text=True)
    assert "33% complete" in dash and "Continue learning" in dash
    # Can't buy it twice.
    r = client.post(f"/courses/{course['id']}/enroll")
    assert "/learn/python-essentials/" in r.headers["Location"]


def test_player_requires_enrollment_but_preview_is_public(client, app):
    course = _course(app, "python-essentials")
    with app.app_context():
        preview = db.query("SELECT l.id FROM lessons l JOIN chapters c ON c.id = l.chapter_id WHERE c.course_id = ? AND l.is_preview = 1",
                           (course["id"],), one=True)["id"]
        locked = db.query("SELECT l.id FROM lessons l JOIN chapters c ON c.id = l.chapter_id WHERE c.course_id = ? AND l.is_preview = 0",
                          (course["id"],), one=True)["id"]
    assert "free preview" in client.get(f"/learn/python-essentials/lessons/{preview}").get_data(as_text=True)
    assert client.get(f"/learn/python-essentials/lessons/{locked}").status_code == 302  # to login
    make_user(app, "nope@example.com")
    client.login("nope@example.com")
    assert client.get(f"/learn/python-essentials/lessons/{locked}").status_code == 403
    assert client.get("/learn/python-essentials/").status_code == 403
    # Lesson ids from another course don't leak through this course's URL.
    other = _course(app, "ai-foundations-live")
    with app.app_context():
        foreign = db.query("SELECT l.id FROM lessons l JOIN chapters c ON c.id = l.chapter_id WHERE c.course_id = ?",
                           (other["id"],), one=True)["id"]
    assert client.get(f"/learn/python-essentials/lessons/{foreign}").status_code == 404


# --- Quizzes ------------------------------------------------------------------------------

def test_grade_quiz_unit():
    qs = [{"id": 1, "kind": "mcq", "answer": "1", "points": 2},
          {"id": 2, "kind": "true_false", "answer": "true", "points": 1},
          {"id": 3, "kind": "short_answer", "answer": "head|df.head()", "points": 1}]
    score, max_score, res = grade_quiz(qs, {"1": "1", "2": "false", "3": "  DF.Head()  "})
    assert (score, max_score) == (3, 4) and res == {1: True, 2: False, 3: True}
    assert grade_quiz(qs, {})[0] == 0


def test_quiz_attempts_limit_and_answer_reveal(client, app):
    course = _course(app, "ai-foundations-live")
    uid = make_user(app, "q@example.com")
    _enroll(app, uid, course["id"], 1)
    client.login("q@example.com")
    with app.app_context():
        quiz = db.query("SELECT * FROM quizzes WHERE course_id = ?", (course["id"],), one=True)
        qs = db.query("SELECT * FROM quiz_questions WHERE quiz_id = ? ORDER BY position", (quiz["id"],))
    url = f"/learn/ai-foundations-live/quizzes/{quiz['id']}"
    wrong = {f"q{q['id']}": "0" if q["kind"] == "mcq" else "false" if q["kind"] == "true_false" else "tail" for q in qs}
    r = client.post(url, wrong, follow_redirects=True).get_data(as_text=True)
    assert "0 / 3" in r and "Try again" in r and "Correct answer:" not in r  # no reveal yet
    client.post(url, wrong)
    r = client.post(url, wrong, follow_redirects=True).get_data(as_text=True)
    assert "Correct answer:" in r and "Try again" not in r  # out of attempts → reveal
    r = client.post(url, wrong, follow_redirects=True).get_data(as_text=True)
    assert "used all attempts" in r
    with app.app_context():
        assert db.query("SELECT COUNT(*) n FROM quiz_attempts WHERE user_id = ?", (uid,), one=True)["n"] == 3


def test_quiz_pass(client, app):
    course = _course(app, "ai-foundations-live")
    uid = make_user(app, "pass@example.com")
    _enroll(app, uid, course["id"], 1)
    client.login("pass@example.com")
    with app.app_context():
        quiz = db.query("SELECT * FROM quizzes WHERE course_id = ?", (course["id"],), one=True)
        qs = db.query("SELECT * FROM quiz_questions WHERE quiz_id = ?", (quiz["id"],))
    right = {f"q{q['id']}": q["answer"].split("|")[0] for q in qs}
    r = client.post(f"/learn/ai-foundations-live/quizzes/{quiz['id']}", right, follow_redirects=True).get_data(as_text=True)
    assert "3 / 3" in r and "Passed" in r
    assert "Passed" in client.get("/learn/ai-foundations-live/grades").get_data(as_text=True)


# --- Assignments ------------------------------------------------------------------------------

def test_assignment_submit_grade_feedback(client, app):
    course = _course(app, "ai-foundations-live")
    uid = make_user(app, "stu@example.com")
    make_user(app, "other@example.com")
    make_user(app, "suman@example.com", role="admin")
    _enroll(app, uid, course["id"], 1)
    with app.app_context():
        a = db.query("SELECT * FROM assignments WHERE course_id = ?", (course["id"],), one=True)
        db.execute("UPDATE assignments SET due_at = '2020-01-01T00:00:00+00:00', due_days = NULL WHERE id = ?", (a["id"],))
    url = f"/learn/ai-foundations-live/assignments/{a['id']}"
    client.login("stu@example.com")
    assert "Overdue" in client.get(url).get_data(as_text=True)
    client.post(url, {"file": (io.BytesIO(b"evil"), "x.exe")}, content_type="multipart/form-data")
    r = client.post(url, {"file": (io.BytesIO(b'{"cells": []}'), "work.ipynb")}, content_type="multipart/form-data",
                    follow_redirects=True).get_data(as_text=True)
    assert "late" in r.lower() and "work.ipynb" in r
    with app.app_context():
        sub = db.query("SELECT * FROM submissions WHERE user_id = ?", (uid,), one=True)
    assert sub["is_late"] == 1 and sub["original_name"] == "work.ipynb"
    assert client.get(f"{url}/my-submission").data == b'{"cells": []}'

    client.post("/account/logout")
    client.login("other@example.com")
    assert client.get(f"{url}/my-submission").status_code == 403

    client.post("/account/logout")
    client.login("suman@example.com")
    assert "stu@example.com" in client.get(f"/admin/courses/{course['id']}/submissions").get_data(as_text=True)
    assert "between 0 and 100" in client.post(f"/admin/submissions/{sub['id']}", {"grade": "150"}).get_data(as_text=True)
    client.post(f"/admin/submissions/{sub['id']}", {"grade": "88", "feedback": "Great **groupby**!", "notify": "1"})
    with app.app_context():
        assert db.query("SELECT grade FROM submissions WHERE id = ?", (sub["id"],), one=True)["grade"] == 88
        assert db.query("SELECT COUNT(*) n FROM outbox WHERE to_email = 'stu@example.com' AND subject LIKE 'Graded:%'", one=True)["n"] == 1

    client.post("/account/logout")
    client.login("stu@example.com")
    grades = client.get("/learn/ai-foundations-live/grades").get_data(as_text=True)
    assert "88/100" in grades and "<strong>groupby</strong>" in grades
    # Graded work is locked.
    client.post(url, {"file": (io.BytesIO(b"v2"), "v2.py")}, content_type="multipart/form-data")
    with app.app_context():
        assert db.query("SELECT original_name FROM submissions WHERE id = ?", (sub["id"],), one=True)["original_name"] == "work.ipynb"


# --- Content safety ---------------------------------------------------------------------------

def test_markdown_is_sanitised():
    html = str(render_markdown("<script>alert(1)</script>\n\n[x](javascript:alert(1)) **ok**\n\n```py\nprint('<b>')\n```"))
    assert "<script>" not in html and "&lt;script&gt;" in html
    assert "javascript:" not in html and "<strong>ok</strong>" in html
    assert "&lt;b&gt;" in html  # code is escaped, not double-escaped


def test_video_embed_urls():
    assert video_embed_url("https://www.youtube.com/watch?v=dQw4w9WgXcQ") == "https://www.youtube-nocookie.com/embed/dQw4w9WgXcQ"
    assert video_embed_url("https://youtu.be/dQw4w9WgXcQ?t=3") == "https://www.youtube-nocookie.com/embed/dQw4w9WgXcQ"
    assert video_embed_url("https://vimeo.com/123456789") == "https://player.vimeo.com/video/123456789"
    assert video_embed_url("https://evil.example.com/watch?v=dQw4w9WgXcQ") is None


# --- Cohort automation & Zoom -------------------------------------------------------------------

def test_schedule_generation_keeps_local_time_across_dst():
    occ = generate_occurrences(date(2027, 3, 23), [1, 3], "19:00", 120, 2, "Europe/London")
    assert [s for s, _ in occ] == ["2027-03-23T19:00:00+00:00", "2027-03-25T19:00:00+00:00",
                                   "2027-03-30T18:00:00+00:00", "2027-04-01T18:00:00+00:00"]
    # Mid-week start still yields the full count.
    assert len(generate_occurrences(date(2027, 1, 7), [0, 2], "10:00", 60, 3, "UTC")) == 6


class FakeZoom:
    def __init__(self):
        self.created, self.updated = [], []

    def create_meeting(self, topic, starts_at, minutes, agenda=""):
        self.created.append((topic, starts_at, minutes))
        return {"id": str(1000 + len(self.created)), "join_url": f"https://zoom.us/j/{1000 + len(self.created)}"}

    def update_meeting(self, meeting_id, topic, starts_at, minutes, agenda=""):
        self.updated.append((meeting_id, starts_at, minutes))


def test_cohort_auto_schedule_and_zoom(client, app):
    zoom = FakeZoom()
    app.config["ZOOM_CLIENT"] = zoom
    course = _course(app, "ai-foundations-live")
    make_user(app, "suman@example.com", role="admin")
    client.login("suman@example.com")
    start = date.today() + timedelta(days=60)
    r = client.post(f"/admin/courses/{course['id']}/cohorts/new", {
        "name": "Auto cohort", "start_date": start.isoformat(), "end_date": "", "capacity": "25",
        "price": "249", "status": "open", "generate": "1", "create_zoom": "1"}, follow_redirects=True)
    assert "with 12 live sessions" in r.get_data(as_text=True) and "Created 12 Zoom meeting(s)" in r.get_data(as_text=True)
    with app.app_context():
        cohort = db.query("SELECT * FROM cohorts WHERE name = 'Auto cohort'", one=True)
        sessions = db.query("SELECT * FROM live_sessions WHERE cohort_id = ? ORDER BY starts_at", (cohort["id"],))
    assert len(sessions) == 12 and all(s["zoom_url"].startswith("https://zoom.us/j/") for s in sessions)
    assert zoom.created[0][2] == 120 and cohort["end_date"] == sessions[-1]["starts_at"][:10]
    assert sessions[0]["title"] == "Week 1 · Class 1" and sessions[-1]["title"] == "Week 6 · Class 12"

    # Rescheduling a session moves its Zoom meeting too.
    s = sessions[0]
    client.post(f"/admin/sessions/{s['id']}", {"title": s["title"], "agenda": "", "starts_at": f"{start}T18:00",
                                               "ends_at": f"{start}T20:00", "zoom_url": s["zoom_url"], "recording_url": ""})
    assert zoom.updated and zoom.updated[0][0] == s["zoom_meeting_id"]


def test_course_type_locked_after_enrollment(client, app):
    course = _course(app, "python-essentials")
    uid = make_user(app, "e@example.com")
    _enroll(app, uid, course["id"])
    make_user(app, "suman@example.com", role="admin")
    client.login("suman@example.com")
    r = client.post(f"/admin/courses/{course['id']}/edit", {"title": course["title"], "skill_level": "Beginner",
                                                            "course_type": "cohort", "tpl_weekdays": ["1"], "tpl_start_time": "19:00",
                                                            "tpl_duration_minutes": "60", "tpl_weeks": "2", "default_capacity": "5"})
    assert "change once students have enrolled" in r.get_data(as_text=True)


# --- Reminders & email delivery ---------------------------------------------------------------

def test_live_class_reminders(app, cohort_id):
    uid = make_user(app, "r@example.com", tz="Asia/Kathmandu")
    with app.app_context():
        course_id = db.query("SELECT course_id FROM cohorts WHERE id = ?", (cohort_id,), one=True)["course_id"]
    _enroll(app, uid, course_id, cohort_id)
    now = utcnow().replace(microsecond=0)
    with app.test_request_context(base_url="https://sumanai.academy"):
        sid = db.execute("INSERT INTO live_sessions (cohort_id, title, starts_at, ends_at) VALUES (?, 'Soon', ?, ?)",
                         (cohort_id, (now + timedelta(minutes=50)).isoformat(), (now + timedelta(minutes=170)).isoformat()))
        assert send_live_class_reminders(now) == 1          # 1h reminder only (24h skipped as stale)
        assert send_live_class_reminders(now) == 0          # never twice
        kinds = {r["kind"] for r in db.query("SELECT kind FROM session_reminders WHERE session_id = ?", (sid,))}
        assert kinds == {"1h", "24h"}
        assert send_live_class_reminders(now + timedelta(minutes=42)) == 1  # 10-minute reminder
        mails = db.query("SELECT * FROM outbox WHERE to_email = 'r@example.com' ORDER BY id")
        assert [m["subject"] for m in mails] == ["Reminder: Soon starts in 1 hour", "Reminder: Soon starts in 10 minutes"]
        assert "+0545" in mails[0]["body"] and "https://sumanai.academy/dashboard/cohorts/" in mails[0]["body"]


class FakeSMTP:
    def __init__(self, fail_for=()):
        self.sent, self.fail_for = [], set(fail_for)

    def send_message(self, msg):
        import smtplib
        if msg["To"] in self.fail_for:
            raise smtplib.SMTPRecipientsRefused({msg["To"]: (550, b"no")})
        self.sent.append(msg)

    def quit(self):
        pass


def test_email_delivery_queue(app):
    fake = FakeSMTP(fail_for={"bad@example.com"})
    with app.app_context():
        from sumanai.mailer import send_email
        send_email("good@example.com", "Hello", "Body")
        send_email("bad@example.com", "Hello", "Body")
        assert deliver_pending() == (0, 0)  # no MAIL_SERVER configured → nothing leaves
        assert deliver_pending(connection_factory=lambda: fake) == (1, 1)
        assert fake.sent[0]["To"] == "good@example.com" and fake.sent[0]["From"]
        assert deliver_pending(connection_factory=lambda: fake) == (0, 1)  # only the failure is retried
        bad = db.query("SELECT * FROM outbox WHERE to_email = 'bad@example.com'", one=True)
        assert bad["attempts"] == 2 and bad["sent_at"] is None and "550" in bad["last_error"]


# --- Blog --------------------------------------------------------------------------------------

def test_blog_publish_flow(client, app):
    make_user(app, "suman@example.com", role="admin")
    client.login("suman@example.com")
    client.post("/admin/blog/new", {"title": "Pandas tips", "excerpt": "Five quick wins", "body": "## Hi\n\n`df.head()`",
                                    "category": "Tutorials", "tags": "python, pandas", "action": "draft"})
    client.post("/account/logout")
    assert client.get("/blog/pandas-tips").status_code == 404  # drafts are hidden
    assert "Pandas tips" not in client.get("/blog/").get_data(as_text=True)

    client.login("suman@example.com")
    with app.app_context():
        pid = db.query("SELECT id FROM blog_posts WHERE slug = 'pandas-tips'", one=True)["id"]
    client.post(f"/admin/blog/{pid}/edit", {"title": "Pandas tips", "excerpt": "Five quick wins", "body": "## Hi\n\n`df.head()`",
                                           "category": "Tutorials", "tags": "python, pandas", "action": "publish"})
    client.post("/account/logout")
    post = client.get("/blog/pandas-tips").get_data(as_text=True)
    assert "<h2>Hi</h2>" in post and "<code>df.head()</code>" in post
    assert "Pandas tips" in client.get("/").get_data(as_text=True)  # homepage snippet
    assert "Pandas tips" in client.get("/blog/?tag=pandas").get_data(as_text=True)
    assert "Pandas tips" not in client.get("/blog/?tag=pan").get_data(as_text=True)  # whole-tag match only
    assert "Pandas tips" in client.get("/blog/?q=quick").get_data(as_text=True)


# --- Admin pages smoke test ----------------------------------------------------------------------

def test_admin_lms_pages_render(client, app):
    make_user(app, "suman@example.com", role="admin")
    client.login("suman@example.com")
    with app.app_context():
        quiz = db.query("SELECT id, course_id FROM quizzes LIMIT 1", one=True)
        lesson = db.query("SELECT id FROM lessons LIMIT 1", one=True)
        a = db.query("SELECT id FROM assignments LIMIT 1", one=True)
    for url in [f"/admin/courses/{quiz['course_id']}", f"/admin/quizzes/{quiz['id']}", f"/admin/quizzes/{quiz['id']}/results",
                f"/admin/lessons/{lesson['id']}/edit", f"/admin/assignments/{a['id']}/edit",
                f"/admin/courses/{quiz['course_id']}/students", f"/admin/courses/{quiz['course_id']}/submissions",
                "/admin/blog", "/admin/blog/new", "/admin/courses/new", f"/admin/courses/{quiz['course_id']}/cohorts/new",
                "/admin/", "/admin/outbox", "/admin/orders"]:
        assert client.get(url).status_code == 200, url
    # Add questions of each type through the builder.
    for data in [{"kind": "mcq", "prompt": "Pick B", "options": "A\nB\nC", "correct_option": "2", "points": "1"},
                 {"kind": "true_false", "prompt": "Sky is blue", "correct_tf": "true", "points": "1"},
                 {"kind": "short_answer", "prompt": "2+2?", "accepted": "4\nfour", "points": "2"},
                 {"kind": "mcq", "prompt": "Bad", "options": "only one", "correct_option": "1"}]:
        client.post(f"/admin/quizzes/{quiz['id']}/questions", data)
    with app.app_context():
        qs = db.query("SELECT * FROM quiz_questions WHERE quiz_id = ? AND prompt IN ('Pick B', 'Sky is blue', '2+2?', 'Bad')", (quiz["id"],))
    assert sorted((q["prompt"], q["answer"]) for q in qs) == [("2+2?", "4|four"), ("Pick B", "1"), ("Sky is blue", "true")]
