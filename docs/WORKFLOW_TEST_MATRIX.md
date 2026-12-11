# Workflow Test Matrix: SumanAI Academy

**Date:** 2026-11-30.

**Evidence key:**
- **T:** test in `tests/test_ux_workflows.py`, unless another file is named.
- **B:** the real-browser script on the dev server. Throwaway accounts and courses only, created and deleted by the script.
- **C:** the read-only crawl.

**Status:** "Actual" is what happened when the evidence was run on 2026-11-30.

| # | Role | Scenario | Expected | Actual | Evidence |
|---|---|---|---|---|---|
| 1 | Anonymous | Register through the form | Account created, signed in, lands on My learning | As expected | B |
| 2 | Student | Choose a photo | Preview appears before saving, marked "not saved yet" | As expected | B |
| 3 | Student | Choose a non-image or a file over 2 MB | Inline error; the form won't submit; the server also refuses | As expected | B (browser), T (server) |
| 4 | Student | Upload a photo | Stored and associated with the account; old file deleted on replace | As expected | T, B |
| 5 | Student | View the dashboard, catalogue and profile | Photo in the header on every page | As expected | T, B |
| 6 | Admin | View the student list and student record | Student's photo shown | As expected | T, B |
| 7 | Student | Remove the photo | Confirmation; file deleted; initials shown everywhere | As expected | T |
| 8 | Any | Photo file missing on disk | Initials shown, no broken icon | Fallback code path in `app.js`; initials always in the HTML | T (initials markup) |
| 9 | Admin | Double-click "Add note" | Exactly one note saved | 0 → 1 | B |
| 10 | Admin | Delete a student: wrong email typed | Refused with a message; nothing changed | As expected | T, B |
| 11 | Admin | Delete a student with orders | Personal and learning data erased; photo file deleted; orders kept with an anonymised owner; session ended; can't log in; gone from list and counts; record 404; audit entry | As expected | T |
| 12 | Admin | Delete a student without orders | User row removed entirely | As expected | T, B |
| 13 | Admin | Delete a student with a refund-required order or an active subscription | Reasons shown; no delete button; POST refused | As expected | T |
| 14 | Instructor, support, TA, content manager | Delete a student | 403; section not shown | As expected | T (×4) |
| 15 | Admin | Delete their own account or a staff account | 403 / refused with "change role first" | As expected | T |
| 16 | Admin | Create a course through the form | Course page opens | As expected | B |
| 17 | Admin | Publish, then unpublish, from the course page | Confirmation explains the effect; state changes; flash message | As expected | T, B |
| 18 | Content manager | Delete an unused course (title typed) | Course, chapters, lessons and files deleted; redirected to the list, where it's gone; flash; audit entry | As expected | T, B |
| 19 | Admin | Open a course students have used | Danger zone explains why (counts) and offers unpublish; no delete button; forced POST refused | As expected | T, B |
| 20 | Admin | Unpublish a used course | Hidden from the catalogue; enrolled student still opens it | As expected | T |
| 21 | Support, TA | Delete or publish a course | 403 | As expected | T |
| 22 | Admin | Delete a course with the wrong title | Refused; course kept | As expected | T |
| 23 | Admin | Cancel a session, remove a slot / waitlist entry / lesson video | Confirmation naming the consequence | `data-confirm` present on every such form | T |
| 24 | Admin | Analytics "Refresh now", repeatedly | The URL doesn't grow | As expected | C |
| 25 | Admin, student | Key pages at 1440, 1280, 768, 390 px | No HTTP errors, no horizontal scroll | 8/8 combinations pass (after the UX-13 fix) | B |
| 26 | Anonymous, student, admin | Every reachable page at 1280 and 390 px | No errors, overflow, broken images, script errors or unnamed controls | 272 pages, 544 loads, 0 problems | C |
| 27 | All | Earlier workflows (enroll, pay, refund, learn, roles, staff preview) | Unchanged | Full suite passes | `tests/` (all) |
