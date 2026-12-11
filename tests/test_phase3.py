import sqlite3
from datetime import timedelta

from sumanai import create_app, db
from sumanai.config import TestConfig
from sumanai.coupons import check_coupon
from sumanai.jobs import send_assignment_deadline_alerts
from sumanai.notifications import notify
from sumanai.timeutil import utcnow

from .conftest import make_user

LONG_BODY = "Here is what I learned this week about pandas and why groupby is so useful for real datasets. " * 2


def _course(app, slug):
    with app.app_context():
        return db.query("SELECT * FROM courses WHERE slug = ?", (slug,), one=True)


def _enroll(app, uid, course_id, cohort_id=None, created_at=None):
    with app.app_context():
        db.execute("INSERT INTO enrollments (user_id, course_id, cohort_id, source, created_at) VALUES (?, ?, ?, 'manual', ?)",
                   (uid, course_id, cohort_id, created_at or utcnow().isoformat(timespec="seconds")))


def _q(app, sql, params=(), one=False):
    with app.app_context():
        return db.query(sql, params, one=one)


def _x(app, sql, params=()):
    with app.app_context():
        return db.execute(sql, params)


def _switch(client, email):
    client.post("/account/logout")
    client.login(email)


# --- Migration -------------------------------------------------------------------------------

def test_phase2_database_upgrades_in_place(tmp_path):
    path = tmp_path / "phase2.sqlite3"
    conn = sqlite3.connect(path)
    conn.executescript((db.MIGRATIONS_DIR / "0001_initial.sql").read_text())
    conn.executescript((db.MIGRATIONS_DIR / "0002_phase2.sql").read_text())
    conn.executescript("""
        CREATE TABLE schema_migrations (name TEXT PRIMARY KEY, applied_at TEXT NOT NULL);
        INSERT INTO schema_migrations VALUES ('0001_initial', 'now'), ('0002_phase2', 'now');
        INSERT INTO users (id, first_name, last_name, email, password_hash, role, created_at) VALUES (1, 'S', 'K', 's@k.co', 'x', 'admin', 'now');
        INSERT INTO blog_posts (id, author_id, slug, title, status, published_at, created_at, updated_at)
            VALUES (7, 1, 'hello', 'Hello', 'published', '2026-01-01T00:00:00+00:00', 'now', 'now');
    """)
    conn.commit()
    conn.close()
    app = create_app(TestConfig, DATABASE=str(path))
    with app.app_context():
        assert db.init_db() == ["0003_phase3", "0004_phase4", "0005_phase5", "0006_phase6", "0007_hardening", "0008_account_erasure"]
        post = db.query("SELECT * FROM blog_posts WHERE id = 7", one=True)
        assert (post["slug"], post["status"], post["is_featured"]) == ("hello", "published", 0)
        db.execute("UPDATE blog_posts SET status = 'pending' WHERE id = 7")  # new status allowed


# --- Student blogging ------------------------------------------------------------------------

