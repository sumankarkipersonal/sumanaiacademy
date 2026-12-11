# Defect Register: SumanAI Academy

**Date:** 2026-11-29.

This register lists every issue found during stabilization, and every lead that was investigated and closed without a code change. Earlier review passes have their own registers: the first audit (H1–H3, M1–M12, L1–L9) is in [SOFTWARE_AUDIT_REPORT.md](SOFTWARE_AUDIT_REPORT.md), and the payments and sanitising pass (S1–S9) is in section 11 of [SECURITY_AUDIT_REPORT.md](SECURITY_AUDIT_REPORT.md). All of those are fixed and their tests still pass.

**How defects were found.** I did not rely on code reading alone.
- **Form fuzzer.** Signed in as each of the 6 roles and as an anonymous visitor, crawled 3,442 pages, and submitted each of 550 distinct forms 3 ways: realistic values, empty values and hostile values.
- **Real-browser pass.** 434 page types, each at 4 widths.
- **Dead-end scan.** Matched every link and form against the permission map.
- **Data checks.** Compared list pages and exports against the database.

**How each defect was handled.** Every defect was reproduced before it was fixed. Every fix has a regression test, and every regression test was mutation-checked: I reverted the fix and confirmed the test failed.

**Severity scale:**
- **Critical:** core function down, a serious security hole or data loss.
- **High:** important function broken, or substantial impact on users or the business.
- **Medium:** inconsistent behaviour or a significant usability problem.
- **Low:** minor.

## Summary

| Severity | Found | Fixed | Open |
|---|---|---|---|
| Critical | 0 | 0 | 0 |
| High | 4 | 4 | 0 |
| Medium | 6 | 6 | 0 |
| Low | 3 | 2 | 1 (STB-13, accepted) |
| Investigated, not a defect | 5 | n/a | n/a |

## Defects

### STB-01: Out-of-range numbers crash pages and forms (500), including a public page
- **Severity:** High. Anyone can trigger it without an account, it produces 500 noise in monitoring, and it also hit admin forms.
- **Module:** request parsing, all blueprints.
- **Reproduce:**
  - `GET /blog/?page=99999999999999999999999` (anonymous).
  - `GET /learn/<course>/lessons/99999999999999999999999`.
  - Admin → Testimonials, with Position = `99999999999999999999999`.
- **Expected:** the first page, a 404, or a form error.
- **Actual:** HTTP 500, with `OverflowError: Python int too large to convert to SQLite INTEGER`.
- **Root cause:** request values were parsed with plain `int` (`type=int`, which appears 36 times, plus `_int()`), and Werkzeug's `<int:…>` URL converter accepts any length. SQLite stores at most 64-bit integers. Separately, `(page - 1) * PAGE_SIZE` overflows even for page numbers inside that range.
- **Fix:** applied once for each input channel.
  1. `SqliteIntConverter`, registered as the app's `int` converter, caps path IDs, so an out-of-range ID gets a 404.
  2. `db.sql_int` replaces every `type=int` and the `_int()` helper. It behaves like `int` but rejects values outside the range, so the field falls back to its default.
  3. `db.page_arg()` clamps page numbers to 1–10,000. It replaces 4 copies of the same pagination code.
- **Regression test:** `test_out_of_range_numbers_are_handled_not_server_errors`.
- **Verification:** **PASS**. 3 mutations were caught (converter, range check, page clamp). The fuzzer re-run found 0 overflow errors.

### STB-02: Invalid date-times crash three admin forms (500)
- **Severity:** Medium.
- **Module:**
  - Live sessions (create and edit).
  - Assignments (create and edit).
  - Cohort enrollment deadline (same flaw, not reached by the fuzzer).
- **Reproduce:** submit a session with start time `yesterday`, or a tampered or garbled `datetime-local` value.
- **Expected:** a form error.
- **Actual:** HTTP 500, with `ValueError: Invalid isoformat string`.
- **Root cause:** validation was inconsistent. Four of the seven callers of `local_input_to_utc_iso` caught `ValueError`; these three didn't.
- **Fix:** the three call sites now follow the existing pattern and return a form error next to the field.
- **Regression test:** `test_invalid_dates_are_form_errors_not_server_errors`.
- **Verification:** **PASS**. 2 mutations were caught.

