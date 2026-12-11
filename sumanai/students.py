"""Admin student directory: search & filters, a full per-student profile (enrollments,
progress, grades, attendance, login history, activity timeline), private admin notes,
and role management (staff roles + which courses a TA works on)."""
from flask import Blueprint, abort, flash, g, redirect, render_template, request, url_for

from .db import execute, page_arg, query, sql_int
from .erasure import erase_student, erasure_blockers
from .lms import course_progress
from .permissions import ROLE_LABELS, STAFF_ROLES, has_permission
from .security import admin_required, staff_courses
from .timeutil import utcnow_iso

bp = Blueprint("students", __name__, url_prefix="/admin/students")
PAGE_SIZE = 50


def _visible_user_ids_sql() -> tuple[str, list]:
    """TAs only see students in their assigned courses."""
    allowed = staff_courses(g.user)
    if allowed is None:
        return "", []
    if not allowed:
        return " AND 0", []
    marks = ",".join("?" * len(allowed))
    return f" AND u.id IN (SELECT user_id FROM enrollments WHERE course_id IN ({marks}))", list(allowed)


@bp.get("/")
@admin_required
def index():
    q = request.args.get("q", "").strip()
    role = request.args.get("role", "")
    course_id = request.args.get("course", type=sql_int)
    status = request.args.get("status", "")
    page = page_arg()
    sql = ("SELECT u.*, (SELECT COUNT(*) FROM enrollments e WHERE e.user_id = u.id AND e.status = 'active') AS n_courses, "
           "(SELECT COALESCE(SUM(amount_pence), 0) FROM orders o WHERE o.user_id = u.id AND o.status = 'paid') AS spent "
           "FROM users u WHERE u.deleted_at IS NULL")
    params: list = []
    if q:
        sql += " AND (u.email LIKE ? OR u.first_name || ' ' || u.last_name LIKE ?)"
        params += [f"%{q}%"] * 2
    if role in ROLE_LABELS:
        sql += " AND u.role = ?"
        params.append(role)
    elif role == "staff":
        sql += f" AND u.role IN ({','.join('?' * len(STAFF_ROLES))})"
        params += list(STAFF_ROLES)
    if course_id:
        sql += " AND u.id IN (SELECT user_id FROM enrollments WHERE course_id = ? AND status = 'active')"
        params.append(course_id)
    if status == "active30":
        sql += " AND u.last_login_at >= datetime('now', '-30 days')"
    elif status == "no_courses":
        sql += " AND NOT EXISTS (SELECT 1 FROM enrollments e WHERE e.user_id = u.id AND e.status = 'active')"
    scope, scope_params = _visible_user_ids_sql()
    sql += scope
    params += scope_params
    total = query(f"SELECT COUNT(*) n FROM ({sql})", params, one=True)["n"]
    rows = query(sql + " ORDER BY u.created_at DESC LIMIT ? OFFSET ?", (*params, PAGE_SIZE, (page - 1) * PAGE_SIZE))
    courses = query("SELECT id, title FROM courses ORDER BY title")
    return render_template("admin/students.html", rows=rows, q=q, role=role, course_id=course_id, status=status,
                           courses=courses, page=page, total=total, has_more=page * PAGE_SIZE < total,
                           role_labels=ROLE_LABELS)


def _student_or_404(user_id):
    user = query("SELECT * FROM users WHERE id = ? AND deleted_at IS NULL", (user_id,), one=True)
    if user is None:
        abort(404)
    allowed = staff_courses(g.user)
    if allowed is not None and not query(
            f"SELECT 1 FROM enrollments WHERE user_id = ? AND course_id IN ({','.join('?' * len(allowed)) or 'NULL'})",
            (user_id, *allowed), one=True):
        abort(403)
    return user


