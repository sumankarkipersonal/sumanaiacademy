"""Marketing integrations (Phase 4).

* Newsletter: consent-based subscribers (footer form, registration opt-in, profile),
  one-click unsubscribe links (RFC 8058 List-Unsubscribe headers) and admin broadcasts.
* Mailchimp: subscribers are synced to an audience by `run-jobs` (optional).
* CRM webhook: key events are queued and POSTed as signed JSON by `run-jobs`, for
  Zapier / HubSpot / Make or any automation tool (optional).
* Abandoned-checkout reminder: one gentle email, opted-in students only.
All outbound calls use the standard library over HTTPS, like the Stripe and Zoom clients.
"""
import base64
import csv
import hashlib
import hmac
import io
import json
import urllib.error
import urllib.request
from datetime import timedelta

from flask import (Blueprint, Response, abort, current_app, flash, g, has_request_context, redirect, render_template,
                   request, url_for)
from itsdangerous import BadSignature, URLSafeSerializer

from .db import execute, query
from .mailer import send_email
from .security import EMAIL_RE, admin_required, safe_next_url
from .timeutil import utcnow, utcnow_iso

bp = Blueprint("marketing", __name__)


def csv_cell(value) -> str:
    """Neutralise spreadsheet formula injection in user-controlled text."""
    text = "" if value is None else str(value)
    return "'" + text if text[:1] in {"=", "+", "-", "@", chr(9), chr(13)} else text


MAX_EVENT_ATTEMPTS = 8


# --- CRM / automation webhook ------------------------------------------------------------------

def emit_event(kind: str, data: dict) -> None:
    """Queue an event for the CRM webhook. No-op unless CRM_WEBHOOK_URL is configured."""
    if not current_app.config.get("CRM_WEBHOOK_URL"):
        return
    execute("INSERT INTO integration_events (kind, payload, created_at) VALUES (?, ?, ?)",
            (kind, json.dumps(data, default=str), utcnow_iso()))


def sign(body: bytes, secret: str) -> str:
    return "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()


def _http_post(url: str, body: bytes, headers: dict) -> int:
    req = urllib.request.Request(url, data=body, method="POST", headers=headers)
    with urllib.request.urlopen(req, timeout=15) as resp:
        return resp.status


def deliver_events(limit: int = 200) -> tuple[int, int]:
    """run-jobs: POST queued events. Returns (delivered, failed)."""
    cfg = current_app.config
    if not cfg.get("CRM_WEBHOOK_URL"):
        return 0, 0
    post = cfg.get("CRM_POST") or _http_post
    delivered = failed = 0
    for e in query("SELECT * FROM integration_events WHERE delivered_at IS NULL AND attempts < ? ORDER BY id LIMIT ?",
                   (MAX_EVENT_ATTEMPTS, limit)):
        body = json.dumps({"id": e["id"], "type": e["kind"], "created_at": e["created_at"],
                           "data": json.loads(e["payload"])}).encode()
        headers = {"Content-Type": "application/json", "User-Agent": "SumanAI-Academy-Webhook/1.0",
                   "X-SumanAI-Event": e["kind"]}
        if cfg.get("CRM_WEBHOOK_SECRET"):
            headers["X-SumanAI-Signature"] = sign(body, cfg["CRM_WEBHOOK_SECRET"])
        try:
            status = post(cfg["CRM_WEBHOOK_URL"], body, headers)
            if not 200 <= status < 300:
                raise RuntimeError(f"HTTP {status}")
            execute("UPDATE integration_events SET delivered_at = ?, attempts = attempts + 1, last_error = NULL WHERE id = ?",
                    (utcnow_iso(), e["id"]))
            delivered += 1
        except (OSError, RuntimeError, urllib.error.URLError) as exc:
            execute("UPDATE integration_events SET attempts = attempts + 1, last_error = ? WHERE id = ?", (str(exc)[:300], e["id"]))
            failed += 1
    return delivered, failed


# --- Subscribers & consent ------------------------------------------------------------------------

def _serializer() -> URLSafeSerializer:
    return URLSafeSerializer(current_app.config["SECRET_KEY"], salt="unsubscribe")


