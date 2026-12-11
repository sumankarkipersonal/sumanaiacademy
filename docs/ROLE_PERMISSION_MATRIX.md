# Role and Permission Matrix: SumanAI Academy

**Date:** 2026-11-30.
**Source of truth in code:** [`sumanai/permissions.py`](../sumanai/permissions.py)
- `ROLE_PERMISSIONS` and `ENDPOINT_PERMISSIONS` control the admin area.
- `is_learner` controls learner participation.

The tables below are derived from that code and verified by tests. They were not written separately from it.

## 1. Roles and what each is for

| Role | Responsibility | Takes part as a learner? |
|---|---|---|
| **Student** | Buys and takes courses, events and coaching. Their progress, results, certificates, reviews and posts belong to them. | **Yes**, and only this role |
| **Super admin** (`admin`) | Runs the academy: everything in the admin area, including finance, settings and staff roles | No: manages and previews |
| **Instructor** | Teaching: content, cohorts, live sessions, grading, students, community, communications, analytics; views orders | No: manages and previews |
| **Teaching assistant** (`ta`) | Grading, students and community, **only for assigned courses** (`staff_courses`) | No: previews assigned courses |
| **Content manager** | Course content and the instructor blog; community moderation | No: manages and previews |
| **Support** | Student directory and notes, manual enrollment, contact inbox; views orders | No (and has no course preview) |
| Anonymous visitor | Browses the public site, preview lessons, verifies certificates | No (must register) |

**Managing is not participating.** Staff open the course player as a **staff preview**: content is visible, and a banner says nothing is recorded. The server refuses every learner action from a staff account:
- complete, quiz submit, upload, heartbeat, certificate claim;
- buy, enroll, register, book, subscribe, wait-list, review.

Staff accounts can't be enrolled manually either. Anyone who needs to experience the course as a student uses a separate student account.

## 2. Admin area: what each role can open

**Legend:**
- ✔ allowed and offered in the menu.
- ✔ᵀ allowed, assigned courses only.
- ✘ refused with 403, and not offered.

| Permission (examples) | Admin | Instructor | TA | Content mgr | Support | Student |
|---|---|---|---|---|---|---|
| `dashboard`: admin home, course list | ✔ | ✔ | ✔ᵀ | ✔ | ✔ | ✘ |
| `content`: courses, chapters, lessons, quizzes, assignments, resources, instructor blog | ✔ | ✔ | ✘ | ✔ | ✘ | ✘ |
| `grading`: submissions, rubrics, quiz results, issue or revoke certificates | ✔ | ✔ | ✔ᵀ | ✘ | ✘ | ✘ |
| `live`: cohorts, sessions, Zoom, attendance, events, coaching slots | ✔ | ✔ | ✘ | ✘ | ✘ | ✘ |
| `students`: directory, learner record, notes, manual enrollment, unenroll and re-enroll | ✔ | ✔ | ✔ᵀ | ✘ | ✔ | ✘ |
| `community`: forums, comments, student posts, reviews, testimonials | ✔ | ✔ | ✔ᵀ (reviews) | ✔ | ✘ | ✘ |
| `comms`: announcements, notices, newsletter, templates, lead magnets, sequences | ✔ | ✔ | ✘ | ✘ | ✘ | ✘ |
| `analytics` | ✔ | ✔ | ✘ | ✘ | ✘ | ✘ |
| `orders_view`: orders list | ✔ | ✔ | ✘ | ✘ | ✔ | ✘ |
| `finance`: refunds, transactions CSV, coupons, affiliates, bundles, subscriptions | ✔ | ✘ | ✘ | ✘ | ✘ | ✘ |
| `messages`: contact inbox | ✔ | ✔ | ✘ | ✘ | ✔ | ✘ |
| `settings`: site settings, pages, **staff roles**, audit log | ✔ | ✘ | ✘ | ✘ | ✘ | ✘ |

**How it's enforced:**
- **Two checks per admin request.** `enforce_admin_area` (before every `/admin` request) and `@admin_required` (on each view) both call `permission_for(endpoint)`.
- **Unknown admin endpoints** default to `settings`, which only the super admin has.
- **TA scope** is checked per record with `require_course_scope`.
- **Menus** come from the same permission map (`navigation.admin_nav`, the `can()` template global). The interface never offers what the server refuses.

## 3. Learner and account features

| Feature | Student | Staff (any role) | Anonymous |
|---|---|---|---|
| Browse catalogue, course pages, blog, events, coaching | ✔ | ✔ (shows a **staff view** with *Preview course content* or *Manage* in place of Enroll/Buy) | ✔ |
| Buy or enroll (course, cohort, bundle, All-Access, paid certificate) | ✔ | ✘ refused (`learner_required`, and `checkout()` itself) | → log in |
| Register for events, book coaching, join a waitlist | ✔ | ✘ refused | → log in |
| Course player: read lessons, quizzes, assignments | ✔ when enrolled or covered by All-Access | ✔ **preview**: teaching staff for their courses (`can_teach`); support has no preview | preview lessons only |
| Record progress, quiz attempts, uploads, learning time, certificate claim | ✔ own records only | ✘ refused (nothing is stored) | ✘ |
| Review a course | ✔ when enrolled | ✘ refused | ✘ |
| "My learning" area (courses, progress, bookings, achievements, posts, affiliate) | ✔ | ✘ not offered; `/dashboard/` redirects to the admin home | ✘ |
| Profile & security, notifications | ✔ | ✔ | ✘ |
| Forum posting, blog comments | ✔ when enrolled | ✔ (instructors answer questions; staff badge) | ✘ |
| Leaderboard | opt-in | never listed | ✘ |
| Change own role | ✘ (no field accepts it) | ✘ (super admins can't change their own role) | ✘ |

## 4. Ownership rules

| Resource | Who may read | Who may change |
|---|---|---|
| Lesson progress, quiz attempts, submissions, learning time | The student. Teaching staff for that course; TA only for assigned courses. | The student; graders grade submissions |
| Orders | The buyer (`_own_order`); `orders_view` roles | Gateway and fulfilment; refunds need `finance` |
| Enrollments | The student; `students` roles (TA: assigned courses) | Fulfilment, refunds; `students` roles (unenroll, re-enroll, manual) |
| Certificates | Public by code (verification) | Issued automatically when eligible, or by `grading` roles; revoked by `grading` |
| Bookings, event registrations, notifications, blog posts, affiliate account | The owner; staff by permission | The owner (cancel, edit); staff by permission |
| Admin notes | Staff with `students` | The author; super admins delete any |

## 5. Role changes

- Only a super admin changes roles, never on their own account, and the last super admin can't be demoted.
- `g.user` is reloaded from the database on every request. A promotion or demotion therefore applies on the user's **next request**, in the same session, to menus, admin routes and learner actions alike.
- Demoting a TA removes their course assignments.
- Verified by `test_role_changes_apply_on_the_next_request_and_cannot_be_self_assigned`.

## 6. Open policy questions (not decided in code)

These are listed in [BUSINESS_LOGIC_AUDIT.md](BUSINESS_LOGIC_AUDIT.md) §5. Each one keeps its current behaviour until you decide:
- **A-1:** instructors are not limited to assigned courses.
- **A-5:** staff may join the affiliate programme.
- **A-12:** support may unenroll paid students.
