# Business Logic Audit: SumanAI Academy

**Date:** 2026-11-30.

**Scope:** this audit looks for behaviour that runs without error but is wrong for the business:
- who may do what;
- valid state changes;
- ownership;
- money;
- consistency between modules.

**Companion documents:**
- [ROLE_PERMISSION_MATRIX.md](ROLE_PERMISSION_MATRIX.md)
- [WORKFLOW_INTEGRITY_TESTS.md](WORKFLOW_INTEGRITY_TESTS.md)

**Method:**
1. Derived intended behaviour from the README, the role definitions in `permissions.py`, the schema (68 tables, foreign keys, unique indexes) and the existing user journeys.
2. Read every write path and access check.
3. **Reproduced every suspected defect** with a script against a throwaway database before changing code. All 12 suspicions reproduced; 3 more were found during the fixes.
4. Fixed root causes in the domain or backend layer first, then the interface.
5. Added positive and negative tests, and mutation-checked them (§4).

No real customer data was used; tests run on temporary databases.

## 1. Domain model

**People and roles:**
- **User**: one role, one of `student`, `admin`, `instructor`, `ta`, `content_manager`, `support`.
  - Owns: enrollments, orders, lesson progress, learning time, quiz attempts, submissions, certificates, reviews, forum and blog posts, bookings, event registrations, waitlist entries, a subscription, an affiliate account, notifications.
- **Staff course assignment** (`staff_courses`): limits a TA to particular courses.

**Courses and their contents:**
- **Course**: `self_paced` or `cohort`; published or not. Contains:
  - chapters → lessons (with resources, drip release);
  - quizzes (→ questions);
  - assignments (→ rubric criteria);
  - materials.
- **Cohort**: a scheduled run of a cohort course. It has a capacity, a state and live sessions with attendance.

**Access and learning:**
- **Enrollment**: student × course (× cohort). It is `active` or `cancelled`, and its source is `purchase` or `manual`, with the order that granted it.
- **Quiz attempt**, **Submission** (graded with rubric scores), **Lesson progress**, **Certificate** (issued automatically, by an admin, or by a paid order).

**Products and money:**
- **Order**: one product, one of course or cohort, bundle, event, booking, certificate, subscription. It records price, discount, coupon, affiliate, gateway references and status.
- **Commissions** are attached to orders.
- **Bundle** → bundle items (course or cohort); **Event** → registrations; **Coaching offering** → slots → bookings; **Subscription** (All-Access, covers self-paced courses in the plan); **Coupon**.

**Records and communication:**
- **Audit log**: staff writes in `/admin`, and now sensitive reads.
- **Notifications** and the **email outbox**.

**Key relationships:**
- Access to a course = an active enrollment **or** All-Access coverage (self-paced, in the plan).
- *Teaching* access (`can_teach`) lets staff view a course. As of this audit it **does not make them a learner**.

## 2. Defect register

**Severity scale:**
- **High:** money, entitlement or role integrity.
- **Medium:** wrong records or irreversible mistakes.
- **Low:** misleading information, or a gap in a control.

### BL-01 (High): Staff took part in courses as learners

| | |
|---|---|
| **Requirement** | Staff manage courses; students learn. Managing a course must not create learner records (the README describes admin as the instructor; the leaderboard and analytics already count `role = 'student'` only). |
| **Existing implementation** | `lms.can_access_course` returns true for teaching staff (`can_teach`). Every player action relies only on that check. |
| **Contradiction** | "May view the content" was treated as "is a student". Analytics, leaderboards and student counts exclude staff, but the progress, attempts and certificates tables did not. |
| **Affected** | Admin, instructor, TA and content manager. Modules: learn, certificates, analytics, grading queues. |
| **Expected** | Staff preview content; nothing is recorded. |
| **Actual (reproduced)** | An admin's lesson completion and quiz attempt were stored. An admin could also upload submissions, which then appeared in grading queues, log learning time and **claim a certificate of completion**. |
| **Root cause** | No concept of learner participation separate from read access. |
| **Security implications** | A staff account could hold certificates it never earned (they verify publicly), and analytics and grading were polluted. |
| **Fix** | `permissions.is_learner` is the single rule. `security.refuse_staff_participation` / `learner_required` apply it to: lesson complete, heartbeat (no-op), quiz POST, assignment POST, certificate claim. The player shows a **staff preview** banner, and its controls are replaced by explanations. |
| **Tests** | `test_staff_preview_the_course_player_but_record_no_learning_activity` (× 4 roles) and the positive `test_students_record_learning_activity` |
| **Verification** | PASS; reproduction re-run shows nothing recorded |

