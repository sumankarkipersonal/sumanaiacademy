# SumanAI Academy

Online academy for AI, Python and Web Development with **Suman Karki**: self-paced courses
plus small live cohorts on Zoom.

**Stack:** Python 3.11+ · Flask 3 · SQLite with numbered migrations (portable to PostgreSQL) ·
server-rendered Jinja · plain CSS/JS · Stripe Checkout and Zoom over their REST APIs (no SDKs) · SMTP email.

**Status:** Phase 1 (MVP) and Phase 2 (LMS, automation, self-paced courses) are complete. 41 automated tests.

## Features

### Public site
- Home: featured cohorts and self-paced courses, latest blog posts, about teaser
- Courses catalogue: search plus filters for topic, level and type (Self-Paced / Scheduled Cohort)
- Course landing pages:
  - **Cohorts:** dates, schedule, seats left, enrollment deadline; the button changes to Sold Out / Closed / Started
  - **Self-paced:** price, estimated hours, lesson count
  - **Both:** curriculum with free preview lessons and an optional preview video
- About Me, Contact (with FAQ), and an instructor **Blog** with categories, tags, search and pagination

### Accounts & payments
- Register / login / password reset, with each student's time zone saved
- Checkout for **cohorts and self-paced courses**:
  - `test` sandbox gateway, or Stripe Checkout plus a signed webhook
  - Order fulfilment is idempotent (safe to run twice) and never over-fills a cohort

### Student learning area
- **My Courses**: progress bars, the next live class, Continue learning
- **Course player**:
  - sidebar with ✓ completion marks
  - Markdown lessons with code blocks and tables
  - YouTube / Vimeo video (privacy-enhanced embeds)
  - mark complete / previous / next
- **Quizzes** (multiple choice, true/false, short answer):
  - auto-graded, with a pass mark and an attempt limit
  - correct answers are revealed only after passing or running out of attempts
- **Assignments**:
  - instructions, deadline (a fixed date, or N days after enrolling), file-type limits
  - upload and re-upload until graded; late work is flagged
- **Grades** page with quiz scores, assignment marks and written feedback
- **Live sessions** hub in each student's own time zone, with a Join button and recordings

### Admin (instructor)
- **Course type** chosen when the course is created; it can't change once students have enrolled
- **Cohort template** (class days, time, length, weeks, seats):
  - each new cohort **generates its full schedule automatically**, keeping local time across daylight-saving changes
  - optionally **creates Zoom meetings** for every session
- Reschedule or cancel a session, with student emails; Zoom meetings move with the session
- **Lesson builder** with Markdown preview, reordering and free-preview flags. Chapters hold lessons plus downloadable files.
- **Quiz builder**, plus **results**: average score, pass count, and the % of students who got each question right (shows which ideas to revisit)
- **Assignment builder**, a **grading queue** (pending / late / graded), and grade + feedback with an email to the student
- **Students & progress** page for each course; manual complimentary enrollment for both course types
- **Blog editor** (draft / publish, Markdown preview), orders, contact inbox, **email log** with delivery status

### Background jobs (`flask run-jobs`)
- Live-class reminders **24 hours, 1 hour and 10 minutes** before each session, in each student's time zone. Never sent twice; if the job was down, stale reminders are skipped.
- Delivery of queued email over SMTP, retrying up to 5 times.

### Security
- Password hashing; CSRF protection on every form
- Session-fixation protection; no open redirects; login and reset pages don't reveal which emails have accounts
- Security headers (CSP, frame-deny, nosniff)
- Markdown can't run scripts: raw HTML is escaped and `javascript:` links are stripped
- Uploads: allowed types only, random stored names, served only to people allowed to see them
- Role and ownership checks on every course, lesson, quiz, assignment, submission and order

## Run it locally

```bash
python -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env              # set SECRET_KEY at minimum
flask --app sumanai init-db       # applies migrations; run again on every deploy
flask --app sumanai create-admin
flask --app sumanai seed-demo     # optional sample cohort course, self-paced course, quiz, assignment, draft blog post
flask --app sumanai run --debug
```

Payments run in **test mode** by default (the checkout page has a "Simulate successful payment" button).

## Tests

```bash
pip install pytest
python -m pytest -q   # 41 tests
```

The tests cover: auth and CSRF; checkout for both course types; the capacity race; webhook signatures; time zones; the
Phase 1 → 2 database upgrade; the course player and access rules; quiz grading and attempt limits; assignment lateness
and grading; Markdown safety; schedule generation across daylight saving; Zoom automation (with a fake Zoom client);
reminders; the email retry queue; and the blog.

## Production setup

1. **Server:** `gunicorn "sumanai:create_app()"` behind HTTPS. Set `SECRET_KEY`, `SITE_URL` and `SESSION_COOKIE_SECURE=true`.
2. **Database:** run `flask --app sumanai init-db` on every deploy; it applies only new migrations.
3. **Cron:** `*/5 * * * * cd /srv/sumanai && .venv/bin/flask --app sumanai run-jobs`
4. **Email:** set the `MAIL_*` settings (any SMTP provider). Until then, mail is kept in Admin → Email log.
5. **Stripe:** set `PAYMENT_GATEWAY=stripe` and `STRIPE_SECRET_KEY`. Add a webhook to `/webhooks/stripe` for `checkout.session.completed` and set `STRIPE_WEBHOOK_SECRET`.
6. **Zoom (optional):** create a *Server-to-Server OAuth* app in the Zoom Marketplace with meeting read/write scopes, then set the `ZOOM_*` settings.

## Project layout

```
sumanai/
  __init__.py        app factory, template filters, CLI (init-db, create-admin, seed-demo, run-jobs)
  config.py          env-driven settings
  migrations/        0001_initial.sql, 0002_phase2.sql  (applied in order by db.init_db)
  db.py              sqlite helpers, transactions, migration runner
  security.py        auth helpers, CSRF, role guards, headers, reset tokens
  enrollment.py      availability rules, idempotent order fulfilment (cohort + self-paced)
  payments.py        test / Stripe gateways, checkout routes, webhook
  lms.py             access rules, safe Markdown, video embeds, progress, quiz grading, deadlines
  scheduling.py      cohort schedule generation from course templates
  zoom.py            Zoom Server-to-Server OAuth client
  mailer.py          email queue + SMTP delivery
  jobs.py            live-class reminders + run_all()
  seed.py            demo content
  public.py auth.py student.py learn.py blog.py admin.py admin_lms.py   blueprints
  content.py         editable homepage/about copy, FAQ, testimonials
tests/
```

## Before launch: content to fill in
- Real testimonials (with permission) in `content.py`; a photo; social links in `.env`.
- Privacy Policy / Terms / Cookie pages (UK GDPR) before taking payments.
- Review the demo lessons, quiz and the **draft** blog post, then edit, publish or delete them.

## Roadmap
- **Phase 3:** student blogs + moderation, course discussion forums, in-app notification centre, advanced analytics,
  site-wide notices, coupons, certificates, refunds through the Stripe API, drip content, student profile analytics.
- **Phase 4:** PostgreSQL + Redis/Celery, performance pass, gamification, affiliates, mobile.
