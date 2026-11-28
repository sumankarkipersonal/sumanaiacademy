"""SumanAI Academy — Flask application factory."""
import hashlib
import logging
from datetime import date, datetime
from functools import lru_cache
from pathlib import Path

import click
from dotenv import load_dotenv
from flask import Flask, g, render_template, request
from markupsafe import Markup, escape
from werkzeug.security import generate_password_hash

from . import (admin, admin_community, admin_lms, affiliates, analytics, auth, blog, certificates, community, db, forum,
               gamification, jobs, learn, marketing, notifications, payments, public, pwa, security, student, tracking)
from .config import Config
from .lms import render_inline_markdown, render_markdown
from .seed import seed_demo_course  # noqa: F401  (re-exported for CLI/tests)
from .timeutil import format_local, utcnow_iso


def create_app(config_object=None, **overrides) -> Flask:
    load_dotenv()
    app = Flask(__name__, instance_relative_config=True)
    app.config.from_object(config_object or Config)
    app.config.update(overrides)
    logging.basicConfig(level=logging.INFO)

    if not app.config["TESTING"] and app.config["SECRET_KEY"].startswith("dev-") and app.config["PAYMENT_GATEWAY"] == "stripe":
        raise RuntimeError("Set a strong SECRET_KEY before enabling live payments.")

    app.teardown_appcontext(db.close_db)
    app.before_request(security.load_current_user)
    app.before_request(security.csrf_protect)
    app.after_request(security.set_security_headers)

    for bp in (public.bp, auth.bp, student.bp, admin.bp, admin_lms.bp, payments.bp, learn.bp, blog.bp,
               forum.bp, community.bp, notifications.bp, certificates.bp, analytics.bp, admin_community.bp,
               tracking.bp, gamification.bp, affiliates.bp, marketing.bp, pwa.bp):
        app.register_blueprint(bp)
    app.context_processor(notifications.inject_globals)
    _register_caching(app)

    _register_template_helpers(app)
    _register_error_handlers(app)
    _register_cli(app)
    return app


def _register_template_helpers(app: Flask) -> None:
    # Globals (not a context processor) so imported macros can use them too.
    app.jinja_env.globals["csrf_token"] = security.csrf_token

    @app.template_filter("money")
    def money(pence: int) -> str:
        symbol = {"GBP": "£", "USD": "$", "EUR": "€"}.get(app.config["CURRENCY"], "")
        return "Free" if pence == 0 else f"{symbol}{pence / 100:,.2f}".replace(".00", "")

    @app.template_filter("cash")
    def cash(pence) -> str:
        """Like money, but 0 shows as an amount (reports) rather than 'Free' (prices)."""
        symbol = {"GBP": "£", "USD": "$", "EUR": "€"}.get(app.config["CURRENCY"], "")
        return f"{symbol}{(pence or 0) / 100:,.2f}".replace(".00", "")

    @app.template_filter("localtime")
    def localtime(value, fmt: str = "%a %d %b %Y, %H:%M") -> str:
        if not value:
            return ""
        if isinstance(value, datetime):
            value = value.isoformat()
        tz = g.user["timezone"] if getattr(g, "user", None) else None
        return format_local(value, tz, fmt)

    @app.template_filter("markdown")
    def markdown_filter(value: str) -> Markup:
        return render_markdown(value)

    app.add_template_filter(render_inline_markdown, "md_inline")

    @app.template_filter("nicedate")
    def nicedate(value: str) -> str:
        return date.fromisoformat(value).strftime("%d %b %Y") if value else ""

    @app.template_filter("lines")
    def lines(value: str) -> list[str]:
        return [line.strip() for line in (value or "").splitlines() if line.strip()]

    @app.template_filter("paragraphs")
    def paragraphs(value: str) -> Markup:
        parts = [p.strip() for p in (value or "").split("\n\n") if p.strip()]
        return Markup("".join(f"<p>{escape(p)}</p>" for p in parts))


PRIVATE_FILE_ENDPOINTS = {"student.download_material", "learn.my_submission", "admin_lms.submission_download",
                          "analytics.transactions_csv"}


def _register_caching(app: Flask) -> None:
    """HTTP caching (Phase 4): fingerprinted static URLs cached for a year; private files
    and signed-in pages never stored by shared caches."""
    static_dir = Path(app.static_folder)

    @lru_cache(maxsize=256)
    def _version(filename: str, mtime_ns: int) -> str:
        return hashlib.sha1((static_dir / filename).read_bytes()).hexdigest()[:10]

    @app.url_defaults
    def static_fingerprint(endpoint, values):
        if endpoint == "static" and "filename" in values and "v" not in values:
            path = static_dir / values["filename"]
            if path.is_file():
                values["v"] = _version(values["filename"], path.stat().st_mtime_ns)

    @app.after_request
    def cache_headers(response):
        if request.endpoint == "static":
            if request.args.get("v"):
                response.headers["Cache-Control"] = "public, max-age=31536000, immutable"
        elif request.endpoint in PRIVATE_FILE_ENDPOINTS:
            response.headers["Cache-Control"] = "private, no-store"
        elif getattr(g, "user", None) and "Cache-Control" not in response.headers:
            response.headers["Cache-Control"] = "private, no-cache"
            response.vary.add("Cookie")
        return response


def _register_error_handlers(app: Flask) -> None:
    for code, title in ((400, "Bad request"), (403, "Access denied"), (404, "Page not found"),
                        (413, "File too large"), (500, "Something went wrong")):
        def handler(err, code=code, title=title):
            message = getattr(err, "description", None) if code == 400 else None
            return render_template("error.html", code=code, title=title, message=message), code
        app.register_error_handler(code, handler)


def _register_cli(app: Flask) -> None:
    @app.cli.command("init-db")
    def init_db_command():
        """Apply pending database migrations (safe to re-run on every deploy)."""
        applied = db.init_db()
        click.echo(f"Applied: {', '.join(applied)}" if applied else "Database is up to date.")

    @app.cli.command("run-jobs")
    def run_jobs_command():
        """Send live-class reminders and deliver queued email. Run from cron every ~5 minutes."""
        with app.test_request_context(base_url=app.config["SITE_URL"]):
            click.echo(jobs.run_all())

    @app.cli.command("create-admin")
    @click.option("--email", prompt=True)
    @click.option("--first-name", prompt=True, default="Suman")
    @click.option("--last-name", prompt=True, default="Karki")
    @click.password_option()
    def create_admin(email, first_name, last_name, password):
        """Create the instructor/admin account (or promote an existing user)."""
        if problems := security.password_problems(password):
            raise click.ClickException("Password needs " + ", ".join(problems))
        db.init_db()
        email = email.strip().lower()
        if db.query("SELECT id FROM users WHERE email = ?", (email,), one=True):
            db.execute("UPDATE users SET role = 'admin', password_hash = ? WHERE email = ?",
                       (generate_password_hash(password), email))
            click.echo(f"Promoted {email} to admin.")
        else:
            db.execute("INSERT INTO users (first_name, last_name, email, password_hash, role, timezone, created_at) "
                       "VALUES (?, ?, ?, ?, 'admin', ?, ?)",
                       (first_name, last_name, email, generate_password_hash(password),
                        app.config["DEFAULT_TIMEZONE"], utcnow_iso()))
            click.echo(f"Admin {email} created.")

    @app.cli.command("seed-demo")
    def seed_demo():
        """Load one example live cohort course so the site has something to show."""
        db.init_db()
        with app.test_request_context(base_url=app.config["SITE_URL"]):
            seed_demo_course(app)
        click.echo("Demo content created.")
