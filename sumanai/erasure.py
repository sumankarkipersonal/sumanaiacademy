"""Deletion policies for the two records whose deletion touches everything else.

Students (account erasure). The Privacy Policy says account and learning records are kept
"for as long as your account is open" and order records "for 6 years". Deleting a student
therefore removes their personal data, learning records, posts and uploaded files, and
keeps their orders attached to an anonymised placeholder row (orders.user_id is NOT NULL).
Erasure is refused while money or a recurring charge is still in flight.

Courses. A course is deleted only while nobody has used it: no orders, enrollments,
learning records, certificates, reviews, waitlist entries or bundle memberships. Once
students have touched it, deletion would destroy their history (and orders block it at
the database level), so the admin is told why and offered "unpublish" instead.
"""
from .db import get_db, query, transaction
from .timeutil import utcnow_iso
from .uploads import remove

# --- Students ---------------------------------------------------------------------------------

def erasure_blockers(user) -> list[str]:
    """Reasons this account can't be erased right now (empty list = it can)."""
    if user["deleted_at"]:
        return ["This account has already been deleted."]
    if user["role"] != "student":
        return ["This is a staff account. Change its role to Student first."]
    reasons = []
    open_orders = query("SELECT COUNT(*) n FROM orders WHERE user_id = ? AND status IN ('pending', 'refund_required')",
                        (user["id"],), one=True)["n"]
    if open_orders:
        reasons.append(f"{open_orders} order{'s are' if open_orders != 1 else ' is'} pending or awaiting a refund. "
                       "Settle them in Orders first.")
    if query("SELECT 1 FROM subscriptions WHERE user_id = ? AND status = 'active'", (user["id"],), one=True):
        reasons.append("They have an active All-Access subscription. Cancel it first so they aren't charged again.")
    return reasons


def _user_files(user_id: int) -> list[tuple[str, str]]:
    files = [("submissions", r["stored_name"]) for r in
             query("SELECT stored_name FROM submissions WHERE user_id = ?", (user_id,))]
    files += [("feedback", r["feedback_file"]) for r in
              query("SELECT feedback_file FROM submissions WHERE user_id = ? AND COALESCE(feedback_file, '') != ''", (user_id,))]
    avatar = query("SELECT avatar FROM users WHERE id = ?", (user_id,), one=True)["avatar"]
    return files + ([("public", avatar)] if avatar else [])


def erase_student(user_id: int) -> None:
    """Erase a student's account in one transaction. The caller checks erasure_blockers()."""
    conn = get_db()
    files = _user_files(user_id)
    email = query("SELECT email FROM users WHERE id = ?", (user_id,), one=True)["email"]
    with transaction():
        # Every table that belongs to the user, found from the schema so new tables are covered:
        # CASCADE rows are deleted, SET NULL references are cleared. Orders (NO ACTION) stay.
        for (table,) in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'").fetchall():
            for fk in conn.execute(f'PRAGMA foreign_key_list("{table}")').fetchall():
                if fk["table"] != "users":
                    continue
                if fk["on_delete"] == "CASCADE":
                    conn.execute(f'DELETE FROM "{table}" WHERE "{fk["from"]}" = ?', (user_id,))
                elif fk["on_delete"] == "SET NULL":
                    conn.execute(f'UPDATE "{table}" SET "{fk["from"]}" = NULL WHERE "{fk["from"]}" = ?', (user_id,))
        conn.execute("DELETE FROM subscribers WHERE email = ?", (email,))
        has_orders = conn.execute("SELECT 1 FROM orders WHERE user_id = ?", (user_id,)).fetchone()
        if has_orders:
            conn.execute(
                "UPDATE users SET first_name = 'Deleted', last_name = 'student', email = ?, password_hash = '!', "
                "avatar = '', bio = '', interests = '', country = '', utm_source = '', utm_medium = '', utm_campaign = '', "
                "marketing_opt_in = 0, show_on_leaderboard = 0, last_login_at = NULL, deleted_at = ? WHERE id = ?",
                (f"deleted-{user_id}@deleted.invalid", utcnow_iso(), user_id))
        else:
            conn.execute("DELETE FROM users WHERE id = ?", (user_id,))
    for area, name in files:  # only after the commit, so a rollback never loses files
        remove(area, name)


