-- Phase 2: self-paced courses, cohort templates, LMS (lessons, progress, quizzes,
-- assignments), Zoom meeting ids, live-class reminders, email queue, instructor blog.
-- Runs with foreign keys disabled inside one transaction (see migrations.py), following
-- SQLite's documented "create new table, copy, drop, rename" procedure for table rebuilds.

-- Courses: self-paced pricing + the cohort "template" used to auto-generate schedules.
ALTER TABLE courses ADD COLUMN price_pence INTEGER NOT NULL DEFAULT 0;          -- self-paced price
ALTER TABLE courses ADD COLUMN est_hours INTEGER NOT NULL DEFAULT 0;            -- self-paced estimate
ALTER TABLE courses ADD COLUMN preview_video_url TEXT NOT NULL DEFAULT '';
ALTER TABLE courses ADD COLUMN tpl_weekdays TEXT NOT NULL DEFAULT '';           -- e.g. "1,3" (Mon=0 … Sun=6)
ALTER TABLE courses ADD COLUMN tpl_start_time TEXT NOT NULL DEFAULT '19:00';    -- platform time zone
ALTER TABLE courses ADD COLUMN tpl_duration_minutes INTEGER NOT NULL DEFAULT 120;
ALTER TABLE courses ADD COLUMN tpl_weeks INTEGER NOT NULL DEFAULT 6;
ALTER TABLE courses ADD COLUMN default_capacity INTEGER NOT NULL DEFAULT 25;

ALTER TABLE live_sessions ADD COLUMN zoom_meeting_id TEXT NOT NULL DEFAULT '';

-- Outbox becomes a queue: request handlers enqueue, `flask run-jobs` delivers.
ALTER TABLE outbox ADD COLUMN sent_at TEXT;
ALTER TABLE outbox ADD COLUMN attempts INTEGER NOT NULL DEFAULT 0;
ALTER TABLE outbox ADD COLUMN last_error TEXT;
UPDATE outbox SET sent_at = created_at;  -- Phase 1 emails were log-only; never send them retroactively.

-- Orders: now belong to a course, and optionally to a cohort (NULL = self-paced purchase).
CREATE TABLE orders_new (
    id                INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id           INTEGER NOT NULL REFERENCES users(id),
    course_id         INTEGER NOT NULL REFERENCES courses(id),
    cohort_id         INTEGER REFERENCES cohorts(id),
    amount_pence      INTEGER NOT NULL,
    currency          TEXT NOT NULL,
    gateway           TEXT NOT NULL,
    gateway_ref       TEXT,
    status            TEXT NOT NULL DEFAULT 'pending'
                      CHECK (status IN ('pending', 'paid', 'failed', 'refund_required', 'refunded')),
    created_at        TEXT NOT NULL,
    paid_at           TEXT
);
INSERT INTO orders_new (id, user_id, course_id, cohort_id, amount_pence, currency, gateway, gateway_ref, status, created_at, paid_at)
    SELECT o.id, o.user_id, c.course_id, o.cohort_id, o.amount_pence, o.currency, o.gateway, o.gateway_ref, o.status, o.created_at, o.paid_at
    FROM orders o JOIN cohorts c ON c.id = o.cohort_id;
DROP TABLE orders;
ALTER TABLE orders_new RENAME TO orders;
CREATE INDEX idx_orders_gateway_ref ON orders(gateway_ref);

-- Enrollments: same idea. One active seat per cohort, one self-paced enrollment per course.
CREATE TABLE enrollments_new (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id     INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    course_id   INTEGER NOT NULL REFERENCES courses(id) ON DELETE CASCADE,
    cohort_id   INTEGER REFERENCES cohorts(id) ON DELETE CASCADE,
    order_id    INTEGER REFERENCES orders(id),
    source      TEXT NOT NULL DEFAULT 'purchase' CHECK (source IN ('purchase', 'manual')),
    status      TEXT NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'cancelled')),
    created_at  TEXT NOT NULL
);
INSERT INTO enrollments_new (id, user_id, course_id, cohort_id, order_id, source, status, created_at)
    SELECT e.id, e.user_id, c.course_id, e.cohort_id, e.order_id, e.source, e.status, e.created_at
    FROM enrollments e JOIN cohorts c ON c.id = e.cohort_id;
DROP TABLE enrollments;
ALTER TABLE enrollments_new RENAME TO enrollments;
CREATE UNIQUE INDEX uq_enrollment_cohort ON enrollments(user_id, cohort_id) WHERE cohort_id IS NOT NULL;
CREATE UNIQUE INDEX uq_enrollment_selfpaced ON enrollments(user_id, course_id) WHERE cohort_id IS NULL;
CREATE INDEX idx_enrollments_course ON enrollments(course_id, status);

