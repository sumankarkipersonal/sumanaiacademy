# SumanAI Academy

Online academy for AI, Python and Web Development with **Suman Karki**: self-paced courses
plus small live cohorts on Zoom.

**Stack:** Python 3.11+ · Flask 3 · SQLite with numbered migrations (portable to PostgreSQL) ·
server-rendered Jinja · plain CSS/JS · Stripe Checkout and Zoom over their REST APIs (no SDKs) · SMTP email.

**Status:** Phases 1–6 are complete, followed by a security, quality and UX audit (see [CHANGELOG.md](CHANGELOG.md)).
232 automated tests.

**Documentation:** [audit report](docs/SOFTWARE_AUDIT_REPORT.md) · [security report](docs/SECURITY_AUDIT_REPORT.md) ·
[QA report](docs/QA_TEST_REPORT.md) · [codebase structure](docs/CODEBASE_STRUCTURE.md) ·
[production deployment guide](docs/PRODUCTION_DEPLOYMENT_GUIDE.md)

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

### Growth & engagement (Phase 4)
- **Gamification:**
  - XP and 10 levels (Newcomer → Legend) earned from lessons, quizzes, assignments, certificates and community posts
  - daily learning streaks in each student's own time zone
  - 14 badges, each with a notification when earned
  - an **opt-in** leaderboard showing first name and initial only
  - an Achievements page, with level and streak shown on My Courses
- **Affiliate programme:**
  - anyone can apply with a referral code; the admin approves, rejects or suspends and sets the commission rate (default 20%)
  - `?ref=CODE` works on any page; clicks are counted once per visit
  - credit is last-click, within 30 days if the visitor allows the referral cookie; self-referrals are ignored
  - commissions start *pending* and are approved after the 14-day refund window; a refund voids them
  - the admin records payouts; affiliates get a dashboard with clicks, sales, conversion and earnings
- **Marketing:**
  - newsletter sign-up in the footer, an opt-in at registration (never pre-ticked), and a profile toggle; consent dates are recorded
  - one-click unsubscribe (RFC 8058 `List-Unsubscribe` headers)
  - newsletter broadcasts with a test send; subscribers CSV export
  - **Mailchimp** audience sync with `student` and course tags
  - **CRM webhook** with signed JSON events (`user.registered`, `order.paid`, `newsletter.*`, `certificate.issued`) for Zapier, HubSpot or Make
  - **abandoned-checkout** reminder (opted-in students only)
  - **campaign attribution** (`utm_*`) and analytics for revenue and sign-ups by source
- **Privacy:** referral and campaign data is kept for the current visit only. It is stored for 30 days only after the visitor
  accepts a small consent banner, which appears only to visitors who arrived through such a link (UK PECR).
- **Installable app (PWA):**
  - web manifest and icons, so the site can be added to the home screen and opens full screen like an app
  - a service worker caches only versioned static files and an offline page; signed-in pages are never stored on the device
- **Mobile & accessibility:**
  - CSS-only ☰ menu on phones; the course outline collapses on phones
  - charts scroll sideways rather than shrink
  - touch-sized buttons, and 16px form text so iOS doesn't zoom into fields
  - skip-to-content link, visible focus rings, reduced-motion support
  - checked with phone-width screenshots (390px) of student and admin pages: no sideways scrolling

### Performance (Phase 4)
Measured on a generated dataset of 3,000 students, 30 courses, 9,000 enrollments and 214,000 lesson completions:

| Page | Before | After |
|---|---|---|
| Admin analytics | 2,774 ms · 7,557 queries | ~260 ms uncached · **~13 ms** cached (60 s) |
| Admin course students | 471 ms · 1,163 queries | **42 ms · 14 queries** |
| Admin orders | 367 ms | **51 ms** (time-zone list cached) |
| Course player / grades | 14–22 ms · 37–43 queries | 13–14 ms · 16–18 queries, no longer growing with course size |
| Course catalogue | 33 queries | 4 queries |

What changed:
- batched progress and certificate queries (no per-student or per-chapter loops)
- about 20 indexes
- SQLite WAL mode with a busy timeout, so several workers and cron can write without "database is locked" errors
- a cached time-zone list
- a 60-second analytics cache with "Refresh now"
- fingerprinted static URLs cached for a year
- `private, no-store` on private downloads and `private, no-cache` on signed-in pages

Regression tests check that query counts stay flat as courses and classes grow.

