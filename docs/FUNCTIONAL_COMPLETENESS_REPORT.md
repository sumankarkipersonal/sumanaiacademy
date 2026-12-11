# Functional Completeness Report: SumanAI Academy

**Date:** 2026-11-30.

This report sets out what works, what was broken or missing, and the evidence for each.

**Evidence key:**
- **T:** an automated test (named).
- **B:** a real-browser run on the dev server, with the database and files checked afterwards.
- **C:** the crawler (every reachable page, no errors).

A feature is listed as working only if one of these was actually run.

## 1. Feature inventory

These are grouped by blueprint. The detailed CRUD verification follows in section 3.

| Area | Features | State after this pass |
|---|---|---|
| Public site | Home, catalogue, course page, about, contact, blog, events, coaching, legal pages, certificate verification | Working: C (anonymous, 28 pages × 2 widths) |
| Accounts | Register, log in/out, reset password, change email (verified), change password, profile, **photo** | Working: T, B. Photo was incomplete (§2). |
| Learning | Course overview, lessons, drip, quizzes (timed), assignments, resources, forum, progress, certificates | Working: C (student, 53 pages × 2), T (earlier suites) |
| Commerce | Checkout (Stripe/PayPal/test), bundles, All-Access, coupons, refunds, paid certificates | Working on the test gateway: T. Live gateways not verified. |
| Admin: content | Courses, chapters, lessons, materials, quizzes, assignments, rubrics, thumbnails/SEO, **publish toggle, course deletion** | Working: T, B, C. Deletion was missing (§2). |
| Admin: people | Student search/filter/pagination, student record, notes, roles, TA scope, manual enrollment, unenroll/re-enroll, **account deletion** | Working: T, B, C. Deletion was missing (§2). |
| Admin: live | Cohorts, sessions, Zoom, attendance, events, coaching, waitlist | Working: T, C |
| Admin: community and comms | Forum moderation, comments, reviews, testimonials, announcements, notices, newsletter, sequences | Working: T, C |
| Admin: finance and insights | Orders, refunds, transactions CSV, analytics, coupons, affiliates | Working: T, C. The analytics refresh link was fixed. |
| Admin: settings | Site settings, pages, integrations, audit log, email templates | Working: T, C |

## 2. Broken or missing, now fixed

| ID | Feature | What was wrong | Fix | Evidence |
|---|---|---|---|---|
| UX-01 | Delete a student | Didn't exist. A naive delete would fail on orders or erase history. | Erasure per the Privacy Policy; orders kept and anonymised; blocked while money is in flight | T ×5, B |
| UX-02 | Delete a course | Didn't exist. A naive delete would fail on orders or erase history. | Deletable only while unused; otherwise explained, with unpublish offered | T ×3, B |
| UX-03 | Photo shown across the app | Profile and one admin page only | Shared `avatar()` component in 6 places | T ×2, B |
| UX-04 | Photo fallback | Broken-image icon | Initials underneath; failed images removed | B (code path), T (initials rendered) |
| UX-05 | Photo preview and validation | None before upload | Preview, plus type, size and decode checks in the browser; server checks unchanged | B |
| UX-06 | Remove photo | Inside the upload form, no confirmation | Separate form with a confirmation | T, B |
| UX-07 | Double submission | Possible on every form | Global guard | B (double-click adds exactly one note) |
| UX-08 to 09 | Confirmations | 4 destructive actions unconfirmed | `data-confirm` added | T |
| UX-10 | Publish/unpublish | Edit form only | Direct action with an explanation | T, B |
| UX-12 | Analytics refresh link | URL grew on every click | Built with `url_for` | C (no repeated parameters in the re-crawl) |
| UX-13 | Mobile header and profile | 39 px overflow at 390 px (introduced by UX-03, then fixed) | Name hidden under 600 px; file inputs capped at 100 % | B (sweep 8/8) |
| UX-15 | Course deletion files | Files left on disk (my own bug, caught by tests) | Explicit non-empty check | T |

## 3. CRUD verification

| Resource | Create | Read | Update | Delete |
|---|---|---|---|---|
| **Student** | Register (B) and admin manual enrollment (T) | List with search, filters and pagination; record (C, T) | Profile (T), role (T) | **Erasure** (T, B). Refused for staff, self, open orders, active subscription (T). |
| **Course** | Form (B) | Admin list, manage page, public page (C) | Edit form (T); **publish toggle** (T, B) | **Unused only** (T, B). Used: refused, explained, unpublish offered (T, B). |
| Chapter / lesson / material | T | C | T | T (existing, with confirmation) |
| Quiz | T | C | T | Only without attempts (T, BL-09) |
| Assignment / submission | T | C | Grading (T) | A graded submission can't be replaced (T) |
| Cohort / session | T | C | T | Session cancel/restore with confirmation (T) |
| Enrollment | Purchase or manual (T) | Student record, course students (C) | Unenroll/re-enroll (T) | Via refund or erasure (T) |
| Event / bundle / coaching slot | T | C | T | Kept when orders exist (T, BL-08) |
| Coupon | T | C | Activate/deactivate (T) | Kept when used (T) |
| Announcement / notice / newsletter | T | C | T | T |
| Profile photo | T, B | T, B | T, B | T, B |
| Admin note | T, B | T | n/a | Author or super admin (T) |

## 4. Integration verification

| Integration | Verified how | Not verified |
|---|---|---|
| Database | Migration 0008 applied to the dev database (backup taken first); foreign keys stay on | n/a |
| File storage | Upload, serve (`/media/<name>`), replace and delete, checked on disk (T, B) | External storage providers: none configured |
| Sessions | Ended after erasure (T); role change applies on the next request (T, earlier) | n/a |
| Audit log | `students.delete_account` and `admin.course_delete` are recorded (T) | n/a |
| Email | Outbox writes (earlier suites) | Live delivery |
| Payments | Test gateway end to end (earlier suites) | Live Stripe/PayPal |
| Security policy | Photo preview works under the existing CSP; no CSP change was needed | n/a |

## 5. Final test results

The commands run, and their results, are recorded in [UX_CHANGELOG.md](UX_CHANGELOG.md) under "Verification". Summary:
- **Full automated suite:** see the changelog (run after the last change).
- **New tests:** `tests/test_ux_workflows.py`, 14 tests, all passing.
- **Real-browser workflow run:** 18/18 workflow checks passed, plus 8/8 responsive checks, with 0 console errors.
- **Crawl:** 544 page loads; 0 HTTP errors, 0 overflow, 0 broken images, 0 script errors, 0 unnamed controls. The only flags were two ZIP downloads, which are expected.

Passing tests don't prove everything works. The open items are listed in [UX_WORKFLOW_AUDIT.md](UX_WORKFLOW_AUDIT.md) §5.
