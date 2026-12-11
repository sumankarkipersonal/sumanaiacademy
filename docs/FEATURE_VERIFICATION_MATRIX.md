# Feature Verification Matrix: SumanAI Academy

**Date:** 2026-11-29.

## Inventory

The inventory was generated from the running application's route map, not from documentation:
- **227 routes** in 34 blueprints;
- **68 database tables**;
- **109 templates**;
- **6 roles** plus anonymous visitors.

**Result key:**
- **PASS:** executed and correct.
- **PASS (fixed):** was broken, now fixed and re-verified.
- **NOT VERIFIED:** not executed; the reason is given.

**Evidence key:**

| Code | What it means |
|---|---|
| **T** | Automated test (file named; 165 tests total) |
| **F** | Form fuzzer: 3,442 pages crawled, 550 distinct forms, each submitted realistic, empty and hostile, for all 7 identities. Final run: 8 errors, all on one form (STB-10), now fixed. |
| **B** | Real-browser pass: Chromium, 434 page types × 4 widths (390/768/1280/1440), all 7 identities, 0 findings |
| **R** | Role × route matrix: every `/admin` route × 7 identities × GET/POST (`test_every_admin_route_enforces_role_permissions`) |
| **D** | Dead-end scan: every offered link or form matched against the role's permissions, 0 remaining |

**Roles:**
- **A** = admin (super admin)
- **I** = instructor
- **TA** = teaching assistant, scoped to assigned courses
- **CM** = content manager
- **S** = support
- **St** = student
- **An** = anonymous

## 1. Public site

| Feature | Entry point | Who | Expected | Actual | Result | Evidence |
|---|---|---|---|---|---|---|
| Home, catalogue (filter, sort), course page | `/`, `/courses`, `/courses/<slug>` | everyone | Published courses only; filters work; cohort availability correct | As expected | PASS | T `test_app`, `test_phase5`; F; B |
| Blog list and posts, comments | `/blog/` | everyone; comments need sign-in | Published posts; comments moderated if enabled; pagination | As expected. Huge `?page` was a 500 | PASS (fixed STB-01) | T `test_phase3`, `test_stabilization`; F; B |
| Events, registration (free and paid) | `/events` | everyone; registration needs sign-in | Capacity enforced; free registers at once; paid via checkout | As expected | PASS | T `test_phase5`; F; B |
| Coaching offers and booking | `/coaching` | everyone; booking needs sign-in | Slots, capacity, booking rules, refund on cancel | As expected | PASS | T `test_phase6`; F; B |
| Bundles, All-Access pricing | `/bundles`, `/pricing` | everyone | Checkout per product | As expected | PASS | T `test_phase5`; F |
| Contact form, newsletter, lead magnets | `/contact`, footer, `/free/<slug>` | An | Validation, honeypot, rate limits, signed download links | As expected | PASS | T `test_app`, `test_phase4`, `test_hardening`; F |
| Pages, sitemap, robots, PWA manifest | `/p/<slug>`, `/sitemap.xml` | An | Rendered, cacheable | As expected | PASS | T `test_phase4`; B |
| Mobile menu | header at 390 px | An | Opens on tap | Opens | PASS | B (menu check) |

## 2. Accounts

| Feature | Who | Expected | Actual | Result | Evidence |
|---|---|---|---|---|---|
| Register | An | Validation, password policy, length limits, rate limit | As expected | PASS | T `test_app`, `test_hardening`; F |
| Log in / log out | all | Lockout after repeated failures; session fixation prevented | As expected | PASS | T `test_hardening` |
| Password reset | An | Generic response, single-use 1-hour token, email cap | As expected | PASS | T `test_hardening` |
| Change password | signed in | Other sessions signed out; this one kept | As expected | PASS | T `test_hardening` |
| Change email | signed in | Password needed, confirmation link, uniqueness rechecked | As expected (the 400 in fuzzing was CSRF rotation, N-2) | PASS | T `test_phase5`; F |
| Profile edit, photo | signed in | Name limit matches registration; image checks | Names were unbounded | PASS (fixed STB-08) | T `test_stabilization`, `test_phase5` |
| Session expiry | signed in | 14 days (`SESSION_DAYS`) | Configured | PASS by config review | NOT VERIFIED by waiting |

## 3. Learning (student)

