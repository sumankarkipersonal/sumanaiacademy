"""Enrollment rules (cohort availability, seat limits, waitlists) and order fulfilment
and refunds for every product: courses & cohorts, bundles, events, paid certificates
and the All-Access subscription."""
from dataclasses import dataclass
from datetime import date

from flask import current_app

from .affiliates import record_commission, void_commission
from .db import execute, query, seats_taken, transaction
from .emails import send_template
from .gamification import award_badges
from .marketing import emit_event
from .notifications import notify, path_for
from .permissions import ROLE_LABELS, is_learner
from .timeutil import format_local, parse_utc, utcnow, utcnow_iso


@dataclass
class Availability:
    state: str          # open | full | waitlist | deadline_passed | started | closed
    seats_left: int
    capacity: int

    @property
    def can_enroll(self) -> bool:
        return self.state == "open"

    @property
    def can_join_waitlist(self) -> bool:
        return self.state in {"full", "waitlist"}

    @property
    def cta_label(self) -> str:
        return {
            "open": "Enroll in this Cohort",
            "full": "Sold Out",
            "waitlist": "Waitlist Active",
            "deadline_passed": "Enrollment Closed",
            "started": "Cohort Already Started",
            "closed": "Enrollment Closed",
        }[self.state]


def cohort_availability(cohort, today: date | None = None) -> Availability:
    taken = seats_taken(cohort["id"])
    left = max(cohort["capacity"] - taken, 0)
    today = today or utcnow().date()
    if cohort["status"] == "waitlist":
        state = "waitlist"
    elif cohort["status"] != "open":
        state = "closed"
    elif date.fromisoformat(cohort["start_date"]) <= today:
        state = "started"
    elif cohort["enrollment_deadline"] and parse_utc(cohort["enrollment_deadline"]) < utcnow():
        state = "deadline_passed"
    elif left == 0:
        state = "full"
    else:
        state = "open"
    return Availability(state=state, seats_left=left, capacity=cohort["capacity"])


def find_enrollment(user_id: int, course_id: int, cohort_id: int | None):
    if cohort_id is None:
        return query("SELECT * FROM enrollments WHERE user_id = ? AND course_id = ? AND cohort_id IS NULL",
                     (user_id, course_id), one=True)
    return query("SELECT * FROM enrollments WHERE user_id = ? AND cohort_id = ?", (user_id, cohort_id), one=True)


def enrollment_refusal(user) -> str | None:
    """Why this account can't be given a place as a student, or None. Staff preview courses
    from the admin area instead (permissions.is_learner)."""
    if not is_learner(user):
        return (f"{user['email']} is a {ROLE_LABELS.get(user['role'], user['role'])} account. Staff can preview any course "
                "they work on, but can't be enrolled as students: enroll a student account instead.")
    return None


def upsert_enrollment(user_id: int, course_id: int, cohort_id: int | None, source: str, order_id: int | None = None) -> None:
    """Create or re-activate an enrollment. Call inside a transaction."""
    existing = find_enrollment(user_id, course_id, cohort_id)
    if existing is None:
        execute("INSERT INTO enrollments (user_id, course_id, cohort_id, order_id, source, created_at) VALUES (?, ?, ?, ?, ?, ?)",
                (user_id, course_id, cohort_id, order_id, source, utcnow_iso()))
    else:
        execute("UPDATE enrollments SET status = 'active', order_id = COALESCE(?, order_id), source = ? WHERE id = ?",
                (order_id, source, existing["id"]))
    # Anyone now enrolled no longer needs their waitlist place.
    execute("DELETE FROM waitlist WHERE user_id = ? AND course_id = ? AND (cohort_id IS ? OR cohort_id IS NULL)",
            (user_id, course_id, cohort_id))


def _cohort_has_seat(cohort, user_id) -> bool:
    existing = find_enrollment(user_id, cohort["course_id"], cohort["id"])
    return (existing is not None and existing["status"] == "active") or seats_taken(cohort["id"]) < cohort["capacity"]


# --- Fulfilment ------------------------------------------------------------------------------

