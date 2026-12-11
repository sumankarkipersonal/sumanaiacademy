# Security Audit Report: SumanAI Academy

**Date:** 2026-11-29.
**Environment:** local development copy only. All dynamic testing ran against temporary test databases or a copy of the development database; no production system was touched.
**Standard:** OWASP Top 10 (2021), with OWASP ASVS 4.0 level 1 and 2 requirements where they apply.

> No software can be shown to be free of vulnerabilities. This report lists what was examined, what was found and fixed, how each fix was verified, and what remains.

## 1. Authentication

| Control | Before | After | Evidence |
|---|---|---|---|
| Password storage | Werkzeug `generate_password_hash` (scrypt, salted). Good. | Unchanged. | Code review |
| Password policy | 10+ characters, mixed case, a digit. | Also a 128-character maximum, so very long inputs can't make hashing expensive. | `test_registration_rejects_oversized_fields` |
| Brute force | None. | 5 failures per account and 30 per network in 15 minutes, then a temporary lock. The lock is checked before the password, and it expires on its own (a stranger can't lock someone out permanently). | `test_login_locks_after_repeated_failures…`, `test_unknown_emails_are_rate_limited_too` |
| Account enumeration | Login and reset already gave identical responses with equal timing (dummy hash). | Unchanged. Registration still reveals existing emails (accepted, rate-limited). | Code review, reset test |
| Session fixation | The session was cleared at login. Good. | Unchanged. | Code review |
| Session invalidation | Logout cleared the session, but a password change left other sessions valid. | A keyed credential fingerprint is stored in the session and checked on every request. Changing or resetting a password signs out all other sessions. | `test_changing_password_signs_out_other_sessions_but_keeps_this_one` |
| Session lifetime and cookies | HttpOnly, SameSite=Lax, Secure configurable; 31 days. | 14 days (`SESSION_DAYS`). Secure cookies are *required* when `APP_ENV=production`. | `test_production_refuses_weak_secret_and_insecure_cookies` |
| Password reset | Signed, 1-hour, single-use tokens. The payload exposed 12 characters of the password hash. | The payload carries an HMAC fingerprint instead, and reset emails are capped at 3 per address per hour and 10 per network per hour. | `test_reset_token_carries_no_part_of_the_password_hash_and_is_single_use`, `test_password_reset_emails_are_capped_per_address` |
| MFA | None. | **Not implemented**. Recommended for super admins (see Unresolved). | |

## 2. Authorization

**Model:** `permissions.py` maps every admin endpoint to one of 12 permissions; roles grant sets of permissions. Unknown endpoints default to super-admin only. TAs are additionally limited to their assigned courses (`require_course_scope` and `staff_courses`).

| Check | Result |
|---|---|
| Function level (vertical) | A full role × route matrix over all 126 `/admin` routes and 7 identities (anonymous plus 6 roles), sending GET and POST. Anonymous users are redirected to login, students get 403, and staff get 403 unless their role holds the permission. **0 failures.** This is now a permanent test: `test_every_admin_route_enforces_role_permissions`. |
| Defence in depth | Added `enforce_admin_area`, a `before_request` hook that applies the same map to every `/admin` URL, so a view that loses its decorator is still protected. Verified by `test_admin_area_guard_protects_views_missing_their_decorator`; a mutation check (hook removed) makes that test fail. |
| Object level (horizontal) | **Found:** TAs could manage enrollments and reviews outside their courses (High and Medium). **Fixed** and tested; a mutation check confirms the enrollment test fails without the fix. Also reviewed: grading, submissions, quiz attempts, rubric, certificates, student detail and notes, forum moderation, lesson and resource downloads, bookings, the booking calendar file, notifications and blog posts. Each checks ownership or course scope. |
| Privilege escalation | Role changes require the `settings` permission (super admin), are refused on your own account, and always keep at least one super admin. The `role` field is never taken from any other form. |
| Mass assignment | Course, cohort and other forms build the update dict from fixed field whitelists (`COURSE_FIELDS` and similar). No endpoint writes request keys straight into SQL. |
| UI vs server | Menus are filtered by role (`navigation.py`), but this is presentation only. Every page is enforced on the server. `test_admin_menu_only_lists_what_the_role_can_open` also opens every link the menu offers. |

## 3. Injection and output encoding

| Class | Result |
|---|---|
| SQL injection | Every query uses `?` parameters. All 31 f-string SQL statements Bandit flagged were traced: they interpolate only constant fragments (`{paid}`, `{opted}`), whitelisted column or table names (`{column}` picked from two literals, `{table}` from two literals), or generated `?` lists. **No injection path.** |
| XSS | Jinja autoescaping is on. Markdown is rendered with raw HTML disabled, and every link and image URL is checked against a scheme allow-list after decoding entities. **Correction:** the first pass called the earlier regex filter safe. The second pass bypassed it with entity-encoded schemes; see S7 in section 11. The 5 `Markup()` uses are on escaped or sanitised content (reviewed and annotated). The CSP limits scripts to `'self'`, with no inline script. |
| SSTI | No user input reaches `render_template_string` or the template source. Email templates edited by admins use `str.format` placeholders from a fixed list. |
| Command injection or unsafe deserialisation | No `subprocess`, `os.system`, `pickle`, `yaml.load` or `eval`. |
| Path traversal | Uploads are stored under random UUID names, served with `send_from_directory` (which blocks traversal), and filenames pass through `secure_filename`. |
| Open redirect | `next` parameters go through `safe_next_url` (same-site relative paths only). Referrer-based redirects check `request.host_url`. |

## 4. Web application security

| Area | Result |
|---|---|
| CSRF | A session token on every POST (form field or `X-CSRF-Token` header), compared in constant time. The only exemptions are the Stripe webhook (signature-verified) and RFC 8058 one-click unsubscribe (signed token). |
| CORS | No CORS headers are sent; the app is same-origin only. |
| Clickjacking | `X-Frame-Options: DENY` and now CSP `frame-ancestors 'none'`. |
| Headers | CSP (adds `object-src 'none'`, `base-uri 'self'`, `frame-ancestors 'none'` and PayPal in `form-action`), HSTS on HTTPS deployments, `nosniff`, `Referrer-Policy`, `Permissions-Policy` and `Cross-Origin-Opener-Policy`. Verified by `test_security_headers` and `test_hsts_when_cookies_are_secure`. |
| Information disclosure | 500 responses show only a reference id; the details go to the server log. `test_internal_errors_show_a_reference_not_details` raises an error carrying a fake secret and checks it never reaches the page or the JSON response. Debug mode is never enabled by the app itself. |
| File uploads | Extension allow-lists, magic-byte signature checks (PNG, JPEG, GIF, WebP, PDF, ZIP), size limits (global `MAX_CONTENT_LENGTH` plus a per-area limit), random stored names, and private areas served only after access checks. SVG is not accepted, so no script can arrive in images. |
| Caching | Private files and signed-in pages get `private, no-store` or `no-cache`. |
| Abuse | Rate limits on login, registration (10 per hour per network), password reset, the contact form (5 per hour) and newsletter sign-up (10 per hour). The honeypot fields are kept. |

## 5. API and endpoint security

The app has no public versioned API. Its JSON endpoints serve its own pages: lesson time heartbeats, editor image upload, curriculum reordering, and the Stripe and PayPal callbacks.

- **Authentication and authorization:** every one is login-, staff- or signature-protected. Reordering checks that the submitted id set matches the course exactly, so it rejects ids from other courses.
- **Size limits:** `MAX_CONTENT_LENGTH` applies globally, and the text fields that were changed are now capped.
- **Pagination:** list pages are paginated (students: 50 rows, audit log: 100) or capped (`LIMIT 200`/`300`).
- **Errors:** fetch clients now get `{"ok": false, "error": …}` JSON with no internals.

## 6. Database security

- **Access:** SQLite file under `instance/` (git-ignored), with no network listener. In production, restrict file permissions to the service user (see the deployment guide).
- **Credentials:** none are needed for SQLite. All secrets come from environment variables, and `.env` is git-ignored.
- **Integrity:** foreign keys are on. Migrations are transactional with a foreign-key check, and 0007 is additive only. Seat and booking capacity checks use `BEGIN IMMEDIATE`.
- **Sensitive data:** passwords are hashed. Login records keep only a shortened IP prefix. Rate-limit rows are pruned after 2 days by `run-jobs`.
- **Backups:** `flask backup-db`, tested by `test_backup_db_command_writes_a_verified_copy`.

## 7. Dependencies and secrets

| Check | Tool | Result |
|---|---|---|
| Known vulnerabilities (runtime requirements) | `pip-audit -r requirements.txt` | No known vulnerabilities found |
| Known vulnerabilities (whole venv) | `pip-audit` | No known vulnerabilities found |
| SAST | Bandit 1.9.4 (`-ll`) | **0 high**; 42 medium, all reviewed as false positives (sections 3 and 4) |
| Lint, including the flake8-bandit `S` rules | Ruff 0.17.6 | All checks passed |
| Secrets in the repository | `git grep` over tracked files plus a search of the new files for common key formats (Stripe `sk_live_`/`sk_test_`, AWS `AKIA…`, private-key blocks, GitHub and Slack tokens, Google API keys); a check for tracked `.env`, `.pem` and `.key` files; a review of the `.env.example` placeholders | No matches; `.env` is git-ignored and untracked. (No dedicated scanner such as gitleaks was run.) |
| Dependency count | `requirements.txt` | 5 runtime packages; nothing new was added at runtime |

## 8. Security testing performed

| Type | What was done |
|---|---|
| SAST | Bandit and Ruff `S` rules, plus a manual code review of auth, permissions, uploads, Markdown, payments and redirects. |
| SCA | pip-audit. |
| DAST (custom, non-destructive) | The role × route matrix scan (126 routes × 7 identities) and object-level tests for TA scope. A 900-page authenticated crawl on a copy of the development data found no 500s and no broken internal links. Header, error-disclosure, rate-limit and session tests ran against the running app. |
| Not performed | A third-party DAST scanner (such as OWASP ZAP) and penetration testing of a deployed HTTPS environment: **NOT VERIFIED**. |

## 9. Fixed vulnerabilities (summary)

| # | Severity | Issue | Status |
|---|---|---|---|
| 1 | High | TA could grant and cancel enrollments outside assigned courses | Fixed, tested |
| 2 | High | No brute-force protection on login | Fixed, tested |
| 3 | High | Password change or reset didn't revoke other sessions | Fixed, tested |
| 4 | Medium | Reset token exposed part of the password hash | Fixed, tested |
| 5 | Medium | TA could moderate reviews of any course | Fixed, tested |
| 6 | Medium | No audit trail of admin actions | Fixed, tested |
| 7 | Medium | Reset, registration, contact and newsletter forms not throttled | Fixed, tested (reset) / code-reviewed (others) |
| 8 | Medium | Client IP wrong behind a reverse proxy | Fixed (`TRUST_PROXY_HOPS`); behaviour behind a real proxy NOT VERIFIED |
| 9 | Medium | Production could start with a development secret or insecure cookies | Fixed, tested |
| 10 | Medium | CSP could block the redirect to PayPal | Fixed; a live PayPal redirect is NOT VERIFIED |
| 11 | Low | Missing hardening headers | Fixed, tested |
| 12 | Low | Session lifetime of 31 days | Reduced to 14 (configurable) |

## 10. Unresolved and accepted risks

| Risk | Impact | Reason | Recommended action |
|---|---|---|---|
| No MFA for staff | A phished super-admin password gives full control | Changes the staff login flow; needs your decision | Add TOTP for the `admin` role (and optionally all staff) |
| Registration reveals existing emails | An attacker can check whether a known email has an account | Better UX for real students; rate-limited | Accept, or change to "check your email" confirmation-first registration |
| `style-src 'unsafe-inline'` | CSS injection could restyle a page (no script execution) | 145 data-driven inline style attributes | Move remaining widths to CSS custom properties set via `data-` attributes |
| Live integrations untested | Payment, Zoom or email failures in production | No sandbox credentials were available | Test each gateway with sandbox keys before launch |
| No external DAST or penetration test | Unknown unknowns | Out of scope for a local audit | Run OWASP ZAP baseline against staging |
| Old email address not told about an email change | A hijacked session plus the password can move the account quietly | Needs a new email template | Send a notice to the old address on confirmation |
| Concurrent quiz submissions | `max_attempts` can be exceeded by one | Low impact | Count attempts inside a write transaction |

## 11. Second-pass review: payments, sanitising and content gating

A second, adversarial review targeted the paths where money or trust changes hands: checkout, gateway callbacks, fulfilment, refunds, reconciliation, the Markdown sanitiser and drip-released content. It found problems the first pass had missed, including one that the first pass had **wrongly reported as safe** (the Markdown sanitiser, section 3).

| # | Severity | Finding | Failure scenario | Fix | Evidence |
|---|---|---|---|---|---|
| S1 | **Critical** (configuration) | The built-in `test` gateway lets any student mark their own order paid. It was the default for `PAYMENT_GATEWAY`, and any misspelt value silently fell back to it. The first pass only *logged a warning* in production. | A deploy that forgets `PAYMENT_GATEWAY`, or sets `strpe`, gives every course, bundle and booking away for free. | Startup now fails on an unknown gateway name in any environment. With `APP_ENV=production` it also fails if `test` is enabled, or if Stripe or PayPal is enabled without its keys and webhook secret. | `test_production_refuses_the_free_test_gateway…`, `test_misspelt_gateway…` |
| S2 | High | The Stripe webhook fulfilled whichever order id the session's metadata named, without checking that the session was that order's payment. | On a Stripe account shared with another shop or app that also sets `order_id` metadata, that shop's payments unlock our orders. | The session must match the order's gateway, its stored session id, its amount and its currency. Mismatches are logged and ignored. | `test_webhook_ignores_sessions_that_are_not_this_orders_payment` |
| S3 | High (reliability, customer money) | PayPal has no webhook. If the capture call timed out after PayPal had taken the money, or the buyer closed the tab before returning, the order stayed `pending` forever. | The student is charged and never gets access, and nobody is told. | New `reconcile_pending_orders` job (the first step of `run-jobs`). It asks Stripe or PayPal about unpaid orders from the last 2 days, older than 10 minutes. Approved PayPal orders are captured, and PayPal captures carry `PayPal-Request-Id`, so a retry cannot capture twice. | `test_reconciliation_settles_paid_stripe_orders…`, `test_reconciliation_captures_approved_paypal_orders_once` |
| S4 | Medium | A payment confirmed for an order already marked `failed` was silently ignored. | The checkout start errored after the gateway session existed and the student paid anyway: charged, with no access. | `failed` orders can be fulfilled by a *confirmed* payment. Only verified paths call fulfilment; the test gateway still requires `pending`. | Same reconciliation test (the `failed` order) |
| S5 | Medium | Refunds weren't protected against double submission: two clicks or two admins sent two gateway refunds. | The second refund either errors confusingly or, for partially captured amounts, refunds more than once. | The order is claimed atomically (`refund_ref`) before the gateway call. The claim is released on failure and expires after 10 minutes if a request crashes. Refunds send `Idempotency-Key` (Stripe) or `PayPal-Request-Id`. | `test_refund_is_claimed…`, `test_failed_refund_releases_its_claim`, `test_gateway_refunds_carry_idempotency_keys` |
| S6 | Medium | PayPal captures and Stripe session confirmations were trusted without comparing the amount and currency. | A capture for a different amount (a misconfigured order, or a tampered or replayed order id) would be fulfilled. | Both now compare amount and currency with the order. | `test_paypal_capture_for_a_different_amount_is_not_honoured` |
| S7 | Medium (High without the CSP) | **The Markdown sanitiser could be bypassed.** It was a regex over the output, so entity-encoded schemes (`&#106;avascript:`, `java&#x09;script:`, `javascript&colon;`) passed through, and browsers decode those. Students can write Markdown in forum posts and blog posts. | Stored XSS through a link in a forum post. Today the CSP (`script-src 'self'`) stops the script from running, so the sanitiser was the only layer that was broken, but loosening the CSP later would have made it exploitable. | Link and image URLs are checked on the Markdown element tree against an allow-list (`http`, `https`, `mailto`, `tel`, relative), after decoding entities and removing control characters as a browser does. Code samples that mention such URLs are left as written. | 8 encoded payloads, an end-to-end forum post, and a regression render of all stored content (no legitimate link changed) |
| S8 | Low | A quiz attached to a drip-released lesson could be opened and submitted by direct URL before the lesson unlocked. | Students take, and see the answers to, quizzes for content not yet released. | Quizzes follow their lesson's release schedule. | `test_quiz_on_a_locked_lesson_cannot_be_opened_early` |
| S9 | Low | Stripe Checkout sessions lived for 24 hours, but a coupon's pending hold lasts 2 hours. | An old tab could redeem a coupon use that was released to someone else meanwhile. | Sessions now expire when the hold does (`expires_at`). The `checkout.session.async_payment_succeeded` event is also handled now, for delayed payment methods. | Code review; live Stripe behaviour **NOT VERIFIED** |

**Each fix was mutation-checked.** I removed it, confirmed its test failed, and restored it (10 of 10 caught).

**Reviewed and found sound in this pass:**
- coupon redemption limits (checked inside the order-insert write transaction);
- affiliate commissions (idempotent, self-referral blocked, voided on refund, held through the refund window);
- the email-change flow (password re-entry, a signed single-use token, uniqueness rechecked on confirmation);
- file serving (private files only after access checks; student uploads always sent as attachments; public media limited to signature-checked images);
- lesson pages for locked content.

**Still open from this pass:**
- **Old address not told about an email change.** The previous address isn't notified when the email changes (ASVS 2.5.x recommends this).
- **Concurrent quiz submissions.** Two submissions arriving at the same time can exceed `max_attempts` by one.
