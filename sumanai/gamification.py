"""Gamification: XP, levels, learning streaks, badges and an opt-in leaderboard.

XP and streaks are derived from real activity (lessons, quizzes, assignments,
certificates, community posts), so they can never drift out of sync. Only earned
badges are stored, so a badge stays earned even if, say, a forum post is deleted.
"""
from datetime import date, timedelta
from zoneinfo import ZoneInfo

from flask import Blueprint, current_app, flash, g, redirect, render_template, request, url_for

from .cache import cached
from .db import execute, query
from .notifications import notify, path_for
from .security import login_required
from .timeutil import is_valid_timezone, parse_utc, utcnow, utcnow_iso

bp = Blueprint("gamification", __name__, url_prefix="/dashboard/achievements")

XP = {"lesson": 10, "quiz_pass": 25, "perfect_quiz": 15, "submission": 30, "certificate": 150,
      "forum_post": 5, "blog_post": 50}

LEVELS = [(0, "Newcomer"), (100, "Explorer"), (300, "Apprentice"), (600, "Builder"), (1000, "Practitioner"),
          (1600, "Specialist"), (2500, "Expert"), (4000, "Master"), (6000, "Grandmaster"), (9000, "Legend")]

# (key, emoji, name, how to earn, test on the stats dict) — shown in this order.
BADGES = [
    ("first_steps", "👣", "First steps", "Complete your first lesson", lambda s: s["lessons"] >= 1),
    ("bookworm", "📚", "Bookworm", "Complete 25 lessons", lambda s: s["lessons"] >= 25),
    ("marathon", "🏃", "Marathon learner", "Complete 100 lessons", lambda s: s["lessons"] >= 100),
    ("streak_3", "🔥", "On fire", "Learn 3 days in a row", lambda s: s["best_streak"] >= 3),
    ("streak_7", "⚡", "Unstoppable", "Learn 7 days in a row", lambda s: s["best_streak"] >= 7),
    ("quiz_whiz", "🧠", "Quiz whiz", "Pass 5 quizzes", lambda s: s["quizzes_passed"] >= 5),
    ("perfectionist", "💯", "Perfectionist", "Score 100% on a quiz", lambda s: s["perfect_quizzes"] >= 1),
    ("on_time", "⏰", "Always on time", "Hand in 3 assignments before the deadline", lambda s: s["on_time"] >= 3),
    ("graduate", "🎓", "Graduate", "Earn your first certificate", lambda s: s["certificates"] >= 1),
    ("scholar", "🏛️", "Scholar", "Earn 3 certificates", lambda s: s["certificates"] >= 3),
    ("live_learner", "🎥", "Live learner", "Join a live cohort", lambda s: s["cohorts"] >= 1),
    ("conversation", "💬", "Conversation starter", "Start a discussion in a course forum", lambda s: s["threads"] >= 1),
    ("helper", "🤝", "Helping hand", "Reply 5 times in course forums", lambda s: s["replies"] >= 5),
    ("author", "✍️", "Published author", "Have a blog post published", lambda s: s["blog_posts"] >= 1),
]
BADGE_INDEX = {b[0]: b for b in BADGES}


def _local_dates(rows, tz_name) -> set[date]:
    tz = ZoneInfo(tz_name if tz_name and is_valid_timezone(tz_name) else current_app.config["DEFAULT_TIMEZONE"])
    return {parse_utc(r["completed_at"]).astimezone(tz).date() for r in rows}


def streaks(days: set[date], today: date) -> tuple[int, int]:
    """(current streak, best streak) in consecutive days. The current streak survives
    until the end of today, so learning yesterday but not yet today still counts."""
    if not days:
        return 0, 0
    best = run = 0
    prev = None
    for d in sorted(days):
        run = run + 1 if prev and d - prev == timedelta(days=1) else 1
        best = max(best, run)
        prev = d
    current, d = 0, today if today in days else today - timedelta(days=1)
    while d in days:
        current += 1
        d -= timedelta(days=1)
    return current, best


def user_stats(user) -> dict:
    uid = user["id"]
    one = lambda sql: query(sql, (uid,), one=True)["n"]  # noqa: E731
    s = {
        "lessons": one("SELECT COUNT(*) n FROM lesson_progress WHERE user_id = ?"),
        "quizzes_passed": one("SELECT COUNT(DISTINCT quiz_id) n FROM quiz_attempts WHERE user_id = ? AND passed = 1"),
        "perfect_quizzes": one("SELECT COUNT(DISTINCT quiz_id) n FROM quiz_attempts WHERE user_id = ? AND max_score > 0 AND score = max_score"),
        "submissions": one("SELECT COUNT(*) n FROM submissions WHERE user_id = ?"),
        "on_time": one("SELECT COUNT(*) n FROM submissions WHERE user_id = ? AND is_late = 0"),
        "certificates": one("SELECT COUNT(*) n FROM certificates WHERE user_id = ?"),
        "cohorts": one("SELECT COUNT(*) n FROM enrollments WHERE user_id = ? AND cohort_id IS NOT NULL AND status = 'active'"),
        "threads": one("SELECT COUNT(*) n FROM forum_threads WHERE user_id = ?"),
        "forum_posts": one("SELECT COUNT(*) n FROM forum_posts WHERE user_id = ?"),
        "blog_posts": one("SELECT COUNT(*) n FROM blog_posts WHERE author_id = ? AND status = 'published'"),
    }
    s["replies"] = max(s["forum_posts"] - s["threads"], 0)
    days = _local_dates(query("SELECT completed_at FROM lesson_progress WHERE user_id = ?", (uid,)), user["timezone"])
    tz = ZoneInfo(user["timezone"] if is_valid_timezone(user["timezone"] or "") else current_app.config["DEFAULT_TIMEZONE"])
    s["current_streak"], s["best_streak"] = streaks(days, utcnow().astimezone(tz).date())
    s["active_days"] = len(days)
    s["xp"] = xp_from(s)
    return s


