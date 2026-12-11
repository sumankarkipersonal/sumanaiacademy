-- Phase 5: everything left from the brief. Staff roles, student directory (notes, login
-- history), CMS/legal pages, testimonials & course reviews, waitlists, events & workshops,
-- bundles, subscriptions, paid certificates, PayPal/refunds, drip content, lesson files &
-- self-hosted video, quiz time limits & fill-in-the-blank, rubrics & feedback files,
-- attendance, recordings, email templates, lead magnets, email sequences, interests.
-- Runs in one transaction with foreign keys off; rebuilt tables follow SQLite's
-- "create new, copy, drop, rename" procedure.

-- Users: more roles + profile fields. ----------------------------------------------------------
CREATE TABLE users_new (
    id                   INTEGER PRIMARY KEY AUTOINCREMENT,
    first_name           TEXT NOT NULL,
    last_name            TEXT NOT NULL,
    email                TEXT NOT NULL UNIQUE COLLATE NOCASE,
    password_hash        TEXT NOT NULL,
    role                 TEXT NOT NULL DEFAULT 'student'
                         CHECK (role IN ('student', 'admin', 'instructor', 'ta', 'content_manager', 'support')),
    timezone             TEXT NOT NULL DEFAULT 'Europe/London',
    created_at           TEXT NOT NULL,
    last_login_at        TEXT,
    show_on_leaderboard  INTEGER NOT NULL DEFAULT 0,
    utm_source           TEXT NOT NULL DEFAULT '',
    utm_medium           TEXT NOT NULL DEFAULT '',
    utm_campaign         TEXT NOT NULL DEFAULT '',
    marketing_opt_in     INTEGER NOT NULL DEFAULT 0,
    avatar               TEXT NOT NULL DEFAULT '',       -- stored file name
    country              TEXT NOT NULL DEFAULT '',       -- ISO 3166 alpha-2, optional
    interests            TEXT NOT NULL DEFAULT '',       -- comma-separated course topics
    bio                  TEXT NOT NULL DEFAULT ''
);
INSERT INTO users_new (id, first_name, last_name, email, password_hash, role, timezone, created_at, last_login_at,
                       show_on_leaderboard, utm_source, utm_medium, utm_campaign, marketing_opt_in)
    SELECT id, first_name, last_name, email, password_hash, role, timezone, created_at, last_login_at,
           show_on_leaderboard, utm_source, utm_medium, utm_campaign, marketing_opt_in FROM users;
DROP TABLE users;
ALTER TABLE users_new RENAME TO users;
CREATE INDEX idx_users_role_created ON users(role, created_at);
CREATE INDEX idx_users_last_login ON users(role, last_login_at);

CREATE TABLE staff_courses (            -- which courses a TA works on
    user_id    INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    course_id  INTEGER NOT NULL REFERENCES courses(id) ON DELETE CASCADE,
    PRIMARY KEY (user_id, course_id)
);
CREATE TABLE admin_notes (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id     INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    author_id   INTEGER REFERENCES users(id) ON DELETE SET NULL,
    body        TEXT NOT NULL,
    created_at  TEXT NOT NULL
);
CREATE INDEX idx_admin_notes_user ON admin_notes(user_id, id);
CREATE TABLE login_events (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id     INTEGER REFERENCES users(id) ON DELETE CASCADE,
    email       TEXT NOT NULL DEFAULT '',
    success     INTEGER NOT NULL,
    ip_prefix   TEXT NOT NULL DEFAULT '',   -- truncated IP (privacy)
    user_agent  TEXT NOT NULL DEFAULT '',
    created_at  TEXT NOT NULL
);
CREATE INDEX idx_login_events_user ON login_events(user_id, id);
CREATE TABLE email_changes (
    user_id     INTEGER PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE,
    new_email   TEXT NOT NULL,
    created_at  TEXT NOT NULL
);

