"""Reporting: the admin analytics dashboard (sales, engagement, cohort performance),
a transactions CSV export, and each student's own progress & performance page.

Dates in reports are UTC calendar days. Figures are computed on demand; at Phase 4
scale these move to cached/materialised aggregates.
"""
import csv
import io
import time
from collections import OrderedDict
from datetime import date, timedelta

from flask import Blueprint, Response, g, render_template, request

from .cache import cached
from .certificates import certificate_for, completion
from .db import query
from .lms import progress_map, progress_of
from .security import admin_required, login_required
from .timeutil import utcnow

bp = Blueprint("analytics", __name__)
ANALYTICS_TTL = 60  # seconds

RANGES = OrderedDict([("7", "Last 7 days"), ("30", "Last 30 days"), ("90", "Last 90 days"),
                      ("365", "Last 12 months"), ("all", "All time"), ("custom", "Custom")])


def date_range():
    """Read ?range= / ?from=&to= into (start, end, preset), inclusive dates."""
    today = utcnow().date()
    preset = request.args.get("range", "30")
    if preset not in RANGES:
        preset = "30"
    start, end = today - timedelta(days=29), today
    if preset == "custom":
        try:
            start = date.fromisoformat(request.args.get("from", ""))
            end = date.fromisoformat(request.args.get("to", ""))
        except ValueError:
            preset = "30"
        if start > end:
            start, end = end, start
    elif preset == "all":
        first = query("SELECT MIN(substr(created_at, 1, 10)) d FROM users", one=True)["d"]
        start = date.fromisoformat(first) if first else today
    else:
        start = today - timedelta(days=int(preset) - 1)
    return start, end, preset


def _bounds(start: date, end: date) -> tuple[str, str]:
    return start.isoformat(), (end + timedelta(days=1)).isoformat()


def _bucket_key(d: date, grain: str) -> date:
    if grain == "week":
        return d - timedelta(days=d.weekday())
    if grain == "month":
        return d.replace(day=1)
    return d


def time_series(start: date, end: date, rows, value_key=None):
    """Bucket rows (each with an ISO 'at' and optional value) into day/week/month bars."""
    span = (end - start).days + 1
    grain = "day" if span <= 45 else "week" if span <= 200 else "month"
    buckets: OrderedDict = OrderedDict()
    d = _bucket_key(start, grain)
    while d <= end:
        buckets[d] = 0
        if grain == "day":
            d += timedelta(days=1)
        elif grain == "week":
            d += timedelta(days=7)
        else:
            d = (d.replace(day=28) + timedelta(days=4)).replace(day=1)
    for r in rows:
        k = _bucket_key(date.fromisoformat(r["at"][:10]), grain)
        if k in buckets:
            buckets[k] += r[value_key] if value_key else 1
    fmt = {"day": "%d %b", "week": "w/c %d %b", "month": "%b %Y"}[grain]
    return bar_chart([{"label": k.strftime(fmt), "value": v} for k, v in buckets.items()], grain)


def _nice_ceiling(v: float) -> float:
    if v <= 0:
        return 1
    mag = 10 ** (len(str(int(v))) - 1)
    for step in (1, 2, 2.5, 5, 10):
        if v <= step * mag:
            return step * mag
    return 10 * mag


