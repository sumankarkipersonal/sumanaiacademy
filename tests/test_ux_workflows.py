"""UX & functional-completeness audit (docs/UX_WORKFLOW_AUDIT.md): student deletion, course
deletion, the profile photo lifecycle and the interaction safeguards. Each workflow is
checked to its verified end state (database, files, sessions, listings), and every refusal
is checked too."""
import io
from pathlib import Path

import pytest

from sumanai import db
from sumanai.timeutil import utcnow_iso

from .conftest import Client, make_user

PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 64


def _q(app, sql, params=(), one=False):
    with app.app_context():
        return db.query(sql, params, one=one)


def _x(app, sql, params=()):
    with app.app_context():
        return db.execute(sql, params)


def _as(app, role, email=None):
    email = email or f"{role}@ux.test"
    make_user(app, email, role)
    c = Client(app)
    c.login(email)
    return c


def _student_with_history(app, email="leaver@ux.test", paid=True):
    """A student with an order, an enrollment, progress, a note, a photo and a newsletter subscription."""
    uid = make_user(app, email)
    course = _q(app, "SELECT * FROM courses WHERE course_type = 'self_paced' ORDER BY id", one=True)
    lesson = _q(app, "SELECT l.id FROM lessons l JOIN chapters c ON c.id = l.chapter_id WHERE c.course_id = ? LIMIT 1",
                (course["id"],), one=True)
    order_id = None
    if paid:
        order_id = _x(app, "INSERT INTO orders (user_id, kind, course_id, amount_pence, currency, gateway, status, created_at, paid_at) "
                           "VALUES (?, 'course', ?, 1000, 'GBP', 'test', 'paid', ?, ?)", (uid, course["id"], utcnow_iso(), utcnow_iso()))
    _x(app, "INSERT INTO enrollments (user_id, course_id, order_id, source, created_at) VALUES (?, ?, ?, ?, ?)",
       (uid, course["id"], order_id, "purchase" if paid else "manual", utcnow_iso()))
    _x(app, "INSERT INTO lesson_progress (user_id, lesson_id, completed_at) VALUES (?, ?, ?)", (uid, lesson["id"], utcnow_iso()))
    _x(app, "INSERT INTO admin_notes (user_id, body, created_at) VALUES (?, 'private', ?)", (uid, utcnow_iso()))
    _x(app, "INSERT INTO subscribers (email, status, created_at) VALUES (?, 'subscribed', ?)", (email, utcnow_iso()))
    photo = Path(app.config["UPLOAD_FOLDER"]) / "public" / "leaver.png"
    photo.parent.mkdir(parents=True, exist_ok=True)
    photo.write_bytes(PNG)
    _x(app, "UPDATE users SET avatar = 'leaver.png', bio = 'about me' WHERE id = ?", (uid,))
    return uid, course, order_id, photo


# --- Student deletion (account erasure) -------------------------------------------------------

def test_deleting_a_student_erases_their_data_and_keeps_anonymised_orders(app):
    uid, course, order_id, photo = _student_with_history(app)
    student = Client(app)
    student.login("leaver@ux.test")
    assert student.get("/dashboard/").status_code == 200
    admin = _as(app, "admin")

    page = admin.get(f"/admin/students/{uid}").get_data(as_text=True)
    assert "Delete this student's account" in page and "1 order record is kept" in page

    r = admin.post(f"/admin/students/{uid}/delete", {"confirm_email": "LEAVER@ux.test "})
    assert r.status_code == 302 and r.headers["Location"].endswith("/admin/students/")
    user = _q(app, "SELECT * FROM users WHERE id = ?", (uid,), one=True)
    assert user["deleted_at"] and user["email"] == f"deleted-{uid}@deleted.invalid"
    assert (user["first_name"], user["avatar"], user["bio"], user["password_hash"]) == ("Deleted", "", "", "!")
    # Orders are kept (tax records); everything else that belonged to the student is gone.
    assert _q(app, "SELECT user_id, status FROM orders WHERE id = ?", (order_id,), one=True)["user_id"] == uid
    for table in ("enrollments", "lesson_progress", "admin_notes"):
        assert not _q(app, f"SELECT 1 FROM {table} WHERE user_id = ?", (uid,)), table
    assert not _q(app, "SELECT 1 FROM subscribers WHERE email = 'leaver@ux.test'")
    assert not photo.exists()
    # Their session ends, they can't log in again, and they leave listings and counts.
    assert student.get("/dashboard/").status_code == 302
    assert Client(app).login("leaver@ux.test").status_code == 200  # login form re-rendered with an error
    listing = admin.get("/admin/students/?q=deleted").get_data(as_text=True)
    assert "Deleted student" not in listing and "Nobody matches" in listing
    assert admin.get(f"/admin/students/{uid}").status_code == 404
    assert _q(app, "SELECT 1 FROM audit_log WHERE action = 'students.delete_account'")


