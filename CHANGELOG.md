# Changelog

## [Unreleased]: Logo & branding, brand colour palette (2026-12-11)

### Added
- **Admin → Logo & branding** (super admins: `settings` permission). Upload, preview, replace or remove the **website logo** (SVG, PNG, JPG or WebP, up to 2 MB) and the **browser icon** (SVG, PNG or ICO, up to 1 MB). The logo appears in the site header and footer, the admin bar, certificates and the offline page. Removing it restores the built-in logo. Replaced or removed files are deleted from disk.
- **Built-in logo** drawn to the Logo Design Plan geometry (Deep Blue ring, teal links, orange nodes, purple centre, "SumanAI" / "Academy"). New favicon and installed-app icons from the same mark.
- **SVG uploads** for the logo and icon. Files with scripts, event handlers, external links, `@import` or DTDs are refused. `/media` serves SVG with a sandboxing Content-Security-Policy.

### Changed
- **Colours follow the Logo Design Plan palette:**
  - Deep Blue `#1E3A8A`: brand, buttons, links, admin bar.
  - Vibrant Teal `#14B8A6`: progress bars, header strip, success.
  - Bright Orange `#F97316`: star ratings, warnings.
  - Soft Purple `#8B5CF6`: level highlight.
  - Neutrals: Light Gray `#F3F4F6` page background, Dark Gray `#374151` secondary text, Near Black `#111827` text.
  - Small text in teal, orange or purple uses the darker shade of the same hue for WCAG AA. Details in [docs/UI_DESIGN_SYSTEM.md](docs/UI_DESIGN_SYSTEM.md).
- The logo field moved from Site settings to the new page.

### Fixed during this work
- An SVG logo without `width`/`height` attributes rendered 0 px tall in the header. Logos now get an explicit height.

### Verification
- `ruff`: clean.
- `pytest`: 232 passed (22 new in `tests/test_branding.py`, plus a certificate-logo check).
- Real browser on the dev server: 35/35 branding checks, 0 console errors. A throwaway logo and icon were uploaded, then removed.
- Crawl (visitor, student, admin × 1280/390 px): 560 page loads, 0 problems.

## [Unreleased]: UX and functional-completeness pass (2026-11-30)

Details are in [docs/UX_WORKFLOW_AUDIT.md](docs/UX_WORKFLOW_AUDIT.md) and [docs/UX_CHANGELOG.md](docs/UX_CHANGELOG.md).

### Added
- **Delete a student account** (super admins only). It erases personal and learning data, keeps order records anonymised (Privacy Policy: orders are kept for 6 years), and is refused while an order is pending or awaiting a refund, or while a subscription is active. Migration `0008_account_erasure` adds `users.deleted_at`.
- **Delete a course** (content roles), only while nobody has used it. Otherwise the course page explains why and offers **Publish / Unpublish**, which is now a direct action.
- **Profile photos everywhere a person appears**, with an initials fallback, a preview before saving, and checks in the browser.
- **Double-submit protection** and a busy state on every POST form.

### Fixed
- Four destructive admin actions now ask for confirmation.
- The analytics "Refresh now" URL no longer grows on every click.
- Mobile overflow in the header and on the profile page at 390 px.

## [Unreleased]: business-logic audit (2026-11-30)

The audit covered role boundaries, ownership, workflow transitions and financial integrity. Every defect was reproduced first, fixed in the domain or backend layer, and covered by positive and negative tests. Details are in [docs/BUSINESS_LOGIC_AUDIT.md](docs/BUSINESS_LOGIC_AUDIT.md), [docs/ROLE_PERMISSION_MATRIX.md](docs/ROLE_PERMISSION_MATRIX.md) and [docs/WORKFLOW_INTEGRITY_TESTS.md](docs/WORKFLOW_INTEGRITY_TESTS.md).

