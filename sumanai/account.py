"""Student account management: change password, change email (verified by a link sent
to the new address), profile photo, and serving profile photos."""
from flask import Blueprint, abort, current_app, flash, g, redirect, request, url_for
from itsdangerous import BadSignature, SignatureExpired, URLSafeTimedSerializer
from werkzeug.security import check_password_hash, generate_password_hash

from .db import execute, query
from .emails import send_template
from .security import EMAIL_RE, login_required, password_problems, refresh_login
from .timeutil import utcnow_iso
from .uploads import IMAGE_EXTS, remove, save

bp = Blueprint("account", __name__, url_prefix="/dashboard/account")
EMAIL_CHANGE_MAX_AGE = 24 * 3600


def _serializer():
    return URLSafeTimedSerializer(current_app.config["SECRET_KEY"], salt="email-change")


@bp.post("/password")
@login_required
def change_password():
    current, new, confirm = (request.form.get(k, "") for k in ("current_password", "new_password", "confirm_password"))
    if not check_password_hash(g.user["password_hash"], current):
        flash("Your current password isn't right.", "error")
    elif problems := password_problems(new):
        flash("New password needs " + ", ".join(problems) + ".", "error")
    elif new != confirm:
        flash("The new passwords don't match.", "error")
    else:
        execute("UPDATE users SET password_hash = ? WHERE id = ?", (generate_password_hash(new), g.user["id"]))
        refresh_login(g.user["id"])  # stay signed in here; every other session is signed out
        flash("Password changed. You've been signed out on your other devices.", "success")
    return redirect(url_for("student.profile") + "#security")


@bp.post("/email")
@login_required
def change_email():
    new = request.form.get("new_email", "").strip().lower()
    if not check_password_hash(g.user["password_hash"], request.form.get("password", "")):
        flash("Enter your current password to change your email.", "error")
    elif not EMAIL_RE.match(new):
        flash("Please enter a valid email address.", "error")
    elif new == g.user["email"].lower():
        flash("That's already your email address.", "info")
    else:
        # Don't reveal whether another account uses the address: check it on confirmation.
        execute("INSERT INTO email_changes (user_id, new_email, created_at) VALUES (?, ?, ?) ON CONFLICT(user_id) "
                "DO UPDATE SET new_email = excluded.new_email, created_at = excluded.created_at",
                (g.user["id"], new, utcnow_iso()))
        token = _serializer().dumps({"uid": g.user["id"], "email": new})
        send_template(new, "email_change", first_name=g.user["first_name"],
                      link=url_for("account.confirm_email", token=token, _external=True))
        flash(f"We've sent a confirmation link to {new}. Your email changes once you click it.", "info")
    return redirect(url_for("student.profile") + "#security")


@bp.get("/email/confirm/<token>")
def confirm_email(token):
    try:
        data = _serializer().loads(token, max_age=EMAIL_CHANGE_MAX_AGE)
    except (BadSignature, SignatureExpired):
        flash("That confirmation link is invalid or has expired.", "error")
        return redirect(url_for("student.profile") if g.user else url_for("auth.login"))
    pending = query("SELECT * FROM email_changes WHERE user_id = ?", (data["uid"],), one=True)
    if pending is None or pending["new_email"] != data["email"]:
        flash("That confirmation link has already been used or replaced.", "error")
    elif query("SELECT 1 FROM users WHERE email = ? AND id != ?", (data["email"], data["uid"]), one=True):
        flash("Another account already uses that email address.", "error")
    else:
        old = query("SELECT email FROM users WHERE id = ?", (data["uid"],), one=True)
        execute("UPDATE users SET email = ? WHERE id = ?", (data["email"], data["uid"]))
        execute("UPDATE subscribers SET email = ?, needs_sync = 1 WHERE email = ?", (data["email"], old["email"]))
        execute("DELETE FROM email_changes WHERE user_id = ?", (data["uid"],))
        flash("Email address updated.", "success")
    return redirect(url_for("student.profile") if g.user else url_for("auth.login"))


@bp.post("/photo")
@login_required
def photo():
    if request.form.get("remove"):
        remove("public", g.user["avatar"])
        execute("UPDATE users SET avatar = '' WHERE id = ?", (g.user["id"],))
        flash("Photo removed.", "info")
    else:
        stored, _, error = save(request.files.get("photo"), "public", IMAGE_EXTS - {"gif"}, max_mb=2)
        if error:
            flash(error, "error")
        else:
            remove("public", g.user["avatar"])
            execute("UPDATE users SET avatar = ? WHERE id = ?", (stored, g.user["id"]))
            flash("Photo updated.", "success")
    return redirect(url_for("student.profile") + "#photo")


def avatar_url(user) -> str:
    return url_for("site.media", name=user["avatar"]) if user and user["avatar"] else ""


def abort_if_not_owner(user_id):
    if g.user is None or g.user["id"] != user_id:
        abort(403)
