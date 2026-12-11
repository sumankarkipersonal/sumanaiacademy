# Workflow Integrity Tests: SumanAI Academy

**Date:** 2026-11-30.

This document has three parts:
- the lifecycle of each business entity, taken from the code and schema;
- the transitions the system allows and refuses;
- the scenario tests that check them end to end.

**Key:**
- **T:** an automated test in `tests/`, run on every change.
- **S:** a scenario run against a throwaway database during this audit (the reproduction script). Each was re-run after the fix.

## 1. Entity lifecycles

### Course
`is_published` 0 → 1, and back. There is no delete.

| Rule | Where it's enforced | Evidence |
|---|---|---|
| Unpublished courses are hidden from the catalogue and the course page, except for `content` staff | `public.course_detail`, list queries | T `test_app` |
| No checkout, waitlist or enrollment for unpublished courses | `payments.enroll*`, `waitlist.join_cohort` (**fixed, BL-10**) | T `test_waitlist_is_for_published_courses_and_students_without_a_seat` |
| Students already enrolled keep access after unpublishing (assumed: a purchase is access) | `lms.can_access_course` | Ambiguity A-2 |

### Cohort
`draft` → `open` → `waitlist` / `closed`. Availability is derived from these states: `open`, `full`, `waitlist`, `deadline_passed`, `started`, `closed`.

| Rule | Where it's enforced | Evidence |
|---|---|---|
| Only `open` with seats, before the start and the deadline, can be bought | `enrollment.cohort_availability`, re-checked at fulfilment (`_cohort_has_seat`) | T `test_app`, `test_phase2` |
| A full cohort stays full: manual add needs an explicit override, and **re-enroll respects capacity** | `admin.enrollment_add`, `admin.enrollment_toggle` (**fixed, BL-07**) | T `test_re_enrolling_respects_capacity_and_becomes_complimentary` |

### Enrollment
`(none)` → `active` → `cancelled` → `active` (re-enroll). There is at most one row per student per cohort or self-paced course (unique indexes).

| Transition | Allowed by | Refused when | Evidence |
|---|---|---|---|
| → active (purchase) | Paid order fulfilment | Staff account (**BL-02**); already active from another paid order, so it's flagged for refund (**BL-11**); no seat (`refund_required`) | T `test_staff_cannot_purchase_or_join_as_learners`, `test_a_second_payment_for_the_same_thing_is_flagged_for_refund_not_kept` |
| → active (manual, complimentary) | `students` staff | Staff account (**BL-03**); already active; full cohort without override | T `test_manual_enrollment_accepts_students_and_refuses_staff_accounts` |
| active → cancelled (unenroll) | `students` staff, for cohort **and self-paced** enrollments | n/a | T `test_self_paced_enrollments_can_be_unenrolled_and_re_enrolled` (was a 500 and not offered, **BL-06**) |
| active → cancelled (refund) | `apply_refund` | **Kept** when another paid order also grants it, and re-pointed to that order (**BL-04**) | T `test_refund_keeps_access_that_another_paid_order_covers` |
| cancelled → active (re-enroll) | `students` staff | Staff account; full cohort. It becomes `source = manual`, because the original order may have been refunded. | T `test_re_enrolling_respects_capacity_and_becomes_complimentary` |

### Order
`pending` → `paid` | `failed` | `refund_required` → `refunded`.

| Rule | Where it's enforced | Evidence |
|---|---|---|
| Price, discount and currency come from the database; the client can't set them | `payments.checkout` | T `test_app`, `test_phase3` |
| Paid only after the gateway confirms it; webhook signature and session/amount match | `fulfil_order`, `stripe_session_matches`, `PayPalGateway._completed` | T `test_integrity` |
| Fulfilment is idempotent; a `failed` order with a confirmed payment is still honoured | `fulfil_order` | T `test_integrity` |
| **A second payment for something already owned → `refund_required` (reason: duplicate)**, with an email to support | `enrollment._deliver`, `_paid_elsewhere` (**BL-11**) | T: two tests (course, All-Access) |
| Refund: finance staff only, gateway call claimed once (`refunding:` claim) | `payments.admin_refund` | T `test_integrity`, `test_stabilization` |
| **Orders are never deleted** with their event, bundle or coaching slot | `events.admin_delete`, `shop.admin_bundle_delete`, `coaching.admin_slot_action` (**BL-08**) | T `test_records_with_orders_are_kept` × 4 statuses |

### Quiz attempt, submission, lesson progress
Created only by the student, in a course they can access, after the drip lock.

