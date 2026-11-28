-- Phase 3: community (student blogging + moderation, blog comments, course forums),
-- notification centre, site-wide notices, targeted announcements, coupons,
-- certificates and site settings. Runs inside one transaction with foreign keys off
-- (see db.init_db), so the blog_posts rebuild follows SQLite's documented procedure.

-- Blog posts gain a review workflow for student authors, review feedback and "featured".
CREATE TABLE blog_posts_new (
    id               INTEGER PRIMARY KEY AUTOINCREMENT,
    author_id        INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    slug             TEXT NOT NULL UNIQUE,
    title            TEXT NOT NULL,
    excerpt          TEXT NOT NULL DEFAULT '',
    body             TEXT NOT NULL DEFAULT '',   -- Markdown
    category         TEXT NOT NULL DEFAULT '',
    tags             TEXT NOT NULL DEFAULT '',   -- comma separated
    status           TEXT NOT NULL DEFAULT 'draft'
                     CHECK (status IN ('draft', 'pending', 'published', 'rejected')),
    is_featured      INTEGER NOT NULL DEFAULT 0,
    review_feedback  TEXT NOT NULL DEFAULT '',   -- private note to a student author
    submitted_at     TEXT,
    published_at     TEXT,
    created_at       TEXT NOT NULL,
    updated_at       TEXT NOT NULL
);
INSERT INTO blog_posts_new (id, author_id, slug, title, excerpt, body, category, tags, status, published_at, created_at, updated_at)
    SELECT id, author_id, slug, title, excerpt, body, category, tags, status, published_at, created_at, updated_at FROM blog_posts;
DROP TABLE blog_posts;
ALTER TABLE blog_posts_new RENAME TO blog_posts;
CREATE INDEX idx_blog_published ON blog_posts(status, published_at);
CREATE INDEX idx_blog_author ON blog_posts(author_id, status);

-- Comments on blog posts. One level of replies (parent_id points at a top-level comment).
CREATE TABLE blog_comments (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    post_id     INTEGER NOT NULL REFERENCES blog_posts(id) ON DELETE CASCADE,
    user_id     INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    parent_id   INTEGER REFERENCES blog_comments(id) ON DELETE CASCADE,
    body        TEXT NOT NULL,
    status      TEXT NOT NULL DEFAULT 'approved' CHECK (status IN ('pending', 'approved', 'spam')),
    created_at  TEXT NOT NULL
);
CREATE INDEX idx_comments_post ON blog_comments(post_id, status, created_at);

-- Course discussion forums. A thread's first post is its opening message.
CREATE TABLE forum_threads (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    course_id     INTEGER NOT NULL REFERENCES courses(id) ON DELETE CASCADE,
    lesson_id     INTEGER REFERENCES lessons(id) ON DELETE SET NULL,
    user_id       INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    title         TEXT NOT NULL,
    is_pinned     INTEGER NOT NULL DEFAULT 0,
    is_locked     INTEGER NOT NULL DEFAULT 0,
    created_at    TEXT NOT NULL,
    last_post_at  TEXT NOT NULL
);
CREATE INDEX idx_threads_course ON forum_threads(course_id, is_pinned, last_post_at);
CREATE TABLE forum_posts (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    thread_id   INTEGER NOT NULL REFERENCES forum_threads(id) ON DELETE CASCADE,
    user_id     INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    body        TEXT NOT NULL,              -- Markdown
    created_at  TEXT NOT NULL
);
CREATE INDEX idx_forum_posts_thread ON forum_posts(thread_id, id);

-- In-app notification centre (the bell).
CREATE TABLE notifications (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id     INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    kind        TEXT NOT NULL,              -- enrollment, grade, forum_reply, blog, reminder, schedule, announcement, ...
    title       TEXT NOT NULL,
    body        TEXT NOT NULL DEFAULT '',
    link        TEXT NOT NULL DEFAULT '',   -- site-relative path
    is_read     INTEGER NOT NULL DEFAULT 0,
    created_at  TEXT NOT NULL
);
CREATE INDEX idx_notifications_user ON notifications(user_id, is_read, id);

-- Targeted announcements composed by the admin (a log; delivery is via notifications/outbox).
CREATE TABLE announcements (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    title        TEXT NOT NULL,
    body         TEXT NOT NULL,
    audience     TEXT NOT NULL CHECK (audience IN ('all', 'course', 'cohort', 'user')),
    audience_label TEXT NOT NULL DEFAULT '',
    send_email   INTEGER NOT NULL DEFAULT 0,
    recipients   INTEGER NOT NULL DEFAULT 0,
    created_by   INTEGER REFERENCES users(id) ON DELETE SET NULL,
    created_at   TEXT NOT NULL
);

-- Site-wide banner notices with an optional display window (UTC).
CREATE TABLE site_notices (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    message     TEXT NOT NULL,
    link_url    TEXT NOT NULL DEFAULT '',
    link_text   TEXT NOT NULL DEFAULT '',
    style       TEXT NOT NULL DEFAULT 'info' CHECK (style IN ('info', 'success', 'warning')),
    starts_at   TEXT,
    ends_at     TEXT,
    is_active   INTEGER NOT NULL DEFAULT 1,
    created_at  TEXT NOT NULL
);

-- Discount codes. discount_value is a percentage (1-100) or an amount in pence.
CREATE TABLE coupons (
    id                INTEGER PRIMARY KEY AUTOINCREMENT,
    code              TEXT NOT NULL UNIQUE COLLATE NOCASE,
    description       TEXT NOT NULL DEFAULT '',
    discount_type     TEXT NOT NULL CHECK (discount_type IN ('percent', 'fixed')),
    discount_value    INTEGER NOT NULL CHECK (discount_value > 0),
    course_id         INTEGER REFERENCES courses(id) ON DELETE CASCADE,   -- NULL = every course
    min_amount_pence  INTEGER NOT NULL DEFAULT 0,
    max_uses          INTEGER,                                          -- NULL = unlimited
    per_user_limit    INTEGER,                                          -- NULL = unlimited
    starts_at         TEXT,
    expires_at        TEXT,
    is_active         INTEGER NOT NULL DEFAULT 1,
    created_at        TEXT NOT NULL
);
ALTER TABLE orders ADD COLUMN coupon_id INTEGER REFERENCES coupons(id) ON DELETE SET NULL;
ALTER TABLE orders ADD COLUMN discount_pence INTEGER NOT NULL DEFAULT 0;
CREATE INDEX idx_orders_coupon ON orders(coupon_id, status);
CREATE INDEX idx_orders_paid ON orders(status, paid_at);

-- Certificates of completion; `code` is the public verification id.
CREATE TABLE certificates (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id     INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    course_id   INTEGER NOT NULL REFERENCES courses(id) ON DELETE CASCADE,
    code        TEXT NOT NULL UNIQUE,
    issued_by   TEXT NOT NULL DEFAULT 'auto' CHECK (issued_by IN ('auto', 'admin')),
    issued_at   TEXT NOT NULL,
    UNIQUE (user_id, course_id)
);

-- Assignment deadline alerts already sent (one per student per assignment).
CREATE TABLE assignment_reminders (
    assignment_id  INTEGER NOT NULL REFERENCES assignments(id) ON DELETE CASCADE,
    user_id        INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    sent_at        TEXT NOT NULL,
    PRIMARY KEY (assignment_id, user_id)
);

-- Simple key/value site settings (student blogging on/off, comment policy).
CREATE TABLE site_settings (
    key    TEXT PRIMARY KEY,
    value  TEXT NOT NULL
);