### STB-03: Admin Orders page hides every non-course order
- **Severity:** High. A data-visibility defect: admins couldn't see or act on those orders.
- **Module:** Admin → Orders.
- **Reproduce:** buy an All-Access subscription, a bundle, an event ticket or a coaching session, then open Admin → Orders.
- **Expected:** every order is listed.
- **Actual:** none of those orders appear. In the QA data, 21 of 43 orders were missing.
- **Root cause:** `JOIN courses c ON c.id = o.course_id` was an INNER JOIN, and those orders have no `course_id`.
- **Fix:** `enrollment.ORDER_ITEM_JOINS` and `ORDER_ITEM_NAME`, a single SQL definition of what an order is, mirroring `describe_order()`. It uses LEFT JOINs to every product table. The column is now "Item", with names like "Starter bundle", "1-on-1 coaching (2026-12-01)" and "All-Access (monthly)".
- **Regression test:** `test_orders_page_lists_every_kind_of_order`.
- **Verification:** **PASS**. The mutation was caught.

### STB-04: Finance export (`transactions.csv`) omits the same orders
- **Severity:** High. Financial reporting was incomplete, so the export's totals couldn't reconcile with the analytics revenue figures.
- **Module:** Analytics → Transactions CSV.
- **Root cause:** the same INNER JOIN as STB-03.
- **Fix:** uses the shared definition. **The CSV columns are unchanged**, so existing spreadsheets keep working. For non-course orders, `course` holds the product name, and `type` now also reports `bundle`, `event`, `booking`, `subscription` or `certificate`.
- **Regression test:** `test_transactions_export_covers_every_order_and_keeps_its_columns`. It checks the exact header, every order kind and the sum.
- **Verification:** **PASS**. The mutation was caught.

### STB-05: Gateway refunds are built but no page offers them
- **Severity:** High. This is incomplete business logic.
- **Module:** Orders and refunds.
- **Reproduce:** Admin → Orders → a paid order. The only action is "Mark refunded". It removes the student's access **without returning any money**, and its confirmation tells the admin to refund by hand in the payment provider's dashboard.
- **Expected:** a refund through Stripe or PayPal from the order, as the README describes ("refunds through the gateway API … refund in Orders").
- **Root cause:** Phase 5 added `POST /admin/orders/<id>/refund` (`payments.admin_refund`) but never linked it from any template. This is not a regression; the template has been unchanged since the last commit.
- **Fix:** a **Refund** button on each paid order. It's shown only to roles with the `finance` permission, and its confirmation states the amount, student and gateway. "Mark refunded (manual)" stays as the fallback for refunds made outside the site.
- **Regression test:** `test_finance_staff_can_refund_from_the_orders_page_and_others_cannot_see_it`. It refunds end to end and checks that instructors and support see neither action.
- **Verification:** **PASS**. The mutation was caught.

### STB-06: Staff pages offer actions the role can't use (21 dead ends ending in "Access denied")
- **Severity:** Medium. Broken journeys and an inconsistent experience. Not a security problem: the server refused every one.
- **Module:** admin templates.
- **Reproduce:** sign in as support, open Orders and click "Mark refunded": you get a 403.
- **Found by:** a crawl of every admin page for each role, matching every link and form against `permissions.permission_for`. The fuzzer showed only 4 of them; the scan found 20. One more (the TA "← Course" back link) surfaced after I fixed a blind spot in the scan, which had been skipping links containing `#fragment`.
- **Dead ends by role:**

  | Role | Actions they were offered but couldn't use |
  |---|---|
  | Instructor | Mark refunded; finance CSV; community settings link |
  | Support | Mark refunded; finance CSV; issue certificate; grade or open quiz attempts; course page links |
  | Content manager | Cohort management; enrollments; course students; quiz results; submissions; rubric; community settings |
  | TA | Course page back links (submissions, rubric, students); quiz editor link; community settings link |

- **Fix:** each action is wrapped in `can('<permission>')`. The permission map stays the single source of truth. Where a back link was gated, the role gets a link it *can* open, such as "← Courses".
- **Regression test:** `test_staff_pages_only_offer_actions_the_role_can_use`, run once for each of the 4 staff roles. It crawls the pages and keeps links that have fragments.
- **Verification:** **PASS**. The scan found 0 dead ends, and 4 mutations were caught, including the TA back link.