def test_a_student_without_orders_is_removed_completely(app):
    uid, *_ = _student_with_history(app, "noorders@ux.test", paid=False)
    admin = _as(app, "admin")
    admin.post(f"/admin/students/{uid}/delete", {"confirm_email": "noorders@ux.test"})
    assert _q(app, "SELECT 1 FROM users WHERE id = ?", (uid,)) == []


def test_student_deletion_is_refused_when_unsafe_or_unconfirmed(app):
    uid, course, *_ = _student_with_history(app)
    admin = _as(app, "admin")
    # Wrong confirmation: nothing happens.
    r = admin.post(f"/admin/students/{uid}/delete", {"confirm_email": "someone@else"})
    assert r.headers["Location"].endswith("#delete")
    assert _q(app, "SELECT deleted_at FROM users WHERE id = ?", (uid,), one=True)["deleted_at"] is None
    # Money in flight blocks erasure.
    _x(app, "INSERT INTO orders (user_id, kind, course_id, amount_pence, currency, gateway, status, created_at) "
            "VALUES (?, 'course', ?, 1000, 'GBP', 'test', 'refund_required', ?)", (uid, course["id"], utcnow_iso()))
    _x(app, "INSERT INTO subscriptions (user_id, plan, gateway, status, current_period_end, created_at) "
            "VALUES (?, 'monthly', 'test', 'active', '2099-01-01T00:00:00+00:00', ?)", (uid, utcnow_iso()))
    page = admin.get(f"/admin/students/{uid}").get_data(as_text=True)
    assert "Not possible yet" in page and "awaiting a refund" in page and "All-Access subscription" in page
    assert "Delete account permanently" not in page
    admin.post(f"/admin/students/{uid}/delete", {"confirm_email": "leaver@ux.test"})
    assert _q(app, "SELECT deleted_at FROM users WHERE id = ?", (uid,), one=True)["deleted_at"] is None


@pytest.mark.parametrize("role", ["instructor", "support", "ta", "content_manager"])
def test_only_super_admins_can_delete_student_accounts(app, role):
    uid, *_ = _student_with_history(app)
    staff = _as(app, role)
    assert staff.post(f"/admin/students/{uid}/delete", {"confirm_email": "leaver@ux.test"}).status_code == 403
    assert _q(app, "SELECT deleted_at FROM users WHERE id = ?", (uid,), one=True)["deleted_at"] is None
    if role in ("instructor", "support"):
        assert "Delete this student's account" not in staff.get(f"/admin/students/{uid}").get_data(as_text=True)


def test_staff_accounts_and_your_own_account_cannot_be_deleted(app):
    admin = _as(app, "admin")
    me = _q(app, "SELECT id FROM users WHERE email = 'admin@ux.test'", one=True)["id"]
    assert admin.post(f"/admin/students/{me}/delete", {"confirm_email": "admin@ux.test"}).status_code == 403
    staff_id = make_user(app, "teacher@ux.test", "instructor")
    assert "Staff accounts can't be deleted" in admin.get(f"/admin/students/{staff_id}").get_data(as_text=True)
    admin.post(f"/admin/students/{staff_id}/delete", {"confirm_email": "teacher@ux.test"})
    assert _q(app, "SELECT role FROM users WHERE id = ?", (staff_id,), one=True)["role"] == "instructor"


# --- Course deletion ---------------------------------------------------------------------------

