"""Events: free webinars and live Q&As, paid workshops and bootcamps.

Students register (free) or buy a ticket (paid, via the normal checkout), get a
confirmation email, an .ics calendar file and reminders 24 hours and 1 hour before.
The join link shows on the event page to registered students only. Admins create
events (optionally with an auto-created Zoom meeting), see attendees, mark attendance
and post the recording afterwards.
"""
import csv
import io
import json
from datetime import timedelta

from flask import Blueprint, Response, abort, current_app, flash, g, redirect, render_template, request, url_for
from markupsafe import Markup

from .admin import _is_http_url, _pounds_to_pence, slugify
from .db import execute, query, sql_int
from .emails import send_template
from .enrollment import register_for_event, send_event_confirmation
from .marketing import csv_cell
from .notifications import notify, path_for
from .security import admin_required, learner_required, login_required
from .timeutil import format_local, local_input_to_utc_iso, parse_utc, utc_iso_to_local_input, utcnow, utcnow_iso
from .zoom import ZoomError, get_zoom_client

bp = Blueprint("events", __name__)

KINDS = {"webinar": "Free webinar", "qa": "Live Q&A", "workshop": "Workshop", "bootcamp": "Bootcamp"}
REMINDERS = (("24h", timedelta(hours=24), "starts in 24 hours"), ("1h", timedelta(hours=1), "starts in about an hour"))


def seats_taken(event_id: int) -> int:
    return query("SELECT COUNT(*) n FROM event_registrations WHERE event_id = ? AND status = 'active'",
                 (event_id,), one=True)["n"]


def registration(event_id: int, user_id: int):
    return query("SELECT * FROM event_registrations WHERE event_id = ? AND user_id = ? AND status = 'active'",
                 (event_id, user_id), one=True)


def event_state(event, now=None) -> str:
    """cancelled | past | live | full | open"""
    now = now or utcnow()
    if event["status"] == "cancelled":
        return "cancelled"
    if parse_utc(event["ends_at"]) < now:
        return "past"
    if parse_utc(event["starts_at"]) <= now:
        return "live"
    if event["capacity"] and seats_taken(event["id"]) >= event["capacity"]:
        return "full"
    return "open"


def upcoming_events(limit: int = 3):
    return query("SELECT * FROM events WHERE status = 'published' AND ends_at >= ? ORDER BY starts_at LIMIT ?",
                 (utcnow_iso(), limit))


def _published_or_404(slug: str):
    event = query("SELECT * FROM events WHERE slug = ?", (slug,), one=True)
    if event is None or (event["status"] == "draft" and not (g.user and g.user["role"] in {"admin", "instructor"})):
        abort(404)
    return event


def _json_ld(event) -> Markup:
    data = {
        "@context": "https://schema.org", "@type": "Event", "name": event["title"],
        "description": event["summary"] or event["title"], "startDate": event["starts_at"], "endDate": event["ends_at"],
        "eventAttendanceMode": "https://schema.org/OnlineEventAttendanceMode",
        "eventStatus": "https://schema.org/EventCancelled" if event["status"] == "cancelled" else "https://schema.org/EventScheduled",
        "location": {"@type": "VirtualLocation", "url": url_for("events.detail", slug=event["slug"], _external=True)},
        "organizer": {"@type": "Person", "name": current_app.config["INSTRUCTOR_NAME"]},
        "offers": {"@type": "Offer", "price": f"{event['price_pence'] / 100:.2f}", "priceCurrency": current_app.config["CURRENCY"],
                   "url": url_for("events.detail", slug=event["slug"], _external=True)},
    }
    # Escape "<" so the JSON can never close the script element.
    return Markup(json.dumps(data).replace("<", "\\u003c"))  # noqa: S704 (JSON-LD; "<" escaped)


# --- Public ---------------------------------------------------------------------------------------

@bp.get("/events")
def index():
    now = utcnow_iso()
    upcoming = query("SELECT * FROM events WHERE status = 'published' AND ends_at >= ? ORDER BY starts_at", (now,))
    past = query("SELECT * FROM events WHERE status = 'published' AND ends_at < ? ORDER BY starts_at DESC LIMIT 12", (now,))
    mine = set()
    if g.user:
        mine = {r["event_id"] for r in query("SELECT event_id FROM event_registrations WHERE user_id = ? AND status = 'active'",
                                             (g.user["id"],))}
    return render_template("events/index.html", upcoming=upcoming, past=past, mine=mine, kinds=KINDS)