| Rule | Where it's enforced | Evidence |
|---|---|---|
| Staff create none of these (staff preview) | `learn.*` via `refuse_staff_participation` / `learner_required` (**BL-01**) | T `test_staff_preview_the_course_player_but_record_no_learning_activity` × 4 roles |
| Attempts limited by `max_attempts`; timed quizzes are server-timed | `learn.quiz` | T `test_phase2`, `test_phase5` |
| A graded submission can't be replaced | `learn.assignment` | T `test_phase2` |
| **A quiz with attempts can't be deleted** (unpublish it instead) | `admin_lms.quiz_delete` (**BL-09**) | T `test_a_quiz_students_have_taken_cannot_be_deleted_but_an_unused_one_can` |
| Always the caller's own records; a `user_id` in the form is ignored | `g.user["id"]` in every write | T `test_a_learner_cannot_see_or_change_another_learners_records` |

### Certificate
Not eligible → eligible (all lessons, all published quizzes passed, all published assignments graded) → issued → (revoked).

| Rule | Where it's enforced | Evidence |
|---|---|---|
| Claimed only by an eligible **student** with access | `certificates.claim` (**BL-01**) | T (staff test above), `test_phase3` |
| The paid-certificate checkout can't charge twice (an existing certificate means a duplicate) | `_deliver` (**BL-11**) | Code review; same path as the course duplicate test |
| The "Eligible" list shows **current** students only | `certificates.eligible_users` (**BL-12**) | T `test_only_current_students_are_listed_as_certificate_eligible` |
| Refunding a paid certificate deletes it | `apply_refund` | T `test_phase5` |

### Subscription (All-Access)
`active` → `cancelled` (runs to period end) → `expired`.

| Rule | Where it's enforced | Evidence |
|---|---|---|
| One active subscription: checkout refuses, and **fulfilment flags a second payment** | `shop.subscribe`, `_deliver` (**BL-11**) | T `test_a_second_all_access_payment_is_flagged_for_refund` |

### Waitlist, event registration, booking
Unique per student. Paid ones follow the order rules above.

| Rule | Where it's enforced | Evidence |
|---|---|---|
| Nobody waits for a seat they already hold | `waitlist.join_cohort` (**BL-10**) | T `test_waitlist_is_for_published_courses_and_students_without_a_seat` |
| A slot with bookings can't be deleted; with orders it's kept and cancelled instead (was a 500) | `coaching.admin_slot_action` (**BL-08**) | T `test_records_with_orders_are_kept` |

## 2. End-to-end scenarios

| # | Scenario | Steps executed | Result | Evidence |
|---|---|---|---|---|
| 1 | **Administrator manages a course** | Log in → dashboard → create and edit a course → chapters, lessons, quiz → publish → view students and progress → open the course page (**staff view**, no Enroll) → *Preview course content* (banner; Mark complete, quiz submit and upload replaced) → try Mark complete by POST → nothing recorded | PASS | T `test_staff_*` tests; `test_phase2`/`test_phase5` (authoring); S BL-1 |
| 2 | **Learner enrolls** | Register → browse → course page → Enroll → test gateway pays → enrollment stored with the order → course in My courses → lessons complete → progress linked to this learner only | PASS | T `test_students_can_purchase_and_join`, `test_students_record_learning_activity`, `test_app` |
| 3 | **Unauthorized access attempts** | Learner opens `/admin/`, POSTs a role change for themselves, sends `role=admin` in the profile form, opens another learner's quiz attempt, order and admin record, posts lesson completion with another `user_id` | All refused (403/404) or ignored | T `test_role_changes_*`, `test_a_learner_cannot_see_or_change_another_learners_records`, `test_every_admin_route_enforces_role_permissions` |
| 4 | **Invalid enrollment** | Unpublished course or cohort; enroll twice (checkout refuses; a second paid tab is flagged); full cohort; waitlist while seated; staff account as student | All refused | T `test_app`, `test_phase2`, BL tests |
| 5 | **Role change** | Student session → promoted to instructor (same session reaches `/admin/` at once; learner actions now refused) → demoted (403 at once; learner again) | PASS | T `test_role_changes_apply_on_the_next_request_and_cannot_be_self_assigned` |
| 6 | **Refund across products** | Course bought, then a bundle with it → refund the bundle → course kept (re-pointed) and the other bundle item cancelled → refund the course → cancelled | PASS | T `test_refund_keeps_access_that_another_paid_order_covers` |
| 7 | **Two tabs, two payments** | Two checkouts for one course, both paid → one enrollment, second order `refund_required`, support emailed with the reason | PASS | T `test_a_second_payment_for_the_same_thing_is_flagged_for_refund_not_kept` |
| 8 | **Catalogue cleanup** | Delete an event, bundle or slot that has pending, failed, refund-required or refunded orders → kept (or unpublished); records without orders delete normally | PASS | T `test_records_with_orders_are_kept`, `test_records_without_orders_can_still_be_deleted` |
| 9 | **Support inspects a learner** | Open the learner record → audit log entry `students.detail`; export the CSV → audited | PASS | T `test_viewing_a_learner_record_and_exports_are_audited` |

## 3. Mutation check

Each fix was reverted in turn and the business-logic tests were re-run. The result is in [BUSINESS_LOGIC_AUDIT.md](BUSINESS_LOGIC_AUDIT.md) §4.
