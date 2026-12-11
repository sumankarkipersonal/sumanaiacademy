# UX Workflow Audit: SumanAI Academy

**Date:** 2026-11-30.
**Scope:** every role, page and workflow of the Flask app.
- 230 routes: 140 GET and 144 POST (some routes accept both).
- 109 templates.

**Related documents:**
- [FUNCTIONAL_COMPLETENESS_REPORT.md](FUNCTIONAL_COMPLETENESS_REPORT.md): what works, with evidence.
- [WORKFLOW_TEST_MATRIX.md](WORKFLOW_TEST_MATRIX.md): scenario by scenario.
- [UI_DESIGN_SYSTEM.md](UI_DESIGN_SYSTEM.md): the shared components.
- [UX_CHANGELOG.md](UX_CHANGELOG.md): files changed.

## 1. How the audit was done

1. **Read the code and the product's own rules.** The routes, the schema (migrations 0001–0008), the permission map and the Privacy Policy and Terms in `sumanai/site.py` were read first. The deletion policies below are derived from those documents, not invented.
2. **Crawled every reachable page per role.** A read-only crawler followed every link each identity can reach (anonymous, student, super admin) at 1280 and 390 px.
   - **Coverage:** 272 distinct pages, 544 page loads.
   - **Checked for:** HTTP errors, horizontal overflow, broken images, script errors and controls with no accessible name.
3. **Ran the important workflows in a real browser.** Chromium was driven through the dev server, then the database and the upload folder were checked after each step:
   - register, profile photo, admin student list;
   - double-click protection, student deletion;
   - course create, publish, unpublish, delete, and a blocked delete.
4. **Responsive sweep.** 11 key pages at 1440, 1280, 768 and 390 px, as admin and as student.
5. **Automated regression tests** for every fix (`tests/test_ux_workflows.py`).

## 2. Roles and their journeys

Roles are defined in `sumanai/permissions.py` (see [ROLE_PERMISSION_MATRIX.md](ROLE_PERMISSION_MATRIX.md)).

| Role | Main journeys as implemented |
|---|---|
| **Anonymous** | Home → Courses → course page → Register or Log in. Also: Blog, Events, Coaching, About, Contact, certificate verification. |
| **Student** | Log in → My learning (`/dashboard/`) → Continue a course (`/learn/<slug>/`) → lessons, quizzes, assignments → Progress → certificate. Buying: course page → Enroll → checkout → My courses. Account: Profile & security (photo, details, password, email), Notifications, Bookings, Achievements, My blog posts, Affiliate. |
| **Super admin** | Log in → Admin dashboard → Courses → Manage course (curriculum, cohorts, quizzes, assignments, **publish/unpublish, delete**) → Students (search, filter) → Student record (progress, notes, role, **delete account**) → Orders (refund) → Analytics, Settings, Audit log. |
| **Instructor** | The admin area without finance or settings: courses, live, grading, students, community, communications, analytics. |
| **Teaching assistant** | Grading, students and reviews, limited to assigned courses. |
| **Content manager** | Courses, lessons, quizzes and the instructor blog; can delete an *unused* course. |
| **Support** | Students (search, record, notes, manual enrollment), messages, orders (view). |

**Browser coverage:** staff roles other than super admin were checked by automated tests, not in the browser. The dev database has no instructor, TA, content-manager or support accounts.

## 3. Problems found

**Severity scale:**
- **High:** the user can't complete the task, or data is at risk.
- **Medium:** the task completes but is misleading, inconsistent or unsafe.
- **Low:** polish.