def xp_from(s) -> int:
    return (s["lessons"] * XP["lesson"] + s["quizzes_passed"] * XP["quiz_pass"] + s["perfect_quizzes"] * XP["perfect_quiz"]
            + s["submissions"] * XP["submission"] + s["certificates"] * XP["certificate"]
            + s["forum_posts"] * XP["forum_post"] + s["blog_posts"] * XP["blog_post"])


def level_for(xp: int) -> dict:
    idx = max(i for i, (threshold, _) in enumerate(LEVELS) if xp >= threshold)
    floor, name = LEVELS[idx]
    nxt = LEVELS[idx + 1] if idx + 1 < len(LEVELS) else None
    pct = 100 if nxt is None else round((xp - floor) * 100 / (nxt[0] - floor))
    return {"number": idx + 1, "name": name, "next_at": nxt[0] if nxt else None, "next_name": nxt[1] if nxt else None,
            "pct": pct}


def award_badges(user_id: int, quiet: bool = False) -> list[str]:
    """Award any newly earned badges (idempotent). Returns the new badge keys."""
    user = query("SELECT * FROM users WHERE id = ?", (user_id,), one=True)
    if user is None or user["role"] != "student":
        return []
    have = {r["badge_key"] for r in query("SELECT badge_key FROM user_badges WHERE user_id = ?", (user_id,))}
    stats = user_stats(user)
    new = [key for key, _, _, _, test in BADGES if key not in have and test(stats)]
    for key in new:
        execute("INSERT OR IGNORE INTO user_badges (user_id, badge_key, earned_at) VALUES (?, ?, ?)", (user_id, key, utcnow_iso()))
        if not quiet:
            _, emoji, name, how, _ = BADGE_INDEX[key]
            notify(user_id, "badge", f"{emoji} Badge earned: {name}", f"{how} — nice work!", path_for("gamification.index"))
    return new


def leaderboard(limit: int = 20):
    """Top opted-in students by XP: a handful of grouped queries for everyone at once."""
    def compute():
        opted = "(SELECT id FROM users WHERE role = 'student' AND deleted_at IS NULL AND show_on_leaderboard = 1)"
        users = {r["id"]: r for r in query(f"SELECT id, first_name, last_name FROM users WHERE id IN {opted}")}
        if not users:
            return []
        totals = {uid: dict.fromkeys(["lessons", "quizzes_passed", "perfect_quizzes", "submissions", "certificates",
                                      "forum_posts", "blog_posts"], 0) for uid in users}
        for key, sql in [
            ("lessons", "SELECT user_id u, COUNT(*) n FROM lesson_progress WHERE user_id IN {o} GROUP BY user_id"),
            ("quizzes_passed", "SELECT user_id u, COUNT(DISTINCT quiz_id) n FROM quiz_attempts WHERE passed = 1 AND user_id IN {o} GROUP BY user_id"),
            ("perfect_quizzes", "SELECT user_id u, COUNT(DISTINCT quiz_id) n FROM quiz_attempts WHERE max_score > 0 AND score = max_score AND user_id IN {o} GROUP BY user_id"),
            ("submissions", "SELECT user_id u, COUNT(*) n FROM submissions WHERE user_id IN {o} GROUP BY user_id"),
            ("certificates", "SELECT user_id u, COUNT(*) n FROM certificates WHERE user_id IN {o} GROUP BY user_id"),
            ("forum_posts", "SELECT user_id u, COUNT(*) n FROM forum_posts WHERE user_id IN {o} GROUP BY user_id"),
            ("blog_posts", "SELECT author_id u, COUNT(*) n FROM blog_posts WHERE status = 'published' AND author_id IN {o} GROUP BY author_id"),
        ]:
            for r in query(sql.format(o=opted)):
                totals[r["u"]][key] = r["n"]
        badges = {r["user_id"]: r["n"] for r in query(
            f"SELECT user_id, COUNT(*) n FROM user_badges WHERE user_id IN {opted} GROUP BY user_id")}
        rows = [{"user_id": uid, "name": f"{u['first_name']} {u['last_name'][:1]}.", "xp": xp_from(totals[uid]),
                 "badges": badges.get(uid, 0)} for uid, u in users.items()]
        rows.sort(key=lambda r: (-r["xp"], r["name"]))
        return rows[:limit]
    return cached("leaderboard", 300, compute)[0]


@bp.get("/")
@login_required
def index():
    award_badges(g.user["id"], quiet=True)  # catch up on anything earned before badges existed
    stats = user_stats(g.user)
    earned = {r["badge_key"]: r["earned_at"] for r in query("SELECT * FROM user_badges WHERE user_id = ?", (g.user["id"],))}
    badges = [{"key": k, "emoji": e, "name": n, "how": h, "earned_at": earned.get(k)} for k, e, n, h, _ in BADGES]
    board = leaderboard()
    return render_template("gamification/index.html", stats=stats, level=level_for(stats["xp"]), badges=badges,
                           earned_count=len(earned), board=board, xp_rules=XP)


@bp.post("/leaderboard")
@login_required
def toggle_leaderboard():
    on = 1 if request.form.get("show") == "1" else 0
    execute("UPDATE users SET show_on_leaderboard = ? WHERE id = ?", (on, g.user["id"]))
    from .cache import clear
    clear()
    flash("You're on the leaderboard." if on else "You've been removed from the leaderboard.", "success")
    return redirect(url_for("gamification.index") + "#leaderboard")
