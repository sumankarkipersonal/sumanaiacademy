"""Certificates of completion.

A student is eligible once the course has something to complete and they have:
finished every lesson, passed every published quiz, and had every published
assignment graded. The instructor can also issue (or revoke) a certificate by hand,
e.g. for a live cohort judged on attendance. Each certificate has a public
verification page at /certificates/<code>, printable to PDF from the browser.
"""
import secrets

from flask import Blueprint, abort, flash, g, redirect, render_template, request, url_for

from .db import execute, query, sql_int
from .gamification import award_badges
from .lms import can_access_course, course_progress, progress_map
from .marketing import emit_event
from .notifications import notify
from .security import admin_required, learner_required, require_course_scope
from .timeutil import utcnow_iso

bp = Blueprint("certificates", __name__)


def completion(user_id: int, course_id: int) -> dict:
    done, total, pct = course_progress(course_id, user_id)
    quizzes = query("SELECT q.id, EXISTS (SELECT 1 FROM quiz_attempts a WHERE a.quiz_id = q.id AND a.user_id = ? "
                    "AND a.passed = 1) AS passed FROM quizzes q WHERE q.course_id = ? AND q.is_published = 1",
                    (user_id, course_id))
    assignments = query("SELECT a.id, EXISTS (SELECT 1 FROM submissions s WHERE s.assignment_id = a.id AND s.user_id = ? "
                        "AND s.grade IS NOT NULL) AS graded FROM assignments a WHERE a.course_id = ? AND a.is_published = 1",
                        (user_id, course_id))
    passed = sum(q["passed"] for q in quizzes)
    graded = sum(a["graded"] for a in assignments)
    has_requirements = bool(total or quizzes or assignments)
    return {
        "lessons_done": done, "lessons_total": total, "pct": pct,
        "quizzes_passed": passed, "quizzes_total": len(quizzes),
        "assignments_graded": graded, "assignments_total": len(assignments),
        "eligible": has_requirements and done == total and passed == len(quizzes) and graded == len(assignments),
    }


def eligible_users(course_id: int, pmap=None) -> set[int]:
    """Batch version of completion()['eligible'] for every student in a course (a few
    grouped queries instead of several per student)."""
    total, progress = pmap or progress_map(course_id)
    n_quizzes = query("SELECT COUNT(*) n FROM quizzes WHERE course_id = ? AND is_published = 1", (course_id,), one=True)["n"]
    n_assign = query("SELECT COUNT(*) n FROM assignments WHERE course_id = ? AND is_published = 1", (course_id,), one=True)["n"]
    if not (total or n_quizzes or n_assign):
        return set()
    passed = {r["user_id"]: r["n"] for r in query(
        "SELECT a.user_id, COUNT(DISTINCT a.quiz_id) n FROM quiz_attempts a JOIN quizzes q ON q.id = a.quiz_id "
        "WHERE q.course_id = ? AND q.is_published = 1 AND a.passed = 1 GROUP BY a.user_id", (course_id,))}
    graded = {r["user_id"]: r["n"] for r in query(
        "SELECT s.user_id, COUNT(*) n FROM submissions s JOIN assignments a ON a.id = s.assignment_id "
        "WHERE a.course_id = ? AND a.is_published = 1 AND s.grade IS NOT NULL GROUP BY s.user_id", (course_id,))}
    users = {r["user_id"] for r in query("SELECT DISTINCT user_id FROM enrollments WHERE course_id = ? AND status = 'active'",
                                         (course_id,))}
    return {u for u in users
            if progress.get(u, (0,))[0] == total and passed.get(u, 0) == n_quizzes and graded.get(u, 0) == n_assign}


def certificate_for(user_id: int, course_id: int):
    return query("SELECT * FROM certificates WHERE user_id = ? AND course_id = ?", (user_id, course_id), one=True)


def _new_code() -> str:
    raw = secrets.token_hex(4).upper()
    return f"SA-{raw[:4]}-{raw[4:]}"


def issue_certificate(user_id: int, course_id: int, issued_by: str = "auto", order_id: int | None = None):
    """Idempotent: returns the existing certificate if there is one."""
    existing = certificate_for(user_id, course_id)
    if existing:
        return existing
    code = _new_code()
    while query("SELECT 1 FROM certificates WHERE code = ?", (code,), one=True):
        code = _new_code()
    execute("INSERT INTO certificates (user_id, course_id, code, issued_by, order_id, issued_at) VALUES (?, ?, ?, ?, ?, ?)",
            (user_id, course_id, code, issued_by, order_id, utcnow_iso()))
    course = query("SELECT title FROM courses WHERE id = ?", (course_id,), one=True)
    link = url_for("certificates.view", code=code)
    notify(user_id, "certificate", f"Certificate earned: {course['title']}",
           "Congratulations! Your certificate of completion is ready to view, print or share.", link, email=True)
    award_badges(user_id)
    user = query("SELECT email, first_name, last_name FROM users WHERE id = ?", (user_id,), one=True)
    emit_event("certificate.issued", {"email": user["email"], "first_name": user["first_name"], "last_name": user["last_name"],
                                      "course": course["title"], "code": code})
    return certificate_for(user_id, course_id)


# --- Student -------------------------------------------------------------------------

@bp.post("/learn/<slug>/certificate")
@learner_required
def claim(slug):
    course = query("SELECT * FROM courses WHERE slug = ?", (slug,), one=True)
    if course is None:
        abort(404)
    if not can_access_course(g.user, course["id"]):
        abort(403)
    status = completion(g.user["id"], course["id"])
    if not status["eligible"]:
        flash("Finish every lesson, pass every quiz and have your assignments graded to earn the certificate.", "info")
        return redirect(url_for("learn.overview", slug=slug))
    existing = certificate_for(g.user["id"], course["id"])
    if existing is None and course["certificate_price_pence"] > 0:
        from .shop import buy_certificate
        return buy_certificate(course)
    cert = existing or issue_certificate(g.user["id"], course["id"])
    return redirect(url_for("certificates.view", code=cert["code"]))


@bp.get("/certificates/<code>")
def view(code):
    cert = query("SELECT c.*, u.first_name, u.last_name, co.title AS course_title, co.course_type "
                 "FROM certificates c JOIN users u ON u.id = c.user_id JOIN courses co ON co.id = c.course_id "
                 "WHERE c.code = ?", (code.upper(),), one=True)
    if cert is None:
        abort(404)
    return render_template("certificates/view.html", cert=cert,
                           verify_url=url_for("certificates.view", code=cert["code"], _external=True))


# --- Admin ---------------------------------------------------------------------------

@bp.post("/admin/courses/<int:course_id>/certificates")
@admin_required
def admin_issue(course_id):
    require_course_scope(course_id)
    user_id = request.form.get("user_id", type=sql_int)
    if not query("SELECT 1 FROM enrollments WHERE user_id = ? AND course_id = ?", (user_id, course_id), one=True):
        abort(404)
    issue_certificate(user_id, course_id, issued_by="admin")
    flash("Certificate issued and the student notified.", "success")
    return redirect(url_for("admin_lms.course_students", course_id=course_id))


@bp.post("/admin/certificates/<int:cert_id>/revoke")
@admin_required
def admin_revoke(cert_id):
    cert = query("SELECT * FROM certificates WHERE id = ?", (cert_id,), one=True)
    if cert is None:
        abort(404)
    require_course_scope(cert["course_id"])
    execute("DELETE FROM certificates WHERE id = ?", (cert_id,))
    flash("Certificate revoked. Its verification link no longer works.", "info")
    return redirect(url_for("admin_lms.course_students", course_id=cert["course_id"]))
