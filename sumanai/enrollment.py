"""Enrollment rules for scheduled cohorts: availability, seat limits and order fulfilment."""
from dataclasses import dataclass
from datetime import date

from flask import current_app

from .db import execute, query, seats_taken, transaction
from .mailer import send_email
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


def fulfil_order(order_id: int, gateway_ref: str | None = None) -> str:
    """Mark an order paid and create the enrollment. Idempotent: safe to call from
    both the success redirect and the webhook. Returns the final order status."""
    with transaction():
        order = query("SELECT * FROM orders WHERE id = ?", (order_id,), one=True)
        if order is None:
            raise LookupError(f"order {order_id} not found")
        if order["status"] != "pending":
            return order["status"]
        cohort = query("SELECT * FROM cohorts WHERE id = ?", (order["cohort_id"],), one=True)
        existing = query(
            "SELECT * FROM enrollments WHERE user_id = ? AND cohort_id = ?",
            (order["user_id"], order["cohort_id"]), one=True,
        )
        now = utcnow_iso()
        # Paid but the last seat went to someone else in the meantime: keep the money
        # trail honest and flag for refund rather than silently over-filling the class.
        if (existing is None or existing["status"] != "active") and seats_taken(cohort["id"]) >= cohort["capacity"]:
            execute(
                "UPDATE orders SET status = 'refund_required', paid_at = ?, gateway_ref = COALESCE(?, gateway_ref) WHERE id = ?",
                (now, gateway_ref, order_id),
            )
            status = "refund_required"
        else:
            execute(
                "UPDATE orders SET status = 'paid', paid_at = ?, gateway_ref = COALESCE(?, gateway_ref) WHERE id = ?",
                (now, gateway_ref, order_id),
            )
            if existing is None:
                execute(
                    "INSERT INTO enrollments (user_id, cohort_id, order_id, source, created_at) VALUES (?, ?, ?, 'purchase', ?)",
                    (order["user_id"], order["cohort_id"], order_id, now),
                )
            else:
                execute(
                    "UPDATE enrollments SET status = 'active', order_id = ?, source = 'purchase' WHERE id = ?",
                    (order_id, existing["id"]),
                )
            status = "paid"

    user = query("SELECT * FROM users WHERE id = ?", (order["user_id"],), one=True)
    if status == "paid":
        send_email(
            user["email"],
            f"You're enrolled: {cohort['name']}",
            f"Hi {user['first_name']},\n\nYour payment was received and your seat in "
            f"{cohort['name']} is confirmed. Your live class schedule and Zoom links are in "
            f"'My Courses' on {current_app.config['SITE_NAME']}.\n\nSee you in class!\nSuman",
        )
    else:
        current_app.logger.warning("Order %s paid but cohort %s is full: refund required", order_id, cohort["id"])
        send_email(
            current_app.config["SUPPORT_EMAIL"],
            f"Refund required for order #{order_id}",
            f"{user['email']} paid for {cohort['name']} but it filled up before payment completed.",
        )
    return status