@bp.get("/events/<slug>")
def detail(slug):
    event = _published_or_404(slug)
    reg = registration(event["id"], g.user["id"]) if g.user else None
    taken = seats_taken(event["id"])
    return render_template("events/detail.html", event=event, reg=reg, state=event_state(event), kinds=KINDS,
                           seats_left=(event["capacity"] - taken) if event["capacity"] else None, json_ld=_json_ld(event))


@bp.post("/events/<slug>/register")
@learner_required
def register(slug):
    event = _published_or_404(slug)
    back = url_for("events.detail", slug=slug)
    if registration(event["id"], g.user["id"]):
        flash("You're already registered.", "info")
        return redirect(back)
    state = event_state(event)
    if state != "open":
        flash({"full": "Sorry, this event is full.", "past": "This event has already happened.",
               "live": "This event has already started.", "cancelled": "This event was cancelled."}[state], "warning")
        return redirect(back)
    if event["price_pence"] > 0:
        from .payments import checkout
        return checkout("event", event["price_pence"], back, event=event)
    register_for_event(event, g.user["id"])
    send_event_confirmation(event, g.user)
    notify(g.user["id"], "event", f"You're registered: {event['title']}", format_local(event["starts_at"], g.user["timezone"]), back)
    flash("You're registered! We've emailed you the details and will remind you before it starts.", "success")
    return redirect(back)


@bp.post("/events/<slug>/cancel")
@login_required
def cancel_registration(slug):
    event = _published_or_404(slug)
    reg = registration(event["id"], g.user["id"])
    if reg and reg["order_id"]:
        flash("Paid tickets can't be cancelled here: contact us and we'll sort out a refund.", "info")
    elif reg:
        execute("UPDATE event_registrations SET status = 'cancelled' WHERE id = ?", (reg["id"],))
        flash("Your registration is cancelled.", "info")
    return redirect(url_for("events.detail", slug=slug))


def _ics_escape(text: str) -> str:
    return text.replace("\\", "\\\\").replace(";", "\\;").replace(",", "\\,").replace("\n", "\\n")


def ics_for(title: str, starts_at: str, ends_at: str, url: str, uid: str, description: str = "") -> str:
    fmt = "%Y%m%dT%H%M%SZ"
    lines = ["BEGIN:VCALENDAR", "VERSION:2.0", f"PRODID:-//{_ics_escape(current_app.config['SITE_NAME'])}//EN",
             "CALSCALE:GREGORIAN", "METHOD:PUBLISH", "BEGIN:VEVENT", f"UID:{uid}",
             f"DTSTAMP:{utcnow().strftime(fmt)}", f"DTSTART:{parse_utc(starts_at).strftime(fmt)}",
             f"DTEND:{parse_utc(ends_at).strftime(fmt)}", f"SUMMARY:{_ics_escape(title)}",
             f"DESCRIPTION:{_ics_escape((description + chr(10) + chr(10) if description else '') + url)}",
             f"URL:{url}", "BEGIN:VALARM", "TRIGGER:-PT30M", "ACTION:DISPLAY", f"DESCRIPTION:{_ics_escape(title)}",
             "END:VALARM", "END:VEVENT", "END:VCALENDAR"]
    return "\r\n".join(lines) + "\r\n"


@bp.get("/events/<slug>/calendar.ics")
def ics(slug):
    event = _published_or_404(slug)
    url = url_for("events.detail", slug=slug, _external=True)
    body = ics_for(event["title"], event["starts_at"], event["ends_at"], url,
                   f"event-{event['id']}@{request.host}", event["summary"])
    return Response(body, mimetype="text/calendar",
                    headers={"Content-Disposition": f'attachment; filename="{event["slug"]}.ics"'})


# --- Jobs -----------------------------------------------------------------------------------------

