"""Registration, login, logout and password reset."""
from datetime import timedelta

from flask import Blueprint, current_app, flash, g, redirect, render_template, request, url_for
from werkzeug.security import check_password_hash, generate_password_hash

from .db import execute, query
from .emails import send_template
from .marketing import emit_event, subscribe
from .permissions import is_staff
from .security import (
    EMAIL_RE,
    hit,
    ip_prefix,
    login_user,
    logout_user,
    make_reset_token,
    password_problems,
    rate_limited,
    safe_next_url,
    too_many,
    verify_reset_token,
)
from .timeutil import COMMON_TIMEZONES, is_valid_timezone, utcnow_iso
from .tracking import current_utm

MAX_NAME = 60  # also enforced when the profile is edited
bp = Blueprint("auth", __name__, url_prefix="/account")

# Pre-computed so unknown emails take as long to reject as wrong passwords (no user enumeration by timing).
_DUMMY_HASH = generate_password_hash("not-a-real-password")

# Brute-force protection. Failed logins are counted per account and per network; a locked
# account unlocks by itself when the window passes (no permanent lock-out a stranger could cause).
LOGIN_FAILS_PER_EMAIL = 5
LOGIN_FAILS_PER_IP = 30
LOGIN_WINDOW = timedelta(minutes=15)
LOCKED_MESSAGE = "Too many failed attempts. Please wait 15 minutes, or reset your password."


def record_login(user_id: int | None, email: str, success: bool) -> None:
    execute("INSERT INTO login_events (user_id, email, success, ip_prefix, user_agent, created_at) VALUES (?, ?, ?, ?, ?, ?)",
            (user_id, email[:254], int(success), ip_prefix(),
             (request.user_agent.string or "")[:200], utcnow_iso()))


@bp.route("/register", methods=["GET", "POST"])
def register():
    if g.user:
        return redirect(url_for("student.dashboard"))
    form = request.form
    errors = {}
    if request.method == "POST" and rate_limited(f"register-ip:{ip_prefix()}", 10, timedelta(hours=1)):
        errors["form"] = "Too many sign-ups from your network. Please try again in an hour."
    elif request.method == "POST":
        first, last = form.get("first_name", "").strip(), form.get("last_name", "").strip()
        email = form.get("email", "").strip().lower()
        password, confirm = form.get("password", ""), form.get("password_confirm", "")
        tz = form.get("timezone") or current_app.config["DEFAULT_TIMEZONE"]

        if not first:
            errors["first_name"] = "Please enter your first name."
        elif len(first) > MAX_NAME:
            errors["first_name"] = f"Please use {MAX_NAME} characters or fewer."
        if not last:
            errors["last_name"] = "Please enter your last name."
        elif len(last) > MAX_NAME:
            errors["last_name"] = f"Please use {MAX_NAME} characters or fewer."
        if not EMAIL_RE.match(email) or len(email) > 254:
            errors["email"] = "Please enter a valid email address."
        elif query("SELECT 1 FROM users WHERE email = ?", (email,), one=True):
            errors["email"] = "An account with this email already exists. Try logging in."
        if problems := password_problems(password):
            errors["password"] = "Password needs " + ", ".join(problems) + "."
        elif len(password) > 128:
            errors["password"] = "Please use 128 characters or fewer."  # noqa: S105
        if password != confirm:
            errors["password_confirm"] = "Passwords don't match."  # noqa: S105
        if not is_valid_timezone(tz):
            tz = current_app.config["DEFAULT_TIMEZONE"]

        if not errors:
            source, medium, campaign = current_utm()
            opt_in = 1 if form.get("marketing_opt_in") else 0
            uid = execute(
                "INSERT INTO users (first_name, last_name, email, password_hash, timezone, utm_source, utm_medium, utm_campaign, "
                "marketing_opt_in, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (first, last, email, generate_password_hash(password), tz, source, medium, campaign, opt_in, utcnow_iso()),
            )
            if opt_in:
                subscribe(email, first, uid, "registration")
            emit_event("user.registered", {"email": email, "first_name": first, "last_name": last, "timezone": tz,
                                           "marketing_opt_in": bool(opt_in), "utm_source": source,
                                           "utm_medium": medium, "utm_campaign": campaign})
            user = query("SELECT * FROM users WHERE id = ?", (uid,), one=True)
            login_user(user)
            send_template(email, "welcome", first_name=first, link=url_for("public.courses", _external=True))
            flash(f"Welcome, {first}! Your account is ready.", "success")
            return redirect(safe_next_url(request.args.get("next")) or url_for("student.dashboard"))
    return render_template("auth/register.html", form=form, errors=errors, timezones=COMMON_TIMEZONES)