| ID | Sev | Area | Problem | Root cause |
|---|---|---|---|---|
| UX-01 | High | Students | **A student could not be deleted.** There was no delete action anywhere. A plain `DELETE` would also fail for anyone who ever placed an order (`orders.user_id` has no cascade), while cascading through 30 other tables would silently erase learning history. | The feature was never built; there was no deletion policy. |
| UX-02 | High | Courses | **A course could not be deleted.** There was no route or button. A plain `DELETE` fails once a course or its cohorts have orders, and would cascade away enrollments, progress, certificates and reviews. | The feature was never built; there was no deletion policy. |
| UX-03 | High | Profile photo | **The photo appeared only on the profile page and one admin page.** The site header showed the first name only, the admin header showed initials only, the student list showed nothing, and forum posts showed nothing. | No shared avatar component; each template decided on its own. |
| UX-04 | Medium | Profile photo | **No fallback.** If the stored file was missing (say, after moving servers without the upload folder), a broken-image icon appeared. | `<img>` rendered unconditionally from the database value. |
| UX-05 | Medium | Profile photo | **No preview or client-side checks.** Choosing a file showed nothing until upload. A 10 MB or non-image file was only rejected after the round trip. "Upload" with no file selected posted anyway. | A plain file input. |
| UX-06 | Medium | Profile photo | "Remove photo" was a second submit button inside the upload form, with no confirmation. | Shared form. |
| UX-07 | Medium | All forms | **No double-submit protection.** Double-clicking "Add note", for example, could post twice. Nothing showed that a request was in progress. | No shared submit behaviour. |
| UX-08 | Medium | Live sessions | "Cancel & notify" emailed every student in the cohort with **no confirmation**. | `data-confirm` missing. |
| UX-09 | Low | Admin | Removing a coaching slot, a waitlist entry or a lesson's uploaded video happened without confirmation. | `data-confirm` missing. |
| UX-10 | Medium | Courses | Publishing or unpublishing needed a trip to "Edit details" and a checkbox. There was no direct action, and no explanation of what unpublishing does to enrolled students. | No action on the manage page. |
| UX-11 | Low | Courses | The staff button said "Preview as student". Since the business-logic audit, staff previews record nothing and staff are not students. | Stale label. |
| UX-12 | Low | Analytics | Each click on "Refresh now" appended another `fresh=1` to the URL (`?fresh=1&fresh=1&…`), so the URL grew with every use. | The link was built by string-appending to `request.full_path`. |
| UX-13 | Medium | Mobile | **Found during this pass, caused by UX-03's fix:** adding the photo to the site header pushed the notifications menu 39 px off-screen at 390 px. Separately, a long file input overflowed the profile card. | Header width; file inputs don't shrink by default. |
| UX-14 | Medium | Privacy | **Caught during this pass, before release:** a draft of UX-03's fix also showed student photos on public course reviews. The help text tells students where their photo appears, and public pages weren't listed. | Reverted. Listed as decision U-4. |
| UX-15 | High | Deletion | **Caught by the new tests:** the first version of course deletion left uploaded files on disk. SQLite treats a text value such as `'v.mp4'` as false in `WHERE video_file`. | Fixed with explicit `COALESCE(col, '') != ''`. No existing code used the pattern (searched). |

## 4. Improvements implemented

### Deleting a student (UX-01)

**Policy.** It's taken from the Privacy Policy:
- "Account and learning records [are kept] for as long as your account is open."
- "Order records for 6 years."

**What deletion erases** (`sumanai/erasure.py`):
- profile, photo file and bio;
- progress, quiz attempts and sessions, submissions and their files, feedback files, certificates;
- reviews, forum and blog posts and comments, bookings, event registrations, waitlist entries, badges;
- notes, notifications, login history, the affiliate account and the newsletter subscription.

**How.** Every table referencing `users` is found from the schema, so tables added later are covered too:
- `CASCADE` rows are deleted;
- `SET NULL` references are cleared.

**Orders.** These are kept:
- if the student has any orders, the user row stays as an anonymised placeholder: "Deleted student", `deleted-<id>@deleted.invalid`, an unusable password, and `deleted_at` set;
- otherwise the row is deleted outright.

**Refused while:**
- an order is `pending` or `refund_required` (money in flight);
- an All-Access subscription is active (it would keep charging);
- the account is a staff account (demote it first);
- it's your own account.

**Who:** super admins only (the `settings` permission). This is the existing rule for anything irreversible about accounts, the same as role changes. See decision U-1.

**Safeguards:**
- a "Delete this student's account" section stating exactly what is erased and kept;
- the blocking reasons, if any, shown in place of the button;
- the student's email must be typed to confirm, plus a browser confirmation;
- one transaction;
- files removed only after commit;
- the audit log entry (`students.delete_account`).

**Afterwards:**
- the student's open sessions end on their next request;
- they can't log in;
- they disappear from the student list and from student counts;
- the record URL returns 404.

### Deleting a course (UX-02)

**Policy:** a course can be deleted only while nobody has used it. It is blocked by any of:
- orders;
- enrollments, past or present;
- completed lessons, quiz attempts, submissions;
- certificates, reviews, discussions;
- waitlist entries, bundle membership.