def unsubscribe_url(email: str) -> str:
    token = _serializer().dumps(email.lower())
    path = url_for("marketing.unsubscribe", token=token)
    base = request.host_url if has_request_context() else current_app.config["SITE_URL"]
    return base.rstrip("/") + path


def subscribe(email: str, first_name: str = "", user_id: int | None = None, source: str = "") -> None:
    email = email.strip().lower()
    now = utcnow_iso()
    existing = query("SELECT * FROM subscribers WHERE email = ?", (email,), one=True)
    if existing:
        execute("UPDATE subscribers SET status = 'subscribed', consent_at = ?, unsubscribed_at = NULL, needs_sync = 1, "
                "first_name = CASE WHEN ? != '' THEN ? ELSE first_name END, user_id = COALESCE(?, user_id) WHERE id = ?",
                (now, first_name, first_name, user_id, existing["id"]))
    else:
        execute("INSERT INTO subscribers (email, first_name, user_id, source, consent_at, created_at) VALUES (?, ?, ?, ?, ?, ?)",
                (email, first_name, user_id, source, now, now))
    execute("UPDATE users SET marketing_opt_in = 1 WHERE email = ?", (email,))
    emit_event("newsletter.subscribed", {"email": email, "first_name": first_name, "source": source})


def unsubscribe_email(email: str) -> None:
    email = email.strip().lower()
    execute("UPDATE subscribers SET status = 'unsubscribed', unsubscribed_at = ?, needs_sync = 1 "
            "WHERE email = ? AND status = 'subscribed'", (utcnow_iso(), email))
    execute("UPDATE users SET marketing_opt_in = 0 WHERE email = ?", (email,))
    emit_event("newsletter.unsubscribed", {"email": email})


def marketing_footer(email: str) -> str:
    return (f"\n\n—\nYou're receiving this because you subscribed to SumanAI Academy updates.\n"
            f"Unsubscribe with one click: {unsubscribe_url(email)}")


def unsubscribe_headers(email: str) -> dict:
    return {"List-Unsubscribe": f"<{unsubscribe_url(email)}>", "List-Unsubscribe-Post": "List-Unsubscribe=One-Click"}


@bp.post("/newsletter/subscribe")
def newsletter_subscribe():
    back = safe_next_url(request.form.get("next")) or url_for("public.home")
    if request.form.get("website"):  # honeypot
        return redirect(back)
    email = request.form.get("email", "").strip().lower()
    if not EMAIL_RE.match(email) or len(email) > 254:
        flash("Please enter a valid email address.", "error")
        return redirect(back)
    already = query("SELECT status FROM subscribers WHERE email = ?", (email,), one=True)
    if not (already and already["status"] == "subscribed"):
        subscribe(email, request.form.get("first_name", "").strip()[:60], g.user["id"] if g.user else None, "website")
        send_email(email, "You're subscribed to SumanAI Academy",
                   "Thanks for subscribing! You'll hear about new courses, cohorts and free resources, "
                   "usually no more than twice a month." + marketing_footer(email), unsubscribe_headers(email))
    # Same message either way, so the form can't reveal who is subscribed.
    flash("Thanks! You're on the list. Check your inbox for a confirmation.", "success")
    return redirect(back)


@bp.route("/newsletter/unsubscribe/<token>", methods=["GET", "POST"])
def unsubscribe(token):
    try:
        email = _serializer().loads(token)
    except BadSignature:
        abort(404)
    if request.method == "POST":  # includes RFC 8058 one-click POSTs from mail clients
        unsubscribe_email(email)
        if request.form.get("List-Unsubscribe") == "One-Click":
            return "", 204
        return render_template("marketing/unsubscribed.html", email=email, done=True)
    return render_template("marketing/unsubscribed.html", email=email, done=False, token=token)


# --- Mailchimp sync ------------------------------------------------------------------------------