@bp.route("/login", methods=["GET", "POST"])
def login():
    if g.user:
        return redirect(url_for("student.dashboard"))
    error = None
    if request.method == "POST":
        email = request.form.get("email", "").strip().lower()[:254]
        password = request.form.get("password", "")[:256]
        email_bucket, ip_bucket = f"login-email:{email}", f"login-ip:{ip_prefix()}"
        user = query("SELECT * FROM users WHERE email = ?", (email,), one=True)
        if too_many(email_bucket, LOGIN_FAILS_PER_EMAIL, LOGIN_WINDOW) or too_many(ip_bucket, LOGIN_FAILS_PER_IP, LOGIN_WINDOW):
            # Checked before the password, so a locked account can't be used to test guesses.
            error = LOCKED_MESSAGE
            if user:
                record_login(user["id"], email, False)
        elif user is None or not check_password_hash(user["password_hash"], password):
            if user is None:
                check_password_hash(_DUMMY_HASH, password)
            else:
                record_login(user["id"], email, False)
            hit(email_bucket)
            hit(ip_bucket)
            error = "Incorrect email or password."
        else:
            record_login(user["id"], email, True)
            login_user(user)
            execute("UPDATE users SET last_login_at = ? WHERE id = ?", (utcnow_iso(), user["id"]))
            default = url_for("admin.index") if is_staff(user) else url_for("student.dashboard")
            return redirect(safe_next_url(request.args.get("next")) or default)
    return render_template("auth/login.html", error=error, email=request.form.get("email", ""))


@bp.post("/logout")
def logout():
    logout_user()
    flash("You've been logged out.", "info")
    return redirect(url_for("public.home"))


@bp.route("/forgot-password", methods=["GET", "POST"])
def forgot_password():
    if request.method == "POST":
        email = request.form.get("email", "").strip().lower()[:254]
        user = query("SELECT * FROM users WHERE email = ?", (email,), one=True)
        # Quietly cap reset emails (per network and per address) so the form can't be used to spam someone.
        limited = (rate_limited(f"reset-ip:{ip_prefix()}", 10, timedelta(hours=1))
                   or rate_limited(f"reset-email:{email}", 3, timedelta(hours=1)))
        if user and not limited:
            link = url_for("auth.reset_password", token=make_reset_token(user), _external=True)
            send_template(user["email"], "password_reset", first_name=user["first_name"], link=link)
        # Same response either way so the form can't be used to discover accounts.
        flash("If an account exists for that email, we've sent a reset link.", "info")
        return redirect(url_for("auth.login"))
    return render_template("auth/forgot_password.html")


@bp.route("/reset-password/<token>", methods=["GET", "POST"])
def reset_password(token):
    user = verify_reset_token(token)
    if user is None:
        flash("That reset link is invalid or has expired. Please request a new one.", "error")
        return redirect(url_for("auth.forgot_password"))
    error = None
    if request.method == "POST":
        password, confirm = request.form.get("password", ""), request.form.get("password_confirm", "")
        if problems := password_problems(password):
            error = "Password needs " + ", ".join(problems) + "."
        elif password != confirm:
            error = "Passwords don't match."
        else:
            # A new hash also signs out every existing session (see security.credential_fingerprint).
            execute("UPDATE users SET password_hash = ? WHERE id = ?", (generate_password_hash(password), user["id"]))
            flash("Password updated. Please log in.", "success")
            return redirect(url_for("auth.login"))
    return render_template("auth/reset_password.html", error=error)