-- Lessons (pre-recorded / text content inside chapters) and per-student progress.
CREATE TABLE lessons (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    chapter_id  INTEGER NOT NULL REFERENCES chapters(id) ON DELETE CASCADE,
    position    INTEGER NOT NULL DEFAULT 0,
    title       TEXT NOT NULL,
    body        TEXT NOT NULL DEFAULT '',     -- Markdown (code blocks supported)
    video_url   TEXT NOT NULL DEFAULT '',     -- YouTube / Vimeo
    duration_minutes INTEGER NOT NULL DEFAULT 0,
    is_preview  INTEGER NOT NULL DEFAULT 0,   -- free sample on the landing page
    created_at  TEXT NOT NULL,
    updated_at  TEXT NOT NULL
);
CREATE TABLE lesson_progress (
    user_id      INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    lesson_id    INTEGER NOT NULL REFERENCES lessons(id) ON DELETE CASCADE,
    completed_at TEXT NOT NULL,
    PRIMARY KEY (user_id, lesson_id)
);

-- Quizzes.
CREATE TABLE quizzes (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    course_id     INTEGER NOT NULL REFERENCES courses(id) ON DELETE CASCADE,
    chapter_id    INTEGER REFERENCES chapters(id) ON DELETE SET NULL,
    title         TEXT NOT NULL,
    description   TEXT NOT NULL DEFAULT '',
    pass_percent  INTEGER NOT NULL DEFAULT 70 CHECK (pass_percent BETWEEN 0 AND 100),
    max_attempts  INTEGER NOT NULL DEFAULT 0,  -- 0 = unlimited
    is_published  INTEGER NOT NULL DEFAULT 0,
    created_at    TEXT NOT NULL
);
CREATE TABLE quiz_questions (
    id        INTEGER PRIMARY KEY AUTOINCREMENT,
    quiz_id   INTEGER NOT NULL REFERENCES quizzes(id) ON DELETE CASCADE,
    position  INTEGER NOT NULL DEFAULT 0,
    kind      TEXT NOT NULL CHECK (kind IN ('mcq', 'true_false', 'short_answer')),
    prompt    TEXT NOT NULL,
    options   TEXT NOT NULL DEFAULT '[]',     -- JSON list (mcq)
    answer    TEXT NOT NULL,                  -- mcq: option index; true_false: true/false; short: accepted answers split by |
    points    INTEGER NOT NULL DEFAULT 1 CHECK (points > 0)
);
CREATE TABLE quiz_attempts (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    quiz_id     INTEGER NOT NULL REFERENCES quizzes(id) ON DELETE CASCADE,
    user_id     INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    answers     TEXT NOT NULL,                -- JSON {question_id: answer}
    score       INTEGER NOT NULL,
    max_score   INTEGER NOT NULL,
    passed      INTEGER NOT NULL,
    created_at  TEXT NOT NULL
);
CREATE INDEX idx_quiz_attempts_user ON quiz_attempts(user_id, quiz_id);

-- Assignments and submissions.
CREATE TABLE assignments (
    id               INTEGER PRIMARY KEY AUTOINCREMENT,
    course_id        INTEGER NOT NULL REFERENCES courses(id) ON DELETE CASCADE,
    chapter_id       INTEGER REFERENCES chapters(id) ON DELETE SET NULL,
    title            TEXT NOT NULL,
    instructions     TEXT NOT NULL DEFAULT '',  -- Markdown
    due_at           TEXT,                      -- fixed UTC deadline (cohorts)
    due_days         INTEGER,                   -- days after enrollment (self-paced)
    max_points       INTEGER NOT NULL DEFAULT 100 CHECK (max_points > 0),
    allowed_types    TEXT NOT NULL DEFAULT 'py,zip,pdf,docx,ipynb',
    is_published     INTEGER NOT NULL DEFAULT 0,
    created_at       TEXT NOT NULL
);
CREATE TABLE submissions (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    assignment_id  INTEGER NOT NULL REFERENCES assignments(id) ON DELETE CASCADE,
    user_id        INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    stored_name    TEXT NOT NULL,
    original_name  TEXT NOT NULL,
    submitted_at   TEXT NOT NULL,
    is_late        INTEGER NOT NULL DEFAULT 0,
    grade          INTEGER,
    feedback       TEXT NOT NULL DEFAULT '',
    graded_at      TEXT,
    UNIQUE (assignment_id, user_id)
);

-- Which live-class reminders have gone out (24h / 1h / 10m), so the job never repeats one.
CREATE TABLE session_reminders (
    session_id  INTEGER NOT NULL REFERENCES live_sessions(id) ON DELETE CASCADE,
    kind        TEXT NOT NULL CHECK (kind IN ('24h', '1h', '10m')),
    sent_at     TEXT NOT NULL,
    PRIMARY KEY (session_id, kind)
);

-- Instructor blog.
CREATE TABLE blog_posts (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    author_id     INTEGER NOT NULL REFERENCES users(id),
    slug          TEXT NOT NULL UNIQUE,
    title         TEXT NOT NULL,
    excerpt       TEXT NOT NULL DEFAULT '',
    body          TEXT NOT NULL DEFAULT '',   -- Markdown
    category      TEXT NOT NULL DEFAULT '',
    tags          TEXT NOT NULL DEFAULT '',   -- comma separated
    status        TEXT NOT NULL DEFAULT 'draft' CHECK (status IN ('draft', 'published')),
    published_at  TEXT,
    created_at    TEXT NOT NULL,
    updated_at    TEXT NOT NULL
);
CREATE INDEX idx_blog_published ON blog_posts(status, published_at);
