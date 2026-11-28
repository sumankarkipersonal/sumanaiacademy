-- Phase 4: performance indexes, gamification, affiliate programme, marketing
-- (newsletter subscribers, CRM event outbox, attribution, cart-abandonment reminders).

-- Performance: indexes for the hot paths found by profiling a 3,000-student dataset.
CREATE INDEX IF NOT EXISTS idx_chapters_course ON chapters(course_id, position);
CREATE INDEX IF NOT EXISTS idx_lessons_chapter ON lessons(chapter_id, position);
CREATE INDEX IF NOT EXISTS idx_lesson_progress_lesson ON lesson_progress(lesson_id, user_id);
CREATE INDEX IF NOT EXISTS idx_quizzes_course ON quizzes(course_id, is_published);
CREATE INDEX IF NOT EXISTS idx_quiz_attempts_quiz ON quiz_attempts(quiz_id, user_id);
CREATE INDEX IF NOT EXISTS idx_assignments_course ON assignments(course_id, is_published);
CREATE INDEX IF NOT EXISTS idx_submissions_user ON submissions(user_id);
CREATE INDEX IF NOT EXISTS idx_enrollments_user ON enrollments(user_id, status);
CREATE INDEX IF NOT EXISTS idx_enrollments_cohort ON enrollments(cohort_id, status);
CREATE INDEX IF NOT EXISTS idx_cohorts_course ON cohorts(course_id, start_date);
CREATE INDEX IF NOT EXISTS idx_sessions_cohort ON live_sessions(cohort_id, starts_at);
CREATE INDEX IF NOT EXISTS idx_sessions_status ON live_sessions(status, starts_at);
CREATE INDEX IF NOT EXISTS idx_materials_chapter ON materials(chapter_id);
CREATE INDEX IF NOT EXISTS idx_orders_user ON orders(user_id, status);
CREATE INDEX IF NOT EXISTS idx_orders_created ON orders(created_at);
CREATE INDEX IF NOT EXISTS idx_outbox_pending ON outbox(id) WHERE sent_at IS NULL;
CREATE INDEX IF NOT EXISTS idx_users_role_created ON users(role, created_at);
CREATE INDEX IF NOT EXISTS idx_certificates_course ON certificates(course_id);
CREATE INDEX IF NOT EXISTS idx_lesson_progress_completed ON lesson_progress(completed_at);
CREATE INDEX IF NOT EXISTS idx_users_last_login ON users(role, last_login_at);

-- Gamification: badges earned (XP and streaks are derived from activity, not stored).
CREATE TABLE user_badges (
    user_id    INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    badge_key  TEXT NOT NULL,
    earned_at  TEXT NOT NULL,
    PRIMARY KEY (user_id, badge_key)
);
ALTER TABLE users ADD COLUMN show_on_leaderboard INTEGER NOT NULL DEFAULT 0;   -- opt-in only

-- Marketing attribution (first touch) and email consent captured at sign-up.
ALTER TABLE users ADD COLUMN utm_source TEXT NOT NULL DEFAULT '';
ALTER TABLE users ADD COLUMN utm_medium TEXT NOT NULL DEFAULT '';
ALTER TABLE users ADD COLUMN utm_campaign TEXT NOT NULL DEFAULT '';
ALTER TABLE users ADD COLUMN marketing_opt_in INTEGER NOT NULL DEFAULT 0;

-- Affiliate programme.
CREATE TABLE affiliates (
    id                  INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id             INTEGER NOT NULL UNIQUE REFERENCES users(id) ON DELETE CASCADE,
    code                TEXT NOT NULL UNIQUE COLLATE NOCASE,
    status              TEXT NOT NULL DEFAULT 'pending' CHECK (status IN ('pending', 'approved', 'rejected', 'suspended')),
    commission_percent  INTEGER NOT NULL DEFAULT 20 CHECK (commission_percent BETWEEN 0 AND 90),
    website             TEXT NOT NULL DEFAULT '',
    pitch               TEXT NOT NULL DEFAULT '',     -- how they plan to promote
    payout_details      TEXT NOT NULL DEFAULT '',     -- e.g. PayPal email; shown only to the admin
    created_at          TEXT NOT NULL,
    approved_at         TEXT
);
CREATE TABLE affiliate_clicks (
    affiliate_id  INTEGER NOT NULL REFERENCES affiliates(id) ON DELETE CASCADE,
    day           TEXT NOT NULL,           -- UTC date
    clicks        INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (affiliate_id, day)
);
CREATE TABLE commissions (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    affiliate_id  INTEGER NOT NULL REFERENCES affiliates(id) ON DELETE CASCADE,
    order_id      INTEGER NOT NULL UNIQUE REFERENCES orders(id) ON DELETE CASCADE,
    amount_pence  INTEGER NOT NULL,
    status        TEXT NOT NULL DEFAULT 'pending' CHECK (status IN ('pending', 'approved', 'paid', 'void')),
    created_at    TEXT NOT NULL,
    approved_at   TEXT,
    paid_at       TEXT
);
CREATE INDEX idx_commissions_affiliate ON commissions(affiliate_id, status);
ALTER TABLE orders ADD COLUMN affiliate_id INTEGER REFERENCES affiliates(id) ON DELETE SET NULL;
ALTER TABLE orders ADD COLUMN utm_source TEXT NOT NULL DEFAULT '';
ALTER TABLE orders ADD COLUMN reminder_sent_at TEXT;       -- abandoned-checkout reminder
ALTER TABLE outbox ADD COLUMN headers TEXT NOT NULL DEFAULT '';  -- JSON extra headers (List-Unsubscribe)

-- Newsletter subscribers (students who opted in and public sign-ups) with consent records.
CREATE TABLE subscribers (
    id               INTEGER PRIMARY KEY AUTOINCREMENT,
    email            TEXT NOT NULL UNIQUE COLLATE NOCASE,
    first_name       TEXT NOT NULL DEFAULT '',
    user_id          INTEGER REFERENCES users(id) ON DELETE SET NULL,
    status           TEXT NOT NULL DEFAULT 'subscribed' CHECK (status IN ('subscribed', 'unsubscribed')),
    source           TEXT NOT NULL DEFAULT '',       -- footer form, registration, ...
    consent_at       TEXT,
    unsubscribed_at  TEXT,
    needs_sync       INTEGER NOT NULL DEFAULT 1,     -- push to the email-marketing platform
    synced_at        TEXT,
    created_at       TEXT NOT NULL
);
CREATE INDEX idx_subscribers_sync ON subscribers(needs_sync);

CREATE TABLE newsletters (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    subject     TEXT NOT NULL,
    body        TEXT NOT NULL,
    recipients  INTEGER NOT NULL DEFAULT 0,
    created_by  INTEGER REFERENCES users(id) ON DELETE SET NULL,
    created_at  TEXT NOT NULL
);

-- Outbox of events for a CRM / automation webhook (Zapier, HubSpot, Make, ...).
CREATE TABLE integration_events (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    kind          TEXT NOT NULL,            -- user.registered, order.paid, enrollment.created, newsletter.*
    payload       TEXT NOT NULL,            -- JSON
    created_at    TEXT NOT NULL,
    delivered_at  TEXT,
    attempts      INTEGER NOT NULL DEFAULT 0,
    last_error    TEXT
);
CREATE INDEX idx_integration_pending ON integration_events(id) WHERE delivered_at IS NULL;