### STB-07: Admin forms overflow sideways at desktop widths
- **Severity:** Medium. It's a UI layout problem.
- **Module:** the design system's `.row` component, as on the Site notices page.
- **Reproduce:** at 1280 or 1440 px, Admin → Site notices. The "Show until" field sticks out of its card and the page scrolls sideways (1,556 px wide at 1440). Phones and tablets were fine because the row stacks below 640 px.
- **Root cause:** `.row` was `grid-template-columns: 1fr 1fr`, which means `minmax(auto, 1fr)`. A column couldn't shrink below a `datetime-local` input's built-in width, which is about 241 px, inside a 340 px side card.
- **First fix, rejected after a screenshot:** `minmax(0, 1fr)` removed the overflow but left date fields too narrow to show the time.
- **Final fix:** `.row` now responds to the width of its container. Fields sit side by side when each gets at least 14rem, otherwise they stack, and there are never more than 2 columns.
- **Verification:**
  - The page measured 1440/1440 and 1280/1280 wide.
  - Before and after screenshots of the narrow form (Site notices) and a wide form (Edit cohort).
  - The full browser regression pass (434 page types × 4 widths) found 0 overflow.

### STB-08: Profile edit has no name length limit, though registration does
- **Severity:** Medium. Validation was inconsistent, and names appear on certificates, in emails, in the forum and in admin lists.
- **Fix:** both forms share `auth.MAX_NAME = 60`.
- **Regression test:** `test_profile_names_have_the_same_limit_as_registration`.
- **Verification:** **PASS**. The mutation was caught.

### STB-09: Student blog post body has no maximum length
- **Severity:** Low. Forum posts allow 20,000 characters, but blog posts had no limit at all.
- **Fix:** `community.MAX_POST_BODY = 50_000`, with a form error.
- **Regression test:** `test_student_blog_posts_have_a_maximum_length`.
- **Verification:** **PASS**. The mutation was caught.

### STB-10: Testimonial for a course that no longer exists crashes (500)
- **Severity:** Medium.
- **Reproduce:** the course is deleted while the form is open, or the dropdown value is tampered with.
- **Root cause:** the `course_id` value was inserted unchecked and hit the foreign key: `IntegrityError: FOREIGN KEY constraint failed`. It was hidden behind STB-01 until that was fixed.
- **Fix:** checks that the course exists and shows a form error if not.
- **Regression test:** `test_testimonial_for_a_missing_course_is_an_error_not_a_crash`.
- **Verification:** **PASS**. The mutation was caught.

### STB-11: Coupon for a course that no longer exists silently becomes site-wide
- **Severity:** Medium. A data-integrity defect.
- **Reproduce:** create a coupon restricted to a course that has since been deleted (or a tampered value).
- **Actual:** the course restriction was dropped silently, so the discount applied to **every** product.
- **Fix:** a form error is now shown next to the field. The coupon form also lacked any error display for this field, which is now added.
- **Regression test:** `test_course_coupon_never_silently_becomes_site_wide`.
- **Verification:** **PASS**. The mutation was caught.

### STB-12: A quiz attached to an unreleased lesson can be opened early
- **Status:** fixed in the previous pass (S8) and re-verified here. It's listed so the register is complete.

### STB-13: Staff-only text fields accept very long values
- **Severity:** Low.
- **Module:** admin forms, such as the blog category.
- **Actual:** a 12,000-character category was stored and shown in full.
- **Status:** **open and accepted.** Only trusted staff can write these fields, nothing crashes and the output is escaped. Fixing it means touching about 40 admin fields one by one, for little risk reduction.
- **Recommendation:** add `maxlength` and server-side truncation as forms are next edited.

## Investigated and closed (not defects)

| ID | Lead | Finding |
|---|---|---|
| N-1 | The fuzzer reported "payload reflected" on 260 pages | It was my detector's fault: it matched the substring `onerror=alert(2)` *inside escaped text*. A precise re-scan of 5,477 pages for raw `<script>`/`<img onerror>` found **0**. Output escaping holds everywhere. |
| N-2 | Change-email form returned 400 for every role | It works on its own (302). The 400 only occurs when it's submitted from a page loaded *before* a password change, because the password change rotates the session and its CSRF token by design. The message says "Your form session expired. Please go back, refresh and try again." |
| N-3 | Lesson and question delete returned 404 during fuzzing | The fuzzer had already deleted those records (or their parent). On clean data, delete returns 302, and deleting again correctly returns 404. |
| N-4 | `/events/` returned 404 in the browser pass | The route is `/events`, which is what the site menu links to. My script's start URL was wrong. |
| N-5 | 74 files show CRLF line endings | Expected: the repository has `core.autocrlf=true`, the index holds LF, and commits are normalised. |
