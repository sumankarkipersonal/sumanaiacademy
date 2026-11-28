"""Registration, login, logout and password reset."""
from flask import Blueprint, current_app, flash, g, redirect, render_template, request, url_for
from werkzeug.security import check_password_hash, generate_password_hash

from .db import execute, query
from .mailer import send_email
from .marketing import emit_event, subscribe
from .tracking import current_utm
from .security import (EMAIL_RE, login_user, logout_user, make_reset_token, password_problems,
                       safe_next_url, verify_reset_token)
from .timeutil import COMMON_TIMEZONES, is_valid_timezone, utcnow_iso

bp = Blueprint("auth", __name__, url_prefix="/account")

# Pre-computed so unknown emails take as long to reject as wrong passwords (no user enumeration by timing).
_DUMMY_HASH = generate_password_hash("not-a-real-password")


@bp.route("/register", methods=["GET", "POST"])
def register():
    if g.user:
        return redirect(url_for("student.dashboard"))
    form = request.form
    errors = {}
    if request.method == "POST":
        first, last = form.get("first_name", "").strip(), form.get("last_name", "").strip()
        email = form.get("email", "").strip().lower()
        password, confirm = form.get("password", ""), form.get("password_confirm", "")
        tz = form.get("timezone") or current_app.config["DEFAULT_TIMEZONE"]

        if not first:
            errors["first_name"] = "Please enter your first name."
        if not last:
            errors["last_name"] = "Please enter your last name."
        if not EMAIL_RE.match(email):
            errors["email"] = "Please enter a valid email address."
        elif query("SELECT 1 FROM users WHERE email = ?", (email,), one=True):
            errors["email"] = "An account with this email already exists. Try logging in."
        if problems := password_problems(password):
            errors["password"] = "Password needs " + ", ".join(problems) + "."
        if password != confirm:
            errors["password_confirm"] = "Passwords don't match."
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
            send_email(email, f"Welcome to {current_app.config['SITE_NAME']}",
                       f"Hi {first},\n\nYour account is ready. Browse courses at {url_for('public.courses', _external=True)}.")
            flash(f"Welcome, {first}! Your account is ready.", "success")
            return redirect(safe_next_url(request.args.get("next")) or url_for("student.dashboard"))
    return render_template("auth/register.html", form=form, errors=errors, timezones=COMMON_TIMEZONES)


@bp.route("/login", methods=["GET", "POST"])
def login():
    if g.user:
        return redirect(url_for("student.dashboard"))
    error = None
    if request.method == "POST":
        email = request.form.get("email", "").strip().lower()
        password = request.form.get("password", "")
        user = query("SELECT * FROM users WHERE email = ?", (email,), one=True)
        if user is None:
            check_password_hash(_DUMMY_HASH, password)
            error = "Incorrect email or password."
        elif not check_password_hash(user["password_hash"], password):
            error = "Incorrect email or password."
        else:
            login_user(user)
            execute("UPDATE users SET last_login_at = ? WHERE id = ?", (utcnow_iso(), user["id"]))
            default = url_for("admin.index") if user["role"] == "admin" else url_for("student.dashboard")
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
        email = request.form.get("email", "").strip().lower()
        user = query("SELECT * FROM users WHERE email = ?", (email,), one=True)
        if user:
            link = url_for("auth.reset_password", token=make_reset_token(user), _external=True)
            send_email(user["email"], "Reset your password",
                       f"Hi {user['first_name']},\n\nUse this link within 1 hour to choose a new password:\n{link}\n\n"
                       "If you didn't ask for this, you can ignore this email.")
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
            execute("UPDATE users SET password_hash = ? WHERE id = ?", (generate_password_hash(password), user["id"]))
            flash("Password updated. Please log in.", "success")
            return redirect(url_for("auth.login"))
    return render_template("auth/reset_password.html", error=error)
