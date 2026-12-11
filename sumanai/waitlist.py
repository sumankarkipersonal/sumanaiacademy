"""Waitlists and "notify me".

* Full cohort (or one set to "Waitlist active"): students join the waitlist. Whenever
  seats open up (an unenrollment, a refund, more capacity), `run-jobs` emails the
  earliest waiters, one per free seat; seats then go to whoever enrolls first.
* Course with no upcoming cohort: "Notify me" signs students up to hear when the next
  cohort is announced. Creating an open cohort emails them straight away.
"""
from flask import Blueprint, abort, current_app, flash, g, redirect, request, url_for

from .db import execute, is_enrolled, query, seats_taken
from .emails import send_template
from .enrollment import cohort_availability
from .notifications import notify, path_for
from .security import admin_required, learner_required, login_required
from .timeutil import utcnow_iso

bp = Blueprint("waitlist", __name__)


def waitlist_for(user_id: int, course_id: int, cohort_id: int | None):
    return query("SELECT * FROM waitlist WHERE user_id = ? AND course_id = ? AND IFNULL(cohort_id, 0) = ?",
                 (user_id, course_id, cohort_id or 0), one=True)


def _absolute(path: str) -> str:
    return current_app.config["SITE_URL"].rstrip("/") + path


@bp.post("/cohorts/<int:cohort_id>/waitlist")
@learner_required
def join_cohort(cohort_id):
    cohort = query("SELECT ch.*, c.slug, c.is_published FROM cohorts ch JOIN courses c ON c.id = ch.course_id WHERE ch.id = ?",
                   (cohort_id,), one=True)
    if cohort is None or cohort["status"] == "draft" or not cohort["is_published"]:
        abort(404)
    back = url_for("public.course_detail", slug=cohort["slug"]) + f"#cohort-{cohort_id}"
    if request.form.get("leave"):
        execute("DELETE FROM waitlist WHERE user_id = ? AND cohort_id = ?", (g.user["id"], cohort_id))
        flash("You've left the waitlist.", "info")
    elif is_enrolled(g.user["id"], cohort_id):
        flash("You already have a place in this cohort.", "info")
    elif not cohort_availability(cohort).can_join_waitlist:
        flash("This cohort isn't taking a waitlist right now.", "info")
    else:
        execute("INSERT OR IGNORE INTO waitlist (course_id, cohort_id, user_id, created_at) VALUES (?, ?, ?, ?)",
                (cohort["course_id"], cohort_id, g.user["id"], utcnow_iso()))
        pos = query("SELECT COUNT(*) n FROM waitlist WHERE cohort_id = ? AND created_at <= "
                    "(SELECT created_at FROM waitlist WHERE cohort_id = ? AND user_id = ?)", (cohort_id, cohort_id, g.user["id"]),
                    one=True)["n"]
        flash(f"You're on the waitlist (position {pos}). We'll email you the moment a seat opens.", "success")
    return redirect(back)


@bp.post("/courses/<int:course_id>/notify-me")
@login_required
def notify_me(course_id):
    course = query("SELECT * FROM courses WHERE id = ? AND is_published = 1", (course_id,), one=True)
    if course is None:
        abort(404)
    if request.form.get("leave"):
        execute("DELETE FROM waitlist WHERE user_id = ? AND course_id = ? AND cohort_id IS NULL", (g.user["id"], course_id))
        flash("You won't get dates for this course any more.", "info")
    else:
        execute("INSERT OR IGNORE INTO waitlist (course_id, cohort_id, user_id, created_at) VALUES (?, NULL, ?, ?)",
                (course_id, g.user["id"], utcnow_iso()))
        flash("Done! We'll email you as soon as the next cohort is announced.", "success")
    return redirect(url_for("public.course_detail", slug=course["slug"]))


def announce_new_cohort(cohort_id: int) -> int:
    """Email everyone who asked to hear about the course's next cohort."""
    cohort = query("SELECT ch.*, c.title, c.slug FROM cohorts ch JOIN courses c ON c.id = ch.course_id WHERE ch.id = ?",
                   (cohort_id,), one=True)
    if cohort is None or cohort["status"] != "open":
        return 0
    rows = query("SELECT w.id, u.id AS uid, u.email, u.first_name FROM waitlist w JOIN users u ON u.id = w.user_id "
                 "WHERE w.course_id = ? AND w.cohort_id IS NULL", (cohort["course_id"],))
    link = path_for("public.course_detail", slug=cohort["slug"])
    for r in rows:
        send_template(r["email"], "new_cohort", first_name=r["first_name"], course=cohort["title"], item=cohort["name"],
                      link=_absolute(link))
        notify(r["uid"], "waitlist", f"New dates: {cohort['name']}", "Enrollment is open.", link)
        execute("UPDATE waitlist SET notified_at = ? WHERE id = ?", (utcnow_iso(), r["id"]))
    return len(rows)


def notify_open_seats() -> int:
    """run-jobs: for each cohort with free seats, email that many un-notified waiters (earliest first)."""
    sent = 0
    for cohort in query("SELECT ch.*, c.slug FROM cohorts ch JOIN courses c ON c.id = ch.course_id "
                        "WHERE ch.status IN ('open', 'waitlist') AND EXISTS (SELECT 1 FROM waitlist w "
                        "WHERE w.cohort_id = ch.id AND w.notified_at IS NULL)"):
        av = cohort_availability(cohort)
        if cohort["status"] == "waitlist" or av.state not in {"open"}:
            continue
        free = cohort["capacity"] - seats_taken(cohort["id"])
        if free <= 0:
            continue
        waiting = query("SELECT w.id, u.id AS uid, u.email, u.first_name FROM waitlist w JOIN users u ON u.id = w.user_id "
                        "WHERE w.cohort_id = ? AND w.notified_at IS NULL ORDER BY w.created_at LIMIT ?", (cohort["id"], free))
        link = path_for("public.course_detail", slug=cohort["slug"])
        for r in waiting:
            send_template(r["email"], "waitlist_open", first_name=r["first_name"], item=cohort["name"],
                          link=_absolute(link) + f"#cohort-{cohort['id']}")
            notify(r["uid"], "waitlist", f"A seat opened: {cohort['name']}", "Enroll soon: seats go first come, first served.", link)
            execute("UPDATE waitlist SET notified_at = ? WHERE id = ?", (utcnow_iso(), r["id"]))
            sent += 1
    return sent


@bp.post("/admin/cohorts/<int:cohort_id>/waitlist/<int:entry_id>/remove")
@admin_required
def admin_remove(cohort_id, entry_id):
    execute("DELETE FROM waitlist WHERE id = ? AND cohort_id = ?", (entry_id, cohort_id))
    return redirect(url_for("admin.cohort_manage", cohort_id=cohort_id) + "#waitlist")


@bp.post("/admin/cohorts/<int:cohort_id>/waitlist/renotify")
@admin_required
def admin_renotify(cohort_id):
    execute("UPDATE waitlist SET notified_at = NULL WHERE cohort_id = ?", (cohort_id,))
    flash("Waitlist will be re-notified the next time seats are free (run-jobs).", "info")
    return redirect(url_for("admin.cohort_manage", cohort_id=cohort_id) + "#waitlist")