class MailchimpClient:
    def __init__(self, api_key: str, audience_id: str):
        self.api_key, self.audience_id = api_key, audience_id
        self.base = f"https://{api_key.rsplit('-', 1)[-1]}.api.mailchimp.com/3.0"

    def upsert(self, email: str, first_name: str, subscribed: bool, tags: list[str]) -> None:
        member = hashlib.md5(email.lower().encode()).hexdigest()  # Mailchimp's member id scheme, not security
        body = {"email_address": email, "status_if_new": "subscribed" if subscribed else "unsubscribed",
                "status": "subscribed" if subscribed else "unsubscribed", "merge_fields": {"FNAME": first_name}}
        self._call("PUT", f"/lists/{self.audience_id}/members/{member}", body)
        if tags:
            self._call("POST", f"/lists/{self.audience_id}/members/{member}/tags",
                       {"tags": [{"name": t, "status": "active"} for t in tags]})

    def _call(self, method: str, path: str, body: dict) -> None:
        req = urllib.request.Request(self.base + path, data=json.dumps(body).encode(), method=method,
                                     headers={"Content-Type": "application/json",
                                              "Authorization": "Basic " + base64.b64encode(
                                                  f"anystring:{self.api_key}".encode()).decode()})
        with urllib.request.urlopen(req, timeout=20) as resp:
            resp.read()


def mailchimp_client():
    cfg = current_app.config
    if cfg.get("MAILCHIMP_CLIENT") is not None:
        return cfg["MAILCHIMP_CLIENT"]
    if cfg.get("MAILCHIMP_API_KEY") and cfg.get("MAILCHIMP_AUDIENCE_ID"):
        return MailchimpClient(cfg["MAILCHIMP_API_KEY"], cfg["MAILCHIMP_AUDIENCE_ID"])
    return None


def sync_mailchimp(limit: int = 500) -> int:
    """run-jobs: push changed subscribers (with student/course tags) to Mailchimp."""
    client = mailchimp_client()
    if client is None:
        return 0
    synced = 0
    for s in query("SELECT * FROM subscribers WHERE needs_sync = 1 ORDER BY id LIMIT ?", (limit,)):
        tags = []
        if s["user_id"]:
            tags = ["student"] + [r["slug"] for r in query(
                "SELECT DISTINCT c.slug FROM enrollments e JOIN courses c ON c.id = e.course_id "
                "WHERE e.user_id = ? AND e.status = 'active'", (s["user_id"],))]
        try:
            client.upsert(s["email"], s["first_name"], s["status"] == "subscribed", tags)
        except (OSError, urllib.error.URLError, ValueError) as exc:
            current_app.logger.error("Mailchimp sync failed for subscriber %s: %s", s["id"], exc)
            continue
        execute("UPDATE subscribers SET needs_sync = 0, synced_at = ? WHERE id = ?", (utcnow_iso(), s["id"]))
        synced += 1
    return synced


# --- Abandoned checkout ----------------------------------------------------------------------------

def send_cart_reminders(now=None) -> int:
    """run-jobs: one reminder for an unfinished checkout, CART_REMINDER_HOURS after it started,
    only for students who opted in to marketing and haven't enrolled since."""
    now = now or utcnow()
    hours = current_app.config["CART_REMINDER_HOURS"]
    newest = (now - timedelta(hours=hours)).isoformat(timespec="seconds")
    oldest = (now - timedelta(hours=72)).isoformat(timespec="seconds")
    sent = 0
    rows = query("SELECT o.*, u.email, u.first_name, u.marketing_opt_in, c.title, c.slug, ch.name AS cohort_name "
                 "FROM orders o JOIN users u ON u.id = o.user_id JOIN courses c ON c.id = o.course_id "
                 "LEFT JOIN cohorts ch ON ch.id = o.cohort_id "
                 "WHERE o.status IN ('pending', 'failed') AND o.reminder_sent_at IS NULL "
                 "AND o.created_at <= ? AND o.created_at >= ? ORDER BY o.id DESC", (newest, oldest))
    seen = set()
    for o in rows:
        execute("UPDATE orders SET reminder_sent_at = ? WHERE id = ?", (utcnow_iso(), o["id"]))
        key = (o["user_id"], o["course_id"], o["cohort_id"])
        if key in seen or not o["marketing_opt_in"]:
            continue
        seen.add(key)
        enrolled = query("SELECT 1 FROM enrollments WHERE user_id = ? AND course_id = ? AND status = 'active' "
                         "AND (cohort_id IS ? OR cohort_id = ?)", (o["user_id"], o["course_id"], o["cohort_id"], o["cohort_id"]),
                         one=True)
        if enrolled:
            continue
        link = current_app.config["SITE_URL"].rstrip("/") + url_for("public.course_detail", slug=o["slug"])
        name = o["cohort_name"] or o["title"]
        send_email(o["email"], f"Still thinking about {name}?",
                   f"Hi {o['first_name']},\n\nYou started enrolling in {name} but didn't finish checking out. "
                   f"Your place isn't reserved yet. Pick up where you left off here:\n{link}\n\n"
                   "Questions before you decide? Just reply to this email.\n\nSuman" + marketing_footer(o["email"]),
                   unsubscribe_headers(o["email"]))
        sent += 1
    return sent


