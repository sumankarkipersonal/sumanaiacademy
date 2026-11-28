# SumanAI Academy

Online academy for AI, Python and Web Development with **Suman Karki**: self-paced courses
plus small live cohorts on Zoom.

**Stack:** Python 3.11+ · Flask 3 · SQLite with numbered migrations (portable to PostgreSQL) ·
server-rendered Jinja · plain CSS/JS · Stripe Checkout and Zoom over their REST APIs (no SDKs) · SMTP email.

**Status:** Phase 1 (MVP), Phase 2 (LMS, automation, self-paced courses) and Phase 3 (community, analytics,
communication tools, coupons, certificates) are complete. 58 automated tests.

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

### Community (Phase 3)
- **Student blogging:** enrolled students write posts (Markdown with preview), save drafts and submit them for review.
  Each post shows its status (Pending review / Published / Changes requested), plus the instructor's feedback.
  Published posts are locked for the student.
- **Moderation:** a review queue in Admin → Blog with Approve & publish / Request changes (with a private note) / Edit
  before publishing, Unpublish, and **Featured** posts (shown first on the blog and homepage)
- **Blog comments:** on all published posts, with one level of replies and author/instructor badges. Admin → Comments
  can approve, mark as spam or delete. Optional approval-before-publishing in Admin → Settings.
- **Course discussion forums:** threads per course, optionally tied to a lesson ("Discuss this lesson"), with search,
  Markdown, an instructor badge, and pin / lock / delete. Only enrolled students and the admin can see them.
- Blog listing shows the author of each post, with tabs for All / From Suman / Student posts.

### Notifications & communication (Phase 3)
- **Notification centre:** bell icon with unread count and a dropdown, a full list, and mark-as-read. Notifications are sent for:
  - enrollment confirmation
  - graded assignments
  - forum replies and blog comments
  - blog review decisions
  - live-class reminders
  - schedule changes and cancellations
  - new recordings
  - certificates
  - **assignment deadline alerts** (24 h before, sent once per student)
- **Targeted announcements:** to all students, one course, one cohort or one student, in-app with optional email, plus a sent log
- **Site-wide notices:** banners with a style, a link and an optional start/end window; visitors can dismiss them

### Sales, analytics & certificates (Phase 3)
- **Coupons:**
  - percentage or fixed amount
  - all courses or one course (including its cohorts)
  - minimum spend, total and per-student limits, start and expiry dates, on/off switch
  - entered on the course page; a 100% coupon enrolls straight away
  - codes already used on orders are kept for your records (deactivate instead of deleting)
- **Admin analytics:**
  - date-range filter (7/30/90/365 days, all time, custom)
  - revenue by course type, course and cohort; revenue in the last 24h/7d/30d
  - charts of revenue, enrollments and sign-ups over time (with a table view)
  - most popular courses; active students; students by time zone
  - self-paced completion rates, quiz pass rate, on-time assignments, community activity
  - a **cohort performance** table
- **Transactions CSV export**, filterable by period and status (protected against formula injection)
- **My progress** for students:
  - enrolled / in-progress / completed courses
  - quiz scores and average
  - on-time vs late assignments and grades
  - certificates and community activity
- **Certificates of completion:**
  - eligibility: every lesson complete, every quiz passed, every assignment graded
  - students claim them from the course overview; the admin can issue or revoke them per student
  - each has a public verification page (`/certificates/<code>`) that prints to PDF

### Background jobs (`flask run-jobs`)
- Live-class reminders **24 hours, 1 hour and 10 minutes** before each session, in each student's time zone. Never sent twice; if the job was down, stale reminders are skipped.
- Assignment deadline alerts 24 hours before each student's due date (fixed or enrollment-relative), sent once.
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
python -m pytest -q   # 58 tests
```

The tests cover: auth and CSRF; checkout for both course types; the capacity race; webhook signatures; time zones; the
Phase 1 → 2 and Phase 2 → 3 database upgrades; the course player and access rules; quiz grading and attempt limits; assignment lateness
and grading; Markdown safety; schedule generation across daylight saving; Zoom automation (with a fake Zoom client);
reminders; the email retry queue; the blog; student blogging and moderation; comments; forums; the notification centre;
notices; announcement targeting; coupon rules and checkout; certificates; analytics and CSV export; and deadline alerts.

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
  migrations/        0001_initial.sql, 0002_phase2.sql, 0003_phase3.sql  (applied in order by db.init_db)
  db.py              sqlite helpers, transactions, migration runner
  security.py        auth helpers, CSRF, role guards, headers, reset tokens
  enrollment.py      availability rules, idempotent order fulfilment (cohort + self-paced)
  payments.py        test / Stripe gateways, checkout routes, webhook
  lms.py             access rules, safe Markdown, video embeds, progress, quiz grading, deadlines
  scheduling.py      cohort schedule generation from course templates
  zoom.py            Zoom Server-to-Server OAuth client
  mailer.py          email queue + SMTP delivery
  jobs.py            live-class reminders, assignment deadline alerts + run_all()
  notifications.py   notification centre, notify(), site notices, announcement audiences
  coupons.py         coupon validation & discounts
  certificates.py    completion rules, issuing, public verification page
  analytics.py       admin analytics, transactions CSV, student progress page
  settings.py        admin-editable site settings (student blogging, comments)
  seed.py            demo content
  public.py auth.py student.py learn.py blog.py admin.py admin_lms.py   blueprints
  forum.py community.py admin_community.py                            Phase 3 blueprints
  content.py         editable homepage/about copy, FAQ, testimonials
tests/
```

## Before launch: content to fill in
- Real testimonials (with permission) in `content.py`; a photo; social links in `.env`.
- Privacy Policy / Terms / Cookie pages (UK GDPR) before taking payments.
- Review the demo lessons, quiz and the **draft** blog post, then edit, publish or delete them.
- Deactivate or delete the demo coupon **WELCOME10** (10% off) in Admin → Coupons.

## Roadmap
- **Not yet built** (in the brief, outside Phases 1–3): drip content, refunds through the Stripe API, 1-on-1 coaching
  bookings, waitlists, live attendance tracking, an admin student directory with notes, staff roles (TA/moderator),
  editable email templates, a rich-text (WYSIWYG) editor instead of Markdown, profile photos and email change.
- **Phase 4:** PostgreSQL + Redis/Celery, performance pass, gamification, affiliates, mobile.