def test_student_blog_review_flow(client, app):
    course = _course(app, "python-essentials")
    uid = make_user(app, "writer@example.com")
    make_user(app, "outsider@example.com")
    admin_id = make_user(app, "suman@example.com", role="admin")
    _enroll(app, uid, course["id"])

    # Not enrolled → can't write.
    client.login("outsider@example.com")
    assert client.get("/dashboard/posts/new").status_code == 302

    _switch(client, "writer@example.com")
    r = client.post("/dashboard/posts/new", {"title": "My first project", "body": "too short", "action": "submit"})
    assert "at least a short paragraph" in r.get_data(as_text=True)
    client.post("/dashboard/posts/new", {"title": "My first project", "body": LONG_BODY, "tags": "python, pandas",
                                         "action": "submit"})
    post = _q(app, "SELECT * FROM blog_posts WHERE author_id = ?", (uid,), one=True)
    assert post["status"] == "pending" and post["slug"] == "my-first-project"
    assert client.get("/blog/my-first-project").status_code == 200  # author can preview
    client.post("/account/logout")
    assert client.get("/blog/my-first-project").status_code == 404  # public can't
    assert _q(app, "SELECT COUNT(*) n FROM notifications WHERE user_id = ? AND kind = 'blog_review'", (admin_id,), one=True)["n"] == 1

    client.login("suman@example.com")
    assert "Review queue (1)" in client.get("/admin/blog").get_data(as_text=True)
    client.post(f"/admin/blog/{post['id']}/review", {"decision": "reject", "feedback": ""})
    assert _q(app, "SELECT status FROM blog_posts WHERE id = ?", (post["id"],), one=True)["status"] == "pending"
    client.post(f"/admin/blog/{post['id']}/review", {"decision": "reject", "feedback": "Add a screenshot of your chart."})
    assert _q(app, "SELECT status FROM blog_posts WHERE id = ?", (post["id"],), one=True)["status"] == "rejected"

    _switch(client, "writer@example.com")
    page = client.get("/dashboard/posts/").get_data(as_text=True)
    assert "Add a screenshot of your chart." in page and "Changes requested" in page
    client.post(f"/dashboard/posts/{post['id']}/edit", {"title": "My first project", "body": LONG_BODY + " Chart added.",
                                                       "action": "submit"})
    assert _q(app, "SELECT review_feedback, status FROM blog_posts WHERE id = ?", (post["id"],), one=True)["status"] == "pending"

    _switch(client, "suman@example.com")
    client.post(f"/admin/blog/{post['id']}/review", {"decision": "approve"})
    client.post(f"/admin/blog/{post['id']}/feature")
    client.post("/account/logout")
    public = client.get("/blog/my-first-project").get_data(as_text=True)
    assert "Chart added." in public and "Student" in public
    assert "Featured" in client.get("/blog/").get_data(as_text=True)
    assert "My first project" in client.get("/blog/?by=students").get_data(as_text=True)
    assert "My first project" in client.get("/").get_data(as_text=True)
    kinds = [r["title"] for r in _q(app, "SELECT title FROM notifications WHERE user_id = ? AND kind = 'blog_review' ORDER BY id", (uid,))]
    assert kinds == ["Changes requested: My first project", "Your post is live: My first project"]

    # Published posts are locked for the student.
    client.login("writer@example.com")
    assert client.get(f"/dashboard/posts/{post['id']}/edit").status_code == 302
    client.post(f"/dashboard/posts/{post['id']}/delete")
    assert _q(app, "SELECT 1 FROM blog_posts WHERE id = ?", (post["id"],), one=True) is not None


def test_students_cannot_touch_others_posts(client, app):
    course = _course(app, "python-essentials")
    a, b = make_user(app, "a@example.com"), make_user(app, "b@example.com")
    _enroll(app, a, course["id"])
    _enroll(app, b, course["id"])
    client.login("a@example.com")
    client.post("/dashboard/posts/new", {"title": "Secret draft", "body": "x", "action": "draft"})
    pid = _q(app, "SELECT id FROM blog_posts WHERE author_id = ?", (a,), one=True)["id"]
    _switch(client, "b@example.com")
    assert client.get(f"/dashboard/posts/{pid}/edit").status_code == 404
    assert client.post(f"/dashboard/posts/{pid}/delete").status_code == 404
    assert client.get("/blog/secret-draft").status_code == 404
    assert client.post(f"/admin/blog/{pid}/review", {"decision": "approve"}).status_code == 403


# --- Comments --------------------------------------------------------------------------------

def _published_post(client, app):
    make_user(app, "suman@example.com", role="admin")
    client.login("suman@example.com")
    client.post("/admin/blog/new", {"title": "Pandas tips", "body": "Hi", "action": "publish"})
    client.post("/account/logout")
    return _q(app, "SELECT * FROM blog_posts WHERE slug = 'pandas-tips'", one=True)