def send_event_reminders(now=None) -> int:
    """run-jobs: email registrants 24 hours and 1 hour before each event (once each)."""
    now = now or utcnow()
    sent = 0
    for kind, lead, text in REMINDERS:
        window_end = (now + lead).isoformat(timespec="seconds")
        due = query("SELECT * FROM events WHERE status = 'published' AND starts_at > ? AND starts_at <= ? "
                    "AND NOT EXISTS (SELECT 1 FROM event_reminders r WHERE r.event_id = events.id AND r.kind = ?)",
                    (now.isoformat(timespec="seconds"), window_end, kind))
        for event in due:
            # Skip the 24h email when the 1h one is about to go too (event created at short notice).
            if kind == "24h" and parse_utc(event["starts_at"]) - now <= timedelta(hours=1):
                execute("INSERT OR IGNORE INTO event_reminders (event_id, kind, sent_at) VALUES (?, ?, ?)",
                        (event["id"], kind, utcnow_iso()))
                continue
            link = current_app.config["SITE_URL"].rstrip("/") + path_for("events.detail", slug=event["slug"])
            for u in query("SELECT u.* FROM event_registrations r JOIN users u ON u.id = r.user_id "
                           "WHERE r.event_id = ? AND r.status = 'active'", (event["id"],)):
                send_template(u["email"], "event_reminder", first_name=u["first_name"], event=event["title"], when_text=text,
                              when=format_local(event["starts_at"], u["timezone"]), link=link)
                sent += 1
            execute("INSERT OR IGNORE INTO event_reminders (event_id, kind, sent_at) VALUES (?, ?, ?)",
                    (event["id"], kind, utcnow_iso()))
    return sent


# --- Admin ----------------------------------------------------------------------------------------

@bp.get("/admin/events")
@admin_required
def admin_list():
    rows = query("SELECT e.*, (SELECT COUNT(*) FROM event_registrations r WHERE r.event_id = e.id AND r.status = 'active') AS regs, "
                 "(SELECT COUNT(*) FROM event_registrations r WHERE r.event_id = e.id AND r.attended = 1) AS attended "
                 "FROM events e ORDER BY e.starts_at DESC")
    return render_template("admin/events.html", rows=rows, kinds=KINDS, now=utcnow_iso())


