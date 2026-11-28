-- SumanAI Academy schema (Phase 1 MVP).
-- Written in portable SQL so it can move to PostgreSQL with minimal change.
-- All timestamps are stored as UTC ISO-8601 strings; money is stored in minor units (pence).

PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS users (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    first_name      TEXT NOT NULL,
    last_name       TEXT NOT NULL,
    email           TEXT NOT NULL UNIQUE COLLATE NOCASE,
    password_hash   TEXT NOT NULL,
    role            TEXT NOT NULL DEFAULT 'student' CHECK (role IN ('student', 'admin')),
    timezone        TEXT NOT NULL DEFAULT 'Europe/London',
    created_at      TEXT NOT NULL,
    last_login_at   TEXT
);

CREATE TABLE IF NOT EXISTS courses (
    id                  INTEGER PRIMARY KEY AUTOINCREMENT,
    slug                TEXT NOT NULL UNIQUE,
    title               TEXT NOT NULL,
    subtitle            TEXT NOT NULL DEFAULT '',
    summary             TEXT NOT NULL DEFAULT '',
    description         TEXT NOT NULL DEFAULT '',
    objectives          TEXT NOT NULL DEFAULT '',   -- one per line
    audience            TEXT NOT NULL DEFAULT '',
    prerequisites       TEXT NOT NULL DEFAULT '',
    topic               TEXT NOT NULL DEFAULT '',
    skill_level         TEXT NOT NULL DEFAULT 'Beginner' CHECK (skill_level IN ('Beginner', 'Intermediate', 'Advanced')),
    course_type         TEXT NOT NULL DEFAULT 'cohort' CHECK (course_type IN ('cohort', 'self_paced')),
    live_platform       TEXT NOT NULL DEFAULT 'Interactive live sessions via Zoom',
    is_published        INTEGER NOT NULL DEFAULT 0,
    created_at          TEXT NOT NULL,
    updated_at          TEXT NOT NULL
);

-- Curriculum outline shown on the landing page; chapters also group materials.
CREATE TABLE IF NOT EXISTS chapters (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    course_id   INTEGER NOT NULL REFERENCES courses(id) ON DELETE CASCADE,
    position    INTEGER NOT NULL DEFAULT 0,
    title       TEXT NOT NULL,
    summary     TEXT NOT NULL DEFAULT '',
    delivery    TEXT NOT NULL DEFAULT 'live' CHECK (delivery IN ('live', 'supplementary'))
);

CREATE TABLE IF NOT EXISTS cohorts (
    id                   INTEGER PRIMARY KEY AUTOINCREMENT,
    course_id            INTEGER NOT NULL REFERENCES courses(id) ON DELETE CASCADE,
    name                 TEXT NOT NULL,
    start_date           TEXT NOT NULL,           -- YYYY-MM-DD (platform timezone)
    end_date             TEXT NOT NULL,
    enrollment_deadline  TEXT,                    -- UTC ISO timestamp, optional
    capacity             INTEGER NOT NULL CHECK (capacity > 0),
    price_pence          INTEGER NOT NULL CHECK (price_pence >= 0),
    schedule_summary     TEXT NOT NULL DEFAULT '',-- e.g. "Tuesdays & Thursdays, 7–9 PM UK time"
    status               TEXT NOT NULL DEFAULT 'open' CHECK (status IN ('draft', 'open', 'closed')),
    created_at           TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS live_sessions (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    cohort_id       INTEGER NOT NULL REFERENCES cohorts(id) ON DELETE CASCADE,
    title           TEXT NOT NULL,
    agenda          TEXT NOT NULL DEFAULT '',
    starts_at       TEXT NOT NULL,                -- UTC ISO timestamp
    ends_at         TEXT NOT NULL,                -- UTC ISO timestamp
    zoom_url        TEXT NOT NULL DEFAULT '',
    recording_url   TEXT NOT NULL DEFAULT '',
    status          TEXT NOT NULL DEFAULT 'scheduled' CHECK (status IN ('scheduled', 'cancelled'))
);

CREATE TABLE IF NOT EXISTS materials (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    chapter_id      INTEGER NOT NULL REFERENCES chapters(id) ON DELETE CASCADE,
    title           TEXT NOT NULL,
    kind            TEXT NOT NULL CHECK (kind IN ('file', 'video')),
    stored_name     TEXT,                         -- file on disk (kind = file)
    original_name   TEXT,
    video_url       TEXT,                         -- embed/link (kind = video)
    created_at      TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS orders (
    id                INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id           INTEGER NOT NULL REFERENCES users(id),
    cohort_id         INTEGER NOT NULL REFERENCES cohorts(id),
    amount_pence      INTEGER NOT NULL,
    currency          TEXT NOT NULL,
    gateway           TEXT NOT NULL,
    gateway_ref       TEXT,                       -- e.g. Stripe Checkout Session id
    status            TEXT NOT NULL DEFAULT 'pending'
                      CHECK (status IN ('pending', 'paid', 'failed', 'refund_required', 'refunded')),
    created_at        TEXT NOT NULL,
    paid_at           TEXT
);
CREATE INDEX IF NOT EXISTS idx_orders_gateway_ref ON orders(gateway_ref);

CREATE TABLE IF NOT EXISTS enrollments (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id     INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    cohort_id   INTEGER NOT NULL REFERENCES cohorts(id) ON DELETE CASCADE,
    order_id    INTEGER REFERENCES orders(id),
    source      TEXT NOT NULL DEFAULT 'purchase' CHECK (source IN ('purchase', 'manual')),
    status      TEXT NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'cancelled')),
    created_at  TEXT NOT NULL,
    UNIQUE (user_id, cohort_id)
);

CREATE TABLE IF NOT EXISTS contact_messages (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    name        TEXT NOT NULL,
    email       TEXT NOT NULL,
    subject     TEXT NOT NULL,
    message     TEXT NOT NULL,
    is_read     INTEGER NOT NULL DEFAULT 0,
    created_at  TEXT NOT NULL
);

-- Outbound email log. In development emails are only recorded here;
-- Phase 2 plugs a real provider (SendGrid / SES) into sumanai/mailer.py.
CREATE TABLE IF NOT EXISTS outbox (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    to_email    TEXT NOT NULL,
    subject     TEXT NOT NULL,
    body        TEXT NOT NULL,
    created_at  TEXT NOT NULL
);