def test_blog_comments_replies_and_moderation(client, app):
    post = _published_post(client, app)
    reader = make_user(app, "reader@example.com")
    make_user(app, "other@example.com")
    assert client.post("/blog/pandas-tips/comments", {"body": "Hi"}).status_code == 302  # to login
    client.login("reader@example.com")
    client.post("/blog/pandas-tips/comments", {"body": "Great tips <b>thanks</b>"})
    page = client.get("/blog/pandas-tips").get_data(as_text=True)
    assert "Great tips &lt;b&gt;thanks&lt;/b&gt;" in page and "Comments (1)" in page  # escaped
    cid = _q(app, "SELECT id FROM blog_comments", one=True)["id"]
    assert _q(app, "SELECT COUNT(*) n FROM notifications WHERE user_id = ? AND kind = 'blog_comment'",
              (post["author_id"],), one=True)["n"] == 1

    _switch(client, "suman@example.com")
    client.post("/blog/pandas-tips/comments", {"body": "Glad it helped!", "parent_id": str(cid)})
    assert _q(app, "SELECT COUNT(*) n FROM notifications WHERE user_id = ? AND kind = 'blog_comment'", (reader,), one=True)["n"] == 1

    # Someone else can't delete the reader's comment.
    _switch(client, "other@example.com")
    assert client.post(f"/blog/comments/{cid}/delete").status_code == 403

    # Approval mode: new comments are held until approved.
    _switch(client, "suman@example.com")
    client.post("/admin/settings", {"student_blogging": "1", "comments_enabled": "1", "comments_require_approval": "1"})
    _switch(client, "other@example.com")
    client.post("/blog/pandas-tips/comments", {"body": "Buy cheap pills"})
    held = _q(app, "SELECT * FROM blog_comments WHERE body = 'Buy cheap pills'", one=True)
    assert held["status"] == "pending"
    client.post("/account/logout")
    assert "Buy cheap pills" not in client.get("/blog/pandas-tips").get_data(as_text=True)
    client.login("suman@example.com")
    assert "Buy cheap pills" in client.get("/admin/comments").get_data(as_text=True)
    client.post(f"/admin/comments/{held['id']}/spam")
    assert _q(app, "SELECT status FROM blog_comments WHERE id = ?", (held["id"],), one=True)["status"] == "spam"

    # Comments switched off.
    client.post("/admin/settings", {"student_blogging": "1"})
    assert client.post("/blog/pandas-tips/comments", {"body": "closed?"}).status_code == 403


# --- Forums ----------------------------------------------------------------------------------

def test_course_forum(client, app):
    course = _course(app, "python-essentials")
    s1, s2 = make_user(app, "s1@example.com"), make_user(app, "s2@example.com")
    make_user(app, "nope@example.com")
    admin_id = make_user(app, "suman@example.com", role="admin")
    _enroll(app, s1, course["id"])
    _enroll(app, s2, course["id"])
    lesson = _q(app, "SELECT l.id FROM lessons l JOIN chapters c ON c.id = l.chapter_id WHERE c.course_id = ? LIMIT 1",
                (course["id"],), one=True)["id"]

    client.login("nope@example.com")
    assert client.get("/learn/python-essentials/forum/").status_code == 403

    _switch(client, "s1@example.com")
    assert client.post("/learn/python-essentials/forum/new", {"title": "", "body": ""}).status_code == 400
    r = client.post("/learn/python-essentials/forum/new", {"title": "Stuck on install", "body": "`pip` fails",
                                                          "lesson_id": str(lesson)})
    tid = int(r.headers["Location"].rstrip("/").split("/")[-1])
    assert _q(app, "SELECT COUNT(*) n FROM notifications WHERE user_id = ?", (admin_id,), one=True)["n"] == 1
    assert "Stuck on install" in client.get(f"/learn/python-essentials/forum/?lesson={lesson}").get_data(as_text=True)
    assert "Stuck on install" not in client.get("/learn/python-essentials/forum/?q=zzz").get_data(as_text=True)

    _switch(client, "s2@example.com")
    client.post(f"/learn/python-essentials/forum/{tid}/reply", {"body": "Try `python -m pip`"})
    assert _q(app, "SELECT COUNT(*) n FROM notifications WHERE user_id = ? AND kind = 'forum_reply'", (s1,), one=True)["n"] == 1
    page = client.get(f"/learn/python-essentials/forum/{tid}").get_data(as_text=True)
    assert "<code>python -m pip</code>" in page

    # The opener can't delete a thread that has replies; the instructor can lock it.
    _switch(client, "s1@example.com")
    first = _q(app, "SELECT MIN(id) m FROM forum_posts WHERE thread_id = ?", (tid,), one=True)["m"]
    client.post(f"/learn/python-essentials/forum/posts/{first}/delete")
    assert _q(app, "SELECT 1 FROM forum_threads WHERE id = ?", (tid,), one=True) is not None
    assert client.post(f"/learn/python-essentials/forum/{tid}/lock").status_code == 403

    _switch(client, "suman@example.com")
    client.post(f"/learn/python-essentials/forum/{tid}/lock")
    client.post(f"/learn/python-essentials/forum/{tid}/reply", {"body": "Instructor answer"})
    _switch(client, "s2@example.com")
    client.post(f"/learn/python-essentials/forum/{tid}/reply", {"body": "after lock"})
    assert _q(app, "SELECT COUNT(*) n FROM forum_posts WHERE body = 'after lock'", one=True)["n"] == 0
    # Threads from another course aren't reachable through this course's URL.
    other = _course(app, "ai-foundations-live")
    _enroll(app, s2, other["id"], 1)
    assert client.get(f"/learn/ai-foundations-live/forum/{tid}").status_code == 404


