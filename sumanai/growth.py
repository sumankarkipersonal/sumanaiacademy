"""Growth: lead magnets (free downloads in exchange for an email), automated email
sequences (drip emails N days after someone subscribes or first enrolls), newsletter
segments, and "new course" alerts for students whose interests match.

Marketing emails only go to people who opted in, and always carry a one-click
unsubscribe link. Student onboarding sequences are service emails about a course the
student joined, so they don't need marketing consent.
"""
from datetime import timedelta

from flask import Blueprint, abort, current_app, flash, redirect, render_template, request, url_for
from itsdangerous import BadSignature, SignatureExpired, URLSafeTimedSerializer

from .admin import slugify
from .db import execute, query, sql_int
from .emails import send_template
from .mailer import send_email
from .marketing import marketing_footer, subscribe, unsubscribe_headers
from .notifications import notify, path_for
from .security import EMAIL_RE, admin_required
from .timeutil import parse_utc, utcnow, utcnow_iso
from .uploads import remove, save, send_private

bp = Blueprint("growth", __name__)
LEAD_EXTS = {"pdf", "zip", "ipynb", "py", "pptx", "docx", "xlsx", "csv", "md", "txt", "png", "jpg", "jpeg"}
DOWNLOAD_MAX_AGE = 7 * 24 * 3600


def _serializer():
    return URLSafeTimedSerializer(current_app.config["SECRET_KEY"], salt="lead-magnet")


def _absolute(path: str) -> str:
    return current_app.config["SITE_URL"].rstrip("/") + path


# --- Lead magnets (public) ---------------------------------------------------------------------------

@bp.get("/free")
def resources():
    rows = query("SELECT * FROM lead_magnets WHERE is_published = 1 ORDER BY created_at DESC")
    return render_template("growth/resources.html", rows=rows)


@bp.post("/free/<slug>")
def request_download(slug):
    lm = query("SELECT * FROM lead_magnets WHERE slug = ? AND is_published = 1", (slug,), one=True)
    if lm is None:
        abort(404)
    if request.form.get("website"):  # honeypot
        return redirect(url_for("growth.resources"))
    email = request.form.get("email", "").strip().lower()
    first = request.form.get("first_name", "").strip()[:60]
    if not EMAIL_RE.match(email):
        flash("Please enter a valid email address.", "error")
        return redirect(url_for("growth.resources") + f"#lm-{lm['id']}")
    if request.form.get("subscribe"):
        subscribe(email, first, None, f"lead:{slug}")
    token = _serializer().dumps({"lm": lm["id"], "email": email})
    send_template(email, "lead_magnet", name_part=f" {first}" if first else "", title=lm["title"],
                  link=url_for("growth.download", token=token, _external=True))
    flash(f"Check your inbox: we've emailed the download link for “{lm['title']}” to {email}.", "success")
    return redirect(url_for("growth.resources"))


@bp.get("/free/download/<token>")
def download(token):
    try:
        data = _serializer().loads(token, max_age=DOWNLOAD_MAX_AGE)
    except (BadSignature, SignatureExpired):
        flash("That download link has expired. Request a new one below.", "warning")
        return redirect(url_for("growth.resources"))
    lm = query("SELECT * FROM lead_magnets WHERE id = ?", (data["lm"],), one=True)
    if lm is None:
        abort(404)
    execute("UPDATE lead_magnets SET downloads = downloads + 1 WHERE id = ?", (lm["id"],))
    return send_private("leadmagnets", lm["stored_name"], lm["original_name"])


# --- Lead magnets (admin) ----------------------------------------------------------------------------

