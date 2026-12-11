"""1-on-1 coaching and small-group session bookings (separate from cohort enrollment).

* The instructor defines offerings ("1-on-1 coaching, 60 min, £80") and publishes
  availability: a block of time on chosen days is split into bookable slots.
* Students pick a slot, say what they'd like to cover, and pay through the normal
  checkout (free offerings are booked straight away).
* Confirmation email + calendar file, reminders 24 hours and 1 hour before, a Zoom
  link (created automatically when Zoom is configured), and "My Bookings".
* Students can cancel up to 24 hours before; paid bookings are then flagged for a
  refund in Orders. The instructor can cancel a slot, which notifies everyone booked.
"""
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from flask import Blueprint, Response, abort, current_app, flash, g, redirect, render_template, request, url_for

from .admin import _is_http_url, _pounds_to_pence, slugify
from .db import execute, query, sql_int, transaction
from .emails import send_template
from .notifications import admin_ids, notify, path_for
from .security import admin_required, learner_required, login_required
from .timeutil import format_local, parse_utc, utc_iso_to_local_input, utcnow, utcnow_iso
from .zoom import ZoomError, get_zoom_client

bp = Blueprint("coaching", __name__)
MIN_NOTICE = timedelta(hours=12)       # students can't book a slot starting sooner than this
CANCEL_NOTICE = timedelta(hours=24)    # ...or cancel later than this
BOOKING_WINDOW = timedelta(days=90)    # how far ahead slots are listed
REMINDERS = (("24h", timedelta(hours=24), "is tomorrow"), ("1h", timedelta(hours=1), "starts in about an hour"))


# --- Helpers ----------------------------------------------------------------------------------------

def _slot(slot_id: int):
    return query("SELECT s.*, o.title, o.slug, o.duration_minutes, o.price_pence, o.capacity, o.description, o.is_active "
                 "FROM coaching_slots s JOIN coaching_offerings o ON o.id = s.offering_id WHERE s.id = ?", (slot_id,), one=True)


def booked_count(slot_id: int, exclude_user: int | None = None) -> int:
    return query("SELECT COUNT(*) n FROM bookings WHERE slot_id = ? AND status = 'active' AND user_id != ?",
                 (slot_id, exclude_user or 0), one=True)["n"]


def slot_has_room(slot, user_id: int | None = None) -> bool:
    return booked_count(slot["id"], user_id) < slot["capacity"]


def open_slots(offering_id: int, now=None):
    """Bookable slots for an offering: open, far enough ahead, with room."""
    now = now or utcnow()
    rows = query("SELECT s.*, o.capacity, (SELECT COUNT(*) FROM bookings b WHERE b.slot_id = s.id AND b.status = 'active') AS taken "
                 "FROM coaching_slots s JOIN coaching_offerings o ON o.id = s.offering_id "
                 "WHERE s.offering_id = ? AND s.status = 'open' AND s.starts_at >= ? AND s.starts_at <= ? ORDER BY s.starts_at",
                 (offering_id, (now + MIN_NOTICE).isoformat(timespec="seconds"),
                  (now + BOOKING_WINDOW).isoformat(timespec="seconds")))
    return [r for r in rows if r["taken"] < r["capacity"]]


def group_by_day(slots, tz_name: str | None):
    tz = ZoneInfo(tz_name or current_app.config["DEFAULT_TIMEZONE"])
    days: dict = {}
    for s in slots:
        local = parse_utc(s["starts_at"]).astimezone(tz)
        days.setdefault(local.date(), []).append({"slot": s, "time": local.strftime("%H:%M")})
    return days


def register_booking(slot, user_id: int, order_id: int | None, notes: str) -> int:
    """Create (or re-activate) a booking. Call inside a transaction."""
    existing = query("SELECT * FROM bookings WHERE slot_id = ? AND user_id = ?", (slot["id"], user_id), one=True)
    if existing:
        execute("UPDATE bookings SET status = 'active', order_id = COALESCE(?, order_id), notes = ?, cancelled_at = NULL "
                "WHERE id = ?", (order_id, notes[:1000], existing["id"]))
        return existing["id"]
    return execute("INSERT INTO bookings (slot_id, user_id, order_id, notes, created_at) VALUES (?, ?, ?, ?, ?)",
                   (slot["id"], user_id, order_id, notes[:1000], utcnow_iso()))