# --- Notifications, notices, announcements -----------------------------------------------------

def test_notification_centre(client, app):
    uid = make_user(app, "n@example.com")
    other = make_user(app, "o@example.com")
    with app.test_request_context():
        notify(uid, "test", "Hello there", "Body", "/courses")
        notify(uid, "test", "Second", "", "https://evil.example.com")
        notify(other, "test", "Not yours")
        nid = db.query("SELECT id FROM notifications WHERE user_id = ?", (other,), one=True)["id"]
    client.login("n@example.com")
    home = client.get("/").get_data(as_text=True)
    assert "Hello there" in home and 'class="badge">2<' in home
    first = _q(app, "SELECT id FROM notifications WHERE user_id = ? AND title = 'Hello there'", (uid,), one=True)["id"]
    assert client.get(f"/notifications/{first}/open").headers["Location"].endswith("/courses")
    evil = _q(app, "SELECT id FROM notifications WHERE user_id = ? AND title = 'Second'", (uid,), one=True)["id"]
    assert "evil.example.com" not in client.get(f"/notifications/{evil}/open").headers["Location"]  # no open redirect
    client.get(f"/notifications/{nid}/open")  # someone else's: ignored
    assert _q(app, "SELECT is_read FROM notifications WHERE id = ?", (nid,), one=True)["is_read"] == 0
    _x(app, "UPDATE notifications SET is_read = 0 WHERE user_id = ?", (uid,))
    client.post("/notifications/read-all")
    assert _q(app, "SELECT COUNT(*) n FROM notifications WHERE user_id = ? AND is_read = 0", (uid,), one=True)["n"] == 0


def test_site_notices(client, app):
    make_user(app, "suman@example.com", role="admin")
    client.login("suman@example.com")
    r = client.post("/admin/notices", {"message": "Bad link", "link_url": "javascript:alert(1)", "style": "info", "is_active": "1"})
    assert "must start with" in r.get_data(as_text=True)
    client.post("/admin/notices", {"message": "Maintenance tonight", "link_url": "/contact", "style": "warning", "is_active": "1"})
    future = (utcnow() + timedelta(days=3)).strftime("%Y-%m-%dT%H:%M")
    client.post("/admin/notices", {"message": "Spring launch", "style": "info", "is_active": "1", "starts_at": future})
    client.post("/account/logout")
    home = client.get("/").get_data(as_text=True)
    assert "Maintenance tonight" in home and "Spring launch" not in home


