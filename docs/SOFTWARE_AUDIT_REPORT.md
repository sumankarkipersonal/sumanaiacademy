# Software Audit Report: SumanAI Academy

**Scope:** the complete repository after Phase 6 (Flask app, 34 blueprints, 7 SQL migrations, 107 templates, CSS/JS, tests and configuration).
**Date:** 2026-11-29.
**Method:**
- Read the code, then enumerate the routes automatically.
- Scan the role × route permission matrix.
- Run static analysis (Ruff, Bandit) and a dependency audit (pip-audit).
- Crawl the app with a real browser (Chromium) at phone and desktop widths.
- Measure database queries per page.
- Run the full test suite before and after every change.

Companion documents:
- [SECURITY_AUDIT_REPORT.md](SECURITY_AUDIT_REPORT.md)
- [QA_TEST_REPORT.md](QA_TEST_REPORT.md)
- [CODEBASE_STRUCTURE.md](CODEBASE_STRUCTURE.md)
- [PRODUCTION_DEPLOYMENT_GUIDE.md](PRODUCTION_DEPLOYMENT_GUIDE.md)
- [../CHANGELOG.md](../CHANGELOG.md)

---

## 1. Initial system assessment

| Area | Finding before the audit |
|---|---|
| Stack | Python 3, Flask 3, SQLite (WAL) with numbered SQL migrations, Jinja templates, one CSS file, one JS file, no build step. Gunicorn in production. |
| Size | About 8,300 lines of Python, 225 routes (126 of them under `/admin`), 76 tables. |
| Entry points | `create_app()` in `sumanai/__init__.py`, plus CLI commands `init-db`, `run-jobs`, `create-admin` and `seed-demo`. |
| Roles | `student`, plus 5 staff roles: `admin` (super admin), `instructor`, `ta` (limited to assigned courses), `content_manager` and `support`. Each admin endpoint maps to one of 12 permissions in `permissions.py`. |
| Auth | Session cookie (signed), Werkzeug password hashing, signed time-limited reset links, CSRF token on every POST. |
| Integrations | Stripe, PayPal, Zoom (server-to-server OAuth), SMTP, Mailchimp, a signed CRM webhook, and Google Analytics (consent-gated). |
| Background work | `flask run-jobs`, run from cron, handles reminders, drip content, email delivery, sequences, commissions and syncs. |
| Tests | 111 pytest tests (functional, one file per phase). No lint, no security tooling, no CI. |

**Overall:** the functionality was complete and the backend was in reasonable shape. SQL was parameterised, CSRF was in place, uploads were checked by file signature, and Markdown was rendered with raw HTML disabled. The main weaknesses were:
- missing authentication hardening;
- a few object-level authorization gaps for teaching assistants;
- no audit trail;
- an admin interface that was not separated from the public site;
- inconsistent styling and accessibility gaps;
- no tooling or CI.

## 2. Architecture assessment

- **Layering.** Blueprints by feature, each with its routes and data access in one module. Shared domain logic lives in `lms.py`, `enrollment.py`, `payments.py` and `db.py`. For an app this size that is appropriate. A separate repository or service layer would add indirection without benefit, so it was **not** introduced.
- **Authorization model.** Sound: one endpoint→permission map, and unknown admin endpoints default to super-admin only. The weakness was that enforcement relied on every view carrying `@admin_required`. A central guard now enforces the same map for every `/admin` URL as well (defence in depth).
- **Data layer.** Plain SQL through a thin helper. Migrations are transactional, with a foreign-key check after each one. `BEGIN IMMEDIATE` transactions protect seat counts. A few frequently filtered columns had no index; they are added in migration 0007.
- **Presentation.** Every page, including all 55 admin pages, extended a single `base.html` with the public marketing header and footer. CSS had grown by phase ("Phase 2…Phase 6" sections) with hard-coded colours, and templates carried 365 inline `style` attributes.

## 3. Issues discovered and remediation

Severity scale: **Critical** (exploitable now, severe impact), **High**, **Medium**, **Low**, **Informational**. Every item below was fixed and verified unless its status says otherwise. Security items are explained in detail in the security report.

### Critical
None found.