-- Cohorts: "waitlist" status. -------------------------------------------------------------------
CREATE TABLE cohorts_new (
    id                   INTEGER PRIMARY KEY AUTOINCREMENT,
    course_id            INTEGER NOT NULL REFERENCES courses(id) ON DELETE CASCADE,
    name                 TEXT NOT NULL,
    start_date           TEXT NOT NULL,
    end_date             TEXT NOT NULL,
    enrollment_deadline  TEXT,
    capacity             INTEGER NOT NULL CHECK (capacity > 0),
    price_pence          INTEGER NOT NULL CHECK (price_pence >= 0),
    schedule_summary     TEXT NOT NULL DEFAULT '',
    status               TEXT NOT NULL DEFAULT 'open' CHECK (status IN ('draft', 'open', 'waitlist', 'closed')),
    created_at           TEXT NOT NULL
);
INSERT INTO cohorts_new SELECT id, course_id, name, start_date, end_date, enrollment_deadline, capacity, price_pence,
                               schedule_summary, status, created_at FROM cohorts;
DROP TABLE cohorts;
ALTER TABLE cohorts_new RENAME TO cohorts;
CREATE INDEX idx_cohorts_course ON cohorts(course_id, start_date);

-- Orders: any product (course/cohort, bundle, event, certificate, subscription) + refunds. -----
CREATE TABLE orders_new (
    id                INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id           INTEGER NOT NULL REFERENCES users(id),
    kind              TEXT NOT NULL DEFAULT 'course'
                      CHECK (kind IN ('course', 'bundle', 'event', 'certificate', 'subscription')),
    course_id         INTEGER REFERENCES courses(id),
    cohort_id         INTEGER REFERENCES cohorts(id),
    bundle_id         INTEGER REFERENCES bundles(id),
    event_id          INTEGER REFERENCES events(id),
    plan              TEXT NOT NULL DEFAULT '',           -- subscription plan
    amount_pence      INTEGER NOT NULL,
    currency          TEXT NOT NULL,
    gateway           TEXT NOT NULL,
    gateway_ref       TEXT,                               -- checkout session / PayPal order id
    payment_ref       TEXT,                               -- payment intent / capture id (for refunds)
    status            TEXT NOT NULL DEFAULT 'pending'
                      CHECK (status IN ('pending', 'paid', 'failed', 'refund_required', 'refunded')),
    created_at        TEXT NOT NULL,
    paid_at           TEXT,
    coupon_id         INTEGER REFERENCES coupons(id) ON DELETE SET NULL,
    discount_pence    INTEGER NOT NULL DEFAULT 0,
    affiliate_id      INTEGER REFERENCES affiliates(id) ON DELETE SET NULL,
    utm_source        TEXT NOT NULL DEFAULT '',
    reminder_sent_at  TEXT,
    refunded_at       TEXT,
    refund_ref        TEXT
);
INSERT INTO orders_new (id, user_id, kind, course_id, cohort_id, amount_pence, currency, gateway, gateway_ref, status,
                        created_at, paid_at, coupon_id, discount_pence, affiliate_id, utm_source, reminder_sent_at)
    SELECT id, user_id, 'course', course_id, cohort_id, amount_pence, currency, gateway, gateway_ref, status,
           created_at, paid_at, coupon_id, discount_pence, affiliate_id, utm_source, reminder_sent_at FROM orders;
DROP TABLE orders;
ALTER TABLE orders_new RENAME TO orders;
CREATE INDEX idx_orders_gateway_ref ON orders(gateway_ref);
CREATE INDEX idx_orders_coupon ON orders(coupon_id, status);
CREATE INDEX idx_orders_paid ON orders(status, paid_at);
CREATE INDEX idx_orders_user ON orders(user_id, status);
CREATE INDEX idx_orders_created ON orders(created_at);

-- Quiz questions: fill-in-the-blank. --------------------------------------------------------------
CREATE TABLE quiz_questions_new (
    id        INTEGER PRIMARY KEY AUTOINCREMENT,
    quiz_id   INTEGER NOT NULL REFERENCES quizzes(id) ON DELETE CASCADE,
    position  INTEGER NOT NULL DEFAULT 0,
    kind      TEXT NOT NULL CHECK (kind IN ('mcq', 'true_false', 'short_answer', 'fill_blank')),
    prompt    TEXT NOT NULL,                  -- fill_blank: "___" marks each blank
    options   TEXT NOT NULL DEFAULT '[]',
    answer    TEXT NOT NULL,                  -- fill_blank: JSON list of accepted answers per blank ("a|b")
    points    INTEGER NOT NULL DEFAULT 1 CHECK (points > 0)
);
INSERT INTO quiz_questions_new SELECT id, quiz_id, position, kind, prompt, options, answer, points FROM quiz_questions;
DROP TABLE quiz_questions;
ALTER TABLE quiz_questions_new RENAME TO quiz_questions;
CREATE INDEX idx_quiz_questions_quiz ON quiz_questions(quiz_id, position);