### BL-02 (High): Staff could buy, enroll, register, book, subscribe, join waitlists and review

| | |
|---|---|
| **Existing** | Purchase and participation views only had `@login_required`; `payments.checkout` had no domain check. |
| **Actual (reproduced)** | An admin bought a course through the test gateway and was enrolled; the course page offered staff "Enroll Now". |
| **Root cause** | As BL-01. The rule existed nowhere, so the interface couldn't reflect it either. |
| **Fix** | `@learner_required` on: cohort enroll, self-paced enroll, bundle buy, subscribe, event register, coaching book, waitlist join, review. `checkout()` itself aborts 403 for non-learners (defence in depth for future views). Course, event, coaching, bundle and pricing pages show staff a **staff view** (Preview course content / Manage course / Manage cohort / See attendees) instead of buy buttons. |
| **Tests** | `test_staff_cannot_purchase_or_join_as_learners` (× 5 roles), `test_students_can_purchase_and_join`, `test_checkout_itself_refuses_staff_so_a_new_view_cannot_bypass_the_rule`, `test_staff_have_no_learner_area_and_students_keep_theirs` |
| **Verification** | PASS |

### BL-03 (Medium): Staff accounts could be enrolled manually as students

| | |
|---|---|
| **Actual (reproduced)** | Entering an instructor's email in "Enroll a student manually" created an active enrollment. |
| **Fix** | `enrollment.enrollment_refusal(user)` (domain rule, built on `is_learner`) is used by both manual-enroll forms and by re-enroll, with a clear message. |
| **Tests** | `test_manual_enrollment_accepts_students_and_refuses_staff_accounts` |

### BL-04 (High): A refund removed access that another paid order still covered

| | |
|---|---|
| **Requirement** | A refund takes back what that order granted, and nothing the customer still paid for. |
| **Existing** | `enrollments.order_id` holds the *latest* order (`upsert_enrollment`). `apply_refund` cancelled every enrollment pointing at the refunded order. |
| **Actual (reproduced)** | A student bought a course, then a bundle containing it. Refunding the bundle cancelled the course they had paid for separately. |
| **Root cause** | An enrollment records one order, but several orders can grant it. |
| **Fix** | `enrollment.other_paid_order()` finds another paid order (the course or cohort itself, or a bundle containing it). `apply_refund` keeps such enrollments, re-points them to that order, and reports "N courses stayed enrolled" to the admin. |
| **Tests** | `test_refund_keeps_access_that_another_paid_order_covers` (including the negative: refunding the remaining order does cancel) |

### BL-05 (Medium): A bundle the student fully owned could still be bought

| | |
|---|---|
| **Existing** | The bundle page hid the button when everything was owned; `buy_bundle` didn't check. It was a frontend-only rule. |
| **Fix** | One helper, `shop.owned_items`, is used by the page and the purchase. The purchase refuses when every item is owned. Partly-owned bundles are still allowed, as the page states. |
| **Tests** | `test_a_bundle_you_already_fully_own_cannot_be_bought` |

### BL-06 (Medium): Self-paced enrollments couldn't be revoked; the action crashed

