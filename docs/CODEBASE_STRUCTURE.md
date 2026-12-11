# Codebase Structure: SumanAI Academy

## Directory layout

```
sumanai-academy/
├── sumanai/                  The Flask application package
│   ├── __init__.py           App factory: config, security hooks, blueprints, template helpers, errors, /healthz, CLI
│   ├── config.py             All settings, read from environment variables (.env in development)
│   ├── db.py                 SQLite connection per request, query helpers, transactions, migration runner
│   ├── migrations/           Numbered SQL migrations (0001…0007); applied in order by `flask init-db`
│   ├── security.py           Current user, login and session revocation, admin-area guard, course scope, rate limiting,
│   │                         CSRF, security headers, audit logging
│   ├── permissions.py        Roles → permissions → admin endpoints (the single source of truth for RBAC)
│   ├── navigation.py         Role-filtered admin sidebar and the student "My learning" menu
│   ├── <feature>.py          One blueprint per feature (see below)
│   ├── templates/            Jinja templates
│   │   ├── base.html         Page skeleton with overridable regions (header, notices, flashes, footer, cookie banner)
│   │   ├── _macros.html      Form fields, CSRF, image upload, course thumbnails…
│   │   ├── _bell.html, _flashes.html   Shared partials
│   │   ├── admin/_layout.html          Admin shell (top bar + grouped sidebar); all admin pages extend it
│   │   ├── student/_layout.html        "My learning" shell; the student's own pages extend it
│   │   └── <feature>/…       Page templates grouped by feature
│   └── static/               site.css (design system), app.js (progressive enhancement), icons, favicon
├── tests/                    pytest suite (conftest.py has fixtures and the CSRF-aware test client)
├── docs/                     Audit, security, QA, structure and deployment documents
├── .github/workflows/ci.yml  CI: ruff, bandit, pip-audit, migration check, pytest
├── pyproject.toml            Project metadata, Ruff and pytest configuration
├── requirements.txt          Runtime dependencies (5)
├── requirements-dev.txt      Test and quality tools
├── .env.example              Every setting, documented, with placeholder values
├── CHANGELOG.md
└── README.md
```

`instance/` (database, uploads, backups) and `.env` are created locally and git-ignored.

## Feature modules

| Area | Modules |
|---|---|
| Public site | `public`, `site` (pages, settings, media, sitemap), `blog`, `events`, `coaching` (public and booking), `shop` (bundles), `subscriptions`, `growth` (lead magnets), `marketing` (newsletter, CRM), `tracking`, `pwa` |
| Accounts | `auth`, `account`, `student`, `notifications`, `gamification`, `affiliates` |
| Learning | `learn`, `lms` (shared domain logic), `forum`, `community`, `certificates`, `reviews`, `waitlist` |
| Payments | `payments` (Stripe, PayPal, test gateway), `enrollment` (fulfilment, refunds), `coupons` |
| Admin | `admin` (dashboard, courses, cohorts, orders, audit log), `admin_lms`, `admin_community`, `content_tools`, `grading_tools`, `live_tools`, `students`, `analytics` |
| Infrastructure | `db`, `security`, `permissions`, `navigation`, `uploads`, `mailer`, `emails`, `jobs`, `cache`, `timeutil`, `scheduling`, `zoom`, `seed` |

## Architectural decisions

1. **Blueprints per feature, SQL in the module.** For about 8k lines and one database, a separate repository or service layer would only add indirection. Logic shared by several blueprints lives in `lms.py`, `enrollment.py`, `payments.py` and `db.py`.
2. **One permission map, enforced twice.** `permissions.ENDPOINT_PERMISSIONS` decides who can use each admin endpoint. Two places enforce it: `@admin_required` on the view, and `security.enforce_admin_area` for every `/admin` URL. Unknown endpoints are super-admin only. Object-level rules (TA course scope, ownership) are checked inside the views.
3. **Separate shells for separate audiences.** Public pages use `base.html` as-is. Admin pages use `admin/_layout.html`, which replaces the header, notices, footer and cookie banner. The student's own pages use `student/_layout.html`. Menus come from `navigation.py`, filtered by role.
4. **No front-end build.** Server-rendered HTML works without JavaScript; `app.js` adds conveniences (uploads, drag and drop, timers). CSP forbids inline scripts.
5. **SQLite with WAL.** Simple to run and back up. Migrations are plain SQL, numbered, transactional and additive where possible.

## Design system (`static/css/site.css`)

The stylesheet has seven layers, in this order:
1. **Tokens.** Colour (`--brand`, `--accent`, `--warn`, `--danger` and their `-soft` backgrounds), radius (6, 10 and 12px), shadows, the 4px spacing scale (`--space-1…8`) and the type scale. Every text/background pair meets WCAG AA.
2. **Base and typography.** Element styles, headings and `.sr-only`.
3. **Layout.** `.container`, `.grid`, `.grid-2`, `.row`, `.stack`, `.page-head`, `.section-head` and `.panel`.
4. **Components.** Buttons (`.btn` plus `-ghost`, `-outline`, `-success`, `-danger`, `-sm`), `.card` (`.flush`, `.soft`), `.stat`, `.pill` (`green`, `amber`, `red`, `grey`), tables (`.table-wrap`, `.num`, `.row-actions`), forms, flash messages, `.empty-state` and `.task-list`.
5. **Areas.** The student `.account-*` classes and the admin `.admin-*` classes.
6. **Feature styles.** Lesson player, quizzes, calendar, charts, certificates, bookings and so on.
7. **Utilities.** `.m-0`, `.mt-0`, `.nowrap`, `.between`.

**Rule of thumb:** use tokens, never raw colours. New pages compose layout and component classes. Add a utility only when a pattern repeats.

## Conventions

- **Python:** PEP 8 via Ruff (`pyproject.toml`, 140 columns). Imports are sorted, type hints appear on public helpers, and docstrings explain *why*.
- **Naming:** blueprint names match their modules. Admin endpoints live under `/admin/…`, and staff-only endpoints in mixed blueprints are prefixed `admin_` (e.g. `coaching.admin_slots`) so that permission prefixes match them.
- **SQL:** always `?` parameters. Identifiers may only come from fixed whitelists in code.
- **Templates:** extend the right shell, use `_macros.html` for fields, and give every control a label.
- **Tests:** test behaviour against requirements (status codes, database state, what a role can see), not implementation details. Use `make_user` and the CSRF-aware `Client` from `conftest.py`.
- **Migrations:** never edit an applied migration; add a new numbered file. Prefer additive changes, and rebuild tables only when SQLite requires it (the runner disables foreign keys and checks them afterwards).

## Important configuration files

| File | Purpose |
|---|---|
| `.env.example` | All environment variables, with explanations |
| `sumanai/config.py` | Defaults, and how each variable is read |
| `pyproject.toml` | Ruff rules (with reasons for each ignore) and pytest options |
| `.github/workflows/ci.yml` | What must pass before merging |
| `sumanai/permissions.py` | Who can do what in the admin area |