### High
| ID | Issue | Remediation | Verified by |
|---|---|---|---|
| H1 | A TA could add any student to a cohort or course they don't teach (free access), and cancel enrollments, through `enrollment_add`, `enrollment_toggle` and `course_enrollment_add`. | Course-scope checks added. | `test_ta_cannot_enroll_or_unenroll_outside_assigned_courses`. A mutation check confirmed the test fails when the check is removed. |
| H2 | No brute-force protection: unlimited password guesses per account and per network. | Per-account (5 failures in 15 min) and per-network (30 in 15 min) lockout. It is checked *before* the password, so a locked account can't be used to test guesses, and it unlocks by itself. | `test_login_locks_after_repeated_failures…`, `test_unknown_emails_are_rate_limited_too` |
| H3 | Changing or resetting a password did not sign out other sessions, so a stolen session survived a password change. | Sessions carry a keyed fingerprint of the password hash. A changed hash invalidates every other session, and the session that changed the password is re-issued. | `test_changing_password_signs_out_other_sessions_but_keeps_this_one` |

### Medium
| ID | Issue | Remediation |
|---|---|---|
| M1 | Password-reset tokens carried the last 12 characters of the password hash in their readable payload. | Replaced with an HMAC fingerprint; the tokens stay single-use. |
| M2 | A TA could see, approve, hide and delete reviews of every course. | List and actions are scoped to assigned courses. |
| M3 | No record of who changed what in the admin area. | `audit_log` table, written automatically for every successful staff write under `/admin`. A super-admin viewer at **System → Audit log** has filters. |
| M4 | The admin interface included the public site's main menu, newsletter footer, cookie banner and marketing notices. Its own navigation was a flat row of about 25 links. | A dedicated admin shell: dark top bar, a sidebar grouped into 8 sections, and none of the public chrome. A slide-in menu on phones. |
| M5 | The dashboard and menus offered links that the viewer's role could not open (403s), for example Support seeing "Manage course" and grading prompts. | Menus are built from the permission map (`navigation.py`). Dashboard tasks and table actions are gated per permission, and a test checks that every menu link a role sees opens. |
| M6 | Password reset, registration, contact and newsletter forms were not throttled, so they could be used for email bombing or spam. | Rate limits per network, plus per address for resets. |
| M7 | Behind a reverse proxy every visitor shared the proxy's IP, which would break rate limiting and login records. | `TRUST_PROXY_HOPS` setting (Werkzeug `ProxyFix`). |
| M8 | CSP `form-action` listed Stripe but not PayPal, so the redirect to PayPal after the checkout form could be blocked by browsers that apply `form-action` to redirects. | PayPal origins added. |
| M9 | The app would start in production with the development `SECRET_KEY` (unless live payments were on), and without secure cookies. | `APP_ENV=production` refuses to start with a weak secret or `SESSION_COOKIE_SECURE` off. |
| M10 | WCAG contrast failures: green text on green pills was 3.05:1, white on green buttons 3.44:1, and form field borders 1.25:1 (3:1 needed for control boundaries). | New tokens give 4.72:1, 5.31:1 and 3.19:1 respectively. |
| M11 | On phones, tables inside cards were clipped and couldn't scroll, and 3 page types scrolled sideways (lesson player sidebar, lesson release options, a screen-reader-only header escaping its container). | Fixed in CSS. The browser crawl now reports 0 overflows across 161 page types. |
| M12 | 20 form controls on the course and cohort management pages had no programmatically associated label. | Controls nested in their labels, and an `aria-label` where only a placeholder existed. |

### Low
| ID | Issue | Remediation |
|---|---|---|
| L1 | Missing headers: HSTS, Permissions-Policy, Cross-Origin-Opener-Policy, and the CSP directives `frame-ancestors`, `object-src` and `base-uri`. | Added. HSTS is sent only on HTTPS deployments. |
| L2 | Remembered logins lasted Flask's default of 31 days. | 14 days (`SESSION_DAYS`). |
| L3 | Unhandled errors were not tied to a reference, and fetch/JSON clients received HTML error pages. | 500s log the full traceback with a short reference, which the visitor also sees. JSON errors go to fetch requests. 405 and 429 pages were added. |
| L4 | No health check for load balancers or uptime monitors. | `GET /healthz` checks database reachability and reports pending migrations. |
| L5 | Missing indexes on `attendance(user_id)`, `course_reviews(course_id, status)`, `submissions(assignment_id, user_id)` and `login_events(email, created_at)`. | Migration `0007_hardening.sql` (additive only). |
| L6 | 7 unused imports, unsorted imports, a bare `try/except/pass`, and an unused loop variable. | Fixed. Ruff is configured and passes cleanly. |
| L7 | CSS organised by build phase with hard-coded colours, plus 365 inline styles. | Reorganised into tokens → base → layout → components → areas → features → utilities. 217 inline styles replaced with utilities; 145 remain, mostly data-driven bar widths. |
| L8 | No CI, lint, security scanning or dependency audit. | `pyproject.toml` (Ruff and pytest config), `requirements-dev.txt`, and a GitHub Actions workflow running Ruff, Bandit, pip-audit, a migration check and pytest. |
| L9 | No safe way to back up the live database. | `flask backup-db`: SQLite online backup with an integrity check. |

