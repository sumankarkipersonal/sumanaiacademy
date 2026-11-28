"""Application configuration.

Values are read from environment variables (optionally via a .env file) so that
secrets never live in source control. See .env.example for the full list.
"""
import os
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent


def _bool(name: str, default: bool = False) -> bool:
    return os.environ.get(name, str(default)).lower() in {"1", "true", "yes", "on"}


class Config:
    SECRET_KEY = os.environ.get("SECRET_KEY", "dev-insecure-change-me")
    DATABASE = os.environ.get("DATABASE_PATH", str(BASE_DIR / "instance" / "sumanai.sqlite3"))
    UPLOAD_FOLDER = os.environ.get("UPLOAD_FOLDER", str(BASE_DIR / "instance" / "uploads"))
    MAX_CONTENT_LENGTH = int(os.environ.get("MAX_UPLOAD_MB", "50")) * 1024 * 1024
    ALLOWED_UPLOAD_EXTENSIONS = {"pdf", "zip", "py", "ipynb", "pptx", "docx", "csv", "txt", "md", "mp4"}

    SITE_NAME = "SumanAI Academy"
    # Public base URL, used to build links in emails sent from background jobs.
    SITE_URL = os.environ.get("SITE_URL", "http://127.0.0.1:5000")
    INSTRUCTOR_NAME = "Suman Karki"
    SUPPORT_EMAIL = os.environ.get("SUPPORT_EMAIL", "hello@sumanai.academy")
    DEFAULT_TIMEZONE = os.environ.get("DEFAULT_TIMEZONE", "Europe/London")
    CURRENCY = os.environ.get("CURRENCY", "GBP")

    # Payments: "test" (built-in sandbox, no real money) or "stripe".
    PAYMENT_GATEWAY = os.environ.get("PAYMENT_GATEWAY", "test")
    STRIPE_SECRET_KEY = os.environ.get("STRIPE_SECRET_KEY", "")
    STRIPE_WEBHOOK_SECRET = os.environ.get("STRIPE_WEBHOOK_SECRET", "")

    # Zoom Server-to-Server OAuth (optional; without it, paste links by hand).
    ZOOM_ACCOUNT_ID = os.environ.get("ZOOM_ACCOUNT_ID", "")
    ZOOM_CLIENT_ID = os.environ.get("ZOOM_CLIENT_ID", "")
    ZOOM_CLIENT_SECRET = os.environ.get("ZOOM_CLIENT_SECRET", "")
    ZOOM_HOST_USER = os.environ.get("ZOOM_HOST_USER", "me")
    ZOOM_CLIENT = None  # tests inject a fake client here

    # Outgoing email via SMTP (e.g. SendGrid, Amazon SES, Mailgun SMTP relays).
    # Without MAIL_SERVER, emails stay in the admin Email log and are not delivered.
    MAIL_SERVER = os.environ.get("MAIL_SERVER", "")
    MAIL_PORT = int(os.environ.get("MAIL_PORT", "587"))
    MAIL_USERNAME = os.environ.get("MAIL_USERNAME", "")
    MAIL_PASSWORD = os.environ.get("MAIL_PASSWORD", "")
    MAIL_USE_TLS = _bool("MAIL_USE_TLS", True)
    MAIL_FROM = os.environ.get("MAIL_FROM", "SumanAI Academy <hello@sumanai.academy>")

    # How many minutes before a live class the "Join Live Class" button unlocks.
    JOIN_WINDOW_MINUTES = int(os.environ.get("JOIN_WINDOW_MINUTES", "15"))
    PASSWORD_RESET_MAX_AGE = 60 * 60  # seconds

    SESSION_COOKIE_HTTPONLY = True
    SESSION_COOKIE_SAMESITE = "Lax"
    SESSION_COOKIE_SECURE = _bool("SESSION_COOKIE_SECURE", False)
    TESTING = False


class TestConfig(Config):
    TESTING = True
    SECRET_KEY = "test-secret"
    PAYMENT_GATEWAY = "test"