| Feature | Who | Expected | Actual | Result | Evidence |
|---|---|---|---|---|---|
| My learning shell (dashboard, progress, bookings, achievements, posts, notifications, affiliate, profile) | St | One sub-navigation, active state, no admin links | As expected | PASS | T `test_hardening`; B |
| Lesson player, drip release, completion, time tracking | St (enrolled) | Locked lessons hidden; 403 on locked complete | As expected | PASS | T `test_phase5`; F; B |
| Quizzes (timed, attempts, reveal rules) | St | Drip lock applies; answers revealed only after passing or running out of attempts | A quiz on a locked lesson opened early | PASS (fixed S8) | T `test_integrity`, `test_phase2` |
| Assignments, submission, feedback | St | File type allow-list; late flag; feedback file private | As expected | PASS | T `test_phase2`, `test_phase5`; F |
| Forum (threads, replies, moderation) | St, staff | Enrolled only; Markdown sanitised | Sanitiser could be bypassed | PASS (fixed S7) | T `test_integrity`, `test_phase3`; F (0 unescaped payloads) |
| Student blog | St | Moderated; length limits | Body was unbounded | PASS (fixed STB-09) | T `test_stabilization`, `test_phase3` |
| Certificates (automatic, paid, verification) | St, public | Issued when eligible; public verification | As expected | PASS | T `test_phase3`, `test_phase5` |
| Notifications, gamification, affiliates | St | Per-user isolation | As expected | PASS | T `test_phase3`, `test_phase4`; F |
| Reviews | St | One per student per course; moderation | As expected | PASS | T `test_phase5`, `test_hardening` |

## 4. Payments (cross-module)

| Feature | Expected | Actual | Result | Evidence |
|---|---|---|---|---|
| Checkout for every product (course, cohort, bundle, event, booking, certificate, subscription) | Order → payment → fulfilment → access → email and notification → affiliate commission | As expected (test gateway) | PASS | T `test_app`, `test_phase5`, `test_phase6` |
| Coupons | Limits safe under concurrency; course restriction kept | A course coupon could silently become site-wide | PASS (fixed STB-11) | T `test_phase3`, `test_stabilization` |
| Stripe webhook | Signature checked; session must match the order (amount, currency, id) | As expected | PASS | T `test_integrity`, `test_app` |
| Reconciliation of lost payments | Paid orders settled by `run-jobs` | As expected (faked gateway) | PASS | T `test_integrity` |
| Admin refund through the gateway | Reachable from Orders, finance roles only, cannot run twice | Was unreachable from the UI | PASS (fixed STB-05) | T `test_stabilization`, `test_integrity` |
| Orders list and finance CSV | Every kind of order is listed and exported | Non-course orders missing | PASS (fixed STB-03, STB-04) | T `test_stabilization` |
| Real Stripe, PayPal, Zoom, SMTP, Mailchimp | Live calls succeed | n/a | **NOT VERIFIED** (no sandbox credentials) | none |

## 5. Administration (by role)

| Area | A | I | TA | CM | S | Evidence |
|---|---|---|---|---|---|---|
| Dashboard, Courses list | ✔ | ✔ | ✔ (own courses) | ✔ | ✔ | R, D, B |
| Course content (curriculum, lessons, quizzes, assignments, extras) | ✔ | ✔ | ✘ | ✔ | ✘ | R, D, F |
| Cohorts and live sessions, Zoom, attendance, recordings | ✔ | ✔ | ✘ | ✘ | ✘ | R, F (STB-02 fixed) |
| Grading, rubrics, quiz results, certificates | ✔ | ✔ | ✔ (own courses) | ✘ | ✘ | R, T (TA scope) |
| Students, notes, enrollments | ✔ | ✔ | ✔ (own courses) | ✘ | ✔ | R, T |
| Orders (view) | ✔ | ✔ | ✘ | ✘ | ✔ | R, D |
| Refunds, finance CSV | ✔ | ✘ | ✘ | ✘ | ✘ | R, D, T (STB-05, STB-06) |
| Community (forum, comments, reviews, testimonials) | ✔ | ✔ | ✔ | ✔ | ✘ | R, F (STB-10 fixed) |
| Marketing (newsletter, sequences, lead magnets, announcements, notices, coupons) | ✔ | ✔ | ✘ | ✘ | ✘ | R, F, B (STB-07 fixed) |
| Analytics | ✔ | ✔ | ✘ | ✘ | ✘ | R |
| Settings, integrations, roles, audit log | ✔ | ✘ | ✘ | ✘ | ✘ | R, T `test_hardening` |

✔ means it works and is offered; ✘ means it's denied by the server (403) **and** not offered in the interface (D: 0 dead ends).

Each role was tested with its own account. Unauthorized access was also attempted through:
- direct URLs (R);
- direct POSTs (R);
- other users' and other courses' IDs (TA scope tests, and ownership checks in `test_phase2`–`test_phase6`);
- replayed requests (CSRF token rotation; single-use reset tokens).

## 6. Background processes

| Job (`flask run-jobs`) | Result | Evidence |
|---|---|---|
| Order reconciliation, subscriptions expiry, event, booking and class reminders, waitlist alerts, drip notices, email sequences, course alerts, deadline alerts, abandoned-cart reminders, commission approval, Mailchimp sync, rate-limit pruning, email delivery with retry | PASS | T `test_phase2`–`test_phase6`, `test_integrity` |
| `flask backup-db` | PASS | T `test_hardening` |
| `/healthz` | PASS | T `test_hardening`; checked live |