def fulfil_order(order_id: int, gateway_ref: str | None = None, payment_ref: str | None = None,
                 subscription_ref: str | None = None) -> str:
    """Mark an order paid and deliver what was bought. Idempotent: safe to call from the
    success redirect, the PayPal return, webhooks and reconciliation. Only call it once the
    payment is confirmed (or the order is free). Returns the final order status."""
    with transaction():
        order = query("SELECT * FROM orders WHERE id = ?", (order_id,), one=True)
        if order is None:
            raise LookupError(f"order {order_id} not found")
        # 'failed' only means the checkout was abandoned or couldn't start; a payment the gateway
        # has confirmed for it is still honoured rather than silently kept.
        if order["status"] not in {"pending", "failed"}:
            return order["status"]
        status, reason = _deliver(order, subscription_ref)
        execute("UPDATE orders SET status = ?, paid_at = ?, gateway_ref = COALESCE(?, gateway_ref), "
                "payment_ref = COALESCE(?, payment_ref) WHERE id = ?",
                (status, utcnow_iso(), gateway_ref, payment_ref, order_id))
    order = query("SELECT * FROM orders WHERE id = ?", (order_id,), one=True)
    user = query("SELECT * FROM users WHERE id = ?", (order["user_id"],), one=True)
    name, link = describe_order(order)
    if status == "paid":
        _confirm(order, user, name, link)
        award_badges(user["id"])
        record_commission(order)
        emit_event("order.paid", {"order_id": order_id, "kind": order["kind"], "email": user["email"],
                                  "first_name": user["first_name"], "last_name": user["last_name"], "item": name,
                                  "amount": order["amount_pence"] / 100, "currency": order["currency"],
                                  "utm_source": order["utm_source"]})
    else:
        current_app.logger.warning("Order %s paid but not delivered (%s): refund required", order_id, reason)
        send_template(current_app.config["SUPPORT_EMAIL"], "refund_required", order_id=order_id, email=user["email"], item=name,
                      reason=REFUND_REASONS[reason])
    return status


REFUND_REASONS = {
    "sold_out": "it filled up before the payment completed",
    "duplicate": "they already had it from another paid order (e.g. two checkouts open at once)",
}


def _paid_elsewhere(row, order) -> bool:
    """Does this active enrollment / registration / booking come from another paid order?"""
    if row is None or row["status"] != "active" or not row["order_id"] or row["order_id"] == order["id"]:
        return False
    return query("SELECT 1 FROM orders WHERE id = ? AND status = 'paid'", (row["order_id"],), one=True) is not None


def _deliver(order, subscription_ref):
    """Inside the fulfilment transaction: grant access. Returns (status, reason): ('paid', None)
    or ('refund_required', 'sold_out' | 'duplicate'). Checkout refuses both cases up front, but a
    payment can complete after the situation changed (the last seat went, or a second checkout
    for the same thing was paid in another tab), so delivery checks again and never charges twice."""
    kind, uid = order["kind"], order["user_id"]
    if kind == "course":
        if _paid_elsewhere(find_enrollment(uid, order["course_id"], order["cohort_id"]), order):
            return "refund_required", "duplicate"
        cohort = query("SELECT * FROM cohorts WHERE id = ?", (order["cohort_id"],), one=True) if order["cohort_id"] else None
        # Paid, but the last seat went to someone else meanwhile: flag for refund, never over-fill.
        if cohort and not _cohort_has_seat(cohort, uid):
            return "refund_required", "sold_out"
        upsert_enrollment(uid, order["course_id"], order["cohort_id"], "purchase", order["id"])
    elif kind == "bundle":
        items = query("SELECT bi.*, ch.capacity FROM bundle_items bi LEFT JOIN cohorts ch ON ch.id = bi.cohort_id "
                      "WHERE bi.bundle_id = ?", (order["bundle_id"],))
        if items and all(_paid_elsewhere(find_enrollment(uid, it["course_id"], it["cohort_id"]), order) for it in items):
            return "refund_required", "duplicate"
        for it in items:
            if it["cohort_id"] and not _cohort_has_seat(query("SELECT * FROM cohorts WHERE id = ?", (it["cohort_id"],), one=True), uid):
                return "refund_required", "sold_out"
        for it in items:
            upsert_enrollment(uid, it["course_id"], it["cohort_id"], "purchase", order["id"])
    elif kind == "event":
        event = query("SELECT * FROM events WHERE id = ?", (order["event_id"],), one=True)
        reg = query("SELECT * FROM event_registrations WHERE event_id = ? AND user_id = ?", (event["id"], uid), one=True)
        if _paid_elsewhere(reg, order):
            return "refund_required", "duplicate"
        taken = query("SELECT COUNT(*) n FROM event_registrations WHERE event_id = ? AND status = 'active' AND user_id != ?",
                      (event["id"], uid), one=True)["n"]
        if event["capacity"] and taken >= event["capacity"]:
            return "refund_required", "sold_out"
        register_for_event(event, uid, order["id"])
    elif kind == "certificate":
        from .certificates import certificate_for, issue_certificate
        if certificate_for(uid, order["course_id"]):
            return "refund_required", "duplicate"
        issue_certificate(uid, order["course_id"], issued_by="auto", order_id=order["id"])
    elif kind == "subscription":
        from .subscriptions import active_subscription, grant_period
        if active_subscription(uid):  # renewals don't come through here (subscriptions.extend_by_ref)
            return "refund_required", "duplicate"
        grant_period(uid, order["plan"], order["gateway"], subscription_ref)
    elif kind == "booking":
        from .coaching import register_booking, slot_has_room
        slot = query("SELECT s.*, o.capacity FROM coaching_slots s JOIN coaching_offerings o ON o.id = s.offering_id "
                     "WHERE s.id = ?", (order["slot_id"],), one=True)
        booking = query("SELECT * FROM bookings WHERE slot_id = ? AND user_id = ?", (order["slot_id"], uid), one=True)
        if _paid_elsewhere(booking, order):
            return "refund_required", "duplicate"
        if slot is None or slot["status"] != "open" or not slot_has_room(slot, uid):
            return "refund_required", "sold_out"
        register_booking(slot, uid, order["id"], order["booking_notes"])
    return "paid", None


