# Regression Test Report: SumanAI Academy

**Date:** 2026-11-29.
**Environment:** Windows 11, Python 3.14, Flask 3, SQLite, Chromium (Playwright).
**Scope of this run:** every check below was executed after the last code change of the stabilization pass.

## 1. Results

| Check | Command or method | Result |
|---|---|---|
| Unit, integration and API tests | `pytest` | **165 passed, 0 failed** (168 s) |
| Lint, including security rules | `ruff check sumanai tests` | **PASS** |
| Static security analysis | `bandit -r sumanai -lll` | **PASS** (0 high severity) |
| Dependency vulnerabilities | `pip-audit -r requirements.txt` | **PASS** (no known vulnerabilities) |
| Migrations on an empty database | `flask init-db`, run twice | **PASS** (0001–0007 applied; second run "Database is up to date") |
| Form fuzzer, all 7 identities | 3,442 pages, 550 distinct forms × 3 input sets | **PASS after fixes**: the final run's 8 errors were all one form (STB-10, then fixed); 0 unescaped payloads; 0 outbound calls |
| Real-browser regression, all 7 identities | 434 page types × 390/768/1280/1440 px | **PASS**: 0 JS exceptions, 0 console errors, 0 failed requests, 0 broken images, 0 overflow, 0 basic accessibility findings, mobile menu opens |
| Dead-end scan, 4 staff roles | every link and form checked against the permission map | **PASS**: 0 (was 21) |
| Live dev server | `/healthz` and key pages | **PASS** |

## 2. Tests added in this pass

These are in `tests/test_stabilization.py`: 10 tests, 13 runs including the parametrized one.

| Test | Defect |
|---|---|
| `test_out_of_range_numbers_are_handled_not_server_errors` | STB-01 |
| `test_invalid_dates_are_form_errors_not_server_errors` | STB-02 |
| `test_orders_page_lists_every_kind_of_order` | STB-03 |
| `test_transactions_export_covers_every_order_and_keeps_its_columns` | STB-04 |
| `test_finance_staff_can_refund_from_the_orders_page_and_others_cannot_see_it` | STB-05 |
| `test_staff_pages_only_offer_actions_the_role_can_use` (× instructor, TA, content manager, support) | STB-06 |
| `test_profile_names_have_the_same_limit_as_registration` | STB-08 |
| `test_student_blog_posts_have_a_maximum_length` | STB-09 |
| `test_testimonial_for_a_missing_course_is_an_error_not_a_crash` | STB-10 |
| `test_course_coupon_never_silently_becomes_site_wide` | STB-11 |

STB-07 is a layout issue, so it's verified by the browser pass and screenshots rather than a unit test.

## 3. Mutation checks: do the tests detect the defects?

I reverted each fix in turn, ran its test, and confirmed the test **failed**. Then I restored the fix.

**This pass:** 16 of 16 caught.
- URL converter, range check, page clamp;
- the session and assignment date guards;
- the orders LEFT JOINs and the export LEFT JOINs;
- the refund button;
- the finance, grading and students permission gates;
- the TA back link;
- the profile name limit, the blog body limit;
- the testimonial course check, the coupon course check.

**Earlier passes:**
- 10 of 10 in the payments pass;
- 2 of 2 in the first audit.

## 4. Regressions found and fixed during the pass

| What | How it was found | Resolution |
|---|---|---|
| A test of my own (`test_production_refuses…`) and the Stripe webhook test failed after the stricter production and webhook rules (previous pass) | Full test run | Updated to realistic inputs: a complete production config, and a webhook carrying `amount_total`/`currency`. The rules themselves were not weakened. |
| First `.row` fix left date fields too narrow to read | Screenshot review | Replaced with the container-responsive row, then re-ran the full browser pass |
| Dead-end detector skipped links with `#fragments` | A TA 403 that the browser saw but the scan didn't | Detector fixed in both the scan and the test; the 1 hidden case fixed; mutation-checked |
| Fuzzer's XSS detector reported false positives | Inspecting the HTML context | Detector tightened to raw tags; 0 real findings |

## 5. Not verified

- Live Stripe, PayPal, Zoom, SMTP and Mailchimp. No sandbox credentials were available; the logic is tested with fakes.
- Firefox and Safari (only Chromium was run).
- Load and concurrency under real traffic. Seat, coupon and refund races are covered by transactions and claims, and by unit tests, not by load.
- A manual screen-reader walkthrough, and a full keyboard-only walkthrough.
- An external DAST or penetration test.
- Deployment to a real HTTPS server.
- Session expiry, by actually waiting 14 days (only the configuration was reviewed).

## 6. How to re-run

```bash
pip install -r requirements-dev.txt
ruff check sumanai tests && bandit -q -r sumanai -lll && pip-audit -r requirements.txt
pytest
```

The fuzzer, browser and dead-end scripts were run from a scratch directory against copies of the database. They are not yet in the repository; see the recommendation in STABILIZATION_MASTER_REPORT.md.
