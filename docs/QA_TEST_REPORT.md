# QA Test Report: SumanAI Academy

**Date:** 2026-11-29.
**Environment:** Windows 11, Python 3.14, Flask 3, SQLite, Playwright (Chromium headless).
**Status meanings:** **PASS** means it was run and passed. **FAIL** means it was run and failed. **NOT VERIFIED** means it was not run, with the reason given.

## 1. Summary

| Suite | Result |
|---|---|
| Automated tests (pytest) | **152 passed, 0 failed** (`pytest`, 152 s) |
| Lint (Ruff, incl. security rules) | **PASS**: all checks passed |
| SAST (Bandit) | **PASS** for high severity (0); 42 medium findings reviewed as false positives |
| Dependency audit (pip-audit) | **PASS**: no known vulnerabilities |
| Migration verification | **PASS**: 0001→0007 apply to an empty database and to a Phase 1 database in place (`test_phase1_database_upgrades_in_place`); 0007 applied to the development database after a backup |
| Server-side crawl, admin session, real data copy | **PASS**: 900 pages, 0 server errors, 0 broken internal links |
| Browser crawl at 390 px, admin and student sessions | **PASS**: 161 page types (120 admin, 41 student), 0 overflow, 0 accessibility findings |
| Screenshots, 1366 px and 390 px | **PASS** after fixes: 21 key pages × 2 widths reviewed by eye |
| Browsers other than Chromium | **NOT VERIFIED** |
| Real Stripe, PayPal, Zoom, SMTP and Mailchimp | **NOT VERIFIED** (only fakes and the sandbox gateway) |
| Load and concurrency testing | **NOT VERIFIED** (seat and booking races are covered by `BEGIN IMMEDIATE` and existing tests, not by load) |
| Manual screen-reader walkthrough | **NOT VERIFIED** |

## 2. Automated tests by area

| File | Tests | Covers |
|---|---|---|
| `test_app.py` | Phase 1 | Public pages, registration, login, reset, cohort checkout (test gateway and Stripe webhook), capacity, admin CRUD, CSRF, open redirect, uploads |
| `test_phase2.py` | Phase 2 | Self-paced courses, lessons, quizzes, assignments, Zoom (fake), reminders, email delivery, blog, migration in place |
| `test_phase3.py` | Phase 3 | Forums, notifications, analytics, coupons, certificates |
| `test_phase4.py` | Phase 4 | Gamification, affiliates, newsletter and Mailchimp (fake), CRM webhook (fake), PWA, caching, query counts |
| `test_phase5.py` | 26 | RBAC roles, subscriptions, bundles, events, reviews, waitlist, uploads, grading tools, attendance, site settings |
| `test_phase6.py` | 7 | Coaching bookings (free, paid, refund, rules), editor image upload, thumbnails and sorting, progress |
| **`test_hardening.py`** (new) | **20** | See below |
| **`test_integrity.py`** (new, second pass) | **21** | Production refusal of the test gateway; Stripe webhook session, amount and currency matching; delayed payments; reconciliation of Stripe and PayPal orders; PayPal amount checks; refund claim, release and idempotency keys; Markdown URL allow-list (8 encoded payloads, safe links, code samples, an end-to-end forum post); drip-locked quizzes. All 10 fixes were mutation-checked. |

### New tests (security and quality audit)

