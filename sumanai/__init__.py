"""SumanAI Academy — Flask application factory."""
import hashlib
import logging
import uuid
from datetime import date, datetime
from functools import lru_cache
from pathlib import Path

import click
from dotenv import load_dotenv
from flask import Flask, g, jsonify, render_template, request
from markupsafe import Markup, escape
from werkzeug.middleware.proxy_fix import ProxyFix
from werkzeug.routing import IntegerConverter
from werkzeug.security import generate_password_hash

from . import (
    account,
    admin,
    admin_community,
    admin_lms,
    affiliates,
    analytics,
    auth,
    blog,
    certificates,
    coaching,
    community,
    content_tools,
    db,
    events,
    forum,
    gamification,
    grading_tools,
    growth,
    jobs,
    learn,
    live_tools,
    marketing,
    notifications,
    payments,
    public,
    pwa,
    reviews,
    security,
    shop,
    site,
    student,
    students,
    subscriptions,
    tracking,
    waitlist,
)
from .config import Config
from .lms import render_inline_markdown, render_markdown
from .permissions import has_permission, is_learner, is_staff
from .seed import seed_demo_course  # noqa: F401  (re-exported for CLI/tests)
from .timeutil import format_local, utcnow_iso


class SqliteIntConverter(IntegerConverter):
    """The standard int URL converter, capped at SQLite's largest integer."""

    def __init__(self, url_map, *args, **kwargs):
        kwargs.setdefault("max", db.SQLITE_INT_MAX)
        super().__init__(url_map, *args, **kwargs)