def _unused_course(app):
    now = utcnow_iso()
    cid = _x(app, "INSERT INTO courses (slug, title, course_type, created_at, updated_at) VALUES ('scratch', 'Scratch course', 'self_paced', ?, ?)",
             (now, now))
    ch = _x(app, "INSERT INTO chapters (course_id, position, title) VALUES (?, 1, 'Intro')", (cid,))
    _x(app, "INSERT INTO lessons (chapter_id, title, video_file, created_at, updated_at) VALUES (?, 'Hello', 'v.mp4', ?, ?)", (ch, now, now))
    video = Path(app.config["UPLOAD_FOLDER"]) / "videos" / "v.mp4"
    video.parent.mkdir(parents=True, exist_ok=True)
    video.write_bytes(b"x")
    return cid, video


def test_an_unused_course_can_be_deleted_with_its_content_and_files(app):
    cid, video = _unused_course(app)
    cm = _as(app, "content_manager")
    page = cm.get(f"/admin/courses/{cid}").get_data(as_text=True)
    assert "Delete course permanently" in page
    r = cm.post(f"/admin/courses/{cid}/delete", {"confirm_title": "Scratch course"})
    assert r.headers["Location"].endswith("/admin/courses")
    assert _q(app, "SELECT 1 FROM courses WHERE id = ?", (cid,)) == []
    assert _q(app, "SELECT 1 FROM chapters WHERE course_id = ?", (cid,)) == []
    assert not video.exists()
    assert "Scratch course” and its content were deleted" in cm.get("/admin/courses").get_data(as_text=True)
    assert "Scratch course" not in cm.get("/admin/courses").get_data(as_text=True)  # gone from the list
    assert _q(app, "SELECT 1 FROM audit_log WHERE action = 'admin.course_delete'")


def test_a_course_students_have_used_is_kept_and_unpublish_is_offered(app):
    _uid, course, order_id, _photo = _student_with_history(app)
    admin = _as(app, "admin")
    page = admin.get(f"/admin/courses/{course['id']}").get_data(as_text=True)
    assert "can't be deleted because students have used it" in page and "1 orders" in page
    assert "Delete course permanently" not in page
    r = admin.post(f"/admin/courses/{course['id']}/delete", {"confirm_title": course["title"]})
    assert r.headers["Location"].endswith("#danger")
    assert _q(app, "SELECT 1 FROM courses WHERE id = ?", (course["id"],))
    assert _q(app, "SELECT 1 FROM orders WHERE id = ?", (order_id,))
    # Unpublish hides it from the catalogue; the enrolled student keeps access.
    admin.post(f"/admin/courses/{course['id']}/publish")
    assert _q(app, "SELECT is_published FROM courses WHERE id = ?", (course["id"],), one=True)["is_published"] == 0
    assert course["title"] not in Client(app).get("/courses").get_data(as_text=True)
    student = Client(app)
    student.login("leaver@ux.test")
    assert student.get(f"/learn/{course['slug']}/").status_code == 200


def test_course_deletion_needs_the_title_and_the_content_permission(app):
    cid, _video = _unused_course(app)
    admin = _as(app, "admin")
    admin.post(f"/admin/courses/{cid}/delete", {"confirm_title": "scratch"})
    assert _q(app, "SELECT 1 FROM courses WHERE id = ?", (cid,))
    for role in ("support", "ta"):
        assert _as(app, role).post(f"/admin/courses/{cid}/delete", {"confirm_title": "Scratch course"}).status_code == 403
        assert _as(app, role, f"{role}2@ux.test").post(f"/admin/courses/{cid}/publish").status_code == 403
    assert _q(app, "SELECT 1 FROM courses WHERE id = ?", (cid,))


# --- Profile photo lifecycle -------------------------------------------------------------------

