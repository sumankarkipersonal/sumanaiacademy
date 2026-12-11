"""Authentication helpers, role guards, rate limiting, CSRF protection, audit logging
and security headers."""
import hashlib
import hmac
import logging
import re
import secrets
from datetime import timedelta
from functools import wraps
from urllib.parse import urlsplit

from flask import abort, current_app, flash, g, redirect, request, session, url_for
from itsdangerous import BadSignature, SignatureExpired, URLSafeTimedSerializer

from .db import execute, get_db, query
from .permissions import COURSE_SCOPED_ROLES, has_permission, is_learner, is_staff, permission_for
from .timeutil import utcnow, utcnow_iso

log = logging.getLogger("sumanai.security")

EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


# --- Current user ------------------------------------------------------------

def credential_fingerprint(user) -> str:
    """A keyed digest of the stored password hash. Kept in the session (and reset links) so
    that changing the password signs out every other session and voids old links. Keyed so
    the (readable, signed-not-encrypted) cookie reveals nothing about the hash itself."""
    key = current_app.config["SECRET_KEY"].encode()
    return hmac.new(key, user["password_hash"].encode(), hashlib.sha256).hexdigest()[:20]


def load_current_user() -> None:
    uid = session.get("user_id")
    user = query("SELECT * FROM users WHERE id = ? AND deleted_at IS NULL", (uid,), one=True) if uid else None
    if user is not None and not hmac.compare_digest(session.get("auth", ""), credential_fingerprint(user)):
        session.clear()  # password changed elsewhere (or the user was deleted): this session is no longer valid
        user = None
    elif uid and user is None:
        session.clear()
    g.user = user


def login_user(user) -> None:
    # Clearing prevents session fixation; referral/campaign attribution for this visit is kept.
    keep = {k: session[k] for k in ("ref", "utm", "ref_counted") if k in session}
    session.clear()
    session.update(keep)
    session["user_id"] = user["id"]
    session["auth"] = credential_fingerprint(user)
    session.permanent = True


def refresh_login(user_id: int) -> None:
    """After the signed-in user changes their own password: keep this session, drop the others."""
    user = query("SELECT * FROM users WHERE id = ?", (user_id,), one=True)
    login_user(user)
    g.user = user


def logout_user() -> None:
    session.clear()


def login_required(view):
    @wraps(view)
    def wrapped(*args, **kwargs):
        if g.user is None:
            flash("Please log in to continue.", "info")
            return redirect(url_for("auth.login", next=request.full_path))
        return view(*args, **kwargs)
    return wrapped


def admin_required(view):
    """Staff-only view. Which staff roles may use it is decided per endpoint by
    permissions.ENDPOINT_PERMISSIONS (unknown endpoints are super-admin only)."""
    @wraps(view)
    def wrapped(*args, **kwargs):
        if g.user is None:
            return redirect(url_for("auth.login", next=request.full_path))
        if not has_permission(g.user, permission_for(request.endpoint)):
            abort(403)
        return view(*args, **kwargs)
    return wrapped


STAFF_PARTICIPATION_MESSAGE = ("Staff accounts can't enroll, buy, book or record learning activity. "
                               "Use a separate student account to take part as a learner.")


def refuse_staff_participation():
    """For learner-only actions: a redirect back (with an explanation) when the signed-in
    user is staff, else None. The rule itself is permissions.is_learner."""
    if is_learner(g.user):
        return None
    log.info("learner-only action refused: user=%s role=%s endpoint=%s",
             g.user["id"] if g.user else None, g.user["role"] if g.user else None, request.endpoint)
    flash(STAFF_PARTICIPATION_MESSAGE, "warning")
    back = safe_next_url(urlsplit(request.referrer or "").path) if request.referrer else None
    return redirect(back or url_for("admin.index"), code=303)


def learner_required(view):
    """Signed-in student accounts only (see permissions.is_learner)."""
    @wraps(view)
    def wrapped(*args, **kwargs):
        if g.user is None:
            flash("Please log in to continue.", "info")
            return redirect(url_for("auth.login", next=request.full_path))
        refused = refuse_staff_participation()
        return refused or view(*args, **kwargs)
    return wrapped