# --- Admin: newsletter & integrations ---------------------------------------------------------------

@bp.route("/admin/newsletter", methods=["GET", "POST"])
@admin_required
def admin_newsletter():
    errors, form = {}, request.form
    if request.method == "POST":
        subject, body = form.get("subject", "").strip(), form.get("body", "").strip()
        if not subject or len(subject) > 200:
            errors["subject"] = "Add a subject (up to 200 characters)."
        if not body:
            errors["body"] = "Write the newsletter."
        if not errors:
            if form.get("action") == "test":
                send_email(g.user["email"], f"[TEST] {subject}", body + marketing_footer(g.user["email"]),
                           unsubscribe_headers(g.user["email"]))
                flash(f"Test sent to {g.user['email']} (see the Email log).", "info")
                return render_template("admin/newsletter.html", **_newsletter_ctx(form, errors))
            recipients = query("SELECT email FROM subscribers WHERE status = 'subscribed'")
            for r in recipients:
                send_email(r["email"], subject, body + marketing_footer(r["email"]), unsubscribe_headers(r["email"]))
            execute("INSERT INTO newsletters (subject, body, recipients, created_by, created_at) VALUES (?, ?, ?, ?, ?)",
                    (subject, body, len(recipients), g.user["id"], utcnow_iso()))
            flash(f"Newsletter queued for {len(recipients)} subscriber(s).", "success")
            return redirect(url_for("marketing.admin_newsletter"))
    return render_template("admin/newsletter.html", **_newsletter_ctx(form if request.method == "POST" else {}, errors))


def _newsletter_ctx(form, errors):
    counts = {r["status"]: r["n"] for r in query("SELECT status, COUNT(*) n FROM subscribers GROUP BY status")}
    cfg = current_app.config
    integrations = {
        "mailchimp": bool(mailchimp_client()),
        "mailchimp_pending": query("SELECT COUNT(*) n FROM subscribers WHERE needs_sync = 1", one=True)["n"],
        "crm": bool(cfg.get("CRM_WEBHOOK_URL")),
        "crm_pending": query("SELECT COUNT(*) n FROM integration_events WHERE delivered_at IS NULL", one=True)["n"],
        "crm_failing": query("SELECT COUNT(*) n FROM integration_events WHERE delivered_at IS NULL AND attempts >= ?",
                             (MAX_EVENT_ATTEMPTS,), one=True)["n"],
    }
    sources = query("SELECT CASE WHEN source = '' THEN 'other' ELSE source END src, COUNT(*) n FROM subscribers "
                    "WHERE status = 'subscribed' GROUP BY src ORDER BY n DESC")
    history = query("SELECT * FROM newsletters ORDER BY id DESC LIMIT 50")
    return {"counts": counts, "integrations": integrations, "sources": sources, "history": history, "form": form,
            "errors": errors}


@bp.get("/admin/newsletter/subscribers.csv")
@admin_required
def subscribers_csv():
    out = io.StringIO()
    w = csv.writer(out)
    w.writerow(["email", "first_name", "status", "source", "consent_at_utc", "unsubscribed_at_utc", "is_student"])
    for s in query("SELECT * FROM subscribers ORDER BY id"):
        w.writerow([csv_cell(v) for v in (
            s["email"], s["first_name"], s["status"], s["source"], s["consent_at"] or "", s["unsubscribed_at"] or "",
            "yes" if s["user_id"] else "no")])
    return Response(out.getvalue(), mimetype="text/csv",
                    headers={"Content-Disposition": 'attachment; filename="subscribers.csv"', "Cache-Control": "private, no-store"})