# --- Courses ----------------------------------------------------------------------------------

COURSE_USAGE = [
    ("orders", "SELECT COUNT(*) FROM orders WHERE course_id = :c OR cohort_id IN (SELECT id FROM cohorts WHERE course_id = :c)"),
    ("enrollments (current or past)", "SELECT COUNT(*) FROM enrollments WHERE course_id = :c"),
    ("completed lessons", "SELECT COUNT(*) FROM lesson_progress WHERE lesson_id IN "
     "(SELECT l.id FROM lessons l JOIN chapters ch ON ch.id = l.chapter_id WHERE ch.course_id = :c)"),
    ("quiz attempts", "SELECT COUNT(*) FROM quiz_attempts WHERE quiz_id IN (SELECT id FROM quizzes WHERE course_id = :c)"),
    ("assignment submissions", "SELECT COUNT(*) FROM submissions WHERE assignment_id IN (SELECT id FROM assignments WHERE course_id = :c)"),
    ("certificates", "SELECT COUNT(*) FROM certificates WHERE course_id = :c"),
    ("reviews", "SELECT COUNT(*) FROM course_reviews WHERE course_id = :c"),
    ("discussions", "SELECT COUNT(*) FROM forum_threads WHERE course_id = :c"),
    ("waitlist entries", "SELECT COUNT(*) FROM waitlist WHERE course_id = :c"),
    ("bundles", "SELECT COUNT(DISTINCT bundle_id) FROM bundle_items WHERE course_id = :c "
     "OR cohort_id IN (SELECT id FROM cohorts WHERE course_id = :c)"),
]


def course_usage(course_id: int) -> list[str]:
    """What stops this course being deleted, e.g. ['3 orders', '2 reviews'] (empty = deletable)."""
    found = []
    for label, sql in COURSE_USAGE:
        n = get_db().execute(sql, {"c": course_id}).fetchone()[0]
        if n:
            found.append(f"{n} {label}")
    return found


def _course_files(course_id: int) -> list[tuple[str, str]]:
    c = {"c": course_id}
    lessons = "SELECT l.id FROM lessons l JOIN chapters ch ON ch.id = l.chapter_id WHERE ch.course_id = :c"
    files = [("public", r[0]) for r in get_db().execute("SELECT thumbnail FROM courses WHERE id = :c AND COALESCE(thumbnail, '') != ''", c)]
    files += [("videos", r[0]) for r in get_db().execute(f"SELECT video_file FROM lessons WHERE id IN ({lessons}) AND COALESCE(video_file, '') != ''", c)]
    files += [("resources", r[0]) for r in get_db().execute(f"SELECT stored_name FROM lesson_resources WHERE lesson_id IN ({lessons})", c)]
    # Chapter materials are stored at the top of the upload folder (admin.material_create).
    files += [("", r[0]) for r in get_db().execute(
        "SELECT stored_name FROM materials WHERE COALESCE(stored_name, '') != '' AND chapter_id IN (SELECT id FROM chapters WHERE course_id = :c)", c)]
    files += [("recordings", r[0]) for r in get_db().execute(
        "SELECT recording_file FROM live_sessions WHERE COALESCE(recording_file, '') != '' AND cohort_id IN (SELECT id FROM cohorts WHERE course_id = :c)", c)]
    return files


def delete_course(course_id: int) -> list[str]:
    """Delete an unused course with its chapters, lessons, quizzes, cohorts and files.
    Returns the usage that blocked it instead (nothing is deleted then)."""
    with transaction():  # usage is re-checked under the write lock, so a sale can't slip in between
        blockers = course_usage(course_id)
        if blockers:
            return blockers
        files = _course_files(course_id)
        get_db().execute("DELETE FROM courses WHERE id = ?", (course_id,))
    for area, name in files:
        remove(area, name)
    return []
