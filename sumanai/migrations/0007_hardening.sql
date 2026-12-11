-- Hardening (security & quality audit). Additive only: no existing data is changed.

-- Who changed what in the admin area (every successful staff write is recorded).
CREATE TABLE audit_log (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id     INTEGER REFERENCES users(id) ON DELETE SET NULL,
    role        TEXT NOT NULL,
    action      TEXT NOT NULL,              -- endpoint name, e.g. students.change_role
    method      TEXT NOT NULL,
    path        TEXT NOT NULL,
    target      TEXT NOT NULL DEFAULT '',   -- URL ids, e.g. user_id=12
    status      INTEGER NOT NULL,
    ip_prefix   TEXT NOT NULL DEFAULT '',
    created_at  TEXT NOT NULL
);
CREATE INDEX idx_audit_log_created ON audit_log(created_at);
CREATE INDEX idx_audit_log_user ON audit_log(user_id, id);

-- Sliding-window rate limiting for login, password reset, registration and public forms.
CREATE TABLE rate_events (
    bucket      TEXT NOT NULL,              -- e.g. login-ip:203.0.113.0
    created_at  TEXT NOT NULL
);
CREATE INDEX idx_rate_events_bucket ON rate_events(bucket, created_at);

-- Indexes for queries that previously scanned whole tables.
CREATE INDEX IF NOT EXISTS idx_attendance_user ON attendance(user_id);
CREATE INDEX IF NOT EXISTS idx_course_reviews_course ON course_reviews(course_id, status);
CREATE INDEX IF NOT EXISTS idx_submissions_assignment ON submissions(assignment_id, user_id);
CREATE INDEX IF NOT EXISTS idx_login_events_email ON login_events(email, created_at);