def ensure_meeting(slot) -> None:
    """Create a Zoom meeting for a booked slot when Zoom is configured and no link is set."""
    client = get_zoom_client()
    if client is None or slot["zoom_url"]:
        return
    try:
        meeting = client.create_meeting(f"{slot['title']} · {current_app.config['SITE_NAME']}", slot["starts_at"],
                                        slot["duration_minutes"], "")
        execute("UPDATE coaching_slots SET zoom_url = ?, zoom_meeting_id = ? WHERE id = ?",
                (meeting["join_url"], meeting["id"], slot["id"]))
    except ZoomError:
        current_app.logger.exception("Could not create a Zoom meeting for coaching slot %s", slot["id"])


def _absolute(path: str) -> str:
    return current_app.config["SITE_URL"].rstrip("/") + path


def send_booking_confirmation(booking_id: int) -> None:
    b = query("SELECT b.*, u.email, u.first_name, u.timezone FROM bookings b JOIN users u ON u.id = b.user_id WHERE b.id = ?",
              (booking_id,), one=True)
    slot = _slot(b["slot_id"])
    ensure_meeting(slot)
    send_template(b["email"], "booking_confirmation", first_name=b["first_name"], session=slot["title"],
                  when=format_local(slot["starts_at"], b["timezone"]), minutes=slot["duration_minutes"],
                  link=_absolute(path_for("coaching.my_bookings")))
    notify(admin_ids(), "booking", f"New booking: {slot['title']}", f"{b['first_name']} · {slot['starts_at'][:16]} UTC",
           path_for("coaching.admin_index"))


# --- Public & student ----------------------------------------------------------------------------------

@bp.get("/coaching")
def index():
    offerings = query("SELECT * FROM coaching_offerings WHERE is_active = 1 ORDER BY position, id")
    rows = []
    for o in offerings:
        slots = open_slots(o["id"])
        rows.append({"o": o, "next": slots[0] if slots else None, "count": len(slots)})
    return render_template("coaching/index.html", rows=rows)