### Changed (behaviour)
- **Only student accounts take part as learners** (`permissions.is_learner`). Staff accounts can no longer:
  - buy, enroll, register, book, subscribe, join waitlists or review;
  - record progress, quiz attempts, uploads or learning time;
  - claim certificates;
  - be enrolled manually.

  Staff open the course player as a **staff preview** (a banner, and nothing is recorded). Course, event, coaching, bundle and pricing pages show staff a **staff view** with Preview / Manage links instead of buy buttons. Staff menus no longer include the learner area (BL-01, -02, -03, -15, -16).
- **A second payment for something the student already has** is marked `refund_required` (reason: duplicate), and support is emailed. It is no longer silently kept (BL-11).

### Fixed
- **Refunds keep access that another paid order still covers.** For example, refunding a bundle no longer removes a course bought separately (BL-04).
- **A bundle the student fully owns can't be bought.** This was enforced only by the page before (BL-05).
- **Self-paced enrollments can be unenrolled and re-enrolled** from the course students page. The action used to crash (BL-06).
- **Re-enrolling respects cohort capacity** and is recorded as complimentary. Manual cohort enrollment now clears the student's waitlist entry (BL-07).
- **Deleting an event, bundle or coaching slot never deletes orders.** Records with orders are cancelled or unpublished instead. Deleting a slot with orders used to crash (BL-08).
- **A quiz that students have taken can't be deleted** (unpublish it instead) (BL-09).
- **Waitlists refuse unpublished courses and students who already hold a place** (BL-10).
- **The certificate "Eligible" list shows current students only** (BL-12).
- **The refund-required page and email give the real reason**, instead of always "the cohort filled up" (BL-13).

### Security
- **Sensitive staff reads are now in the audit log:** a learner's record, submission and feedback downloads, and the transactions and subscriber CSV exports (BL-14).

### Tests
- `tests/test_business_logic.py`: 31 runs. Mutation-checked: 21 of 21 reverted fixes were caught. The full suite is 196 passed.

## [Unreleased]: stabilization pass (2026-11-29)

No new features. Defects were found by fuzzing every form as every role, a real-browser pass at 4 widths, a permission dead-end scan and data reconciliation. Details are in [docs/DEFECT_REGISTER.md](docs/DEFECT_REGISTER.md) and [docs/STABILIZATION_MASTER_REPORT.md](docs/STABILIZATION_MASTER_REPORT.md).

### Fixed
- **Out-of-range numbers** in URLs, query strings or forms no longer cause server errors. This includes a public page (`/blog/?page=…`). Fixed centrally with a bounded `int` URL converter, `db.sql_int` and `db.page_arg` (STB-01).
- **Invalid date-times** in live sessions, assignments and cohort deadlines are now form errors, not crashes (STB-02).
- **Admin Orders lists every order.** Subscriptions, bundles, events and coaching bookings were missing. The column is now "Item" (STB-03).
- **The finance CSV export includes every order.** Its columns are unchanged, and `type` now also reports bundle, event, booking, subscription or certificate (STB-04).
- **Gateway refunds are available from Orders** for roles with the finance permission. Previously only "Mark refunded" was offered, which removed access without returning money (STB-05).
- **Staff are only offered actions their role can perform.** 21 dead-end links and buttons were removed (STB-06).
- **Form rows adapt to their container.** A pair of fields in a narrow card no longer overflows the page at desktop widths (STB-07).
- **Profile names** are limited like registration (60 characters), and student blog posts to 50,000 characters (STB-08, STB-09).
- **A testimonial or coupon pointing to a deleted course** is now a form error. A course coupon no longer silently becomes site-wide (STB-10, STB-11).

### Tests
- `tests/test_stabilization.py`: 10 tests (13 runs), each mutation-checked. Total: 165 passing.

### Upgrade notes
- No database changes, and no configuration changes.

## [Unreleased]: second-pass review: payments and sanitising (2026-11-29)

An adversarial review of money and trust paths. Details are in section 11 of [docs/SECURITY_AUDIT_REPORT.md](docs/SECURITY_AUDIT_REPORT.md).