@bp.route("/admin/events/new", methods=["GET", "POST"])
@bp.route("/admin/events/<int:event_id>/edit", methods=["GET", "POST"])
@admin_required
def admin_form(event_id=None):
    event = query("SELECT * FROM events WHERE id = ?", (event_id,), one=True) if event_id else None
    if event_id and event is None:
        abort(404)
    errors = {}
    if request.method == "POST":
        f = request.form
        title = f.get("title", "").strip()
        kind = f.get("kind") if f.get("kind") in KINDS else "webinar"
        price = _pounds_to_pence(f.get("price", "0") or "0")
        capacity = f.get("capacity", type=sql_int)
        status = f.get("status") if f.get("status") in {"draft", "published", "cancelled"} else "draft"
        if not title:
            errors["title"] = "Give the event a title."
        if price is None:
            errors["price"] = "Enter a price like 25 or 0 for free."
        try:
            starts = local_input_to_utc_iso(f.get("starts_at", ""))
            ends = local_input_to_utc_iso(f.get("ends_at", ""))
            if parse_utc(ends) <= parse_utc(starts):
                errors["ends_at"] = "The end must be after the start."
        except ValueError:
            errors["starts_at"] = "Enter a start and end date and time."
            starts = ends = None
        for key in ("zoom_url", "recording_url"):
            if not _is_http_url(f.get(key, "").strip()):
                errors[key] = "Links must start with https://"
        slug = slugify(f.get("slug") or title)
        if not errors and query("SELECT 1 FROM events WHERE slug = ? AND id != ?", (slug, event_id or 0), one=True):
            errors["slug"] = "Another event already uses this web address."
        if not errors:
            values = dict(slug=slug, title=title[:200], kind=kind, summary=f.get("summary", "").strip()[:300],
                          description=f.get("description", "").strip(), starts_at=starts, ends_at=ends, price_pence=price,
                          capacity=capacity if capacity and capacity > 0 else None, zoom_url=f.get("zoom_url", "").strip(),
                          recording_url=f.get("recording_url", "").strip(), status=status)
            if event:
                execute("UPDATE events SET " + ", ".join(f"{k} = ?" for k in values) + " WHERE id = ?",
                        (*values.values(), event_id))
                if status == "cancelled" and event["status"] != "cancelled":
                    _notify_cancelled(event_id)
            else:
                event_id = execute("INSERT INTO events (" + ", ".join(values) + ", created_at) VALUES ("
                                   + ", ".join("?" * (len(values) + 1)) + ")", (*values.values(), utcnow_iso()))
            event = query("SELECT * FROM events WHERE id = ?", (event_id,), one=True)
            client = get_zoom_client()
            if client and f.get("create_zoom") and not event["zoom_meeting_id"] and not event["zoom_url"]:
                try:
                    minutes = int((parse_utc(ends) - parse_utc(starts)).total_seconds() // 60)
                    meeting = client.create_meeting(title, starts, minutes, event["summary"])
                    execute("UPDATE events SET zoom_url = ?, zoom_meeting_id = ? WHERE id = ?",
                            (meeting["join_url"], meeting["id"], event_id))
                except ZoomError as exc:
                    flash(f"Saved, but Zoom said: {exc}", "warning")
            flash("Event saved.", "success")
            return redirect(url_for("events.admin_list"))
        form = f
    elif event:
        form = dict(event)
        form["price"] = f"{event['price_pence'] / 100:g}"
        form["starts_at"] = utc_iso_to_local_input(event["starts_at"])
        form["ends_at"] = utc_iso_to_local_input(event["ends_at"])
        form["capacity"] = event["capacity"] or ""
    else:
        form = {"kind": "webinar", "price": "0", "status": "draft", "create_zoom": "1" if get_zoom_client() else ""}
    return render_template("admin/event_form.html", event=event, form=form, errors=errors, kinds=KINDS,
                           zoom_ready=get_zoom_client() is not None)


def _notify_cancelled(event_id: int) -> None:
    event = query("SELECT * FROM events WHERE id = ?", (event_id,), one=True)
    ids = [r["user_id"] for r in query("SELECT user_id FROM event_registrations WHERE event_id = ? AND status = 'active'", (event_id,))]
    notify(ids, "event", f"Cancelled: {event['title']}", "Paid tickets will be refunded.",
           path_for("events.detail", slug=event["slug"]), email=True)


@bp.get("/admin/events/<int:event_id>/attendees")
@admin_required
def admin_attendees(event_id):
    event = query("SELECT * FROM events WHERE id = ?", (event_id,), one=True) or abort(404)
    rows = query("SELECT r.*, u.first_name, u.last_name, u.email, o.amount_pence FROM event_registrations r "
                 "JOIN users u ON u.id = r.user_id LEFT JOIN orders o ON o.id = r.order_id WHERE r.event_id = ? "
                 "ORDER BY r.status, r.created_at", (event_id,))
    if request.args.get("format") == "csv":
        buf = io.StringIO()
        w = csv.writer(buf)
        w.writerow(["first_name", "last_name", "email", "status", "attended", "paid", "registered_at"])
        for r in rows:
            w.writerow([csv_cell(r["first_name"]), csv_cell(r["last_name"]), csv_cell(r["email"]), r["status"], r["attended"],
                        f"{(r['amount_pence'] or 0) / 100:.2f}", r["created_at"]])
        return Response(buf.getvalue(), mimetype="text/csv",
                        headers={"Content-Disposition": f'attachment; filename="{event["slug"]}-attendees.csv"'})
    return render_template("admin/event_attendees.html", event=event, rows=rows, kinds=KINDS)


@bp.post("/admin/events/<int:event_id>/attendance")
@admin_required
def admin_attendance(event_id):
    present = {int(x) for x in request.form.getlist("attended") if x.isdigit()}
    for r in query("SELECT id FROM event_registrations WHERE event_id = ?", (event_id,)):
        execute("UPDATE event_registrations SET attended = ? WHERE id = ?", (int(r["id"] in present), r["id"]))
    flash("Attendance saved.", "success")
    return redirect(url_for("events.admin_attendees", event_id=event_id))


@bp.post("/admin/events/<int:event_id>/delete")
@admin_required
def admin_delete(event_id):
    # Orders are financial records: a pending or failed checkout can still be paid late.
    if query("SELECT 1 FROM orders WHERE event_id = ?", (event_id,), one=True):
        flash("This event has orders, so it can't be deleted. Set it to Cancelled instead.", "warning")
        return redirect(url_for("events.admin_list"))
    execute("DELETE FROM events WHERE id = ?", (event_id,))
    flash("Event deleted.", "info")
    return redirect(url_for("events.admin_list"))