def enforce_admin_area() -> None:
    """Defence in depth: every URL under /admin/ is checked here, before the view runs, using
    the same endpoint→permission map as @admin_required. A view that forgets its decorator
    is still protected, and unknown admin endpoints default to super-admin only."""
    if not request.path.startswith("/admin") or request.endpoint is None:
        return None
    if g.user is None:
        return redirect(url_for("auth.login", next=request.full_path))
    if not has_permission(g.user, permission_for(request.endpoint)):
        log.warning("admin access denied: user=%s role=%s endpoint=%s", g.user["id"], g.user["role"], request.endpoint)
        abort(403)
    return None


def staff_courses(user) -> set[int] | None:
    """Course ids a course-scoped role (TA) may work on; None means all courses."""
    if user is None or user["role"] not in COURSE_SCOPED_ROLES:
        return None
    return {r["course_id"] for r in query("SELECT course_id FROM staff_courses WHERE user_id = ?", (user["id"],))}


def require_course_scope(course_id: int) -> None:
    """403 when a course-scoped staff member (TA) isn't assigned to this course."""
    allowed = staff_courses(g.user)
    if allowed is not None and course_id not in allowed:
        abort(403)


def can_teach(user, course_id: int) -> bool:
    """Staff who may see course content & moderate its forum (not finance/support roles)."""
    if not is_staff(user) or user["role"] == "support":
        return False
    allowed = staff_courses(user)
    return allowed is None or course_id in allowed


def safe_next_url(target: str | None) -> str | None:
    """Only allow same-site relative redirects (blocks open-redirect attacks)."""
    if target and target.startswith("/") and not target.startswith("//") and "\\" not in target:
        return target
    return None


# --- Passwords ----------------------------------------------------------------

def password_problems(password: str) -> list[str]:
    problems = []
    if len(password) < 10:
        problems.append("at least 10 characters")
    if not re.search(r"[a-z]", password) or not re.search(r"[A-Z]", password):
        problems.append("upper- and lower-case letters")
    if not re.search(r"\d", password):
        problems.append("a number")
    return problems


# --- Password-reset tokens ------------------------------------------------------

def _serializer() -> URLSafeTimedSerializer:
    return URLSafeTimedSerializer(current_app.config["SECRET_KEY"], salt="password-reset")


def make_reset_token(user) -> str:
    # Binding the token to a keyed digest of the current hash makes it single-use: once the
    # password changes, the fingerprint no longer matches. (The token payload is readable,
    # so it must not carry any part of the hash itself.)
    return _serializer().dumps({"uid": user["id"], "fp": credential_fingerprint(user)})


def verify_reset_token(token: str):
    try:
        data = _serializer().loads(token, max_age=current_app.config["PASSWORD_RESET_MAX_AGE"])
    except (BadSignature, SignatureExpired):
        return None
    if not isinstance(data, dict):
        return None
    user = query("SELECT * FROM users WHERE id = ?", (data.get("uid"),), one=True)
    if user is None or not hmac.compare_digest(credential_fingerprint(user), str(data.get("fp", ""))):
        return None
    return user


# --- Rate limiting ----------------------------------------------------------------

def client_ip() -> str:
    """The client's address (behind a reverse proxy, set TRUST_PROXY_HOPS so this is the real one)."""
    return request.remote_addr or "unknown"


def ip_prefix(ip: str | None = None) -> str:
    """Shorten an IP for privacy: keep the network, drop the host part."""
    ip = ip if ip is not None else client_ip()
    if ":" in ip:
        return ":".join(ip.split(":")[:3]) + "::"
    parts = ip.split(".")
    return ".".join(parts[:3]) + ".0" if len(parts) == 4 else ""


def too_many(bucket: str, limit: int, window: timedelta) -> bool:
    """True when `bucket` already has `limit` events inside the window (doesn't record one)."""
    if not current_app.config.get("RATE_LIMITS_ENABLED", True):
        return False
    since = (utcnow() - window).isoformat(timespec="seconds")
    n = query("SELECT COUNT(*) n FROM rate_events WHERE bucket = ? AND created_at >= ?", (bucket, since), one=True)["n"]
    return n >= limit


def hit(bucket: str) -> None:
    execute("INSERT INTO rate_events (bucket, created_at) VALUES (?, ?)", (bucket, utcnow_iso()))