### Phase 5: completing the brief
- **Staff roles**: super admin, instructor, teaching assistant (limited to assigned courses), content manager and
  support. Every admin page maps to a permission (`permissions.py`); new pages are admin-only until opened up.
  Staff manage and **preview** courses but never take part as learners: only student accounts buy, enroll,
  record progress or earn certificates (see [docs/ROLE_PERMISSION_MATRIX.md](docs/ROLE_PERMISSION_MATRIX.md)).
- **Student directory**: search and filters, a full profile per student (courses, progress, quizzes, assignments,
  attendance, orders, certificates, login history, activity timeline, time spent), private staff notes, role changes.
- **Account self-service**: change password, change email (confirmed by a link to the new address), profile photo,
  country, interests and bio.
- **Logo & branding** (Admin → Logo & branding): upload, preview, replace or remove the site logo (SVG/PNG/JPG/WebP) and the browser icon; brand colours from the Logo Design Plan.
- **Site settings & CMS**: site name, instructor photo, currency, time zone, social links, About video and research
  links, GA4 ID, All-Access prices; an integrations status page (secrets stay in `.env`); editable pages, including
  Privacy, Terms and Cookie templates; editable email templates with preview.
- **Sales**: PayPal alongside Stripe (students choose), refunds through the gateway API, course bundles, the All-Access
  subscription (Stripe recurring billing; webhooks renew and end it), paid certificates, cohort-specific coupons,
  free and paid **events** (webinars, Q&As, workshops, bootcamps) with .ics files and reminders.
- **Waitlists**: join when a cohort is full (or set to "Waitlist only"); `run-jobs` emails the next in line when seats
  free up. "Notify me" for courses without dates; creating a cohort emails them.
- **Reviews & testimonials**: star ratings from enrolled students (optional moderation), testimonials managed in admin,
  course and event JSON-LD, Open Graph tags, course thumbnails and SEO fields, `sitemap.xml` and `robots.txt`.
- **Content**: drip release by days-after-enrollment or a fixed date (chapters and lessons), lesson resources,
  self-hosted video streaming (range requests), Vimeo private links and Wistia, drag-and-drop reordering, timed quizzes
  (server-enforced), fill-in-the-blank questions, quizzes inside lessons, editor image uploads.
- **Grading**: rubrics, feedback files, filters by cohort/student/assignment, ZIP download, quiz attempt review and
  score overrides with a note to the student.