### Security and reliability
- **Production refuses the free `test` gateway.** The app no longer starts with it in production, or with Stripe or PayPal enabled but keys or the webhook secret missing. An unknown `PAYMENT_GATEWAY` name fails at startup in every environment instead of silently falling back to `test`.
- **Payment checks:** Stripe webhooks and confirmations must match the order's gateway, session, amount and currency. PayPal captures must match the amount and currency.
- **Lost payments recovered:** new `reconcile_pending_orders` job (the first step of `run-jobs`) settles paid orders whose return page or webhook never arrived, including PayPal orders that were approved but never captured.
- **Failed orders:** an order marked `failed` is fulfilled if its payment is later confirmed.
- **Refunds:** claimed before the gateway call, so a double click can't refund twice. They also carry idempotency keys (Stripe `Idempotency-Key`, `PayPal-Request-Id`).
- **Markdown sanitiser fixed:** it could be bypassed with entity-encoded `javascript:` URLs. URLs are now allow-listed on the element tree.
- **Drip schedule:** quizzes attached to an unreleased lesson can't be opened early.
- **Stripe details:** Checkout sessions expire with the coupon hold. Delayed payment methods (`checkout.session.async_payment_succeeded`) are handled.

### Tests
- `tests/test_integrity.py`, with 21 tests, each mutation-checked. Total: 152 passing.
- The Stripe webhook test now sends the `amount_total` and `currency` that real events carry.

### Upgrade notes
- Production: `PAYMENT_GATEWAY` must be `stripe` and/or `paypal`, with their keys. For Stripe, also set `STRIPE_WEBHOOK_SECRET`.
- Add `checkout.session.async_payment_succeeded` to the Stripe webhook's events.
- No database changes.

## [Unreleased]: security, quality and UX hardening (2026-11-29)

A full audit of the Phase 6 codebase. All existing features are kept. Details are in [docs/SOFTWARE_AUDIT_REPORT.md](docs/SOFTWARE_AUDIT_REPORT.md).

### Security
- **Access control:**
  - Teaching assistants can no longer add or cancel enrollments, or moderate reviews, in courses they aren't assigned to.
  - Every `/admin` URL is now also checked centrally (`security.enforce_admin_area`), so a view that forgets its decorator stays protected.
- **Brute force and abuse:**
  - Login now locks after 5 failures per account or 30 per network within 15 minutes, checked before the password.
  - Password reset emails are capped at 3 per address and 10 per network per hour.
  - Registration, the contact form and newsletter sign-up are also limited per network.
- **Sessions:**
  - Changing or resetting a password signs out all other sessions.
  - Remembered logins now last 14 days instead of 31 (`SESSION_DAYS`).
- **Reset links:** they no longer carry any part of the password hash.
- **Headers:**
  - HSTS on HTTPS deployments, plus `Permissions-Policy` and `Cross-Origin-Opener-Policy`.
  - CSP now includes `frame-ancestors 'none'`, `object-src 'none'` and `base-uri 'self'`, and allows PayPal in `form-action`.
- **Production guard:** with `APP_ENV=production` the app refuses to start with a weak `SECRET_KEY` or with insecure cookies.
- **Reverse proxies:** set `TRUST_PROXY_HOPS` to get correct client IPs behind nginx or a load balancer.
- **Errors:** pages and JSON responses never show internals. A 500 shows a reference id that matches the server log. New 405 and 429 pages.

### Added
- **Audit log:** every staff change in the admin area is recorded (who, what, which record, network). Super admins can view it at **System → Audit log**.
- **Health check:** `GET /healthz` reports the database status and pending migrations.
- **Backups:** `flask backup-db` makes a consistent online database backup with an integrity check.
- **Admin Courses page:** `/admin/courses`, with student and to-grade counts and actions that depend on the viewer's role.
- **Tooling:**
  - `pyproject.toml` with Ruff and pytest configuration.
  - Ruff, Bandit and pip-audit added to `requirements-dev.txt`.
  - A GitHub Actions CI workflow.