def test_targeted_announcements(client, app):
    course = _course(app, "ai-foundations-live")
    a, b, c = (make_user(app, f"{x}@example.com") for x in "abc")
    _enroll(app, a, course["id"], 1)
    _enroll(app, b, course["id"], 1)
    make_user(app, "suman@example.com", role="admin")
    client.login("suman@example.com")
    client.post("/admin/announcements", {"title": "Room change", "body": "We're moving to a new Zoom link.",
                                         "audience": "cohort", "cohort_id": "1", "send_email": "1"})
    assert {r["user_id"] for r in _q(app, "SELECT user_id FROM notifications WHERE title = 'Room change'")} == {a, b}
    assert _q(app, "SELECT COUNT(*) n FROM outbox WHERE subject = 'Room change'", one=True)["n"] == 2
    client.post("/admin/announcements", {"title": "Just you", "body": "Hi", "audience": "user", "email": "C@example.com"})
    assert [r["user_id"] for r in _q(app, "SELECT user_id FROM notifications WHERE title = 'Just you'")] == [c]
    r = client.post("/admin/announcements", {"title": "Nobody", "body": "x", "audience": "user", "email": "ghost@example.com"})
    assert "Nobody matches" in r.get_data(as_text=True)
    assert "3 recipient" not in client.get("/admin/announcements").get_data(as_text=True)
    assert "2 recipients" in client.get("/admin/announcements").get_data(as_text=True)


# --- Coupons --------------------------------------------------------------------------------------

def test_coupon_rules(app):
    course, other = _course(app, "python-essentials"), _course(app, "ai-foundations-live")
    uid = make_user(app, "c@example.com")
    now = utcnow()
    with app.app_context():
        ins = ("INSERT INTO coupons (code, discount_type, discount_value, course_id, min_amount_pence, max_uses, per_user_limit, "
               "starts_at, expires_at, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'now')")
        db.execute(ins, ("FIVER", "fixed", 500, None, 0, None, None, None, None))
        db.execute(ins, ("OLD", "percent", 10, None, 0, None, None, None, (now - timedelta(days=1)).isoformat()))
        db.execute(ins, ("SOON", "percent", 10, None, 0, None, None, (now + timedelta(days=1)).isoformat(), None))
        db.execute(ins, ("PYONLY", "percent", 50, course["id"], 0, None, None, None, None))
        db.execute(ins, ("BIG", "percent", 10, None, 10000, None, None, None, None))
        db.execute(ins, ("ONCE", "percent", 10, None, 0, 1, None, None, None))
        assert check_coupon("fiver", uid, course["id"], 4900)[1] == 500           # case-insensitive
        assert check_coupon("welcome10", uid, course["id"], 4900)[1] == 490     # seeded 10% demo code
        assert "expired" in check_coupon("OLD", uid, course["id"], 4900)[2]
        assert "isn't active yet" in check_coupon("SOON", uid, course["id"], 4900)[2]
        assert "doesn't apply" in check_coupon("PYONLY", uid, other["id"], 24900)[2]
        assert check_coupon("PYONLY", uid, course["id"], 4900)[1] == 2450
        assert "minimum spend" in check_coupon("BIG", uid, course["id"], 4900)[2]
        assert "isn't valid" in check_coupon("NOPE", uid, course["id"], 4900)[2]
        once = db.query("SELECT id FROM coupons WHERE code = 'ONCE'", one=True)["id"]
        db.execute("INSERT INTO orders (user_id, course_id, amount_pence, currency, gateway, status, coupon_id, created_at) "
                   "VALUES (?, ?, 4410, 'GBP', 'test', 'paid', ?, 'now')", (uid, course["id"], once))
        assert "fully redeemed" in check_coupon("ONCE", uid, course["id"], 4900)[2]