def bar_chart(points, grain="day", width=720, height=220):
    """Pre-compute SVG geometry for a single-series bar chart: bars anchored to the
    baseline with rounded data ends, a 2px gap between bars, three recessive gridlines,
    thinned x labels, and only the peak bar direct-labelled."""
    left, right, top, bottom = 56, 8, 14, 30
    plot_w, plot_h = width - left - right, height - top - bottom
    n = max(len(points), 1)
    ceiling = _nice_ceiling(max((p["value"] for p in points), default=0))
    slot = plot_w / n
    bar_w = max(min(slot - 2, 42), 1)
    every = max(1, -(-n // 8))  # at most ~8 x labels
    peak = max(range(len(points)), key=lambda i: points[i]["value"]) if points and any(p["value"] for p in points) else None
    bars = []
    for i, p in enumerate(points):
        h = plot_h * p["value"] / ceiling
        x = left + i * slot + (slot - bar_w) / 2
        y = top + plot_h - h
        r = min(4, bar_w / 2, h)
        path = (f"M{x:.1f},{top + plot_h:.1f} V{y + r:.1f} Q{x:.1f},{y:.1f} {x + r:.1f},{y:.1f} "
                f"H{x + bar_w - r:.1f} Q{x + bar_w:.1f},{y:.1f} {x + bar_w:.1f},{y + r:.1f} V{top + plot_h:.1f} Z") if h > 0 else ""
        bars.append({**p, "path": path, "cx": x + bar_w / 2, "y": y, "hit_x": left + i * slot, "hit_w": slot,
                     "show_label": i % every == 0, "is_peak": i == peak})
    grid = [{"y": top + plot_h - plot_h * f, "value": ceiling * f} for f in (0, 0.5, 1)]
    return {"grain": grain, "points": points, "bars": bars, "grid": grid, "width": width, "height": height,
            "left": left, "right": width - right, "baseline": top + plot_h, "label_y": height - 8,
            "total": sum(p["value"] for p in points)}


@bp.get("/admin/analytics")
@admin_required
def admin_analytics():
    start, end, preset = date_range()
    # Aggregates over every student are cached for a minute per period (per worker);
    # "Refresh now" (?fresh=1) recomputes immediately.
    data, computed_at = cached(("analytics", start.isoformat(), end.isoformat()), ANALYTICS_TTL,
                               lambda: _analytics_data(start, end), refresh=bool(request.args.get("fresh")))
    age = max(0, int(time.time() - computed_at))
    return render_template("admin/analytics.html", start=start, end=end, preset=preset, ranges=RANGES,
                           cache_age=age, **data)


def _analytics_data(start: date, end: date) -> dict:
    lo, hi = _bounds(start, end)
    now = utcnow()
    day = lambda n: (now - timedelta(days=n)).isoformat(timespec="seconds")  # noqa: E731
    paid = "o.status = 'paid'"

    kpi = {
        "students": query("SELECT COUNT(*) n FROM users WHERE role = 'student'", one=True)["n"],
        "active_30d": query("SELECT COUNT(*) n FROM users WHERE role = 'student' AND last_login_at >= ?", (day(30),), one=True)["n"],
        "new_students": query("SELECT COUNT(*) n FROM users WHERE role = 'student' AND created_at >= ? AND created_at < ?",
                              (lo, hi), one=True)["n"],
        "revenue_all": query(f"SELECT COALESCE(SUM(amount_pence), 0) n FROM orders o WHERE {paid}", one=True)["n"],
    }
    for label, n in (("today", 1), ("week", 7), ("month", 30)):
        kpi[f"revenue_{label}"] = query(f"SELECT COALESCE(SUM(amount_pence), 0) n FROM orders o WHERE {paid} AND paid_at >= ?",
                                        (day(n),), one=True)["n"]
    sales = query(f"SELECT COUNT(*) n, COALESCE(SUM(amount_pence), 0) revenue, COALESCE(SUM(discount_pence), 0) discounts "
                  f"FROM orders o WHERE {paid} AND paid_at >= ? AND paid_at < ?", (lo, hi), one=True)
    by_type = {r["t"]: r for r in query(
        f"SELECT CASE WHEN cohort_id IS NULL THEN 'self_paced' ELSE 'cohort' END t, COUNT(*) n, SUM(amount_pence) revenue "
        f"FROM orders o WHERE {paid} AND paid_at >= ? AND paid_at < ? GROUP BY t", (lo, hi))}
    by_course = query(f"SELECT c.id, c.title, c.course_type, COUNT(*) n, SUM(o.amount_pence) revenue FROM orders o "
                      f"JOIN courses c ON c.id = o.course_id WHERE {paid} AND o.paid_at >= ? AND o.paid_at < ? "
                      f"GROUP BY c.id ORDER BY revenue DESC", (lo, hi))
    by_cohort = query(f"SELECT ch.id, ch.name, COUNT(*) n, SUM(o.amount_pence) revenue FROM orders o "
                      f"JOIN cohorts ch ON ch.id = o.cohort_id WHERE {paid} AND o.paid_at >= ? AND o.paid_at < ? "
                      f"GROUP BY ch.id ORDER BY revenue DESC", (lo, hi))
    revenue_series = time_series(start, end, query(
        f"SELECT paid_at AS at, amount_pence FROM orders o WHERE {paid} AND paid_at >= ? AND paid_at < ?", (lo, hi)), "amount_pence")
    enrollment_series = time_series(start, end, query(
        "SELECT created_at AS at FROM enrollments WHERE created_at >= ? AND created_at < ?", (lo, hi)))
    signup_series = time_series(start, end, query(
        "SELECT created_at AS at FROM users WHERE role = 'student' AND created_at >= ? AND created_at < ?", (lo, hi)))

    popular = query("SELECT c.id, c.title, c.course_type, COUNT(DISTINCT e.user_id) students FROM courses c "
                    "JOIN enrollments e ON e.course_id = c.id AND e.status = 'active' GROUP BY c.id ORDER BY students DESC LIMIT 8")

    # Engagement -------------------------------------------------------------------------
    pmaps = {}  # course_id -> progress_map, computed once per course

    def pmap_for(course_id):
        if course_id not in pmaps:
            pmaps[course_id] = progress_map(course_id)
        return pmaps[course_id]

    self_paced = []
    for c in query("SELECT id, title FROM courses WHERE course_type = 'self_paced' ORDER BY title"):
        users = [r["user_id"] for r in query("SELECT DISTINCT user_id FROM enrollments WHERE course_id = ? AND status = 'active'",
                                             (c["id"],))]
        pm = pmap_for(c["id"])
        pcts = [progress_of(pm, u)[2] for u in users]
        certs = query("SELECT COUNT(*) n FROM certificates WHERE course_id = ?", (c["id"],), one=True)["n"]
        self_paced.append({"course": c, "students": len(users), "avg": round(sum(pcts) / len(pcts)) if pcts else None,
                           "completed": sum(p == 100 for p in pcts), "certificates": certs})
    avg_completion = [s["avg"] for s in self_paced if s["avg"] is not None]
    quiz = query("SELECT COUNT(*) n, COALESCE(SUM(passed), 0) passed, AVG(score * 100.0 / max_score) avg_pct "
                 "FROM quiz_attempts WHERE max_score > 0 AND created_at >= ? AND created_at < ?", (lo, hi), one=True)
    subs = query("SELECT COUNT(*) n, COALESCE(SUM(is_late), 0) late, COALESCE(SUM(grade IS NOT NULL), 0) graded "
                 "FROM submissions WHERE submitted_at >= ? AND submitted_at < ?", (lo, hi), one=True)
    lessons_done = query("SELECT COUNT(*) n FROM lesson_progress WHERE completed_at >= ? AND completed_at < ?", (lo, hi), one=True)["n"]
    community = {
        "threads": query("SELECT COUNT(*) n FROM forum_threads WHERE created_at >= ? AND created_at < ?", (lo, hi), one=True)["n"],
        "posts": query("SELECT COUNT(*) n FROM forum_posts WHERE created_at >= ? AND created_at < ?", (lo, hi), one=True)["n"],
        "comments": query("SELECT COUNT(*) n FROM blog_comments WHERE status = 'approved' AND created_at >= ? AND created_at < ?",
                          (lo, hi), one=True)["n"],
        "student_posts": query("SELECT COUNT(*) n FROM blog_posts b JOIN users u ON u.id = b.author_id WHERE u.role = 'student' "
                               "AND b.status = 'published' AND b.published_at >= ? AND b.published_at < ?", (lo, hi), one=True)["n"],
    }

    # Cohort performance -------------------------------------------------------------------
    cohorts = []
    for ch in query("SELECT ch.*, c.title AS course_title FROM cohorts ch JOIN courses c ON c.id = ch.course_id "
                    "WHERE ch.status != 'draft' ORDER BY ch.start_date DESC LIMIT 20"):
        users = [r["user_id"] for r in query("SELECT user_id FROM enrollments WHERE cohort_id = ? AND status = 'active'", (ch["id"],))]
        members = "(SELECT user_id FROM enrollments WHERE cohort_id = ? AND status = 'active')"
        pm = pmap_for(ch["course_id"])
        pcts = [progress_of(pm, u)[2] for u in users]
        best = query(f"SELECT AVG(best) v FROM (SELECT MAX(a.score * 100.0 / a.max_score) best FROM quiz_attempts a "
                     f"JOIN quizzes q ON q.id = a.quiz_id WHERE q.course_id = ? AND a.max_score > 0 AND a.user_id IN {members} "
                     f"GROUP BY a.user_id, a.quiz_id)", (ch["course_id"], ch["id"]), one=True)["v"]
        sub = query(f"SELECT COUNT(*) n, COALESCE(SUM(s.is_late), 0) late FROM submissions s JOIN assignments a ON a.id = s.assignment_id "
                    f"WHERE a.course_id = ? AND s.user_id IN {members}", (ch["course_id"], ch["id"]), one=True)
        sessions = query("SELECT COUNT(*) total, COALESCE(SUM(ends_at < ?), 0) done FROM live_sessions "
                         "WHERE cohort_id = ? AND status = 'scheduled'", (now.isoformat(timespec="seconds"), ch["id"]), one=True)
        cohorts.append({"c": ch, "seats": len(users), "fill": round(len(users) * 100 / ch["capacity"]) if ch["capacity"] else 0,
                        "progress": round(sum(pcts) / len(pcts)) if pcts else None,
                        "quiz": round(best) if best is not None else None, "subs": sub["n"], "late": sub["late"],
                        "sessions": sessions})

    timezones = query("SELECT timezone, COUNT(*) n FROM users WHERE role = 'student' GROUP BY timezone ORDER BY n DESC LIMIT 12")

    # Marketing attribution ---------------------------------------------------------------
    signups_by_source = query(
        "SELECT CASE WHEN utm_source = '' THEN '(direct / unknown)' ELSE utm_source END src, COUNT(*) n FROM users "
        "WHERE role = 'student' AND created_at >= ? AND created_at < ? GROUP BY src ORDER BY n DESC LIMIT 10", (lo, hi))
    revenue_by_source = query(
        "SELECT CASE WHEN o.affiliate_id IS NOT NULL THEN 'Affiliate: ' || a.code "
        "WHEN o.utm_source != '' THEN o.utm_source ELSE '(direct / unknown)' END src, COUNT(*) n, SUM(o.amount_pence) revenue "
        "FROM orders o LEFT JOIN affiliates a ON a.id = o.affiliate_id "
        "WHERE o.status = 'paid' AND o.paid_at >= ? AND o.paid_at < ? GROUP BY src ORDER BY revenue DESC LIMIT 12", (lo, hi))
    return dict(kpi=kpi,
                           sales=sales, by_type=by_type, by_course=by_course, by_cohort=by_cohort,
                           revenue_series=revenue_series, enrollment_series=enrollment_series, signup_series=signup_series,
                           popular=popular, self_paced=self_paced,
                           avg_completion=round(sum(avg_completion) / len(avg_completion)) if avg_completion else None,
                           quiz=quiz, subs=subs, lessons_done=lessons_done, community=community, cohorts=cohorts,
                           timezones=timezones, signups_by_source=signups_by_source, revenue_by_source=revenue_by_source)


def _csv_cell(value):
    """Neutralise spreadsheet formula injection in user-controlled text."""
    text = "" if value is None else str(value)
    return "'" + text if text[:1] in {"=", "+", "-", "@", "\t", "\r"} else text


@bp.get("/admin/reports/transactions.csv")
@admin_required
def transactions_csv():
    start, end, _ = date_range()
    lo, hi = _bounds(start, end)
    status = request.args.get("status", "")
    sql = ("SELECT o.*, u.first_name, u.last_name, u.email, c.title AS course_title, ch.name AS cohort_name, cp.code AS coupon_code "
           "FROM orders o JOIN users u ON u.id = o.user_id JOIN courses c ON c.id = o.course_id "
           "LEFT JOIN cohorts ch ON ch.id = o.cohort_id LEFT JOIN coupons cp ON cp.id = o.coupon_id "
           "WHERE o.created_at >= ? AND o.created_at < ?")
    params = [lo, hi]
    if status:
        sql += " AND o.status = ?"
        params.append(status)
    out = io.StringIO()
    w = csv.writer(out)
    w.writerow(["order_id", "created_at_utc", "paid_at_utc", "student", "email", "course", "cohort", "type",
                "list_price", "discount", "coupon", "amount_paid", "currency", "gateway", "transaction_id", "status"])
    for o in query(sql + " ORDER BY o.id", params):
        w.writerow([_csv_cell(v) for v in (
            o["id"], o["created_at"], o["paid_at"] or "", f"{o['first_name']} {o['last_name']}", o["email"], o["course_title"],
            o["cohort_name"] or "", "cohort" if o["cohort_id"] else "self-paced",
            f"{(o['amount_pence'] + o['discount_pence']) / 100:.2f}", f"{o['discount_pence'] / 100:.2f}", o["coupon_code"] or "",
            f"{o['amount_pence'] / 100:.2f}", o["currency"], o["gateway"], o["gateway_ref"] or "", o["status"])])
    name = f"transactions_{start.isoformat()}_{end.isoformat()}.csv"
    return Response(out.getvalue(), mimetype="text/csv", headers={"Content-Disposition": f'attachment; filename="{name}"'})


# --- Student portfolio analytics -------------------------------------------------------

@bp.get("/dashboard/progress")
@login_required
def my_progress():
    uid = g.user["id"]
    courses = []
    for c in query("SELECT DISTINCT c.* FROM enrollments e JOIN courses c ON c.id = e.course_id "
                   "WHERE e.user_id = ? AND e.status = 'active' ORDER BY c.title", (uid,)):
        status = completion(uid, c["id"])
        cert = certificate_for(uid, c["id"])
        state = "completed" if cert or (status["eligible"]) else "in_progress" if status["lessons_done"] else "not_started"
        courses.append({"course": c, "status": status, "certificate": cert, "state": state})

    quizzes = query("SELECT q.id, q.title, c.title AS course_title, c.slug, COUNT(a.id) attempts, "
                    "MAX(a.score * 100.0 / a.max_score) best, MAX(a.passed) passed FROM quiz_attempts a "
                    "JOIN quizzes q ON q.id = a.quiz_id JOIN courses c ON c.id = q.course_id "
                    "WHERE a.user_id = ? AND a.max_score > 0 GROUP BY q.id ORDER BY c.title, q.id", (uid,))
    subs = query("SELECT s.*, a.title, a.max_points, c.title AS course_title, c.slug FROM submissions s "
                 "JOIN assignments a ON a.id = s.assignment_id JOIN courses c ON c.id = a.course_id "
                 "WHERE s.user_id = ? ORDER BY s.submitted_at DESC", (uid,))
    graded = [s for s in subs if s["grade"] is not None]
    summary = {
        "enrolled": len(courses),
        "completed": sum(c["state"] == "completed" for c in courses),
        "in_progress": sum(c["state"] == "in_progress" for c in courses),
        "certificates": sum(1 for c in courses if c["certificate"]),
        "quiz_avg": round(sum(q["best"] for q in quizzes) / len(quizzes)) if quizzes else None,
        "on_time": sum(not s["is_late"] for s in subs), "late": sum(s["is_late"] for s in subs),
        "grade_avg": round(sum(s["grade"] * 100 / s["max_points"] for s in graded) / len(graded)) if graded else None,
        "lessons": query("SELECT COUNT(*) n FROM lesson_progress WHERE user_id = ?", (uid,), one=True)["n"],
        "forum_posts": query("SELECT COUNT(*) n FROM forum_posts WHERE user_id = ?", (uid,), one=True)["n"],
        "blog_posts": query("SELECT COUNT(*) n FROM blog_posts WHERE author_id = ? AND status = 'published'", (uid,), one=True)["n"],
    }
    return render_template("student/progress.html", courses=courses, quizzes=quizzes, subs=subs, summary=summary)