- **Tests:** `tests/test_hardening.py`, with 20 tests. It covers:
  - the full role × route permission matrix;
  - TA scope;
  - lockout, rate limits and session revocation;
  - reset tokens, headers, error handling and the production config;
  - the audit log;
  - admin/student separation and backups.
- **Documentation:** in `docs/`, the audit, security, QA, structure and deployment documents.

### Changed (UI/UX)
- **Admin area:** it now has its own shell.
  - A top bar with "View site", notifications and an account menu.
  - A sidebar grouped into Overview, Teaching, Live & bookings, People, Community, Marketing, Sales and System, showing only what the role can open. It slides in on phones.
  - The public menu, newsletter footer, cookie banner and site notices no longer appear in admin.
- **Admin dashboard:** KPI tiles and a single "Needs attention" list, filtered by permission. The courses table only shows actions the viewer can use.
- **Student area ("My learning"):** one sub-navigation across My courses, Progress, Bookings, Achievements, My blog posts, Notifications, Affiliate and Profile. It's a sidebar on desktop and tabs on phones. The emoji shortcut buttons are replaced by a level/XP chip.
- **Design system:**
  - The stylesheet is reorganised into tokens, base, layout, components, areas, features and utilities.
  - One button shape with an 8px radius instead of pill shapes, calmer heading sizes, and a flat course placeholder instead of a gradient.
  - Tabular numbers in tables and stats, coloured status edges on messages, and table header styling.
  - 217 inline styles replaced with utility classes.
- **Accessibility:**
  - Contrast fixes: green text and buttons now meet 4.5:1, and form borders 3:1.
  - 20 form controls given proper labels.
  - Flash messages are announced (`aria-live`, `role="alert"` for errors).
  - Menu buttons have accessible names.
- **Phones:** wide tables scroll inside their card instead of being clipped. Fixed sideways scrolling on the lesson player sidebar, the lesson release options and the admin dashboard.

### Performance
- Migration `0007_hardening` adds indexes on `attendance(user_id)`, `course_reviews(course_id, status)`, `submissions(assignment_id, user_id)` and `login_events(email, created_at)`.
- `run-jobs` now prunes rate-limit records older than 2 days.

### Fixed (code quality)
- Removed unused imports (including `send_email` in `admin.py` and `admin_lms.py`) and sorted imports.
- Replaced a silent `except: pass` in the mailer with logged handling.
- Marked non-security hashes (`usedforsecurity=False`).

### Files
- **Created:**
  - `sumanai/navigation.py`
  - `sumanai/migrations/0007_hardening.sql`
  - templates `_bell.html`, `_flashes.html`, `student/_layout.html`, `admin/_course_table.html`, `admin/courses.html`, `admin/audit_log.html`
  - `tests/test_hardening.py`, `pyproject.toml`, `.github/workflows/ci.yml`, `CHANGELOG.md`
  - `docs/*.md` (5 documents)
- **Substantially modified:**
  - `sumanai/security.py`, `sumanai/auth.py`, `sumanai/__init__.py`, `sumanai/config.py`
  - `sumanai/static/css/site.css`
  - templates `base.html`, `admin/_layout.html`, `admin/index.html`
  - all 9 student-area templates
- **Smaller edits:**
  - `admin.py`, `admin_lms.py`, `reviews.py`, `account.py`, `public.py`, `marketing.py`, `jobs.py`, `mailer.py`, `pwa.py`, `site.py`, `permissions.py`
  - about 60 templates (utility classes, labels)
  - the migration lists in older tests
- **Removed:** none. No functionality was removed.

### Upgrade notes
- Run `flask init-db` to apply migration `0007_hardening`. It only adds tables and indexes.
- Everyone is signed out once after deploying, because sessions now carry a credential fingerprint.
- New optional settings: `APP_ENV`, `LOG_LEVEL`, `TRUST_PROXY_HOPS`, `SESSION_DAYS`, `RATE_LIMITS_ENABLED`. See `.env.example`.