| | |
|---|---|
| **Actual (reproduced)** | `POST /admin/enrollments/<self-paced id>/toggle` returned a 500 (`BuildError`: it redirected to a cohort page with no cohort). The course students page offered no unenroll. |
| **Impact** | A complimentary self-paced grant made by mistake couldn't be corrected. |
| **Fix** | The toggle redirects to the right page. Unenroll / Re-enroll is offered on the course students page (gated by `can('students')`). |
| **Tests** | `test_self_paced_enrollments_can_be_unenrolled_and_re_enrolled` |

### BL-07 (Medium): Re-enrolling ignored capacity and the refund history

| | |
|---|---|
| **Actual (reproduced)** | Re-enrolling a cancelled student into a full cohort over-filled it, with no override. A refunded paid enrollment came back still marked `purchase`. Manual cohort enrollment also left the student's waitlist entry in place. |
| **Fix** | Re-enroll applies the same rules as a manual add: learner accounts only, full stays full, and it becomes `source = manual`. Both paths now use `upsert_enrollment`, which clears the waitlist entry. The "paid enrollment" warning now points to Refund in Orders. |
| **Tests** | `test_re_enrolling_respects_capacity_and_becomes_complimentary` |

### BL-08 (High): Deleting an event or bundle deleted its orders; deleting a slot crashed

| | |
|---|---|
| **Existing** | The delete was guarded only for `paid` / `refunded` orders. It then ran `DELETE FROM orders` for pending, failed **and `refund_required`** orders. |
| **Actual (reproduced)** | A `refund_required` order (money taken, refund owed) was destroyed. `fulfil_order` honours confirmed payments for `pending` and `failed` orders, so a late payment would have arrived for an order that no longer existed. A coaching slot with a refunded booking order raised an integrity error (500). |
| **Fix** | Any order keeps the record: events must be Cancelled, bundles are unpublished, slots are cancelled instead. Orders are never deleted. |
| **Tests** | `test_records_with_orders_are_kept` (× pending, failed, refund_required, refunded), `test_records_without_orders_can_still_be_deleted` |

### BL-09 (Medium): Deleting a quiz erased students' results

| | |
|---|---|
| **Existing** | `quiz_attempts` cascade on quiz delete. |
| **Impact** | Graded history disappeared, and students could become certificate-eligible without having passed. |
| **Fix** | A quiz with attempts can't be deleted; the message says to unpublish it. |
| **Tests** | `test_a_quiz_students_have_taken_cannot_be_deleted_but_an_unused_one_can` |

### BL-10 (Low): Waitlist accepted seated students and unpublished courses

| | |
|---|---|
| **Fix** | Unpublished course → 404. Already enrolled → "You already have a place". |
| **Tests** | `test_waitlist_is_for_published_courses_and_students_without_a_seat` |

### BL-11 (High): A second payment for the same thing was silently kept

| | |
|---|---|
| **Requirement** | No duplicate charges for one entitlement. |
| **Existing** | Duplicates were checked only when checkout *started*. Two tabs, or a back-button retry, could create two pending orders. Both were then fulfilled as `paid`: the course was charged twice, two Stripe subscriptions were created, and so on. Nothing flagged it. |
| **Fix** | `enrollment._deliver` checks again at payment time. If the student already holds the course, cohort, bundle contents, event seat, booking, certificate or an active subscription **from another paid order**, the new order becomes `refund_required` with reason "duplicate", and support gets an email. The dashboard and the Orders filter already surface `refund_required`. The result page and the support email no longer claim "the cohort filled up" when the real reason was a duplicate, or for events and bookings (**BL-13**). |
| **Tests** | `test_a_second_payment_for_the_same_thing_is_flagged_for_refund_not_kept` (course, including the support email) and `test_a_second_all_access_payment_is_flagged_for_refund` |

### BL-12 (Low): "Eligible for certificate" listed former students

| | |
|---|---|
| **Fix** | `certificates.eligible_users` counts active enrollments only. Admins can still issue a certificate by hand (A-6). |
| **Tests** | `test_only_current_students_are_listed_as_certificate_eligible` |

