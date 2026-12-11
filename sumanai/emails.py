"""System email templates, editable in Admin → Email templates.

Each template has a subject and plain-text body with {placeholders}. The defaults below
are used until an admin saves a custom version; unknown or malformed placeholders fall
back safely instead of breaking the send.
"""
from flask import current_app

from .db import query
from .mailer import send_email

SIGN_OFF = "\n\nSuman\n{site_name}"

TEMPLATES = {
    "welcome": ("Welcome email", "Welcome to {site_name}",
                "Hi {first_name},\n\nYour account is ready. Browse courses at {link}." + SIGN_OFF,
                ["first_name", "link"]),
    "password_reset": ("Password reset", "Reset your password",
                       "Hi {first_name},\n\nUse this link within 1 hour to choose a new password:\n{link}\n\n"
                       "If you didn't ask for this, you can ignore this email.",
                       ["first_name", "link"]),
    "email_change": ("Confirm a new email address", "Confirm your new email address",
                     "Hi {first_name},\n\nConfirm that you'd like to use this address for your {site_name} account:\n{link}\n\n"
                     "The link works for 24 hours. If you didn't ask for this, ignore this email.",
                     ["first_name", "link"]),
    "enrollment": ("Enrollment & payment confirmation", "You're enrolled: {item}",
                   "Hi {first_name},\n\nYour payment was received and your enrollment in {item} is confirmed. {where}\n{link}"
                   "\n\nSee you in class!" + SIGN_OFF, ["first_name", "item", "where", "link"]),
    "refund_required": ("Refund needed (to the admin)", "Refund required for order #{order_id}",
                        "{email} paid for {item}, but it wasn't delivered: {reason}. Please refund them from Orders.",
                        ["order_id", "email", "item", "reason"]),
    "live_reminder": ("Live class reminder", "Reminder: {session} {when_text}",
                      "Hi {first_name},\n\nYour live class \"{session}\" ({cohort}) {when_text}.\nWhen: {when}\n\n"
                      "Join from your course page (the Join button unlocks shortly before class):\n{link}\n\nSee you there!"
                      + SIGN_OFF, ["first_name", "session", "cohort", "when_text", "when", "link"]),
    "grade": ("Assignment graded", "{verb}: {assignment}",
              "Hi {first_name},\n\nYour submission for \"{assignment}\" has been graded: {grade}/{max_points}.\n\n"
              "See your feedback under Grades: {link}" + SIGN_OFF,
              ["first_name", "verb", "assignment", "grade", "max_points", "link"]),
    "cohort_update": ("Schedule change / cancellation", "{subject}",
                      "Hi {first_name},\n\n{message}" + SIGN_OFF, ["first_name", "subject", "message"]),
    "event_registration": ("Event registration", "You're registered: {event}",
                           "Hi {first_name},\n\nYou're registered for {event}.\nWhen: {when}\n\nDetails and the join link: {link}"
                           + SIGN_OFF, ["first_name", "event", "when", "link"]),
    "event_reminder": ("Event reminder", "Starting soon: {event}",
                       "Hi {first_name},\n\n{event} {when_text}.\nWhen: {when}\nJoin here: {link}" + SIGN_OFF,
                       ["first_name", "event", "when_text", "when", "link"]),
    "booking_confirmation": ("Coaching booking confirmation", "Booked: {session} on {when}",
                             "Hi {first_name},\n\nYour {session} is booked.\nWhen: {when} ({minutes} minutes)\n\n"
                             "The join link and a calendar file are in My Bookings:\n{link}" + SIGN_OFF,
                             ["first_name", "session", "when", "minutes", "link"]),
    "booking_reminder": ("Coaching session reminder", "Reminder: {session} {when_text}",
                         "Hi {first_name},\n\nYour {session} {when_text}.\nWhen: {when}\nJoin: {link}" + SIGN_OFF,
                         ["first_name", "session", "when_text", "when", "link"]),
    "booking_cancelled": ("Coaching booking cancelled", "Cancelled: {session} on {when}",
                          "Hi {first_name},\n\nYour {session} on {when} has been cancelled. {reason}\n\n"
                          "Book another time here: {link}" + SIGN_OFF,
                          ["first_name", "session", "when", "reason", "link"]),
    "waitlist_open": ("Waitlist: a seat opened", "A seat just opened in {item}",
                      "Hi {first_name},\n\nGood news: a place is available in {item}. Seats go to whoever enrolls first:\n{link}"
                      + SIGN_OFF, ["first_name", "item", "link"]),
    "new_cohort": ("New cohort for a course you follow", "New dates announced: {item}",
                   "Hi {first_name},\n\nYou asked to hear when {course} runs again. {item} is now open for enrollment:\n{link}"
                   + SIGN_OFF, ["first_name", "course", "item", "link"]),
    "newsletter_confirm": ("Newsletter sign-up confirmation", "You're subscribed to {site_name}",
                           "Thanks for subscribing! You'll hear about new courses, cohorts and free resources, "
                           "usually no more than twice a month.", []),
    "cart_reminder": ("Abandoned-checkout reminder", "Still thinking about {item}?",
                      "Hi {first_name},\n\nYou started enrolling in {item} but didn't finish checking out. Your place isn't "
                      "reserved yet. Pick up where you left off here:\n{link}\n\nQuestions before you decide? Just reply to "
                      "this email." + SIGN_OFF, ["first_name", "item", "link"]),
    "lead_magnet": ("Free resource download", "Your free download: {title}",
                    "Hi{name_part},\n\nHere's your copy of {title}:\n{link}\n\nThe link works for 7 days." + SIGN_OFF,
                    ["name_part", "title", "link"]),
    "notification": ("Other notifications (by email)", "{title}", "Hi {first_name},\n\n{body}{link_part}" + SIGN_OFF,
                     ["first_name", "title", "body", "link_part"]),
}


class _Safe(dict):
    def __missing__(self, key):
        return "{" + key + "}"


def _fill(text: str, ctx: dict) -> str:
    try:
        return text.format_map(_Safe(ctx))
    except (ValueError, IndexError, AttributeError):  # stray "{" in an edited template
        return text


def render(key: str, **ctx) -> tuple[str, str]:
    _, subject, body, _ = TEMPLATES[key]
    row = query("SELECT subject, body FROM email_templates WHERE key = ?", (key,), one=True)
    if row:
        subject, body = row["subject"], row["body"]
    ctx.setdefault("site_name", current_app.config["SITE_NAME"])
    return _fill(subject, ctx).replace("\n", " ")[:200], _fill(body, ctx)


def send_template(to_email: str, key: str, headers: dict | None = None, footer: str = "", **ctx) -> None:
    subject, body = render(key, **ctx)
    send_email(to_email, subject, body + footer, headers)