def test_checkout_with_coupons(client, app):
    course = _course(app, "python-essentials")
    uid = make_user(app, "buyer@example.com")
    client.login("buyer@example.com")
    r = client.post(f"/courses/{course['id']}/enroll", {"coupon": "BOGUS"}, follow_redirects=True)
    assert "That coupon code isn" in r.get_data(as_text=True)
    assert _q(app, "SELECT COUNT(*) n FROM orders", one=True)["n"] == 0
    checkout = client.post(f"/courses/{course['id']}/enroll", {"coupon": "welcome10"}).headers["Location"]
    page = client.get(checkout).get_data(as_text=True)
    assert "£44.10" in page and "−£4.90" in page
    client.post(checkout, {"action": "pay"})
    o = _q(app, "SELECT * FROM orders WHERE user_id = ?", (uid,), one=True)
    assert (o["amount_pence"], o["discount_pence"], o["status"]) == (4410, 490, "paid")
    # Per-student limit of 1 on the demo code.
    _x(app, "UPDATE enrollments SET status = 'cancelled' WHERE user_id = ?", (uid,))
    r = client.post(f"/courses/{course['id']}/enroll", {"coupon": "WELCOME10"}, follow_redirects=True)
    assert "already used" in r.get_data(as_text=True)

    # 100% off skips the payment page entirely.
    make_user(app, "suman@example.com", role="admin")
    _switch(client, "suman@example.com")
    r = client.post("/admin/coupons/new", {"code": "bad code!", "discount_type": "percent", "discount_value": "150"})
    assert "3–32 letters" in r.get_data(as_text=True) and "1–100" in r.get_data(as_text=True)
    client.post("/admin/coupons/new", {"code": "FREEBIE", "discount_type": "percent", "discount_value": "100",
                                       "course_id": str(course["id"]), "max_uses": "5", "is_active": "1"})
    make_user(app, "lucky@example.com")
    _switch(client, "lucky@example.com")
    r = client.post(f"/courses/{course['id']}/enroll", {"coupon": "freebie"})
    assert "/learn/python-essentials/" in r.headers["Location"]
    assert _q(app, "SELECT amount_pence FROM orders WHERE coupon_id = (SELECT id FROM coupons WHERE code = 'FREEBIE')",
              one=True)["amount_pence"] == 0
    # Coupons used on orders can't be deleted.
    _switch(client, "suman@example.com")
    fid = _q(app, "SELECT id FROM coupons WHERE code = 'FREEBIE'", one=True)["id"]
    client.post(f"/admin/coupons/{fid}/delete")
    assert _q(app, "SELECT 1 FROM coupons WHERE id = ?", (fid,), one=True) is not None
    assert "FREEBIE" in client.get("/admin/coupons").get_data(as_text=True)


# --- Certificates ----------------------------------------------------------------------------------

def test_certificate_earned_by_completion(client, app):
    course = _course(app, "python-essentials")
    uid = make_user(app, "grad@example.com")
    _enroll(app, uid, course["id"])
    client.login("grad@example.com")
    client.post("/learn/python-essentials/certificate")
    assert _q(app, "SELECT COUNT(*) n FROM certificates", one=True)["n"] == 0  # not eligible yet

    for l in _q(app, "SELECT l.id FROM lessons l JOIN chapters c ON c.id = l.chapter_id WHERE c.course_id = ?", (course["id"],)):
        client.post(f"/learn/python-essentials/lessons/{l['id']}/complete", {})
    quiz = _q(app, "SELECT * FROM quizzes WHERE course_id = ?", (course["id"],), one=True)
    qs = _q(app, "SELECT * FROM quiz_questions WHERE quiz_id = ?", (quiz["id"],))
    client.post(f"/learn/python-essentials/quizzes/{quiz['id']}", {f"q{q['id']}": q["answer"] for q in qs})
    assert "Claim your certificate" in client.get("/learn/python-essentials/").get_data(as_text=True)

    r = client.post("/learn/python-essentials/certificate")
    cert = _q(app, "SELECT * FROM certificates WHERE user_id = ?", (uid,), one=True)
    assert r.headers["Location"].endswith(f"/certificates/{cert['code']}")
    client.post("/learn/python-essentials/certificate")  # idempotent
    assert _q(app, "SELECT COUNT(*) n FROM certificates", one=True)["n"] == 1
    client.post("/account/logout")
    public = client.get(f"/certificates/{cert['code']}").get_data(as_text=True)  # public verification
    assert "Test User" in public and "Python Essentials" in public and cert["code"] in public
    assert '<p class="certificate-logo m-0"><span class="brand-lockup">' in public  # brand logo (built-in until one is uploaded)
    assert client.get("/certificates/SA-0000-0000").status_code == 404
    assert _q(app, "SELECT COUNT(*) n FROM outbox WHERE subject LIKE 'Certificate earned%'", one=True)["n"] == 1