def test_profile_photo_upload_display_replace_remove(app):
    make_user(app, "pic@ux.test")
    c = Client(app)
    c.login("pic@ux.test")
    # Invalid files are refused with a message and nothing is stored.
    c.post("/dashboard/account/photo", {"photo": (io.BytesIO(b"not an image"), "x.png")}, content_type="multipart/form-data")
    assert _q(app, "SELECT avatar FROM users WHERE email = 'pic@ux.test'", one=True)["avatar"] == ""
    c.post("/dashboard/account/photo", {"photo": (io.BytesIO(PNG + b"\x00" * (2 * 1024 * 1024)), "big.png")},
           content_type="multipart/form-data")
    assert _q(app, "SELECT avatar FROM users WHERE email = 'pic@ux.test'", one=True)["avatar"] == ""
    # Upload: stored, served, and shown in the header on every page (not just the profile).
    r = c.post("/dashboard/account/photo", {"photo": (io.BytesIO(PNG), "me.png")}, content_type="multipart/form-data")
    assert r.headers["Location"].endswith("/dashboard/profile#photo")
    first = _q(app, "SELECT avatar FROM users WHERE email = 'pic@ux.test'", one=True)["avatar"]
    assert first and c.get(f"/media/{first}").status_code == 200
    for path in ("/dashboard/", "/courses", "/dashboard/profile"):
        assert f"/media/{first}" in c.get(path).get_data(as_text=True), path
    # Staff see it in the student list and on the student record.
    admin = _as(app, "admin")
    uid = _q(app, "SELECT id FROM users WHERE email = 'pic@ux.test'", one=True)["id"]
    assert f"/media/{first}" in admin.get("/admin/students/?q=pic").get_data(as_text=True)
    assert f"/media/{first}" in admin.get(f"/admin/students/{uid}").get_data(as_text=True)
    # Replace: the new file is used everywhere and the old file is deleted.
    c.post("/dashboard/account/photo", {"photo": (io.BytesIO(PNG), "me2.png")}, content_type="multipart/form-data")
    second = _q(app, "SELECT avatar FROM users WHERE id = ?", (uid,), one=True)["avatar"]
    assert second != first and not (Path(app.config["UPLOAD_FOLDER"]) / "public" / first).exists()
    assert f"/media/{second}" in c.get("/dashboard/").get_data(as_text=True)
    # Remove: initials fallback everywhere, file gone.
    c.post("/dashboard/account/photo", {"remove": "1"})
    assert _q(app, "SELECT avatar FROM users WHERE id = ?", (uid,), one=True)["avatar"] == ""
    assert not (Path(app.config["UPLOAD_FOLDER"]) / "public" / second).exists()
    page = c.get("/dashboard/profile").get_data(as_text=True)
    assert "/media/" + second not in page and 'class="av-initials">TU<' in page


def test_admin_header_shows_the_staff_members_photo(app):
    admin = _as(app, "admin")
    admin.post("/dashboard/account/photo", {"photo": (io.BytesIO(PNG), "a.png")}, content_type="multipart/form-data")
    name = _q(app, "SELECT avatar FROM users WHERE email = 'admin@ux.test'", one=True)["avatar"]
    assert f"/media/{name}" in admin.get("/admin/").get_data(as_text=True)


# --- Interaction safeguards --------------------------------------------------------------------

def test_destructive_actions_ask_for_confirmation(app):
    """Every delete/remove/cancel form on these admin pages carries data-confirm."""
    import re
    admin = _as(app, "admin")
    cohort = _q(app, "SELECT * FROM cohorts ORDER BY id", one=True)
    lesson = _q(app, "SELECT id FROM lessons ORDER BY id", one=True)
    now = utcnow_iso()
    _x(app, "INSERT INTO live_sessions (cohort_id, title, starts_at, ends_at) VALUES (?, 'S1', ?, ?)", (cohort["id"], now, now))
    uid = make_user(app, "waiting@ux.test")
    _x(app, "INSERT INTO waitlist (user_id, course_id, cohort_id, created_at) VALUES (?, ?, ?, ?)",
       (uid, cohort["course_id"], cohort["id"], now))
    pages = [f"/admin/cohorts/{cohort['id']}", f"/admin/courses/{cohort['course_id']}", "/admin/coaching/slots"]
    _x(app, "UPDATE lessons SET video_file = 'v.mp4' WHERE id = ?", (lesson["id"],))
    pages.append(f"/admin/content/lessons/{lesson['id']}/extras")
    checked = 0
    for path in pages:
        r = admin.get(path)
        if r.status_code != 200:
            continue
        for form in re.findall(r"<form[^>]*>", r.get_data(as_text=True)):
            if re.search(r"(delete|remove|cancel)", form, re.I) and 'method="post"' in form:
                checked += 1
                assert "data-confirm" in form, (path, form)
    assert checked >= 3