| Test | Requirement checked | Result |
|---|---|---|
| `test_every_admin_route_enforces_role_permissions` | Every `/admin` route × anonymous + 6 roles × GET/POST behaves as the permission map says | PASS |
| `test_admin_area_guard_protects_views_missing_their_decorator` | An undecorated admin view is still protected | PASS (fails when the guard is removed: mutation-checked) |
| `test_ta_cannot_enroll_or_unenroll_outside_assigned_courses` | Object-level scope for enrollments | PASS (fails when the scope check is removed: mutation-checked) |
| `test_ta_only_moderates_reviews_of_assigned_courses` | Object-level scope for reviews | PASS |
| `test_login_locks_after_repeated_failures_even_for_the_right_password` | Brute-force lockout, other accounts unaffected | PASS |
| `test_unknown_emails_are_rate_limited_too` | No free guessing against non-existent accounts | PASS |
| `test_password_reset_emails_are_capped_per_address` | Reset email cap with an identical response | PASS |
| `test_changing_password_signs_out_other_sessions_but_keeps_this_one` | Session revocation | PASS |
| `test_reset_token_carries_no_part_of_the_password_hash_and_is_single_use` | Token payload and single use | PASS |
| `test_registration_rejects_oversized_fields` | Boundary values | PASS |
| `test_security_headers`, `test_hsts_when_cookies_are_secure` | Headers | PASS |
| `test_internal_errors_show_a_reference_not_details` | No internals in HTML or JSON errors; details logged | PASS |
| `test_healthz` | Health endpoint | PASS |
| `test_production_refuses_weak_secret_and_insecure_cookies` | Production configuration guard | PASS |
| `test_admin_writes_are_audited_and_only_super_admins_can_read_the_log` | Audit log written for writes only; viewer is super-admin only | PASS |
| `test_admin_area_has_its_own_shell_without_public_chrome` | Admin/public separation | PASS |
| `test_admin_menu_only_lists_what_the_role_can_open` | Role-specific menu; every offered link opens | PASS |
| `test_student_area_navigation_and_no_admin_links` | Student area navigation; no admin links; admin URL 403 | PASS |
| `test_backup_db_command_writes_a_verified_copy` | Backup and recovery tooling | PASS |

## 3. Functional areas exercised

Each area below is covered by automated tests (valid, invalid and unauthorised paths) and was also reached by the crawls:

- **Accounts:** registration, login, logout, password reset, email change, password change, profile photo.
- **Courses:** catalogue (filter and sort), course pages, cohort and self-paced enrollment, coupons, bundles, All-Access subscription, refunds.
- **Learning:** lesson player, drip release, quizzes (timed and fill-in-the-blank), assignments with rubric and feedback files, grades, certificates, forum, student blog, notifications, progress, achievements.
- **Live:** cohorts and session generation, Zoom (fake), attendance, recordings, events, waitlists, coaching bookings (free, paid, cancel, refund, reminders).
- **Admin:** dashboard, courses, students (notes and roles), orders, analytics and CSV export, newsletter, sequences, lead magnets, email templates, pages, site settings, integrations, audit log.

## 4. Role-based access results

| Identity | Admin routes allowed | Result |
|---|---|---|
| Anonymous | none (redirected to login) | PASS (126/126) |
| Student | none (403) | PASS (126/126) |
| Support | dashboard, students, messages, orders (view) | PASS |
| TA | dashboard, grading, community, students, **assigned courses only** | PASS |
| Content manager | dashboard, content, community | PASS |
| Instructor | everything except finance and settings | PASS |
| Super admin | everything | PASS |

## 5. Browser, responsive and accessibility results

| Check | Method | Result |
|---|---|---|
| Desktop 1366 px | Screenshots of 21 pages (public, student, admin) | PASS |
| Phone 390 px | Screenshots plus the crawl of 161 page types | PASS. 3 overflowing page types and clipped tables were found and fixed; the admin dashboard overflowed by 49 px before the fix |
| Tablet 768 px | Layouts switch at 820 px (public and student) and 960 px (admin); not screenshotted separately | NOT VERIFIED by screenshot |
| Phone admin menu | Playwright opens the menu and checks the sidebar is visible | PASS |
| Form labels, image alt text, empty links and buttons, single `main`, an `h1` on every page | Automated in-browser check on 161 page types | PASS (20 unlabelled controls fixed) |
| Colour contrast (WCAG 1.4.3 / 1.4.11) | Computed ratios for every text/background token pair and the control borders | PASS (3 failures fixed) |
| Keyboard focus | Visible `:focus-visible` outline on all interactive elements; skip link; menus are native `<details>` or checkbox controls | PASS by inspection; full keyboard walkthrough NOT VERIFIED |
| Error announcements | Flash list `aria-live="polite"`, errors `role="alert"` | PASS by inspection |
| Reduced motion | `prefers-reduced-motion` disables transitions | PASS by inspection |
| Firefox / Safari | none | NOT VERIFIED |

## 6. Failed and unverified items

- **Failed checks:** none outstanding. Everything that failed during the audit (contrast, overflow, labels, the TA scope gaps) was fixed and re-run.
- **Not verified:** real third-party integrations, browsers other than Chromium, tablet screenshots, load testing, a manual screen-reader and keyboard walkthrough, an external DAST scan, and deployment to a real HTTPS server.

## 7. How to re-run

```bash
pip install -r requirements-dev.txt
ruff check sumanai tests
bandit -q -r sumanai -lll
pip-audit -r requirements.txt
pytest
```