-- Course building: thumbnails, SEO, drip release, lesson files, self-hosted video, quiz placement & timing.
ALTER TABLE courses ADD COLUMN thumbnail TEXT NOT NULL DEFAULT '';
ALTER TABLE courses ADD COLUMN meta_title TEXT NOT NULL DEFAULT '';
ALTER TABLE courses ADD COLUMN meta_description TEXT NOT NULL DEFAULT '';
ALTER TABLE courses ADD COLUMN certificate_price_pence INTEGER NOT NULL DEFAULT 0;   -- 0 = certificate included
ALTER TABLE courses ADD COLUMN in_subscription INTEGER NOT NULL DEFAULT 1;         -- self-paced: part of All-Access
ALTER TABLE courses ADD COLUMN announced_at TEXT;                                   -- interest alerts sent
ALTER TABLE chapters ADD COLUMN release_days INTEGER;        -- unlock N days after enrolling
ALTER TABLE chapters ADD COLUMN release_at TEXT;             -- or on a fixed date (UTC)
ALTER TABLE lessons ADD COLUMN release_days INTEGER;
ALTER TABLE lessons ADD COLUMN release_at TEXT;
ALTER TABLE lessons ADD COLUMN video_file TEXT NOT NULL DEFAULT '';   -- self-hosted video (stored name)
CREATE TABLE lesson_resources (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    lesson_id      INTEGER NOT NULL REFERENCES lessons(id) ON DELETE CASCADE,
    title          TEXT NOT NULL,
    stored_name    TEXT NOT NULL,
    original_name  TEXT NOT NULL,
    created_at     TEXT NOT NULL
);
CREATE INDEX idx_lesson_resources ON lesson_resources(lesson_id);
CREATE TABLE drip_notices (              -- "a new lesson unlocked" sent once per student
    user_id    INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    lesson_id  INTEGER NOT NULL REFERENCES lessons(id) ON DELETE CASCADE,
    sent_at    TEXT NOT NULL,
    PRIMARY KEY (user_id, lesson_id)
);
ALTER TABLE quizzes ADD COLUMN lesson_id INTEGER REFERENCES lessons(id) ON DELETE SET NULL;
ALTER TABLE quizzes ADD COLUMN time_limit_minutes INTEGER NOT NULL DEFAULT 0;     -- 0 = untimed
CREATE TABLE quiz_sessions (            -- when a timed attempt started
    quiz_id     INTEGER NOT NULL REFERENCES quizzes(id) ON DELETE CASCADE,
    user_id     INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    started_at  TEXT NOT NULL,
    PRIMARY KEY (quiz_id, user_id)
);
ALTER TABLE quiz_attempts ADD COLUMN auto_score INTEGER;      -- original auto-graded score when overridden
ALTER TABLE quiz_attempts ADD COLUMN override_note TEXT NOT NULL DEFAULT '';
ALTER TABLE quiz_attempts ADD COLUMN timed_out INTEGER NOT NULL DEFAULT 0;
CREATE TABLE lesson_time (              -- time spent learning (heartbeats from the lesson page)
    user_id    INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    lesson_id  INTEGER NOT NULL REFERENCES lessons(id) ON DELETE CASCADE,
    day        TEXT NOT NULL,
    seconds    INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (user_id, lesson_id, day)
);
CREATE INDEX idx_lesson_time_day ON lesson_time(day);

-- Grading: rubrics and feedback files. --------------------------------------------------------
CREATE TABLE rubric_criteria (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    assignment_id  INTEGER NOT NULL REFERENCES assignments(id) ON DELETE CASCADE,
    position       INTEGER NOT NULL DEFAULT 0,
    title          TEXT NOT NULL,
    description    TEXT NOT NULL DEFAULT '',
    max_points     INTEGER NOT NULL CHECK (max_points > 0)
);
CREATE TABLE rubric_scores (
    submission_id  INTEGER NOT NULL REFERENCES submissions(id) ON DELETE CASCADE,
    criterion_id   INTEGER NOT NULL REFERENCES rubric_criteria(id) ON DELETE CASCADE,
    points         INTEGER NOT NULL,
    PRIMARY KEY (submission_id, criterion_id)
);
ALTER TABLE submissions ADD COLUMN feedback_file TEXT NOT NULL DEFAULT '';
ALTER TABLE submissions ADD COLUMN feedback_file_name TEXT NOT NULL DEFAULT '';