def rate_limited(bucket: str, limit: int, window: timedelta) -> bool:
    """Record one event for the bucket; True if that goes over the limit."""
    if too_many(bucket, limit, window):
        log.warning("rate limit hit: %s", bucket)
        return True
    hit(bucket)
    return False


def prune_rate_events(days: int = 2) -> int:
    """run-jobs housekeeping: rate windows are at most a day long."""
    cutoff = (utcnow() - timedelta(days=days)).isoformat(timespec="seconds")
    return get_db().execute("DELETE FROM rate_events WHERE created_at < ?", (cutoff,)).rowcount


# --- CSRF ---------------------------------------------------------------------

# The unsubscribe endpoint is authenticated by its signed token and must accept RFC 8058
# one-click POSTs sent by mail providers, which carry no CSRF token.
CSRF_EXEMPT_ENDPOINTS = {"payments.stripe_webhook", "marketing.unsubscribe"}


def csrf_token() -> str:
    if "_csrf" not in session:
        session["_csrf"] = secrets.token_urlsafe(32)
    return session["_csrf"]


def csrf_protect() -> None:
    if request.method in {"GET", "HEAD", "OPTIONS"} or request.endpoint in CSRF_EXEMPT_ENDPOINTS:
        return
    sent = request.form.get("_csrf") or request.headers.get("X-CSRF-Token", "")
    expected = session.get("_csrf", "")
    if not expected or not hmac.compare_digest(sent, expected):
        abort(400, description="Your form session expired. Please go back, refresh and try again.")


def set_security_headers(response):
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("X-Frame-Options", "DENY")
    ga = bool(getattr(g, "ga_enabled", False))
    response.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
    response.headers.setdefault("Permissions-Policy", "camera=(), microphone=(), geolocation=(), payment=(), usb=()")
    response.headers.setdefault("Cross-Origin-Opener-Policy", "same-origin")
    if current_app.config.get("SESSION_COOKIE_SECURE") or request.is_secure:
        # Only over HTTPS deployments; sending HSTS from plain-http dev servers would be ignored anyway.
        response.headers.setdefault("Strict-Transport-Security", "max-age=31536000; includeSubDomains")
    response.headers.setdefault(
        "Content-Security-Policy",
        "default-src 'self'; img-src 'self' data: https:; style-src 'self' 'unsafe-inline'; media-src 'self'; "
        "script-src 'self'" + (" https://www.googletagmanager.com" if ga else "") + "; "
        + ("connect-src 'self' https://*.google-analytics.com https://*.analytics.google.com; " if ga else "")
        + "frame-src https://www.youtube-nocookie.com https://player.vimeo.com https://fast.wistia.net; "
        "object-src 'none'; base-uri 'self'; frame-ancestors 'none'; "
        "form-action 'self' https://checkout.stripe.com https://www.paypal.com https://www.sandbox.paypal.com",
    )
    return response


# --- Audit log --------------------------------------------------------------------

AUDIT_METHODS = {"POST", "PUT", "PATCH", "DELETE"}


# Staff reads of one person's private data, or bulk exports of it: audited like writes, so
# "who looked at this learner's record / downloaded this list" can be answered.
AUDITED_READS = {"students.detail", "admin_lms.submission_download", "grading_tools.feedback_download",
                 "analytics.transactions_csv", "marketing.subscribers_csv"}


def audit_admin_writes(response):
    """Record every successful staff write in the admin area (who, what, which record), plus
    the sensitive reads in AUDITED_READS."""
    audited = request.method in AUDIT_METHODS or request.endpoint in AUDITED_READS
    if (audited and request.path.startswith("/admin") and response.status_code < 400
            and getattr(g, "user", None) is not None and request.endpoint):
        target = ", ".join(f"{k}={v}" for k, v in (request.view_args or {}).items())
        try:
            execute("INSERT INTO audit_log (user_id, role, action, method, path, target, status, ip_prefix, created_at) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (g.user["id"], g.user["role"], request.endpoint, request.method, request.path[:300], target[:300],
                     response.status_code, ip_prefix(), utcnow_iso()))
        except Exception:  # never fail the user's request because the audit insert failed, but make it visible
            log.exception("could not write audit log entry for %s", request.endpoint)
    return response