@bp.route("/admin/lead-magnets", methods=["GET", "POST"])
@admin_required
def admin_lead_magnets():
    if request.method == "POST":
        title = request.form.get("title", "").strip()
        if not title:
            flash("Give the resource a title.", "error")
        else:
            stored, original, error = save(request.files.get("file"), "leadmagnets", LEAD_EXTS, max_mb=50)
            if error:
                flash(error, "error")
            else:
                slug = slugify(title)
                if query("SELECT 1 FROM lead_magnets WHERE slug = ?", (slug,), one=True):
                    slug = f"{slug}-{utcnow().strftime('%H%M%S')}"
                execute("INSERT INTO lead_magnets (slug, title, description, stored_name, original_name, created_at) "
                        "VALUES (?, ?, ?, ?, ?, ?)",
                        (slug, title[:200], request.form.get("description", "").strip()[:600], stored, original, utcnow_iso()))
                flash("Free resource published on the Free resources page.", "success")
        return redirect(url_for("growth.admin_lead_magnets"))
    rows = query("SELECT lm.*, (SELECT COUNT(*) FROM subscribers s WHERE s.source = 'lead:' || lm.slug) AS signups "
                 "FROM lead_magnets lm ORDER BY created_at DESC")
    return render_template("admin/lead_magnets.html", rows=rows)


@bp.post("/admin/lead-magnets/<int:lm_id>/<any(toggle, delete):action>")
@admin_required
def admin_lead_magnet_action(lm_id, action):
    lm = query("SELECT * FROM lead_magnets WHERE id = ?", (lm_id,), one=True)
    if lm is None:
        abort(404)
    if action == "toggle":
        execute("UPDATE lead_magnets SET is_published = 1 - is_published WHERE id = ?", (lm_id,))
    else:
        remove("leadmagnets", lm["stored_name"])
        execute("DELETE FROM lead_magnets WHERE id = ?", (lm_id,))
        flash("Resource deleted.", "info")
    return redirect(url_for("growth.admin_lead_magnets"))


# --- Email sequences ---------------------------------------------------------------------------------

AUDIENCES = {"subscriber": "Newsletter subscribers (days after they subscribe)",
             "student": "Students (days after their first enrollment)"}


@bp.route("/admin/sequences", methods=["GET", "POST"])
@bp.route("/admin/sequences/<int:step_id>", methods=["GET", "POST"])
@admin_required
def admin_sequences(step_id=None):
    step = query("SELECT * FROM sequence_steps WHERE id = ?", (step_id,), one=True) if step_id else None
    if step_id and step is None:
        abort(404)
    if request.method == "POST":
        f = request.form
        if f.get("action") == "delete" and step:
            execute("DELETE FROM sequence_steps WHERE id = ?", (step_id,))
            flash("Step deleted.", "info")
            return redirect(url_for("growth.admin_sequences"))
        audience = f.get("audience") if f.get("audience") in AUDIENCES else None
        day = f.get("day_offset", type=sql_int)
        subject, body = f.get("subject", "").strip(), f.get("body", "").strip()
        if not audience or day is None or not 0 <= day <= 365 or not subject or not body:
            flash("Choose who it's for, the day (0–365), a subject and the email text.", "error")
        else:
            active = 1 if f.get("is_active") else 0
            if step:
                execute("UPDATE sequence_steps SET audience=?, day_offset=?, subject=?, body=?, is_active=? WHERE id = ?",
                        (audience, day, subject[:200], body, active, step_id))
            else:
                execute("INSERT INTO sequence_steps (audience, day_offset, subject, body, is_active, created_at) "
                        "VALUES (?, ?, ?, ?, ?, ?)", (audience, day, subject[:200], body, active, utcnow_iso()))
            flash("Sequence step saved. It goes to people who reach that day from now on (not retroactively).", "success")
            return redirect(url_for("growth.admin_sequences"))
    steps = query("SELECT st.*, (SELECT COUNT(*) FROM sequence_sends ss WHERE ss.step_id = st.id) AS sent FROM sequence_steps st "
                  "ORDER BY audience, day_offset, id")
    return render_template("admin/sequences.html", steps=steps, step=step, audiences=AUDIENCES)


def _sequence_people(audience: str):
    """(email, first_name, start date) for everyone a sequence applies to."""
    if audience == "subscriber":
        return query("SELECT email, first_name, COALESCE(consent_at, created_at) AS started FROM subscribers "
                     "WHERE status = 'subscribed'")
    return query("SELECT u.email, u.first_name, MIN(e.created_at) AS started FROM enrollments e JOIN users u ON u.id = e.user_id "
                 "WHERE e.status = 'active' GROUP BY u.id")


