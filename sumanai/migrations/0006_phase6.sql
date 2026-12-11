-- Phase 6: 1-on-1 coaching & small-group session bookings.

-- What can be booked: "1-on-1 coaching (60 min)", "Code review (30 min)", "Small-group workshop"...
CREATE TABLE coaching_offerings (
    id                INTEGER PRIMARY KEY AUTOINCREMENT,
    slug              TEXT NOT NULL UNIQUE,
    title             TEXT NOT NULL,
    description       TEXT NOT NULL DEFAULT '',
    duration_minutes  INTEGER NOT NULL CHECK (duration_minutes BETWEEN 10 AND 480),
    price_pence       INTEGER NOT NULL DEFAULT 0 CHECK (price_pence >= 0),
    capacity          INTEGER NOT NULL DEFAULT 1 CHECK (capacity >= 1),   -- 1 = one-to-one, more = small group
    is_active         INTEGER NOT NULL DEFAULT 1,
    position          INTEGER NOT NULL DEFAULT 0,
    created_at        TEXT NOT NULL
);

-- The instructor's availability: each slot is one bookable time (UTC).
CREATE TABLE coaching_slots (
    id               INTEGER PRIMARY KEY AUTOINCREMENT,
    offering_id      INTEGER NOT NULL REFERENCES coaching_offerings(id) ON DELETE CASCADE,
    starts_at        TEXT NOT NULL,
    ends_at          TEXT NOT NULL,
    status           TEXT NOT NULL DEFAULT 'open' CHECK (status IN ('open', 'cancelled')),
    zoom_url         TEXT NOT NULL DEFAULT '',
    zoom_meeting_id  TEXT NOT NULL DEFAULT '',
    created_at       TEXT NOT NULL
);
CREATE INDEX idx_coaching_slots_time ON coaching_slots(starts_at);
CREATE INDEX idx_coaching_slots_offering ON coaching_slots(offering_id, starts_at);

CREATE TABLE bookings (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    slot_id     INTEGER NOT NULL REFERENCES coaching_slots(id) ON DELETE CASCADE,
    user_id     INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    order_id    INTEGER REFERENCES orders(id),
    status      TEXT NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'cancelled')),
    notes       TEXT NOT NULL DEFAULT '',          -- what the student wants to cover
    created_at  TEXT NOT NULL,
    cancelled_at TEXT,
    UNIQUE (slot_id, user_id)
);
CREATE INDEX idx_bookings_user ON bookings(user_id, status);

CREATE TABLE booking_reminders (
    booking_id  INTEGER NOT NULL REFERENCES bookings(id) ON DELETE CASCADE,
    kind        TEXT NOT NULL,
    sent_at     TEXT NOT NULL,
    PRIMARY KEY (booking_id, kind)
);

-- Orders can now be for a booking.
CREATE TABLE orders_new (
    id                INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id           INTEGER NOT NULL REFERENCES users(id),
    kind              TEXT NOT NULL DEFAULT 'course'
                      CHECK (kind IN ('course', 'bundle', 'event', 'certificate', 'subscription', 'booking')),
    course_id         INTEGER REFERENCES courses(id),
    cohort_id         INTEGER REFERENCES cohorts(id),
    bundle_id         INTEGER REFERENCES bundles(id),
    event_id          INTEGER REFERENCES events(id),
    slot_id           INTEGER REFERENCES coaching_slots(id),
    booking_notes     TEXT NOT NULL DEFAULT '',
    plan              TEXT NOT NULL DEFAULT '',
    amount_pence      INTEGER NOT NULL,
    currency          TEXT NOT NULL,
    gateway           TEXT NOT NULL,
    gateway_ref       TEXT,
    payment_ref       TEXT,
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
INSERT INTO orders_new (id, user_id, kind, course_id, cohort_id, bundle_id, event_id, plan, amount_pence, currency, gateway,
                        gateway_ref, payment_ref, status, created_at, paid_at, coupon_id, discount_pence, affiliate_id,
                        utm_source, reminder_sent_at, refunded_at, refund_ref)
    SELECT id, user_id, kind, course_id, cohort_id, bundle_id, event_id, plan, amount_pence, currency, gateway,
           gateway_ref, payment_ref, status, created_at, paid_at, coupon_id, discount_pence, affiliate_id,
           utm_source, reminder_sent_at, refunded_at, refund_ref FROM orders;
DROP TABLE orders;
ALTER TABLE orders_new RENAME TO orders;
CREATE INDEX idx_orders_gateway_ref ON orders(gateway_ref);
CREATE INDEX idx_orders_coupon ON orders(coupon_id, status);
CREATE INDEX idx_orders_paid ON orders(status, paid_at);
CREATE INDEX idx_orders_user ON orders(user_id, status);
CREATE INDEX idx_orders_created ON orders(created_at);