@bp.get("/<int:user_id>")
@admin_required
def detail(user_id):
    user = _student_or_404(user_id)
    enrollments = query("SELECT e.*, c.title, c.slug, c.course_type, ch.name AS cohort_name FROM enrollments e "
                        "JOIN courses c ON c.id = e.course_id LEFT JOIN cohorts ch ON ch.id = e.cohort_id "
                        "WHERE e.user_id = ? ORDER BY e.created_at DESC", (user_id,))
    progress = {e["course_id"]: course_progress(e["course_id"], user_id) for e in enrollments}
    quizzes = query("SELECT a.*, q.title, c.title AS course_title FROM quiz_attempts a JOIN quizzes q ON q.id = a.quiz_id "
                    "JOIN courses c ON c.id = q.course_id WHERE a.user_id = ? ORDER BY a.created_at DESC LIMIT 100", (user_id,))
    subs = query("SELECT s.*, a.title, a.max_points, c.title AS course_title FROM submissions s JOIN assignments a ON a.id = s.assignment_id "
                 "JOIN courses c ON c.id = a.course_id WHERE s.user_id = ? ORDER BY s.submitted_at DESC", (user_id,))
    attendance = query("SELECT at.*, s.title, s.starts_at, ch.name AS cohort_name FROM attendance at "
                       "JOIN live_sessions s ON s.id = at.session_id JOIN cohorts ch ON ch.id = s.cohort_id "
                       "WHERE at.user_id = ? ORDER BY s.starts_at DESC", (user_id,))
    present = sum(a["status"] != "absent" for a in attendance)
    orders = query("SELECT * FROM orders WHERE user_id = ? ORDER BY created_at DESC", (user_id,)) \
        if has_permission(g.user, "orders_view") else []
    certs = query("SELECT ce.*, c.title FROM certificates ce JOIN courses c ON c.id = ce.course_id WHERE ce.user_id = ?", (user_id,))
    logins = query("SELECT * FROM login_events WHERE user_id = ? ORDER BY id DESC LIMIT 30", (user_id,))
    notes = query("SELECT n.*, a.first_name AS author FROM admin_notes n LEFT JOIN users a ON a.id = n.author_id "
                  "WHERE n.user_id = ? ORDER BY n.id DESC", (user_id,))
    time_spent = query("SELECT COALESCE(SUM(seconds), 0) n FROM lesson_time WHERE user_id = ?", (user_id,), one=True)["n"]
    activity = query(
        "SELECT * FROM ("
        " SELECT lp.completed_at AS at, 'Completed lesson' AS what, l.title AS detail FROM lesson_progress lp JOIN lessons l ON l.id = lp.lesson_id WHERE lp.user_id = :u"
        " UNION ALL SELECT created_at, 'Quiz attempt', score || '/' || max_score FROM quiz_attempts WHERE user_id = :u"
        " UNION ALL SELECT submitted_at, 'Submitted assignment', original_name FROM submissions WHERE user_id = :u"
        " UNION ALL SELECT created_at, 'Forum post', substr(body, 1, 60) FROM forum_posts WHERE user_id = :u"
        " UNION ALL SELECT created_at, 'Enrolled', '' FROM enrollments WHERE user_id = :u"
        " UNION ALL SELECT created_at, CASE WHEN success THEN 'Logged in' ELSE 'Failed login' END, user_agent FROM login_events WHERE user_id = :u"
        ") ORDER BY at DESC LIMIT 60", {"u": user_id})
    assigned = {r["course_id"] for r in query("SELECT course_id FROM staff_courses WHERE user_id = ?", (user_id,))}
    courses = query("SELECT id, title FROM courses ORDER BY title")
    return render_template("admin/student_detail.html", u=user, enrollments=enrollments, progress=progress, quizzes=quizzes,
                           subs=subs, attendance=attendance, attendance_rate=round(present * 100 / len(attendance)) if attendance else None,
                           orders=orders, certs=certs, logins=logins, notes=notes, activity=activity, time_spent=time_spent,
                           role_labels=ROLE_LABELS, assigned=assigned, courses=courses,
                           can_change_role=has_permission(g.user, "settings") and g.user["id"] != user_id,
                           can_delete=has_permission(g.user, "settings") and g.user["id"] != user_id,
                           erasure_blockers=erasure_blockers(user))


@bp.post("/<int:user_id>/notes")
@admin_required
def add_note(user_id):
    _student_or_404(user_id)
    body = request.form.get("body", "").strip()
    if body:
        execute("INSERT INTO admin_notes (user_id, author_id, body, created_at) VALUES (?, ?, ?, ?)",
                (user_id, g.user["id"], body[:5000], utcnow_iso()))
        flash("Note added (only staff can see it).", "success")
    return redirect(url_for("students.detail", user_id=user_id) + "#notes")


@bp.post("/notes/<int:note_id>/delete")
@admin_required
def delete_note(note_id):
    note = query("SELECT * FROM admin_notes WHERE id = ?", (note_id,), one=True)
    if note is None:
        abort(404)
    _student_or_404(note["user_id"])
    if note["author_id"] != g.user["id"] and g.user["role"] != "admin":
        abort(403)
    execute("DELETE FROM admin_notes WHERE id = ?", (note_id,))
    return redirect(url_for("students.detail", user_id=note["user_id"]) + "#notes")


@bp.post("/<int:user_id>/role")
@admin_required
def change_role(user_id):
    if not has_permission(g.user, "settings") or g.user["id"] == user_id:
        abort(403)  # only super admins, and never on their own account (avoids locking yourself out)
    user = _student_or_404(user_id)
    role = request.form.get("role", "")
    if role not in ROLE_LABELS:
        abort(400)
    if user["role"] == "admin" and role != "admin" and \
            query("SELECT COUNT(*) n FROM users WHERE role = 'admin'", one=True)["n"] <= 1:
        flash("There must always be at least one super admin.", "error")
        return redirect(url_for("students.detail", user_id=user_id))
    execute("UPDATE users SET role = ? WHERE id = ?", (role, user_id))
    execute("DELETE FROM staff_courses WHERE user_id = ?", (user_id,))
    for cid in request.form.getlist("courses", type=sql_int) if role == "ta" else []:
        execute("INSERT OR IGNORE INTO staff_courses (user_id, course_id) VALUES (?, ?)", (user_id, cid))
    flash(f"Role set to {ROLE_LABELS[role]}.", "success")
    return redirect(url_for("students.detail", user_id=user_id))


@bp.post("/<int:user_id>/delete")
@admin_required
def delete_account(user_id):
    """Erase a student's account (see erasure.py for the policy). Super admins only."""
    if not has_permission(g.user, "settings") or g.user["id"] == user_id:
        abort(403)
    user = _student_or_404(user_id)
    name = f"{user['first_name']} {user['last_name']}"
    if request.form.get("confirm_email", "").strip().lower() != user["email"].lower():
        flash("Type the student's email address exactly to confirm deletion.", "error")
        return redirect(url_for("students.detail", user_id=user_id) + "#delete")
    if blockers := erasure_blockers(user):
        flash(f"{name}'s account can't be deleted yet: " + " ".join(blockers), "error")
        return redirect(url_for("students.detail", user_id=user_id) + "#delete")
    erase_student(user_id)
    flash(f"{name}'s account and learning records were deleted. Their order records are kept, anonymised, "
          "for tax purposes.", "success")
    return redirect(url_for("students.index"))