def run_sequences(now=None, limit: int = 500) -> int:
    """run-jobs: send each active step to people who've reached its day. A step only goes to
    people whose day falls after the step was created, so adding a step never blasts old contacts."""
    now = now or utcnow()
    sent = 0
    for step in query("SELECT * FROM sequence_steps WHERE is_active = 1 ORDER BY day_offset"):
        created = parse_utc(step["created_at"]) - timedelta(days=1)
        already = {r["email"].lower() for r in query("SELECT email FROM sequence_sends WHERE step_id = ?", (step["id"],))}
        for person in _sequence_people(step["audience"]):
            if sent >= limit:
                return sent
            email = person["email"].lower()
            due = parse_utc(person["started"]) + timedelta(days=step["day_offset"])
            if email in already or due > now or due < created:
                continue
            body = step["body"].replace("{first_name}", person["first_name"] or "there")
            if step["audience"] == "subscriber":
                send_email(email, step["subject"], body + marketing_footer(email), unsubscribe_headers(email))
            else:
                send_email(email, step["subject"], body)
            execute("INSERT OR IGNORE INTO sequence_sends (step_id, email, sent_at) VALUES (?, ?, ?)",
                    (step["id"], email, utcnow_iso()))
            already.add(email)
            sent += 1
    return sent


# --- Segments & interest alerts ------------------------------------------------------------------------

def segment_options():
    opts = [("all", "All subscribers"), ("students", "Subscribers who are students"),
            ("prospects", "Subscribers who haven't enrolled yet")]
    for c in query("SELECT id, title FROM courses WHERE is_published = 1 ORDER BY title"):
        opts.append((f"course:{c['id']}", f"Students of {c['title']}"))
    for t in query("SELECT DISTINCT topic FROM courses WHERE is_published = 1 AND topic != '' ORDER BY topic"):
        opts.append((f"interest:{t['topic']}", f"Interested in {t['topic']}"))
    return opts


def segment_emails(segment: str) -> list[str]:
    """Subscribed emails in a newsletter segment (always limited to people who opted in)."""
    base = "SELECT s.email FROM subscribers s LEFT JOIN users u ON u.email = s.email WHERE s.status = 'subscribed'"
    enrolled = "EXISTS (SELECT 1 FROM enrollments e WHERE e.user_id = u.id AND e.status = 'active'{extra})"
    if segment == "students":
        rows = query(f"{base} AND {enrolled.format(extra='')}")
    elif segment == "prospects":
        rows = query(f"{base} AND (u.id IS NULL OR NOT {enrolled.format(extra='')})")
    elif segment.startswith("course:") and segment[7:].isdigit():
        rows = query(f"{base} AND {enrolled.format(extra=' AND e.course_id = ?')}", (int(segment[7:]),))
    elif segment.startswith("interest:"):
        rows = query(f"{base} AND (',' || REPLACE(u.interests, ', ', ',') || ',') LIKE ?", (f"%,{segment[9:]},%",))
    else:
        rows = query(base)
    return [r["email"] for r in rows]


def announce_courses() -> int:
    """run-jobs: tell opted-in students whose interests match a newly published course."""
    sent = 0
    for course in query("SELECT * FROM courses WHERE is_published = 1 AND announced_at IS NULL"):
        execute("UPDATE courses SET announced_at = ? WHERE id = ?", (utcnow_iso(), course["id"]))
        if not course["topic"]:
            continue
        link = path_for("public.course_detail", slug=course["slug"])
        for u in query("SELECT u.* FROM users u JOIN subscribers s ON s.email = u.email AND s.status = 'subscribed' "
                       "WHERE u.role = 'student' AND (',' || REPLACE(u.interests, ', ', ',') || ',') LIKE ? "
                       "AND NOT EXISTS (SELECT 1 FROM enrollments e WHERE e.user_id = u.id AND e.course_id = ?)",
                       (f"%,{course['topic']},%", course["id"])):
            body = (f"Hi {u['first_name']},\n\nYou told us you're interested in {course['topic']}, so here's a heads-up: "
                    f"a new course just launched.\n\n{course['title']}\n{course['summary']}\n\n{_absolute(link)}")
            send_email(u["email"], f"New course: {course['title']}", body + marketing_footer(u["email"]),
                       unsubscribe_headers(u["email"]))
            notify(u["id"], "course", f"New course: {course['title']}", course["summary"][:200], link)
            sent += 1
    return sent
