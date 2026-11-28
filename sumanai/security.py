"""Authentication helpers, role guards, CSRF protection and security headers."""
import hmac
import re
import secrets
from functools import wraps

from flask import abort, current_app, flash, g, redirect, request, session, url_for
from itsdangerous import BadSignature, SignatureExpired, URLSafeTimedSerializer

from .db import query

EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


# --- Current user ------------------------------------------------------------

def load_current_user() -> None:
    uid = session.get("user_id")
    g.user = query("SELECT * FROM users WHERE id = ?", (uid,), one=True) if uid else None


def login_user(user) -> None:
    # Clearing prevents session fixation; referral/campaign attribution for this visit is kept.
    keep = {k: session[k] for k in ("ref", "utm", "ref_counted") if k in session}
    session.clear()
    session.update(keep)
    session["user_id"] = user["id"]
    session.permanent = True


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
    @wraps(view)
    def wrapped(*args, **kwargs):
        if g.user is None:
            return redirect(url_for("auth.login", next=request.full_path))
        if g.user["role"] != "admin":
            abort(403)
        return view(*args, **kwargs)
    return wrapped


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
    # Binding the token to the current hash makes it single-use: once the
    # password changes, the fingerprint no longer matches.
    return _serializer().dumps({"uid": user["id"], "fp": user["password_hash"][-12:]})


def verify_reset_token(token: str):
    try:
        data = _serializer().loads(token, max_age=current_app.config["PASSWORD_RESET_MAX_AGE"])
    except (BadSignature, SignatureExpired):
        return None
    user = query("SELECT * FROM users WHERE id = ?", (data.get("uid"),), one=True)
    if user is None or not hmac.compare_digest(user["password_hash"][-12:], data.get("fp", "")):
        return None
    return user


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
    response.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
    response.headers.setdefault(
        "Content-Security-Policy",
        "default-src 'self'; img-src 'self' data: https:; style-src 'self' 'unsafe-inline'; "
        "script-src 'self'; frame-src https://www.youtube-nocookie.com https://player.vimeo.com; "
        "form-action 'self' https://checkout.stripe.com",
    )
    return response