- **Live teaching**: a month calendar, attendance (manual or imported from Zoom's participant report), uploaded
  recordings with a publish switch, a host "Start meeting" link.
- **Growth**: lead magnets (email-gated downloads), email sequences for subscribers and new students, newsletter
  segments, new-course alerts matched to students' interests, pop-up site notices.
- **Analytics**: time spent learning, live attendance rates, students by country, revenue by product type.

### Phase 6: coaching bookings and finishing touches
- **1-on-1 coaching & small-group bookings** (`/coaching`): the instructor creates offerings (length, price, seats)
  and publishes availability: a time window on chosen days is split into bookable slots (overlaps are skipped).
  Students pick a time, say what they'd like to cover and pay through the normal checkout (free sessions book at once).
  They get a confirmation email, a calendar file, reminders 24 h and 1 h before, a Zoom link (created automatically when
  Zoom is set up) and a **My bookings** page. Students can cancel up to 24 hours before (paid bookings are flagged for a
  refund in Orders); the instructor can cancel a slot, which emails everyone booked. Booked sessions appear on the admin
  calendar, and coaching revenue on the analytics page.
- **Image upload in the editors** (lessons, assignments, instructor blog, student blog): the image is inserted at the
  cursor as Markdown.
- **Course thumbnails** on the catalog, homepage and My Courses (a branded placeholder when none is uploaded).
- **Catalog sorting**: A–Z, newest, price (low/high), starting soonest, skill level.
- **My progress** now shows time spent learning (total, last 7 days, per course) and live-class attendance.

### Background jobs (`flask run-jobs`)
- Phase 5–6 add: event and coaching reminders (24 h and 1 h), waitlist seat alerts, drip-unlock notifications, email sequences,
  new-course interest alerts and All-Access expiry.
- Live-class reminders **24 hours, 1 hour and 10 minutes** before each session, in each student's time zone. Never sent twice; if the job was down, stale reminders are skipped.
- Assignment deadline alerts 24 hours before each student's due date (fixed or enrollment-relative), sent once.
- Abandoned-checkout reminders; affiliate commission approval after the refund window.
- Mailchimp subscriber sync and CRM webhook delivery (retried up to 8 times).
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
pip install -r requirements-dev.txt
python -m pytest -q          # 232 tests
ruff check sumanai tests     # lint (config in pyproject.toml)
bandit -q -r sumanai -lll    # security lint
pip-audit -r requirements.txt
```

The same checks run in CI (`.github/workflows/ci.yml`). `tests/test_hardening.py` checks every admin URL against
every role, plus login lockout, session revocation, the audit log and the admin/student separation.

The tests cover: auth and CSRF; checkout for both course types; the capacity race; webhook signatures; time zones; the
Phase 1 → 2 and Phase 2 → 3 database upgrades; the course player and access rules; quiz grading and attempt limits; assignment lateness
and grading; Markdown safety; schedule generation across daylight saving; Zoom automation (with a fake Zoom client);
reminders; the email retry queue; the blog; student blogging and moderation; comments; forums; the notification centre;
notices; announcement targeting; coupon rules and checkout; certificates; analytics and CSV export; deadline alerts;
query-count regressions; HTTP caching; streaks, badges and the opt-in leaderboard; the full affiliate commission lifecycle;
cookie consent; newsletter consent and one-click unsubscribe; CRM webhook signing and retries; Mailchimp sync;
abandoned-checkout reminders; and the PWA files.

## Production setup

The full procedure (systemd, nginx, backups, monitoring, rollback) is in
[docs/PRODUCTION_DEPLOYMENT_GUIDE.md](docs/PRODUCTION_DEPLOYMENT_GUIDE.md). In short:

1. **Server:** `gunicorn -w 3 "sumanai:create_app()"` behind HTTPS (nginx/Caddy). Set `APP_ENV=production`, a strong `SECRET_KEY`,
   `SITE_URL`, `SESSION_COOKIE_SECURE=true` and `TRUST_PROXY_HOPS=1` (behind nginx). Let the proxy gzip/brotli-compress text responses. The installable app (service worker)
   needs HTTPS.
2. **Database:** run `flask --app sumanai init-db` on every deploy; it applies only new migrations.
3. **Cron:** `*/5 * * * * cd /srv/sumanai && .venv/bin/flask --app sumanai run-jobs`
4. **Email:** set the `MAIL_*` settings (any SMTP provider). Until then, mail is kept in Admin → Email log.
5. **Stripe:** set `PAYMENT_GATEWAY=stripe` and `STRIPE_SECRET_KEY`. Add a webhook to `/webhooks/stripe` for `checkout.session.completed` and set `STRIPE_WEBHOOK_SECRET`.
6. **Marketing (optional):** set `MAILCHIMP_*` and/or `CRM_WEBHOOK_URL` + `CRM_WEBHOOK_SECRET`. List them as processors
   in your privacy policy.
7. **Zoom (optional):** create a *Server-to-Server OAuth* app in the Zoom Marketplace with meeting read/write scopes, then set the `ZOOM_*` settings.

## Project layout

```
sumanai/
  __init__.py        app factory, template filters, CLI (init-db, create-admin, seed-demo, run-jobs)
  config.py          env-driven settings
  migrations/        0001_initial.sql … 0004_phase4.sql  (applied in order by db.init_db)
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
  cache.py           tiny in-process TTL cache (analytics, leaderboard)
  gamification.py    XP, levels, streaks, badges, leaderboard
  affiliates.py      affiliate programme, commissions, payouts
  tracking.py        referral/campaign attribution with cookie consent
  marketing.py       newsletter, unsubscribe, Mailchimp sync, CRM webhook, abandoned-checkout reminders
  pwa.py             web manifest, service worker, offline page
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
- **Possible next steps:**
  - PostgreSQL + Redis, when one server is no longer enough. The data layer is small, and the TTL cache has a Redis-shaped interface.
  - native mobile apps, only if the installable web app proves too limited
- **Deliberately not built**: a React front end, PostgreSQL/Celery/Redis and native iOS/Android apps (the installable
  web app covers phones). Lesson and blog text stays Markdown (with image upload) rather than a WYSIWYG editor.
- **Before launch**: have the Privacy/Terms/Cookie templates reviewed for your business; set All-Access prices only after
  the Stripe webhook is configured (`checkout.session.completed`, `invoice.paid`, `customer.subscription.deleted`).
