"""Thin data-access layer over sqlite3.

Kept deliberately small: one connection per request, rows as dict-like objects,
and helpers for the few queries used everywhere. Swapping to PostgreSQL later
means replacing `get_db` and the placeholder style, not the call sites.
"""
import sqlite3
from contextlib import contextmanager
from pathlib import Path

from flask import current_app, g


def get_db() -> sqlite3.Connection:
    if "db" not in g:
        path = current_app.config["DATABASE"]
        if path != ":memory:":
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(path, detect_types=sqlite3.PARSE_DECLTYPES, isolation_level=None)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        g.db = conn
    return g.db


def close_db(_exc=None) -> None:
    conn = g.pop("db", None)
    if conn is not None:
        conn.close()


def init_db() -> None:
    schema = (Path(__file__).parent / "schema.sql").read_text()
    get_db().executescript(schema)


def query(sql: str, params=(), one: bool = False):
    cur = get_db().execute(sql, params)
    rows = cur.fetchall()
    return (rows[0] if rows else None) if one else rows


def execute(sql: str, params=()) -> int:
    """Run a write statement and return lastrowid."""
    cur = get_db().execute(sql, params)
    return cur.lastrowid


@contextmanager
def transaction(immediate: bool = True):
    """Explicit transaction. IMMEDIATE takes the write lock up front, which is what
    makes the seat-capacity check + insert atomic under concurrent checkouts."""
    conn = get_db()
    conn.execute("BEGIN IMMEDIATE" if immediate else "BEGIN")
    try:
        yield conn
    except Exception:
        conn.execute("ROLLBACK")
        raise
    else:
        conn.execute("COMMIT")


# --- Shared domain queries -------------------------------------------------

def seats_taken(cohort_id: int) -> int:
    row = query(
        "SELECT COUNT(*) AS n FROM enrollments WHERE cohort_id = ? AND status = 'active'",
        (cohort_id,), one=True,
    )
    return row["n"]


def is_enrolled(user_id: int, cohort_id: int) -> bool:
    return query(
        "SELECT 1 FROM enrollments WHERE user_id = ? AND cohort_id = ? AND status = 'active'",
        (user_id, cohort_id), one=True,
    ) is not None