@bp.get("/coaching/<slug>")
def offering(slug):
    o = query("SELECT * FROM coaching_offerings WHERE slug = ?", (slug,), one=True)
    if o is None or (not o["is_active"] and not (g.user and g.user["role"] == "admin")):
        abort(404)
    tz = g.user["timezone"] if g.user else None
    return render_template("coaching/offering.html", o=o, days=group_by_day(open_slots(o["id"]), tz),
                           min_notice_hours=int(MIN_NOTICE.total_seconds() // 3600))


@bp.post("/coaching/<slug>/book")
@learner_required
def book(slug):
    o = query("SELECT * FROM coaching_offerings WHERE slug = ? AND is_active = 1", (slug,), one=True)
    if o is None:
        abort(404)
    back = url_for("coaching.offering", slug=slug)
    slot = _slot(request.form.get("slot_id", type=sql_int) or 0)
    if slot is None or slot["offering_id"] != o["id"]:
        flash("Choose a time first.", "error")
        return redirect(back)
    if slot["status"] != "open" or parse_utc(slot["starts_at"]) < utcnow() + MIN_NOTICE or not slot_has_room(slot, g.user["id"]):
        flash("Sorry, that time is no longer available. Please pick another.", "warning")
        return redirect(back)
    if query("SELECT 1 FROM bookings WHERE slot_id = ? AND user_id = ? AND status = 'active'", (slot["id"], g.user["id"]), one=True):
        flash("You've already booked this time.", "info")
        return redirect(url_for("coaching.my_bookings"))
    notes = request.form.get("notes", "").strip()
    if o["price_pence"] > 0:
        from .payments import checkout
        return checkout("booking", o["price_pence"], back, slot=slot, booking_notes=notes)
    with transaction():
        if not slot_has_room(slot, g.user["id"]):
            flash("Sorry, that time was just taken.", "warning")
            return redirect(back)
        booking_id = register_booking(slot, g.user["id"], None, notes)
    send_booking_confirmation(booking_id)
    notify(g.user["id"], "booking", f"Booked: {o['title']}", format_local(slot["starts_at"], g.user["timezone"]),
           url_for("coaching.my_bookings"))
    flash("Booked! We've emailed you the details and will remind you before the session.", "success")
    return redirect(url_for("coaching.my_bookings"))


@bp.get("/dashboard/bookings")
@login_required
def my_bookings():
    rows = query("SELECT b.*, s.starts_at, s.ends_at, s.zoom_url, s.status AS slot_status, o.title, o.slug, o.duration_minutes, "
                 "ord.amount_pence FROM bookings b JOIN coaching_slots s ON s.id = b.slot_id "
                 "JOIN coaching_offerings o ON o.id = s.offering_id LEFT JOIN orders ord ON ord.id = b.order_id "
                 "WHERE b.user_id = ? ORDER BY s.starts_at DESC", (g.user["id"],))
    now = utcnow_iso()
    upcoming = sorted([r for r in rows if r["ends_at"] >= now and r["status"] == "active"], key=lambda r: r["starts_at"])
    past = [r for r in rows if r not in upcoming]
    cutoff = (utcnow() + CANCEL_NOTICE).isoformat(timespec="seconds")
    return render_template("coaching/my_bookings.html", upcoming=upcoming, past=past, cancel_cutoff=cutoff, now=now)


def _own_booking(booking_id):
    b = query("SELECT b.*, s.starts_at, s.ends_at, s.zoom_url, o.title, o.duration_minutes, o.description FROM bookings b "
              "JOIN coaching_slots s ON s.id = b.slot_id JOIN coaching_offerings o ON o.id = s.offering_id WHERE b.id = ?",
              (booking_id,), one=True)
    if b is None or b["user_id"] != g.user["id"]:
        abort(404)
    return b


@bp.post("/dashboard/bookings/<int:booking_id>/cancel")
@login_required
def cancel(booking_id):
    b = _own_booking(booking_id)
    if b["status"] != "active":
        return redirect(url_for("coaching.my_bookings"))
    if parse_utc(b["starts_at"]) - utcnow() < CANCEL_NOTICE:
        flash("Bookings can only be cancelled up to 24 hours before. Please contact us if something has come up.", "warning")
        return redirect(url_for("coaching.my_bookings"))
    execute("UPDATE bookings SET status = 'cancelled', cancelled_at = ? WHERE id = ?", (utcnow_iso(), booking_id))
    msg = "Your booking is cancelled."
    if b["order_id"]:
        execute("UPDATE orders SET status = 'refund_required' WHERE id = ? AND status = 'paid'", (b["order_id"],))
        notify(admin_ids(), "booking", f"Refund needed: cancelled {b['title']}", f"Order #{b['order_id']}",
               url_for("admin.orders"))
        msg += " Your refund will be processed within a few working days."
    flash(msg, "info")
    return redirect(url_for("coaching.my_bookings"))


@bp.get("/dashboard/bookings/<int:booking_id>/calendar.ics")
@login_required
def ics(booking_id):
    from .events import ics_for
    b = _own_booking(booking_id)
    body = ics_for(b["title"], b["starts_at"], b["ends_at"], b["zoom_url"] or url_for("coaching.my_bookings", _external=True),
                   f"booking-{b['id']}@{request.host}", b["description"][:300])
    return Response(body, mimetype="text/calendar", headers={"Content-Disposition": 'attachment; filename="coaching.ics"'})


# --- Jobs ------------------------------------------------------------------------------------------

def send_booking_reminders(now=None) -> int:
    """run-jobs: remind students 24 hours and 1 hour before each booked session (once each)."""
    now = now or utcnow()
    sent = 0
    for kind, lead, text in REMINDERS:
        due = query("SELECT b.id, s.starts_at, s.zoom_url, o.title, u.email, u.first_name, u.timezone FROM bookings b "
                    "JOIN coaching_slots s ON s.id = b.slot_id JOIN coaching_offerings o ON o.id = s.offering_id "
                    "JOIN users u ON u.id = b.user_id WHERE b.status = 'active' AND s.status = 'open' "
                    "AND s.starts_at > ? AND s.starts_at <= ? "
                    "AND NOT EXISTS (SELECT 1 FROM booking_reminders r WHERE r.booking_id = b.id AND r.kind = ?)",
                    (now.isoformat(timespec="seconds"), (now + lead).isoformat(timespec="seconds"), kind))
        for b in due:
            execute("INSERT OR IGNORE INTO booking_reminders (booking_id, kind, sent_at) VALUES (?, ?, ?)",
                    (b["id"], kind, utcnow_iso()))
            if kind == "24h" and parse_utc(b["starts_at"]) - now <= timedelta(hours=1):
                continue  # the 1-hour reminder is about to go out anyway
            send_template(b["email"], "booking_reminder", first_name=b["first_name"], session=b["title"], when_text=text,
                          when=format_local(b["starts_at"], b["timezone"]),
                          link=b["zoom_url"] or _absolute(path_for("coaching.my_bookings")))
            sent += 1
    return sent


# --- Admin -----------------------------------------------------------------------------------------

@bp.get("/admin/coaching")
@admin_required
def admin_index():
    offerings = query("SELECT o.*, (SELECT COUNT(*) FROM coaching_slots s WHERE s.offering_id = o.id AND s.status = 'open' "
                      "AND s.starts_at >= ?) AS future_slots FROM coaching_offerings o ORDER BY position, id", (utcnow_iso(),))
    bookings = query("SELECT b.*, s.starts_at, s.zoom_url, s.id AS slot_id, o.title, u.first_name, u.last_name, u.email, "
                     "ord.amount_pence, ord.status AS order_status FROM bookings b JOIN coaching_slots s ON s.id = b.slot_id "
                     "JOIN coaching_offerings o ON o.id = s.offering_id JOIN users u ON u.id = b.user_id "
                     "LEFT JOIN orders ord ON ord.id = b.order_id WHERE s.ends_at >= ? ORDER BY s.starts_at",
                     (utcnow_iso(),))
    return render_template("admin/coaching.html", offerings=offerings, bookings=bookings)


@bp.route("/admin/coaching/offerings/new", methods=["GET", "POST"])
@bp.route("/admin/coaching/offerings/<int:offering_id>/edit", methods=["GET", "POST"])
@admin_required
def admin_offering(offering_id=None):
    o = query("SELECT * FROM coaching_offerings WHERE id = ?", (offering_id,), one=True) if offering_id else None
    if offering_id and o is None:
        abort(404)
    errors = {}
    if request.method == "POST":
        f = request.form
        title = f.get("title", "").strip()
        minutes = f.get("duration_minutes", type=sql_int) or 0
        capacity = f.get("capacity", type=sql_int) or 1
        price = _pounds_to_pence(f.get("price", "0") or "0")
        if not title:
            errors["title"] = "Give it a name."
        if not 10 <= minutes <= 480:
            errors["duration_minutes"] = "Between 10 and 480 minutes."
        if price is None:
            errors["price"] = "Enter a price like 60 (0 = free)."
        if not 1 <= capacity <= 50:
            errors["capacity"] = "Between 1 (one-to-one) and 50."
        slug = slugify(f.get("slug") or title)
        if not errors and query("SELECT 1 FROM coaching_offerings WHERE slug = ? AND id != ?", (slug, offering_id or 0), one=True):
            errors["slug"] = "Another offering already uses this web address."
        if not errors:
            vals = (slug, title[:150], f.get("description", "").strip(), minutes, price, capacity,
                    1 if f.get("is_active") else 0, f.get("position", type=sql_int) or 0)
            if o:
                execute("UPDATE coaching_offerings SET slug=?, title=?, description=?, duration_minutes=?, price_pence=?, "
                        "capacity=?, is_active=?, position=? WHERE id = ?", (*vals, offering_id))
            else:
                offering_id = execute("INSERT INTO coaching_offerings (slug, title, description, duration_minutes, price_pence, "
                                      "capacity, is_active, position, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                                      (*vals, utcnow_iso()))
            flash("Saved. Now add some availability." if not o else "Saved.", "success")
            return redirect(url_for("coaching.admin_slots", offering_id=offering_id))
        form = f
    elif o:
        form = dict(o)
        form["price"] = f"{o['price_pence'] / 100:g}"
    else:
        form = {"duration_minutes": 60, "capacity": 1, "price": "0", "is_active": 1}
    return render_template("admin/coaching_offering.html", o=o, form=form, errors=errors)


WEEKDAYS = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]


def generate_slots(offering, first_day, last_day, weekdays, start_time, end_time, buffer_minutes, tz_name):
    """Split each chosen day's window into back-to-back slots. Returns (created, skipped_overlaps)."""
    tz = ZoneInfo(tz_name)
    length = timedelta(minutes=offering["duration_minutes"])
    step = length + timedelta(minutes=buffer_minutes)
    existing = query("SELECT starts_at, ends_at FROM coaching_slots WHERE status = 'open' AND ends_at >= ?",
                     (datetime.combine(first_day, datetime.min.time()).isoformat(),))
    busy = [(parse_utc(r["starts_at"]), parse_utc(r["ends_at"])) for r in existing]
    created = skipped = 0
    day = first_day
    while day <= last_day:
        if day.weekday() in weekdays:
            start = datetime.combine(day, start_time, tzinfo=tz)
            window_end = datetime.combine(day, end_time, tzinfo=tz)
            while start + length <= window_end:
                s_utc, e_utc = start.astimezone(ZoneInfo("UTC")), (start + length).astimezone(ZoneInfo("UTC"))
                if any(s_utc < b_end and e_utc > b_start for b_start, b_end in busy):
                    skipped += 1
                elif s_utc > utcnow():
                    execute("INSERT INTO coaching_slots (offering_id, starts_at, ends_at, created_at) VALUES (?, ?, ?, ?)",
                            (offering["id"], s_utc.isoformat(timespec="seconds"), e_utc.isoformat(timespec="seconds"),
                             utcnow_iso()))
                    busy.append((s_utc, e_utc))
                    created += 1
                start += step
        day += timedelta(days=1)
    return created, skipped


@bp.route("/admin/coaching/offerings/<int:offering_id>/slots", methods=["GET", "POST"])
@admin_required
def admin_slots(offering_id):
    o = query("SELECT * FROM coaching_offerings WHERE id = ?", (offering_id,), one=True)
    if o is None:
        abort(404)
    tz_name = current_app.config["DEFAULT_TIMEZONE"]
    if request.method == "POST":
        f = request.form
        try:
            first = datetime.strptime(f.get("first_day", ""), "%Y-%m-%d").date()
            last = datetime.strptime(f.get("last_day", "") or f.get("first_day", ""), "%Y-%m-%d").date()
            start_t = datetime.strptime(f.get("start_time", ""), "%H:%M").time()
            end_t = datetime.strptime(f.get("end_time", ""), "%H:%M").time()
        except ValueError:
            flash("Enter the dates and the start and end times.", "error")
            return redirect(url_for("coaching.admin_slots", offering_id=offering_id))
        days = {int(d) for d in f.getlist("weekdays") if d.isdigit() and int(d) < 7} or {first.weekday()}
        if last < first or (last - first).days > 120 or end_t <= start_t:
            flash("Check the dates (up to 120 days at a time) and that the end time is after the start.", "error")
        else:
            created, skipped = generate_slots(o, first, last, days, start_t, end_t, max(0, f.get("buffer", type=sql_int) or 0), tz_name)
            flash(f"Added {created} slot{'s' if created != 1 else ''}."
                  + (f" Skipped {skipped} that overlapped existing availability." if skipped else ""), "success")
        return redirect(url_for("coaching.admin_slots", offering_id=offering_id))
    slots = query("SELECT s.*, (SELECT COUNT(*) FROM bookings b WHERE b.slot_id = s.id AND b.status = 'active') AS taken, "
                  "(SELECT GROUP_CONCAT(u.first_name || ' ' || u.last_name, ', ') FROM bookings b JOIN users u ON u.id = b.user_id "
                  "WHERE b.slot_id = s.id AND b.status = 'active') AS who FROM coaching_slots s "
                  "WHERE s.offering_id = ? AND s.ends_at >= ? ORDER BY s.starts_at", (offering_id, utcnow_iso()))
    return render_template("admin/coaching_slots.html", o=o, slots=slots, weekdays=WEEKDAYS, tz_name=tz_name,
                           today=utcnow().date().isoformat(), to_local=utc_iso_to_local_input)


@bp.post("/admin/coaching/slots/<int:slot_id>/<any(cancel, delete, link):action>")
@admin_required
def admin_slot_action(slot_id, action):
    slot = _slot(slot_id)
    if slot is None:
        abort(404)
    back = redirect(url_for("coaching.admin_slots", offering_id=slot["offering_id"]))
    active = query("SELECT b.*, u.email, u.first_name, u.timezone FROM bookings b JOIN users u ON u.id = b.user_id "
                   "WHERE b.slot_id = ? AND b.status = 'active'", (slot_id,))
    if action == "link":
        url = request.form.get("zoom_url", "").strip()
        if not _is_http_url(url):
            flash("Links must start with https://", "error")
        else:
            execute("UPDATE coaching_slots SET zoom_url = ? WHERE id = ?", (url, slot_id))
            flash("Link saved.", "success")
        return back
    if action == "delete":
        if active:
            flash("This time has bookings: cancel it instead, so the students are told.", "warning")
            return back
        if query("SELECT 1 FROM orders WHERE slot_id = ?", (slot_id,), one=True):
            flash("This time has orders (paid, refunded or in progress), so it's kept for the records: cancel it instead.",
                  "warning")
            return back
        execute("DELETE FROM coaching_slots WHERE id = ?", (slot_id,))
        return back
    reason = request.form.get("reason", "").strip()[:300] or "Sorry for the inconvenience."
    with transaction():
        execute("UPDATE coaching_slots SET status = 'cancelled' WHERE id = ?", (slot_id,))
        for b in active:
            execute("UPDATE bookings SET status = 'cancelled', cancelled_at = ? WHERE id = ?", (utcnow_iso(), b["id"]))
            if b["order_id"]:
                execute("UPDATE orders SET status = 'refund_required' WHERE id = ? AND status = 'paid'", (b["order_id"],))
    for b in active:
        send_template(b["email"], "booking_cancelled", first_name=b["first_name"], session=slot["title"],
                      when=format_local(slot["starts_at"], b["timezone"]),
                      reason=reason + (" You'll get a full refund." if b["order_id"] else ""),
                      link=_absolute(path_for("coaching.offering", slug=slot["slug"])))
        notify(b["user_id"], "booking", f"Cancelled: {slot['title']}", reason, path_for("coaching.my_bookings"))
    client = get_zoom_client()
    if client and slot["zoom_meeting_id"]:
        try:
            client.delete_meeting(slot["zoom_meeting_id"])
        except ZoomError:
            current_app.logger.warning("Could not delete Zoom meeting for slot %s", slot_id)
    flash(f"Slot cancelled{' and ' + str(len(active)) + ' student(s) notified' if active else ''}."
          + (" Paid bookings are flagged for refund in Orders." if any(b["order_id"] for b in active) else ""), "info")
    return back
