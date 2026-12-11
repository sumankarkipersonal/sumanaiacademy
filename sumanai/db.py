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
        # Concurrency & speed (Phase 4): WAL lets readers proceed while one request writes;
        # busy_timeout makes concurrent writers (several gunicorn workers, cron) wait
        # instead of failing with "database is locked"; NORMAL sync is safe under WAL.
        conn.execute("PRAGMA busy_timeout = 5000")
        if path != ":memory:":
            conn.execute("PRAGMA journal_mode = WAL")
        conn.execute("PRAGMA synchronous = NORMAL")
        conn.execute("PRAGMA temp_store = MEMORY")
        if current_app.config.get("COUNT_QUERIES"):
            g.query_count = 0

            def _count(_sql):
                g.query_count += 1
            conn.set_trace_callback(_count)
        g.db = conn
    return g.db


def close_db(_exc=None) -> None:
    conn = g.pop("db", None)
    if conn is not None:
        conn.close()


MIGRATIONS_DIR = Path(__file__).parent / "migrations"


def init_db() -> list[str]:
    """Apply any pending migrations in order. Safe to run on every deploy.
    Returns the names of migrations applied."""
    conn = get_db()
    conn.execute("CREATE TABLE IF NOT EXISTS schema_migrations (name TEXT PRIMARY KEY, applied_at TEXT NOT NULL)")
    applied = {r["name"] for r in conn.execute("SELECT name FROM schema_migrations")}
    # A Phase 1 database predates the migrations table: its tables already match 0001.
    legacy = conn.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'users'").fetchone()
    if not applied and legacy:
        conn.execute("INSERT INTO schema_migrations VALUES ('0001_initial', datetime('now'))")
        applied.add("0001_initial")

    done = []
    for path in sorted(MIGRATIONS_DIR.glob("*.sql")):
        name = path.stem
        if name in applied:
            continue
        sql = path.read_text()
        conn.execute("PRAGMA foreign_keys = OFF")  # required for table rebuilds; must be outside a transaction
        try:
            conn.executescript(
                f"BEGIN;\n{sql}\n;INSERT INTO schema_migrations VALUES ('{name}', datetime('now'));\nCOMMIT;"
            )
        except Exception:
            if conn.in_transaction:
                conn.execute("ROLLBACK")
            raise
        finally:
            conn.execute("PRAGMA foreign_keys = ON")
        problems = conn.execute("PRAGMA foreign_key_check").fetchall()
        if problems:
            raise RuntimeError(f"Migration {name} left foreign-key violations: {[tuple(p) for p in problems]}")
        done.append(name)
    return done


def query(sql: str, params=(), one: bool = False):
    cur = get_db().execute(sql, params)
    rows = cur.fetchall()
    return (rows[0] if rows else None) if one else rows


SQLITE_INT_MIN, SQLITE_INT_MAX = -(2 ** 63), 2 ** 63 - 1


def sql_int(value) -> int:
    """int() for request values that reach SQLite: also rejects numbers outside SQLite's
    64-bit range (which would otherwise raise OverflowError deep inside a query).
    Raises ValueError, so `request.args.get(key, type=sql_int)` returns the default."""
    number = int(value)
    if not SQLITE_INT_MIN <= number <= SQLITE_INT_MAX:
        raise ValueError(f"{value!r} is out of range")
    return number


MAX_PAGE = 10_000


def page_arg(name: str = "page") -> int:
    """The ?page= number for paginated lists, clamped to 1..MAX_PAGE (so OFFSET arithmetic
    can't overflow and junk values show the first page)."""
    from flask import request
    return min(max(request.args.get(name, 1, type=sql_int), 1), MAX_PAGE)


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