-- Live sessions: uploaded recordings, publish switch, attendance. ------------------------------
ALTER TABLE live_sessions ADD COLUMN recording_file TEXT NOT NULL DEFAULT '';
ALTER TABLE live_sessions ADD COLUMN recording_published INTEGER NOT NULL DEFAULT 1;
CREATE TABLE attendance (
    session_id  INTEGER NOT NULL REFERENCES live_sessions(id) ON DELETE CASCADE,
    user_id     INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    status      TEXT NOT NULL CHECK (status IN ('present', 'late', 'absent')),
    minutes     INTEGER NOT NULL DEFAULT 0,
    source      TEXT NOT NULL DEFAULT 'manual' CHECK (source IN ('manual', 'zoom')),
    PRIMARY KEY (session_id, user_id)
);

-- Content: CMS pages (legal etc.), testimonials, course reviews. -------------------------------
CREATE TABLE pages (
    slug        TEXT PRIMARY KEY,
    title       TEXT NOT NULL,
    body        TEXT NOT NULL DEFAULT '',   -- Markdown
    updated_at  TEXT NOT NULL
);
CREATE TABLE testimonials (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    quote       TEXT NOT NULL,
    name        TEXT NOT NULL,
    role        TEXT NOT NULL DEFAULT '',   -- e.g. "AI Foundations, Oct 2026 cohort"
    course_id   INTEGER REFERENCES courses(id) ON DELETE SET NULL,
    mentions_live INTEGER NOT NULL DEFAULT 0,
    is_published INTEGER NOT NULL DEFAULT 1,
    position    INTEGER NOT NULL DEFAULT 0,
    created_at  TEXT NOT NULL
);
CREATE TABLE course_reviews (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    course_id   INTEGER NOT NULL REFERENCES courses(id) ON DELETE CASCADE,
    user_id     INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    rating      INTEGER NOT NULL CHECK (rating BETWEEN 1 AND 5),
    body        TEXT NOT NULL DEFAULT '',
    status      TEXT NOT NULL DEFAULT 'approved' CHECK (status IN ('pending', 'approved', 'hidden')),
    created_at  TEXT NOT NULL,
    updated_at  TEXT NOT NULL,
    UNIQUE (course_id, user_id)
);

-- Waitlists (a cohort) and "notify me" (a course with no cohort scheduled). ---------------------
CREATE TABLE waitlist (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    course_id    INTEGER NOT NULL REFERENCES courses(id) ON DELETE CASCADE,
    cohort_id    INTEGER REFERENCES cohorts(id) ON DELETE CASCADE,
    user_id      INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    created_at   TEXT NOT NULL,
    notified_at  TEXT
);
CREATE UNIQUE INDEX uq_waitlist ON waitlist(user_id, course_id, IFNULL(cohort_id, 0));

-- Events: free webinars / live Q&A and paid workshops & bootcamps. ----------------------------
CREATE TABLE events (
    id               INTEGER PRIMARY KEY AUTOINCREMENT,
    slug             TEXT NOT NULL UNIQUE,
    title            TEXT NOT NULL,
    kind             TEXT NOT NULL DEFAULT 'webinar' CHECK (kind IN ('webinar', 'qa', 'workshop', 'bootcamp')),
    summary          TEXT NOT NULL DEFAULT '',
    description      TEXT NOT NULL DEFAULT '',
    starts_at        TEXT NOT NULL,
    ends_at          TEXT NOT NULL,
    price_pence      INTEGER NOT NULL DEFAULT 0,
    capacity         INTEGER,
    zoom_url         TEXT NOT NULL DEFAULT '',
    zoom_meeting_id  TEXT NOT NULL DEFAULT '',
    recording_url    TEXT NOT NULL DEFAULT '',
    status           TEXT NOT NULL DEFAULT 'draft' CHECK (status IN ('draft', 'published', 'cancelled')),
    created_at       TEXT NOT NULL
);
CREATE TABLE event_registrations (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    event_id    INTEGER NOT NULL REFERENCES events(id) ON DELETE CASCADE,
    user_id     INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    order_id    INTEGER REFERENCES orders(id),
    status      TEXT NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'cancelled')),
    attended    INTEGER NOT NULL DEFAULT 0,
    created_at  TEXT NOT NULL,
    UNIQUE (event_id, user_id)
);
CREATE TABLE event_reminders (
    event_id  INTEGER NOT NULL REFERENCES events(id) ON DELETE CASCADE,
    kind      TEXT NOT NULL,
    sent_at   TEXT NOT NULL,
    PRIMARY KEY (event_id, kind)
);