This follows the rule already applied to quizzes, events, bundles, coupons and coaching slots (see BL-08 and BL-09 in [BUSINESS_LOGIC_AUDIT.md](BUSINESS_LOGIC_AUDIT.md)): records with history are kept.

**When it's blocked:** the course page says exactly why (for example "1 orders, 1 enrollments") and offers **Unpublish**, which hides the course from the catalogue while enrolled students keep access. A deletion attempted anyway is refused with the same explanation.

**When it's allowed:**
- it deletes the course with its chapters, lessons, quizzes, assignments, cohorts and sessions;
- it removes their uploaded files (thumbnail, videos, resources, materials, recordings) after commit;
- the usage check runs again inside the write transaction, so a purchase can't slip in between.

**Who:** `content` roles (super admin, instructor, content manager). Deleting an unused course is the undo of creating one.

**Safeguards:** type the course title, plus a browser confirmation; the audit log; a success message naming the course; a redirect to the course list, where it no longer appears.

### Profile photo lifecycle (UX-03 to UX-06)

| Step | Now |
|---|---|
| Select | A file input that accepts JPG, PNG or WebP and is required. Its help text says where the photo appears. |
| Validate | **In the browser:** type, size (2 MB) and "is it a readable image?", with the message in an `role="alert"` region. **On the server:** extension, file signature and size, unchanged. |
| Preview | The chosen image appears in the avatar circle, labelled "Preview: not saved yet". It's built from a `data:` URL, which the site's security policy allows; `blob:` URLs are blocked by it. |
| Upload and store | A random file name in `uploads/public/`. The old file is deleted on replace. |
| Associate | `users.avatar` on the signed-in account only. The route has no `user_id` parameter. |
| Retrieve and display | One `avatar()` component (`_macros.html`), used in: the site header, the admin header, the profile, the admin student list, the student record, and forum posts. |
| Replace | The new file is shown everywhere at once. The URL changes, so caches never show the old photo. |
| Remove | A separate form with a confirmation. The file is deleted and initials appear. |
| Fallback | Initials are always rendered underneath the photo. If the image fails to load, `app.js` removes it and the initials show. |
| On account deletion | The file is deleted (above). |

### Interaction safeguards (UX-07 to UX-10)

**Every POST form** (one handler in `app.js`):
- it runs the `data-confirm` question if there is one;
- it marks the form `aria-busy`;
- it disables its buttons and shows a spinner on the button pressed;
- a second submit is ignored.

Buttons are disabled only *after* the browser has collected the form data, so a button's own `name=value` is still sent. They re-enable if the page comes back from history, or after 10 s (for downloads).

**Also added:**
- confirmations on "Cancel & notify" (it names the session and says students will be emailed), slot removal, waitlist removal and video removal;
- **Publish / Unpublish** directly on the course page, with a confirmation that explains the effect.

**Feedback model.** The app renders pages on the server and redirects after every POST. A success message is therefore only shown after the server has committed; there is no optimistic UI to get out of step. Every changed action ends in a flash message naming the record, and a view that reflects the new state.

## 5. Remaining issues and decisions needed

| ID | Item | Status |
|---|---|---|
| U-1 | **Who may delete student accounts?** Super admins only (chosen as the conservative default). Should support staff be able to? | Your decision |
| U-2 | **Self-service account deletion.** The Privacy Policy says students request deletion "by emailing". No self-service button was added. | Your decision |
| U-3 | **Suspend/deactivate an account** (block login, keep everything) doesn't exist. Only full erasure does. | Your decision; not built |
| U-4 | **Photos on public reviews.** Not shown; reviews show first name and last initial only. | Your decision |
| U-5 | **Erasure deletes certificates,** so their public verification links stop working. This follows "learning records while the account is open". | Please confirm |
| U-6 | **No separate "archived" state** for courses; unpublish is used. | Your decision |
| R-1 | Photos are stored at their uploaded size (the admin's is 1800 px) and shown at 28–72 px. There is no image library (Pillow) to resize them. | Performance only; not fixed |
| R-2 | Only Chromium was tested. Instructor, TA, content-manager and support journeys were covered by automated tests, not in the browser. | Open |
| R-3 | Accessibility was checked automatically: names on controls, focus styles from the existing design system, `role="alert"` on errors, reduced motion. **No screen-reader session** was run in this pass. | Open |
| R-4 | Confirmations use the browser's native `confirm()`. It's accessible and consistent, but plain. Destructive deletes add a typed confirmation. | By design |
