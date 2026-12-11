# Stabilization Master Report: SumanAI Academy

**Date:** 2026-11-29.
**Scope:** the whole application (Phases 1–6 plus two earlier review passes). No new features were added.

**Companion documents:**
- [DEFECT_REGISTER.md](DEFECT_REGISTER.md)
- [FEATURE_VERIFICATION_MATRIX.md](FEATURE_VERIFICATION_MATRIX.md)
- [REGRESSION_TEST_REPORT.md](REGRESSION_TEST_REPORT.md)
- [UI_CONSISTENCY_REPORT.md](UI_CONSISTENCY_REPORT.md)
- [SECURITY_REVALIDATION_REPORT.md](SECURITY_REVALIDATION_REPORT.md)

## 1. Overall health

The application is **functionally stable for all verified journeys**.
- 13 defects were found in this pass and 12 fixed. The one left open (STB-13) is Low and accepted. No Critical or High issue remains open.
- 165 automated tests pass, every one of this pass's 16 fixes was mutation-checked, and a 434-page-type browser pass at 4 widths found nothing.

**It is not yet production-ready.** The payment, video and email integrations have never run against real provider accounts, and no deployment to a real server has been rehearsed (section 7).

## 2. How the actual state was established

I didn't trust earlier reports, including my own. Each verification method found issues the earlier ones had missed:

| Method | What it covered | What it found |
|---|---|---|
| Route inventory from the live app | 227 routes, 34 blueprints, 68 tables, 109 templates | Basis for the feature matrix |
| **Form fuzzer** | Each of the 6 roles plus anonymous crawled the app (3,442 pages) and submitted every distinct form (550) with realistic, empty and hostile values. Outbound calls were blocked. | STB-01, -02, -10; the "realistic submission rejected" leads that became STB-06 and N-2 |
| **Dead-end scan** | Every admin link and form checked against the role's permissions | STB-06: 21 dead ends |
| **Data reconciliation** | List pages and exports compared with database counts | STB-03, -04: 21 of 43 orders invisible |
| **Real-browser pass** (Chromium) | 434 page types × 1440/1280/768/390 px: console, network, JS exceptions, images, overflow, accessibility basics, mobile menu | STB-07; and the TA back link that exposed a blind spot in my own scan |
| Reading the code where symptoms pointed | Refund flow, validation patterns | STB-05: refund built but unreachable; STB-11: coupon scope widening |

## 3. Feature inventory

The inventory comes from the running app. The full per-feature table, with roles, expected and actual behaviour and evidence, is in [FEATURE_VERIFICATION_MATRIX.md](FEATURE_VERIFICATION_MATRIX.md).

| Area | Blueprints | Routes (GET / POST) |
|---|---|---|
| Public site and content | public, site, blog, events, coaching, shop, subscriptions, growth, marketing, tracking, pwa | 54 / 35 |
| Accounts and student area | auth, account, student, notifications, gamification, affiliates, myblog | 18 / 16 |
| Learning | learn, forum, certificates, reviews, waitlist | 16 / 20 |
| Payments | payments, (enrollment, coupons: logic only) | 4 / 5 |
| Administration | admin, admin_lms, admin_community, content_tools, content_uploads, grading_tools, live_tools, students, analytics | 47 / 65 |
| Infrastructure | `/healthz`, CLI (`init-db`, `run-jobs`, `backup-db`, `create-admin`) | 1 / 0 |

## 4. Defect statistics (this pass)

| | Critical | High | Medium | Low | Total |
|---|---|---|---|---|---|
| Found | 0 | 4 | 6 | 3 | 13 |
| Fixed and verified | 0 | 4 | 6 | 2 | 12 |
| Open | 0 | 0 | 0 | 1 (accepted) | 1 |

**The High defects:**
- **STB-01:** unauthenticated requests could cause 500s with out-of-range numbers.
- **STB-03:** the Orders page hid subscriptions, bundles, events and bookings.
- **STB-04:** the finance export omitted the same orders.
- **STB-05:** gateway refunds were built but unreachable from any page, so "Mark refunded" removed access without returning money.

**The pattern behind these defects:** most were *inconsistencies*, not missing code.
- One form validated dates and the next didn't.
- One query used LEFT JOIN and the next used INNER JOIN.
- Registration limited names, but profile editing didn't.

