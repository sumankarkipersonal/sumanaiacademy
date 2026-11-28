"""Enrollment rules: cohort availability, seat limits and order fulfilment for both
scheduled cohorts and self-paced courses."""
from dataclasses import dataclass
from datetime import date

from flask import current_app, url_for

from .db import execute, query, seats_taken, transaction
from .mailer import send_email
from .affiliates import record_commission
from .gamification import award_badges
from .marketing import emit_event
from .notifications import notify, path_for
from .timeutil import parse_utc, utcnow, utcnow_iso


@dataclass
class Availability:
    state: str          # open | full | deadline_passed | started | closed
    seats_left: int
    capacity: int

    @property
    def can_enroll(self) -> bool:
        return self.state == "open"

    @property
    def cta_label(self) -> str:
        return {
            "open": "Enroll in this Cohort",
            "full": "Sold Out",
            "deadline_passed": "Enrollment Closed",
            "started": "Cohort Already Started",
            "closed": "Enrollment Closed",
        }[self.state]


def cohort_availability(cohort, today: date | None = None) -> Availability:
    taken = seats_taken(cohort["id"])
    left = max(cohort["capacity"] - taken, 0)
    today = today or utcnow().date()
    if cohort["status"] != "open":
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


def upsert_enrollment(user_id: int, course_id: int, cohort_id: int | None, source: str, order_id: int | None = None) -> None:
    """Create or re-activate an enrollment. Call inside a transaction."""
    existing = find_enrollment(user_id, course_id, cohort_id)
    if existing is None:
        execute("INSERT INTO enrollments (user_id, course_id, cohort_id, order_id, source, created_at) VALUES (?, ?, ?, ?, ?, ?)",
                (user_id, course_id, cohort_id, order_id, source, utcnow_iso()))
    else:
        execute("UPDATE enrollments SET status = 'active', order_id = COALESCE(?, order_id), source = ? WHERE id = ?",
                (order_id, source, existing["id"]))


def fulfil_order(order_id: int, gateway_ref: str | None = None) -> str:
    """Mark an order paid and create the enrollment. Idempotent: safe to call from
    both the success redirect and the webhook. Returns the final order status."""
    with transaction():
        order = query("SELECT * FROM orders WHERE id = ?", (order_id,), one=True)
        if order is None:
            raise LookupError(f"order {order_id} not found")
        if order["status"] != "pending":
            return order["status"]
        now = utcnow_iso()
        cohort = query("SELECT * FROM cohorts WHERE id = ?", (order["cohort_id"],), one=True) if order["cohort_id"] else None
        existing = find_enrollment(order["user_id"], order["course_id"], order["cohort_id"])
        already_seated = existing is not None and existing["status"] == "active"
        # Paid, but the last seat went to someone else in the meantime: keep the money
        # trail honest and flag for refund rather than silently over-filling the class.
        if cohort and not already_seated and seats_taken(cohort["id"]) >= cohort["capacity"]:
            status = "refund_required"
        else:
            status = "paid"
            upsert_enrollment(order["user_id"], order["course_id"], order["cohort_id"], "purchase", order_id)
        execute("UPDATE orders SET status = ?, paid_at = ?, gateway_ref = COALESCE(?, gateway_ref) WHERE id = ?",
                (status, now, gateway_ref, order_id))

    user = query("SELECT * FROM users WHERE id = ?", (order["user_id"],), one=True)
    course = query("SELECT * FROM courses WHERE id = ?", (order["course_id"],), one=True)
    name = cohort["name"] if cohort else course["title"]
    if status == "paid":
        where = ("Your live class schedule and Zoom links are in 'My Courses'." if cohort
                 else f"Start learning any time: {url_for('learn.overview', slug=course['slug'], _external=True)}")
        send_email(user["email"], f"You're enrolled: {name}",
                   f"Hi {user['first_name']},\n\nYour payment was received and your enrollment in {name} "
                   f"is confirmed. {where}\n\nSee you in class!\nSuman")
        link = (path_for("student.course", cohort_id=cohort["id"]) if cohort
                else path_for("learn.overview", slug=course["slug"]))
        notify(user["id"], "enrollment", f"You're enrolled: {name}",
               "Payment received and your place is confirmed.", link)
        award_badges(user["id"])
        paid_order = query("SELECT * FROM orders WHERE id = ?", (order_id,), one=True)
        record_commission(paid_order)
        emit_event("order.paid", {"order_id": order_id, "email": user["email"], "first_name": user["first_name"],
                                  "last_name": user["last_name"], "course": course["title"], "course_slug": course["slug"],
                                  "cohort": cohort["name"] if cohort else None, "amount": paid_order["amount_pence"] / 100,
                                  "currency": paid_order["currency"], "utm_source": paid_order["utm_source"]})
    else:
        current_app.logger.warning("Order %s paid but cohort %s is full: refund required", order_id, cohort["id"])
        send_email(current_app.config["SUPPORT_EMAIL"], f"Refund required for order #{order_id}",
                   f"{user['email']} paid for {name} but it filled up before payment completed.")
    return status
