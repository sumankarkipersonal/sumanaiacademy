# SumanAI Academy: Phase 1 MVP

Online academy for AI, Python and Web Development with **Suman Karki**. Phase 1 is built
around one **Scheduled Cohort Course** (live classes on Zoom), as set out in the project brief.

**Stack:** Python 3.11+ · Flask 3 · SQLite (schema written to move to PostgreSQL) · server-rendered
Jinja templates · plain CSS · Stripe Checkout through its REST API (no SDK).

## What's included

| Area | Features |
|---|---|
| Public site | Home (hero, upcoming cohorts with seats left, about teaser), About Me, Courses (search + level filter), Course landing page (objectives, curriculum split into live and supplementary, cohort dates, schedule, capacity/seats, deadline; the CTA changes to Sold Out / Closed / Started), Contact form with FAQ and honeypot |
| Accounts | Register (password strength meter + server validation, time zone auto-detected), login, logout, forgot/reset password (signed, 1-hour, single-use token) |
| Enrollment & payments | Enroll → order → checkout → fulfilment. The `test` gateway is a sandbox for development; `stripe` uses Stripe Checkout plus a signed webhook. Fulfilment is idempotent and capacity-safe: a payment that arrives after the last seat goes is flagged `refund_required` and never over-fills the cohort |
| Student area | My Courses (next live class), course page with every live session in the **student's time zone**; the Join button unlocks 15 min before class; recordings link; chapter materials (downloads served only to enrolled students); profile with time zone |
| Admin | Dashboard (students, enrollments, revenue, unread messages, upcoming sessions, Zoom links still missing), course create/edit/publish, chapters (reorder), material upload / video links, cohorts (dates, price, capacity, deadline, status), live sessions with Zoom & recording links, reschedule / cancel with student email notice, manual complimentary enroll / unenroll, orders + mark refunded, contact inbox, email log |
| Security | Werkzeug password hashing, CSRF on every form, session fixation protection, no open redirects, no account enumeration (login and forgot password), CSP / X-Frame-Options / nosniff headers, upload type allow-list + random stored names, role guards, ownership checks on orders |

## Run it locally

```bash
python -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env            # then set SECRET_KEY
flask --app sumanai init-db
flask --app sumanai create-admin   # prompts for email + password
flask --app sumanai seed-demo      # optional: sample "AI Foundations" cohort
flask --app sumanai run --debug
```

Open http://127.0.0.1:5000. Log in with the admin account → **Admin**. Payments run in **test mode**
by default: the checkout page has a "Simulate successful payment" button.

## Tests

```bash
pip install pytest
python -m pytest -q        # 25 tests: auth, CSRF, checkout, capacity race, webhook signature, time zones, admin flows, uploads
```

## Going live with Stripe

1. Set `PAYMENT_GATEWAY=stripe`, `STRIPE_SECRET_KEY`, a strong `SECRET_KEY`, and `SESSION_COOKIE_SECURE=true`.
2. In the Stripe dashboard add a webhook to `https://<your-domain>/webhooks/stripe` for
   `checkout.session.completed`, then copy its signing secret into `STRIPE_WEBHOOK_SECRET`.
3. Serve with a WSGI server behind HTTPS, e.g. `gunicorn "sumanai:create_app()"`.
4. Issue refunds in the Stripe dashboard, then click **Mark refunded** on the Orders page (refunds through the API are Phase 3).

## Project layout

```
sumanai/
  __init__.py     app factory, template filters, CLI (init-db, create-admin, seed-demo)
  config.py       env-driven settings
  schema.sql      database schema
  db.py           sqlite helpers + transactions
  security.py     auth helpers, CSRF, role guards, headers, reset tokens
  enrollment.py   availability rules + idempotent order fulfilment
  payments.py     gateways (test / Stripe), checkout routes, webhook
  public.py auth.py student.py admin.py   blueprints
  content.py      editable homepage / about copy, FAQ, testimonials
  mailer.py       email (logged to outbox table in Phase 1)
  templates/ static/
tests/
```

## Before launch: content to fill in

- `sumanai/content.py`: check the bio wording; add **real** testimonials (with permission) to show that section.
- `.env`: `LINKEDIN_URL`, `GITHUB_URL`, `YOUTUBE_URL`, `SUPPORT_EMAIL`.
- Add a professional photo (see the comment in `templates/public/about.html`).
- Privacy Policy / Terms / Cookie pages (needed for UK GDPR before taking payments).
- Connect a real email provider in `mailer.py` (Phase 2). Until then emails only appear under **Admin → Email log**.

## Roadmap (from the brief)

- **Phase 2:** self-paced courses + lesson player, cohort templates that auto-generate schedules, Zoom API meetings, quizzes/assignments/grading, email provider + live-class reminders, instructor blog.
- **Phase 3:** student blogs + moderation, course forums, advanced analytics, site notices, coupons, certificates, refunds through the API.
- **Phase 4:** performance/caching (Redis, Celery), PostgreSQL, gamification, affiliates, mobile.