Where a pattern repeated, the fix was made once, centrally:
- a bounded int parser and URL converter;
- one SQL definition of an order;
- one shared name limit;
- one container-responsive form row.

That way the next page added inherits the fix.

**Investigated and closed as not defects:** 5 leads (N-1 to N-5 in the register), each with its evidence.

## 5. Quality gates

| Gate | Status | Evidence |
|---|---|---|
| 1. Architecture understood | **PASSED** | Route inventory; [CODEBASE_STRUCTURE.md](CODEBASE_STRUCTURE.md) |
| 2. Complete feature inventory | **PASSED** | Feature matrix (generated from the route map) |
| 3. Defects reproduced and documented | **PASSED** | Defect register: reproduction steps, root cause, fix, test, result for each |
| 4. Critical and High defects resolved | **PASSED** | 0 open; all fixed with mutation-checked tests |
| 5. Functional workflows verified | **PASSED, with exceptions** | 165 tests; the fuzzer; live integrations **NOT VERIFIED** |
| 6. Cross-module integrations | **PASSED, with exceptions** | Checkout → fulfilment → access → email → notifications → commission → refund → reports, tested across modules. Real external services **NOT VERIFIED**. |
| 7. UI and navigation consistency | **PASSED** | Browser pass 0 findings; dead-end scan 0; Firefox and Safari **NOT VERIFIED** |
| 8. Role and permission boundaries | **PASSED** | Role × route matrix; per-role fuzzing; TA scope tests; dead-end tests |
| 9. Security checks | **PASSED** | Revalidation report; 0 Critical or High open |
| 10. Regression suite | **PASSED** | 165/165; ruff, bandit and pip-audit clean |
| 11. Production build and deployment checks | **PARTIAL** | No build step (server-rendered). Migrations are verified on an empty database and are idempotent, and the startup guards are tested. **Blocker:** no real server or HTTPS environment was available, so the deployment guide hasn't been run end to end. |

## 6. Changes made in this pass

**Code:**
- **`db.py`:** `sql_int`, `page_arg`.
- **`__init__.py`:** `SqliteIntConverter`.
- **`type=int` replaced by `sql_int`** in 16 modules.
- **Date guards:** `admin.py` (sessions, cohort deadline), `admin_lms.py` (assignments).
- **`enrollment.py`:** `ORDER_ITEM_JOINS`, `ORDER_ITEM_NAME`, `ORDER_TYPE`. Used by the admin orders list and by `analytics.transactions_csv`.
- **`reviews.py`, `admin_community.py`:** missing-course handling.
- **`auth.py` / `student.py`:** the shared `MAX_NAME`.
- **`community.py`:** `MAX_POST_BODY`.

**Templates:**
- `orders.html` (Refund button, Item column, finance gate);
- `course_manage.html`, `course_students.html`, `student_detail.html`, `quiz_results.html`, `quiz_manage.html`, `submissions.html`, `rubric.html`, `comments.html`, `reviews.html`, `analytics.html` (permission gates);
- `coupon_form.html` (field error).

**CSS:** the container-responsive `.row`.

**Tests:** `tests/test_stabilization.py`, 10 tests, 13 runs.

**Kept as it was:** no features were removed, no database migration was needed, and no external contract changed (the CSV columns are identical).

## 7. Remaining risks and blockers

**External authorization or credentials needed:**
1. **Sandbox credentials** for Stripe, PayPal, Zoom, SMTP and Mailchimp, to run each integration end to end.
2. **A staging server with HTTPS**, to run the deployment guide, reverse-proxy IP handling, HSTS and an OWASP ZAP baseline scan.
3. **Decision on MFA** for staff accounts.
4. **Commit approval.** All work since Phase 4 is uncommitted on branch `phase-5`.

**Accepted or open (Low):**
- STB-13: staff field lengths.
- The 145 inline styles and the CSP's `'unsafe-inline'` for styles.
- No dark mode.
- No notification to the old address on an email change.
- The quiz-attempt race.

**Not verified:**
- Firefox and Safari.
- Load testing.
- A screen-reader walkthrough.
- A keyboard-only walkthrough.

**Recommendation:** move the fuzzer, browser-pass and dead-end-scan scripts into the repository (e.g. `tools/qa/`) and run them in CI. They found more than the unit tests did. They are currently in a scratch directory and weren't added, because that would be new tooling beyond stabilization scope.
