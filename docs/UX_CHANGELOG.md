# UX Changelog: SumanAI Academy

## 2026-11-30: UX and functional-completeness pass

The reasons and the policies behind these changes are in [UX_WORKFLOW_AUDIT.md](UX_WORKFLOW_AUDIT.md).

### Functional improvements
- **Student account deletion** (super admins). Personal and learning data are erased; orders are kept and anonymised; it's refused while money is in flight; a typed confirmation is required. (UX-01)
- **Course deletion** (content roles). Allowed only while unused; otherwise the page explains why and offers unpublish. (UX-02)
- **Publish / Unpublish** directly on the course page, with an explanation of the effect. (UX-10)
- **Profile photo lifecycle:**
  - shown everywhere a person appears (both headers, student list and record, forum posts);
  - an initials fallback;
  - a preview before saving;
  - type, size and decode checks in the browser;
  - a separate, confirmed "Remove". (UX-03 to UX-06)
- **Double-submit protection and busy state** on every POST form. (UX-07)

### Bug fixes
- 4 destructive actions now ask for confirmation: Cancel & notify, remove a coaching slot, remove a waitlist entry, remove a lesson video. (UX-08, UX-09)
- The analytics "Refresh now" link no longer appends `fresh=1` on every click. (UX-12)
- Mobile: no header overflow at 390 px; file inputs no longer overflow their card. (UX-13)
- "Preview as student" is renamed "Preview course content". Staff previews record nothing. (UX-11)

### Components redesigned or added
- `avatar()` macro and `.av` styles: one avatar component with an initials fallback.
- `.danger-zone` card for irreversible actions.
- `.is-busy` spinner and disabled-button styles (no spinner animation under reduced motion).
- `.photo-card` layout; `input[type=file] { max-width: 100% }`.
- `app.js`:
  - the global submit handler, which replaces the per-form confirm handler;
  - the avatar fallback;
  - image-input preview and validation.

### Pages modified
- Site header (`base.html`), admin header (`admin/_layout.html`)
- Student: `student/profile.html`
- Admin: `admin/students.html`, `admin/student_detail.html`, `admin/course_manage.html`, `admin/cohort_manage.html`, `admin/coaching_slots.html`, `admin/lesson_extras.html`, `admin/analytics.html`
- Forum: `forum/thread.html`

### Files changed
| File | Change |
|---|---|
| `sumanai/erasure.py` (new) | Deletion policies: `erasure_blockers`, `erase_student`, `course_usage`, `delete_course` |
| `sumanai/migrations/0008_account_erasure.sql` (new) | `users.deleted_at` |
| `sumanai/students.py` | `delete_account` route; erased accounts hidden from the list and record; deletion context for the record page |
| `sumanai/admin.py` | `course_publish` and `course_delete` routes; usage passed to the course page |
| `sumanai/permissions.py` | `admin.course_publish` and `admin.course_delete` → `content`; `students.delete_account` → `settings` |
| `sumanai/security.py` | Erased accounts never load as the current user |
| `sumanai/analytics.py`, `admin.py`, `notifications.py`, `gamification.py` | Student counts, announcements and the leaderboard exclude erased accounts |
| `sumanai/account.py` | Photo redirect returns to `#photo` |
| `sumanai/forum.py` | Post query includes the author's photo |
| `sumanai/templates/_macros.html` | `avatar()` macro |
| `sumanai/static/css/site.css` | Avatar, danger zone, busy state, photo card, file-input and header rules |
| `sumanai/static/js/app.js` | Submit guard, avatar fallback, image preview and validation |
| Templates listed under "Pages modified" | As described above |
| `tests/test_ux_workflows.py` (new) | 14 tests |
| `tests/test_phase2.py`, `test_phase3.py`, `test_phase4.py` | Expected migration lists include 0008 |
| `docs/` | This file, plus UX_WORKFLOW_AUDIT, FUNCTIONAL_COMPLETENESS_REPORT, UI_DESIGN_SYSTEM and WORKFLOW_TEST_MATRIX |

### Verification (run on 2026-11-30, after the last change)
- `ruff check sumanai tests`: clean.
- `pytest -q`: **210 passed** (196 before, plus 14 new).
- Real-browser workflow script on the dev server: **26/26** checks passed, 0 console errors. Throwaway accounts and courses only.
- Crawl, 3 roles × 2 widths: 544 page loads, 0 problems. The only flags were 2 ZIP downloads, which are expected.
- **Database:** migration 0008 applied to the dev database. A backup copy was taken first (scratchpad, `devdb-before-ux.sqlite3`).