-- Bundles and the All-Access subscription. ------------------------------------------------------
CREATE TABLE bundles (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    slug         TEXT NOT NULL UNIQUE,
    title        TEXT NOT NULL,
    summary      TEXT NOT NULL DEFAULT '',
    description  TEXT NOT NULL DEFAULT '',
    price_pence  INTEGER NOT NULL CHECK (price_pence >= 0),
    is_published INTEGER NOT NULL DEFAULT 0,
    created_at   TEXT NOT NULL
);
CREATE TABLE bundle_items (
    bundle_id  INTEGER NOT NULL REFERENCES bundles(id) ON DELETE CASCADE,
    course_id  INTEGER NOT NULL REFERENCES courses(id) ON DELETE CASCADE,
    cohort_id  INTEGER REFERENCES cohorts(id) ON DELETE CASCADE,   -- required for cohort courses
    PRIMARY KEY (bundle_id, course_id)
);
CREATE TABLE subscriptions (
    id                  INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id             INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    plan                TEXT NOT NULL CHECK (plan IN ('monthly', 'annual')),
    status              TEXT NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'cancelled', 'expired')),
    gateway             TEXT NOT NULL,
    gateway_ref         TEXT,                 -- Stripe subscription id
    current_period_end  TEXT NOT NULL,
    cancel_at_period_end INTEGER NOT NULL DEFAULT 0,
    created_at          TEXT NOT NULL,
    cancelled_at        TEXT
);
CREATE INDEX idx_subscriptions_user ON subscriptions(user_id, status);
CREATE INDEX idx_subscriptions_ref ON subscriptions(gateway_ref);
ALTER TABLE certificates ADD COLUMN order_id INTEGER REFERENCES orders(id);
ALTER TABLE coupons ADD COLUMN cohort_id INTEGER REFERENCES cohorts(id) ON DELETE CASCADE;

-- Communication: modal notices, editable email templates. -------------------------------------
ALTER TABLE site_notices ADD COLUMN display TEXT NOT NULL DEFAULT 'banner';   -- banner | modal

CREATE TABLE email_templates (
    key         TEXT PRIMARY KEY,
    subject     TEXT NOT NULL,
    body        TEXT NOT NULL,
    updated_at  TEXT NOT NULL
);

-- Marketing: lead magnets and automated email sequences. --------------------------------------
CREATE TABLE lead_magnets (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    slug           TEXT NOT NULL UNIQUE,
    title          TEXT NOT NULL,
    description    TEXT NOT NULL DEFAULT '',
    stored_name    TEXT NOT NULL,
    original_name  TEXT NOT NULL,
    is_published   INTEGER NOT NULL DEFAULT 1,
    downloads      INTEGER NOT NULL DEFAULT 0,
    created_at     TEXT NOT NULL
);
CREATE TABLE sequence_steps (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    audience    TEXT NOT NULL CHECK (audience IN ('subscriber', 'student')),
    day_offset  INTEGER NOT NULL CHECK (day_offset >= 0),
    subject     TEXT NOT NULL,
    body        TEXT NOT NULL,
    is_active   INTEGER NOT NULL DEFAULT 1,
    created_at  TEXT NOT NULL
);
CREATE TABLE sequence_sends (
    step_id  INTEGER NOT NULL REFERENCES sequence_steps(id) ON DELETE CASCADE,
    email    TEXT NOT NULL COLLATE NOCASE,
    sent_at  TEXT NOT NULL,
    PRIMARY KEY (step_id, email)
);

-- Courses already live before Phase 5 don't trigger "new course" alerts.
UPDATE courses SET announced_at = created_at WHERE is_published = 1;