### Informational (accepted or deferred)
| ID | Note |
|---|---|
| I1 | Registration says when an email already has an account. This is kept for usability: the login and reset forms do *not* reveal it, and registration is rate-limited. |
| I2 | `style-src 'unsafe-inline'` remains because of the 145 data-driven inline styles. Script execution is still limited to `'self'`. |
| I3 | SQLite allows one writer at a time. That's fine for a single-instructor academy; see the deployment guide for when to move to PostgreSQL. |
| I4 | The TA role's "community" permission covers site-wide blog comments by design (they are not course-specific). |
| I5 | No multi-factor authentication. This is recommended next for super-admin accounts; it was not built because it changes the login flow for staff and needs your decision. |
| I6 | Bandit's 42 medium findings were each reviewed: 31 SQL f-strings (constant fragments, whitelisted columns or `?` lists), 6 `urlopen` calls on operator-configured URLs, and 5 `Markup` calls on escaped or sanitised content. There are no high-severity findings. |

## 4. UI/UX problems and redesign

| Problem | Change |
|---|---|
| The admin pages looked like the public site with a link row on top. | **Admin shell** (`admin/_layout.html`): a top bar (brand, "View site", notifications, account menu) and a grouped sidebar (Overview, Teaching, Live & bookings, People, Community, Marketing, Sales, System) with the current page highlighted. The sidebar slides in on phones. |
| The dashboard was a wall of coloured notices, with a course table showing links the role couldn't use. | **Dashboard**: KPI tiles, a single "Needs attention" task list filtered by permission, a course table with student and to-grade counts and per-permission actions, and upcoming sessions. A new **Courses** page lists all courses. |
| The student pages had no shared navigation; the dashboard used five emoji shortcut buttons. | **"My learning" area** (`student/_layout.html`): one sub-navigation shared by My courses, Progress, Bookings, Achievements, My blog posts, Notifications, Affiliate and Profile. It is a sidebar on desktop and a scrollable tab row on phones. The header link was renamed "My learning". |
| Inconsistent shapes: pill-shaped buttons, 14px cards, a gradient placeholder, oversized h1. | **Design tokens**: colour, radius (6/10/12px), shadows, a 4px spacing scale and a type scale. One button shape (8px radius) with variants that change only colour. A flat placeholder thumbnail. Calmer heading sizes. Tabular numbers in stats and tables. |
| Flash messages had no visual status or announcement. | A coloured status edge, `aria-live` on the list, and `role="alert"` for errors. |
| Hover and focus were inconsistent. | Defined hover states for every button variant and nav link. A visible `:focus-visible` outline everywhere. |

## 5. Performance

Measured on a copy of the development data. These are request times through the Flask test client, without network latency.

| Page | Queries | Time |
|---|---|---|
| Admin dashboard | 19 | 65 ms |
| Admin analytics (first load; then cached) | 47 | 64 ms |
| Students list | 8 | 21 ms |
| Student dashboard / progress | 21 / 24 | 23 / 34 ms |
| Course catalogue | 8 | 21 ms |

No page showed N+1 behaviour that grows with the data. The new Courses list gets its per-course counts in one query. Optimisation beyond the added indexes was not justified by the evidence.

## 6. Remaining risks

1. **Real payment, Zoom, SMTP and Mailchimp services were not exercised.** Only the sandbox gateway and fake clients were used. Test each with sandbox credentials before launch.
2. **Browsers other than Chromium were not tested** (Firefox and Safari: NOT VERIFIED). The phone-menu CSS uses `:has()`, which is supported in current Chrome, Edge, Safari and Firefox (121+).
3. **No full manual WCAG 2.2 AA audit** (screen reader, keyboard-only walkthrough of every flow). Automated checks and contrast measurement are done; see the QA report.
4. **Deployment will sign everyone out once**, because sessions now carry the credential fingerprint. This is expected; mention it to students if you announce the release.
5. **SQLite concurrency limits** at much higher traffic; see the deployment guide.
6. **No MFA** for staff (I5).