def register_for_event(event, user_id: int, order_id: int | None = None) -> None:
    existing = query("SELECT * FROM event_registrations WHERE event_id = ? AND user_id = ?", (event["id"], user_id), one=True)
    if existing:
        execute("UPDATE event_registrations SET status = 'active', order_id = COALESCE(?, order_id) WHERE id = ?",
                (order_id, existing["id"]))
    else:
        execute("INSERT INTO event_registrations (event_id, user_id, order_id, created_at) VALUES (?, ?, ?, ?)",
                (event["id"], user_id, order_id, utcnow_iso()))


# SQL counterpart of describe_order(), for lists and exports that cover every kind of order.
# Use LEFT JOINs only: an INNER JOIN on courses silently drops subscriptions, bundles, events
# and bookings (orders without a course_id).
ORDER_ITEM_JOINS = ("LEFT JOIN courses c ON c.id = o.course_id LEFT JOIN cohorts ch ON ch.id = o.cohort_id "
                    "LEFT JOIN bundles b ON b.id = o.bundle_id LEFT JOIN events ev ON ev.id = o.event_id "
                    "LEFT JOIN coaching_slots sl ON sl.id = o.slot_id "
                    "LEFT JOIN coaching_offerings co ON co.id = sl.offering_id")
ORDER_ITEM_NAME = ("CASE o.kind WHEN 'course' THEN COALESCE(ch.name, c.title) WHEN 'bundle' THEN b.title "
                   "WHEN 'event' THEN ev.title WHEN 'certificate' THEN 'Certificate: ' || c.title "
                   "WHEN 'booking' THEN COALESCE(co.title || ' (' || substr(sl.starts_at, 1, 10) || ')', 'Coaching session') "
                   "ELSE 'All-Access (' || o.plan || ')' END")
ORDER_TYPE = "CASE WHEN o.kind != 'course' THEN o.kind WHEN o.cohort_id IS NULL THEN 'self-paced' ELSE 'cohort' END"


def describe_order(order) -> tuple[str, str]:
    """(item name, site-relative link to what was bought)."""
    kind = order["kind"]
    if kind == "course":
        if order["cohort_id"]:
            c = query("SELECT name FROM cohorts WHERE id = ?", (order["cohort_id"],), one=True)
            return c["name"], path_for("student.course", cohort_id=order["cohort_id"])
        c = query("SELECT title, slug FROM courses WHERE id = ?", (order["course_id"],), one=True)
        return c["title"], path_for("learn.overview", slug=c["slug"])
    if kind == "bundle":
        b = query("SELECT title FROM bundles WHERE id = ?", (order["bundle_id"],), one=True)
        return b["title"], path_for("student.dashboard")
    if kind == "event":
        e = query("SELECT title, slug FROM events WHERE id = ?", (order["event_id"],), one=True)
        return e["title"], path_for("events.detail", slug=e["slug"])
    if kind == "certificate":
        c = query("SELECT title, slug FROM courses WHERE id = ?", (order["course_id"],), one=True)
        return f"Certificate: {c['title']}", path_for("learn.overview", slug=c["slug"])
    if kind == "booking":
        s = query("SELECT o.title, s.starts_at FROM coaching_slots s JOIN coaching_offerings o ON o.id = s.offering_id "
                  "WHERE s.id = ?", (order["slot_id"],), one=True)
        return (f"{s['title']} ({s['starts_at'][:10]})" if s else "Coaching session"), path_for("coaching.my_bookings")
    return f"All-Access ({order['plan']})", path_for("subscriptions.pricing")