### BL-13 (Low): Misleading refund-required messages

| | |
|---|---|
| **Problem** | "This cohort just filled up" was shown for events, coaching bookings and duplicates too, and the admin email said the same. |
| **Fix** | A generic student message. The support email carries the actual reason (`{reason}`). Customised templates keep working because unknown placeholders are tolerated. |
| **Tests** | Covered by the duplicate test (email body). |

### BL-14 (Low): Staff reads of personal data weren't audited

| | |
|---|---|
| **Problem** | Only admin *writes* were logged. Viewing a learner's full record, downloading submissions and feedback files, and the transaction and subscriber CSV exports were not. |
| **Fix** | `security.AUDITED_READS` adds these five endpoints to the existing audit log (who, role, path, record, IP prefix). |
| **Tests** | `test_viewing_a_learner_record_and_exports_are_audited` (including the negative: an ordinary list view isn't logged) |

### BL-15 (Low): The learner area appeared in staff navigation

| | |
|---|---|
| **Problem** | "My learning" appeared in the admin user menu and the site header for staff. The staff profile page listed learner pages (courses, progress, achievements, bookings, affiliate). |
| **Fix** | Staff menus show Profile & security and Notifications only. `/dashboard/` redirects staff to the admin home, and the learning-history card on the profile page shows for students only. |
| **Tests** | `test_staff_have_no_learner_area_and_students_keep_theirs` |

### BL-16 (Low, introduced and fixed during this audit): Preview offered to staff who can't preview

| | |
|---|---|
| **Problem** | The new staff panel offered "Preview course content" to Support staff and to TAs on unassigned courses. The player refuses both (`can_teach`). |
| **Fix** | The course page passes `can_preview` (the same `can_access_course` check the player uses). Without it, the panel says so. |
| **Tests** | Asserted in `test_staff_have_no_learner_area_and_students_keep_theirs` (support case) |

## 3. Verified correct, no change needed

Each item below was checked against the code and covered by existing or new tests:
- **Role changes:**
  - they apply on the next request (`g.user` is reloaded each time);
  - there's no self-assignment (no learner-facing form writes `role`);
  - a super admin can't change their own role;
  - the last super admin can't be demoted.
- **Admin authorization:**
  - checked centrally twice (before every request and per view);
  - unknown endpoints are super-admin only;
  - no staff view lives outside `/admin` (checked against the route map).
- **TA scope** is enforced per record.
- **Prices, discounts and coupons** are computed on the server. Coupon limits hold under concurrency.
- **Payment confirmation:**
  - comes from the gateway (webhook signature, session, amount and currency match, PayPal capture amount);
  - fulfilment is idempotent;
  - refunds are claimed once.
- **Ownership:** orders, quiz attempts, submissions, feedback files, bookings, notifications and posts are always scoped to `g.user`; form `user_id` values are ignored.
- **Unpublished courses** are hidden from the catalogue and checkout. **Drip locks** apply to lessons, resources and quizzes.
- **Uniqueness** is enforced in the database: one enrollment per student per cohort or self-paced course, one registration, booking, review, certificate or submission per student, one commission per order.

## 4. Mutation check

Each fix was reverted in turn and `tests/test_business_logic.py` re-run. A fix "caught" means at least one test failed while it was reverted.

**21 of 21 caught.**

| Fix reverted | Caught | Fix reverted | Caught |
|---|---|---|---|
| `is_learner` rule (BL-01/02) | ✔ | Event delete guard (BL-08) | ✔ |
| `checkout()` guard (BL-02) | ✔ | Bundle delete guard (BL-08) | ✔ |
| Manual-enroll refusal (BL-03) | ✔ | Slot delete guard (BL-08) | ✔ |
| Refund keeps covered access (BL-04) | ✔ | Quiz delete guard (BL-09) | ✔ |
| Fully-owned bundle (BL-05) | ✔ | Waitlist: already seated (BL-10) | ✔ |
| Duplicate payment (BL-11) | ✔ | Waitlist: unpublished (BL-10) | ✔ |
| Duplicate subscription (BL-11) | ✔ | Eligible: current students (BL-12) | ✔ |
| Toggle back link (BL-06) | ✔ | Audited reads (BL-14) | ✔ |
| Re-enroll capacity (BL-07) | ✔ | Staff nav filter (BL-15) | ✔ |
| Staff dashboard redirect (BL-15) | ✔ | Heartbeat ignored for staff (BL-01) | ✔ |
| Course page staff view (BL-02) | ✔ | | |

## 5. Open questions and escalations

None of these were changed, because the intended behaviour can't be determined with confidence from the product material. Each needs a product decision.

| ID | Question | Current behaviour | Risk |
|---|---|---|---|
| A-1 | Should instructors be limited to assigned courses, like TAs? | Instructors see and manage all courses (single-instructor academy, per the README) | Matters only with several instructors. Adding `instructor` to `COURSE_SCOPED_ROLES` would do it. |
| A-2 | Do enrolled students keep access when a course is unpublished? | Yes (a purchase is access) | Low |
| A-3 | May an All-Access subscriber buy permanent access to a course already in their plan? | The page hides the button; the server allows it (lifetime ownership is a plausible reason) | Low |
| A-4 | May All-Access subscribers review courses? | No: reviews need an enrollment | Low |
| A-5 | May staff join the affiliate programme (commission on referrals)? | Allowed, but hidden from staff menus | Conflict of interest: a policy call |
| A-6 | May a former (refunded) student be issued a certificate by hand? | Allowed (admin discretion) | Low |
| A-7 | A complimentary enrollment that's later bought: on refund, should the free grant come back? | The free grant isn't recorded separately, so the refund cancels access | Low. A fix needs an entitlement history table. |
| A-8 | **Editing quiz questions after students attempted them changes how past attempts are scored on display** (`grade_quiz` re-grades stored answers against the current questions) | Stored score and pass flag are unchanged; the per-question display can change | **Medium**: historical results aren't immutable. A fix means storing per-question results with each attempt (a schema change). |
| A-9 | Should lessons or chapters with student progress be deletable? | Yes (progress cascades) | Low, accepted as content editing |
| A-10 | Existing staff enrollments created before this rule (the development database has one admin enrollment) | Left as they are, and inert (staff can't record activity) | Clean up by hand if wanted |
| A-11 | May support staff unenroll paid students? | Yes (the `students` permission includes manual enrollment) | Business policy |

## 6. Residual risks

- **Duplicate payments are detected, not prevented.** A second paid order is flagged `refund_required` and support is emailed, but the refund itself is manual (Orders → Refund). Preventing two simultaneous checkouts outright would need a pending-order lock, which also blocks legitimate retries after an abandoned payment.
- **Live gateways not verified.** All payment behaviour above is verified with the test gateway and faked Stripe/PayPal responses; real sandbox runs still need credentials.
- **No browser check of staff panels beyond Chromium** (see §7).

## 7. Verification summary

| Check | Result |
|---|---|
| Reproduction script (12 suspected defects) | 12/12 reproduced before the fixes; 0 after |
| `tests/test_business_logic.py` | 31 passed (19 test functions; several run once per role or status) |
| Full suite | **196 passed**, 0 failed (165 existing + 31 new) |
| `ruff`, `bandit -lll`, `pip-audit` | Clean, 0 high, no known vulnerabilities |
| Mutation check | 21/21 caught (§4) |
| Browser (Chromium, dev server, read-only page visits) | Admin and student × 1440 and 390 px on the course pages, player, profile and admin: 0 overflow, 0 script errors (the only console error is the student's expected 403 on `/admin/`). The screenshots confirm the staff view and preview banner. |
