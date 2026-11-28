"""SumanAI Academy — Flask application factory."""
import logging
from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

import click
from dotenv import load_dotenv
from flask import Flask, g, render_template
from markupsafe import Markup, escape
from werkzeug.security import generate_password_hash

from . import admin, auth, db, payments, public, security, student
from .config import Config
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

    for bp in (public.bp, auth.bp, student.bp, admin.bp, payments.bp):
        app.register_blueprint(bp)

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

    @app.template_filter("localtime")
    def localtime(value: str, fmt: str = "%a %d %b %Y, %H:%M") -> str:
        tz = g.user["timezone"] if getattr(g, "user", None) else None
        return format_local(value, tz, fmt) if value else ""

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
        """Create database tables (safe to re-run)."""
        db.init_db()
        click.echo("Database initialised.")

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
        seed_demo_course(app)
        click.echo("Demo course created.")


def seed_demo_course(app: Flask, start: date | None = None) -> int:
    """Create the flagship cohort course with a Tue/Thu 7–9pm (platform time) schedule for 6 weeks."""
    if existing := db.query("SELECT id FROM courses WHERE slug = 'ai-foundations-live'", one=True):
        return existing["id"]
    now = utcnow_iso()
    course_id = db.execute(
        "INSERT INTO courses (slug, title, subtitle, summary, description, objectives, audience, prerequisites, topic, "
        "skill_level, course_type, live_platform, is_published, created_at, updated_at) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'cohort', ?, 1, ?, ?)",
        (
            "ai-foundations-live",
            "AI Foundations with Python — Live Cohort",
            "Go from Python basics to your first working machine-learning models in 6 weeks",
            "A small-group, live online course covering Python for data, core machine-learning ideas and a portfolio project.",
            "This course is for people who want to understand how modern AI works and build with it, not just read about it.\n\n"
            "Over six weeks of live classes we go from Python and data handling to training, evaluating and explaining "
            "machine-learning models. Every week ends with a hands-on exercise, and you finish with a portfolio project "
            "you can show employers.",
            "Write clean Python for data analysis with NumPy and pandas\nExplain supervised vs unsupervised learning and when to use each\n"
            "Train and evaluate models with scikit-learn\nAvoid common pitfalls like data leakage and overfitting\n"
            "Present a complete end-to-end ML project",
            "Beginners and career-changers who want a guided, practical start in AI; students who want projects for their CV.",
            "Basic computer skills. Some exposure to any programming language helps but isn't required.",
            "Foundations of AI", "Beginner", "Interactive live sessions via Zoom", now, now,
        ),
    )
    chapters = [
        ("Python for data: the essentials", "live"), ("Working with data: NumPy & pandas", "live"),
        ("How machine learning works", "live"), ("Supervised learning in practice", "live"),
        ("Evaluating and improving models", "live"), ("Portfolio project & demo day", "live"),
        ("Reading list and practice notebooks", "supplementary"),
    ]
    for pos, (title, delivery) in enumerate(chapters, start=1):
        db.execute("INSERT INTO chapters (course_id, position, title, delivery) VALUES (?, ?, ?, ?)",
                   (course_id, pos, title, delivery))

    tz = ZoneInfo(app.config["DEFAULT_TIMEZONE"])
    start = start or (date.today() + timedelta(days=21))
    while start.weekday() != 1:  # align to a Tuesday
        start += timedelta(days=1)
    class_days = [start + timedelta(weeks=w, days=d) for w in range(6) for d in (0, 2)]
    cohort_id = db.execute(
        "INSERT INTO cohorts (course_id, name, start_date, end_date, capacity, price_pence, schedule_summary, status, created_at) "
        "VALUES (?, ?, ?, ?, 25, 24900, ?, 'open', ?)",
        (course_id, f"AI Foundations — {start.strftime('%b %Y')} Cohort", start.isoformat(), class_days[-1].isoformat(),
         "Live online classes: Tuesdays & Thursdays, 7:00–9:00 PM UK time, for 6 weeks", now),
    )
    for i, day in enumerate(class_days, start=1):
        s = datetime.combine(day, time(19, 0), tz)
        db.execute("INSERT INTO live_sessions (cohort_id, title, starts_at, ends_at) VALUES (?, ?, ?, ?)",
                   (cohort_id, f"Week {(i + 1) // 2} · Class {i}",
                    s.astimezone(ZoneInfo("UTC")).isoformat(timespec="seconds"),
                    (s + timedelta(hours=2)).astimezone(ZoneInfo("UTC")).isoformat(timespec="seconds")))
    return course_id