def test_admin_issues_and_revokes_certificate(client, app):
    course = _course(app, "ai-foundations-live")
    uid = make_user(app, "live@example.com")
    make_user(app, "stranger@example.com")
    _enroll(app, uid, course["id"], 1)
    make_user(app, "suman@example.com", role="admin")
    client.login("suman@example.com")
    client.post(f"/admin/courses/{course['id']}/certificates", {"user_id": str(uid)})
    cert = _q(app, "SELECT * FROM certificates WHERE user_id = ?", (uid,), one=True)
    assert cert["issued_by"] == "admin"
    assert cert["code"] in client.get(f"/admin/courses/{course['id']}/students").get_data(as_text=True)
    stranger = _q(app, "SELECT id FROM users WHERE email = 'stranger@example.com'", one=True)["id"]
    assert client.post(f"/admin/courses/{course['id']}/certificates", {"user_id": str(stranger)}).status_code == 404
    client.post(f"/admin/certificates/{cert['id']}/revoke")
    assert client.get(f"/certificates/{cert['code']}").status_code == 404


# --- Analytics -------------------------------------------------------------------------------------

def test_admin_analytics_and_csv(client, app):
    course = _course(app, "python-essentials")
    make_user(app, "=cmd@example.com")
    client.login("=cmd@example.com")
    checkout = client.post(f"/courses/{course['id']}/enroll").headers["Location"]
    client.post(checkout, {"action": "pay"})
    client.post("/account/logout")
    assert client.get("/admin/analytics").status_code == 302
    make_user(app, "suman@example.com", role="admin")
    client.login("suman@example.com")
    page = client.get("/admin/analytics").get_data(as_text=True)
    assert "£49" in page and "Python Essentials (Self-Paced)" in page and "<svg" in page
    assert "Europe/London" in page  # students by time zone
    for rng in ("7", "90", "365", "all"):
        assert client.get(f"/admin/analytics?range={rng}").status_code == 200
    today = utcnow().date()
    custom = client.get(f"/admin/analytics?range=custom&from={today}&to={today - timedelta(days=60)}").get_data(as_text=True)
    assert "w/c" in custom  # 61-day span → weekly buckets, reversed dates swapped
    csv_text = client.get("/admin/reports/transactions.csv?range=all").get_data(as_text=True)
    assert "order_id" in csv_text.splitlines()[0] and "49.00" in csv_text
    assert "'=cmd@example.com" in csv_text  # formula injection neutralised


def test_student_progress_page(client, app):
    course = _course(app, "ai-foundations-live")
    uid = make_user(app, "p@example.com")
    _enroll(app, uid, course["id"], 1)
    quiz = _q(app, "SELECT * FROM quizzes WHERE course_id = ?", (course["id"],), one=True)
    _x(app, "INSERT INTO quiz_attempts (quiz_id, user_id, answers, score, max_score, passed, created_at) "
            "VALUES (?, ?, '{}', 2, 3, 0, 'now')", (quiz["id"], uid))
    client.login("p@example.com")
    page = client.get("/dashboard/progress").get_data(as_text=True)
    assert "AI Foundations" in page and "67%" in page and "Not started" in page
    assert client.get("/dashboard/").status_code == 200


# --- Jobs & live-session notifications -------------------------------------------------------------