def _confirm(order, user, name, link):
    kind = order["kind"]
    if kind == "event":
        event = query("SELECT * FROM events WHERE id = ?", (order["event_id"],), one=True)
        send_event_confirmation(event, user)
    elif kind == "booking":
        from .coaching import send_booking_confirmation
        booking = query("SELECT * FROM bookings WHERE order_id = ?", (order["id"],), one=True)
        send_booking_confirmation(booking["id"])
        notify(user["id"], "booking", f"Booked: {name}", "Payment received and your session is confirmed.", link)
        return
    elif kind != "certificate":  # certificates send their own "earned" email
        where = {"course": "Your course is in My Courses.", "bundle": "Every course in the bundle is now in My Courses.",
                 "subscription": "Every self-paced course in the plan is unlocked."}[kind]
        send_template(user["email"], "enrollment", first_name=user["first_name"], item=name, where=where,
                      link=_absolute(link))
    notify(user["id"], "enrollment", f"You're enrolled: {name}", "Payment received and your place is confirmed.", link)


def send_event_confirmation(event, user) -> None:
    send_template(user["email"], "event_registration", first_name=user["first_name"], event=event["title"],
                  when=format_local(event["starts_at"], user["timezone"]),
                  link=_absolute(path_for("events.detail", slug=event["slug"])))


def _absolute(link: str) -> str:
    return current_app.config["SITE_URL"].rstrip("/") + link if link else current_app.config["SITE_URL"]


# --- Refunds ---------------------------------------------------------------------------------

def other_paid_order(enrollment, excluding_order_id: int):
    """Another paid order of the same student that also grants this enrollment (the course or
    cohort bought on its own, or a bundle containing it), or None. An enrollment row records only
    the latest order, so a refund must check this before taking access away."""
    return query(
        "SELECT o.* FROM orders o WHERE o.user_id = ? AND o.status = 'paid' AND o.id != ? AND ("
        " (o.kind = 'course' AND o.course_id = ? AND o.cohort_id IS ?)"
        " OR (o.kind = 'bundle' AND EXISTS (SELECT 1 FROM bundle_items bi WHERE bi.bundle_id = o.bundle_id"
        "     AND bi.course_id = ? AND bi.cohort_id IS ?))) ORDER BY o.paid_at, o.id LIMIT 1",
        (enrollment["user_id"], excluding_order_id, enrollment["course_id"], enrollment["cohort_id"],
         enrollment["course_id"], enrollment["cohort_id"]), one=True)


def apply_refund(order, refund_ref: str | None = None) -> str:
    """Mark an order refunded and take back what it granted. Returns a note for the admin.
    Access that another paid order also grants is kept (and re-pointed to that order)."""
    kept = 0
    with transaction():
        execute("UPDATE orders SET status = 'refunded', refunded_at = ?, refund_ref = COALESCE(?, refund_ref) WHERE id = ?",
                (utcnow_iso(), refund_ref, order["id"]))
        for e in query("SELECT * FROM enrollments WHERE order_id = ?", (order["id"],)):
            still_paid = other_paid_order(e, order["id"])
            if still_paid and e["status"] == "active":
                execute("UPDATE enrollments SET order_id = ? WHERE id = ?", (still_paid["id"], e["id"]))
                kept += 1
            else:
                execute("UPDATE enrollments SET status = 'cancelled' WHERE id = ?", (e["id"],))
        if order["kind"] == "event":
            execute("UPDATE event_registrations SET status = 'cancelled' WHERE order_id = ?", (order["id"],))
        elif order["kind"] == "booking":
            execute("UPDATE bookings SET status = 'cancelled', cancelled_at = ? WHERE order_id = ?",
                    (utcnow_iso(), order["id"]))
        elif order["kind"] == "certificate":
            execute("DELETE FROM certificates WHERE order_id = ?", (order["id"],))
        elif order["kind"] == "subscription":
            execute("UPDATE subscriptions SET status = 'expired', current_period_end = ? WHERE user_id = ? "
                    "AND status IN ('active', 'cancelled')", (utcnow_iso(), order["user_id"]))
    previous = void_commission(order["id"])
    note = f" {kept} course{'s' if kept != 1 else ''} stayed enrolled: another paid order covers {'them' if kept != 1 else 'it'}."         if kept else ""
    if previous == "paid":
        return note + " The affiliate commission was already paid out: recover it manually."
    return note + (" Its affiliate commission was voided." if previous else "")