def create_app(config_object=None, **overrides) -> Flask:
    load_dotenv()
    app = Flask(__name__, instance_relative_config=True)
    # Before any route is added: <int:…> ids beyond SQLite's range are a 404, not an
    # OverflowError (500) inside the view's query.
    app.url_map.converters["int"] = SqliteIntConverter
    app.config.from_object(config_object or Config)
    app.config.update(overrides)
    logging.basicConfig(level=getattr(logging, app.config["LOG_LEVEL"].upper(), logging.INFO),
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    _check_production_config(app)
    if app.config["TRUST_PROXY_HOPS"]:
        hops = app.config["TRUST_PROXY_HOPS"]
        app.wsgi_app = ProxyFix(app.wsgi_app, x_for=hops, x_proto=hops, x_host=hops)

    app.teardown_appcontext(db.close_db)
    app.before_request(security.load_current_user)
    app.before_request(security.csrf_protect)
    app.before_request(security.enforce_admin_area)
    app.after_request(security.set_security_headers)
    app.after_request(security.audit_admin_writes)

    for bp in (public.bp, auth.bp, student.bp, admin.bp, admin_lms.bp, payments.bp, learn.bp, blog.bp,
               forum.bp, community.bp, notifications.bp, certificates.bp, analytics.bp, admin_community.bp,
               tracking.bp, gamification.bp, affiliates.bp, marketing.bp, pwa.bp, account.bp, students.bp, site.bp,
               subscriptions.bp, reviews.bp, waitlist.bp, events.bp, shop.bp, content_tools.bp, content_tools.student_bp, grading_tools.bp,
               live_tools.bp, growth.bp, coaching.bp):
        app.register_blueprint(bp)
    app.context_processor(notifications.inject_globals)
    _register_caching(app)

    _register_template_helpers(app)
    _register_error_handlers(app)
    _register_cli(app)
    return app


def _check_production_config(app: Flask) -> None:
    """Refuse to start a production deployment with development defaults."""
    cfg = app.config
    if cfg["TESTING"]:
        return
    weak_key = cfg["SECRET_KEY"].startswith("dev-") or len(cfg["SECRET_KEY"]) < 32
    gateways = {n.strip() for n in cfg["PAYMENT_GATEWAY"].split(",") if n.strip()}
    unknown = gateways - set(payments.GATEWAYS)
    if unknown:
        # An unknown name used to fall back silently to the free test sandbox.
        raise RuntimeError(f"PAYMENT_GATEWAY has unknown gateway(s): {', '.join(sorted(unknown))}. "
                           f"Use any of: {', '.join(payments.GATEWAYS)}.")
    live_payments = {"stripe", "paypal"} & gateways
    if weak_key and (live_payments or cfg["APP_ENV"] == "production"):
        raise RuntimeError("Set a strong SECRET_KEY (32+ random characters) before running in production "
                           "or enabling live payments.")
    if cfg["APP_ENV"] == "production":
        if not cfg["SESSION_COOKIE_SECURE"]:
            raise RuntimeError("APP_ENV=production requires SESSION_COOKIE_SECURE=1 (serve the site over HTTPS).")
        # The test sandbox lets any student mark their own order as paid.
        if "test" in gateways or not gateways:
            raise RuntimeError("APP_ENV=production can't use the 'test' payment sandbox: set PAYMENT_GATEWAY to "
                               "stripe and/or paypal.")
        if "stripe" in gateways and not (cfg["STRIPE_SECRET_KEY"] and cfg["STRIPE_WEBHOOK_SECRET"]):
            raise RuntimeError("Stripe needs STRIPE_SECRET_KEY and STRIPE_WEBHOOK_SECRET (renewals arrive by webhook).")
        if "paypal" in gateways and not (cfg["PAYPAL_CLIENT_ID"] and cfg["PAYPAL_CLIENT_SECRET"]):
            raise RuntimeError("PayPal needs PAYPAL_CLIENT_ID and PAYPAL_CLIENT_SECRET.")


def _register_template_helpers(app: Flask) -> None:
    # Globals (not a context processor) so imported macros can use them too.
    app.jinja_env.globals["csrf_token"] = security.csrf_token
    app.jinja_env.globals["is_staff"] = is_staff
    app.jinja_env.globals["is_learner"] = is_learner
    from .lms import video_embed_url
    app.jinja_env.globals["embed_url"] = video_embed_url
    app.jinja_env.globals["can"] = lambda permission: has_permission(g.get("user"), permission)
    app.jinja_env.globals["staff_label"] = lambda role: {"admin": "Instructor", "instructor": "Instructor", "ta": "TA",
                                                         "content_manager": "Staff", "support": "Support"}.get(role, "")
    from .navigation import admin_nav, student_nav
    from .permissions import ROLE_LABELS
    app.jinja_env.globals["admin_nav"] = admin_nav
    app.jinja_env.globals["student_nav"] = student_nav
    app.jinja_env.globals["role_label"] = lambda role: ROLE_LABELS.get(role, role)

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
        return Markup("".join(f"<p>{escape(p)}</p>" for p in parts))  # noqa: S704 (each part escaped)


PRIVATE_FILE_ENDPOINTS = {"student.download_material", "learn.my_submission", "admin_lms.submission_download",
                          "analytics.transactions_csv", "learn.resource_download", "learn.video", "learn.feedback_file",
                          "grading_tools.feedback_download", "grading_tools.submissions_zip", "live_tools.recording",
                          "growth.download", "events.admin_attendees", "students.detail", "coaching.ics"}


def _register_caching(app: Flask) -> None:
    """HTTP caching (Phase 4): fingerprinted static URLs cached for a year; private files
    and signed-in pages never stored by shared caches."""
    static_dir = Path(app.static_folder)

    @lru_cache(maxsize=256)
    def _version(filename: str, mtime_ns: int) -> str:
        return hashlib.sha1((static_dir / filename).read_bytes(), usedforsecurity=False).hexdigest()[:10]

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


def _wants_json() -> bool:
    return request.headers.get("X-Requested-With") == "fetch" or request.accept_mimetypes.best == "application/json"


def _register_error_handlers(app: Flask) -> None:
    for code, title in ((400, "Bad request"), (403, "Access denied"), (404, "Page not found"), (405, "Not allowed"),
                        (413, "File too large"), (429, "Too many requests"), (500, "Something went wrong")):
        def handler(err, code=code, title=title):
            message = getattr(err, "description", None) if code in (400, 429) else None
            if code == 500:
                # Full details go to the server log only; the visitor sees a plain message and a reference.
                ref = uuid.uuid4().hex[:8]
                logging.getLogger("sumanai").error("unhandled error ref=%s %s %s", ref, request.method, request.path,
                                                   exc_info=getattr(err, "original_exception", None) or err)
                message = f"Reference: {ref}"
            if _wants_json():
                return jsonify(ok=False, error=message or title), code
            return render_template("error.html", code=code, title=title, message=message), code
        app.register_error_handler(code, handler)

    @app.get("/healthz")
    def healthz():
        """Load-balancer / uptime check: the app is up and the database answers."""
        try:
            db.query("SELECT 1")
            pending = sorted({p.stem for p in db.MIGRATIONS_DIR.glob("*.sql")}
                             - {r["name"] for r in db.query("SELECT name FROM schema_migrations")})
        except Exception:
            logging.getLogger("sumanai").exception("health check failed")
            return jsonify(status="error", database="unavailable"), 503
        body = {"status": "ok" if not pending else "degraded", "database": "ok", "pending_migrations": pending}
        resp = jsonify(body)
        resp.headers["Cache-Control"] = "no-store"
        return resp, 200 if not pending else 503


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
            site.apply_site_settings()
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

    @app.cli.command("backup-db")
    @click.argument("destination", required=False)
    def backup_db(destination):
        """Copy the database safely while the site is running (SQLite online backup API).
        DESTINATION defaults to instance/backups/sumanai-<UTC timestamp>.sqlite3."""
        import sqlite3
        from datetime import timezone
        src_path = Path(app.config["DATABASE"])
        if destination is None:
            stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
            destination = src_path.parent / "backups" / f"sumanai-{stamp}.sqlite3"
        destination = Path(destination)
        destination.parent.mkdir(parents=True, exist_ok=True)
        with sqlite3.connect(src_path) as src, sqlite3.connect(destination) as dst:
            src.backup(dst)
            ok = dst.execute("PRAGMA integrity_check").fetchone()[0]
        if ok != "ok":
            raise click.ClickException(f"Backup written but failed its integrity check: {ok}")
        click.echo(f"Backup written to {destination} (integrity check passed).")