def test_assignment_deadline_alerts(app):
    course = _course(app, "ai-foundations-live")  # seeded assignment: due 7 days after enrollment
    late, fresh, done = make_user(app, "late@example.com"), make_user(app, "fresh@example.com"), make_user(app, "done@example.com")
    six_and_half_days_ago = (utcnow() - timedelta(days=6, hours=12)).isoformat(timespec="seconds")
    _enroll(app, late, course["id"], 1, created_at=six_and_half_days_ago)
    _enroll(app, done, course["id"], 1, created_at=six_and_half_days_ago)
    _enroll(app, fresh, course["id"], 1)
    a = _q(app, "SELECT id FROM assignments WHERE course_id = ?", (course["id"],), one=True)
    _x(app, "INSERT INTO submissions (assignment_id, user_id, stored_name, original_name, submitted_at) "
            "VALUES (?, ?, 'x.py', 'x.py', 'now')", (a["id"], done))
    with app.test_request_context(base_url="https://sumanai.academy"):
        assert send_assignment_deadline_alerts() == 1
        assert send_assignment_deadline_alerts() == 0  # once only
        n = db.query("SELECT * FROM notifications WHERE kind = 'deadline'", one=True)
        assert n["user_id"] == late and n["link"].startswith("/learn/ai-foundations-live/assignments/")
        assert db.query("SELECT COUNT(*) n FROM outbox WHERE to_email = 'late@example.com' AND subject LIKE 'Due soon%'",
                        one=True)["n"] == 1


def test_reschedule_and_recording_notify_in_app(client, app, cohort_id):
    course = _course(app, "ai-foundations-live")
    uid = make_user(app, "stu@example.com")
    _enroll(app, uid, course["id"], cohort_id)
    make_user(app, "suman@example.com", role="admin")
    client.login("suman@example.com")
    s = _q(app, "SELECT * FROM live_sessions WHERE cohort_id = ? ORDER BY starts_at LIMIT 1", (cohort_id,), one=True)
    day = s["starts_at"][:10]
    client.post(f"/admin/sessions/{s['id']}", {"title": s["title"], "agenda": "", "starts_at": f"{day}T10:00",
                                               "ends_at": f"{day}T12:00", "zoom_url": "", "recording_url": "https://vimeo.com/123456789"})
    titles = [r["title"] for r in _q(app, "SELECT title FROM notifications WHERE user_id = ? AND kind = 'schedule' ORDER BY id", (uid,))]
    assert titles == [f"Schedule change: {s['title']}", f"Recording available: {s['title']}"]
    assert _q(app, "SELECT COUNT(*) n FROM outbox WHERE to_email = 'stu@example.com'", one=True)["n"] == 0  # email not ticked


def test_phase3_pages_render(client, app):
    course = _course(app, "python-essentials")
    uid = make_user(app, "r@example.com")
    _enroll(app, uid, course["id"])
    client.login("r@example.com")
    for url in ["/notifications/", "/dashboard/posts/", "/dashboard/posts/new", "/dashboard/progress",
                "/learn/python-essentials/forum/", "/blog/", "/blog/?by=instructor"]:
        assert client.get(url).status_code == 200, url
    for url in ["/admin/analytics", "/admin/comments", "/admin/notices", "/admin/announcements", "/admin/coupons",
                "/admin/coupons/new", "/admin/settings"]:
        assert client.get(url).status_code == 403, url
    make_user(app, "suman@example.com", role="admin")
    _switch(client, "suman@example.com")
    coupon = _q(app, "SELECT id FROM coupons LIMIT 1", one=True)["id"]
    for url in ["/admin/analytics", "/admin/comments?status=spam", "/admin/notices", "/admin/announcements", "/admin/coupons",
                "/admin/coupons/new", f"/admin/coupons/{coupon}/edit", "/admin/settings", "/admin/blog?status=pending",
                "/admin/orders?status=paid", f"/admin/courses/{course['id']}/students", "/admin/"]:
        assert client.get(url).status_code == 200, url
