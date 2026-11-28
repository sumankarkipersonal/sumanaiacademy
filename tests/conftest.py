import pytest
from werkzeug.security import generate_password_hash

from sumanai import create_app, db, seed_demo_course
from sumanai.config import TestConfig
from sumanai.timeutil import utcnow_iso

PASSWORD = "Str0ngPassword"


@pytest.fixture
def app(tmp_path):
    app = create_app(TestConfig, DATABASE=str(tmp_path / "test.sqlite3"), UPLOAD_FOLDER=str(tmp_path / "uploads"))
    with app.app_context():
        db.init_db()
        seed_demo_course(app)
    return app


class Client:
    """Test client wrapper that adds the CSRF token to every POST."""

    def __init__(self, app):
        self.app = app
        self.c = app.test_client()

    def token(self):
        self.c.get("/")  # ensure a session exists
        with self.c.session_transaction() as s:
            s.setdefault("_csrf", "test-token")
            return s["_csrf"]

    def get(self, *a, **kw):
        return self.c.get(*a, **kw)

    def post(self, url, data=None, csrf=True, **kw):
        data = dict(data or {})
        if csrf:
            data["_csrf"] = self.token()
        return self.c.post(url, data=data, **kw)

    def login(self, email, password=PASSWORD):
        return self.post("/account/login", {"email": email, "password": password})


@pytest.fixture
def client(app):
    return Client(app)


def make_user(app, email, role="student", tz="Europe/London"):
    with app.app_context():
        return db.execute(
            "INSERT INTO users (first_name, last_name, email, password_hash, role, timezone, created_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
            ("Test", "User", email, generate_password_hash(PASSWORD), role, tz, utcnow_iso()),
        )


@pytest.fixture
def cohort_id(app):
    with app.app_context():
        return db.query("SELECT id FROM cohorts LIMIT 1", one=True)["id"]
