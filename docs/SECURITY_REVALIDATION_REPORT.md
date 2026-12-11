# Security Revalidation Report: SumanAI Academy

**Date:** 2026-11-29.

## Purpose

This report independently re-checks the security controls claimed in [SECURITY_AUDIT_REPORT.md](SECURITY_AUDIT_REPORT.md). Every claim was re-run against the current code, not taken from earlier conclusions.

No software can be shown to be free of vulnerabilities. This report states what was tested and what remains.

**Environment:**
- Local only.
- Destructive tests ran against copies of the development database.
- All outbound network calls were blocked during fuzzing; 0 were attempted.

## 1. Revalidation of existing controls

| Control | How it was re-checked | Result |
|---|---|---|
| Authentication: lockout, password policy, reset tokens, session revocation | `test_hardening` re-run | PASS |
| Authorization: every admin route × 7 identities × GET/POST | `test_every_admin_route_enforces_role_permissions` re-run | PASS |
| Authorization: fuzzing as each role | Each role submitted every form it could reach, hostile values included. No privileged action succeeded for a role without the permission; the server returned 403. | PASS |
| Object level (IDOR): TA course scope, ownership of attempts, submissions, files, bookings, notifications, posts | Scope and ownership tests re-run | PASS |
| UI vs server | Menus and actions are now filtered to match the permission map. Enforcement stays on the server; the UI change only removes dead ends (STB-06). | PASS |
| CSRF | Every POST in the fuzzer needed the page's token. A stale token after a password change is rejected (N-2). | PASS |
| XSS / output encoding | Hostile payloads submitted to all 550 forms as 7 identities, then 5,477 pages re-crawled for raw `<script>`/`<img onerror>`: **0** | PASS |
| Markdown sanitiser | 8 encoded `javascript:` payloads plus an end-to-end forum post (`test_integrity`) | PASS |
| SQL injection | All queries parameterised. Hostile values in every field and query parameter produced no SQL errors other than the integer-range class (STB-01, fixed) and the foreign-key class (STB-10, fixed). | PASS |
| File uploads | Hostile `evil.html` uploads in every file field: none accepted where not allowed; student files always served as attachments | PASS |
| Payments: webhook matching, refund claims, test gateway refused in production | `test_integrity` re-run | PASS |
| Headers, error disclosure | `test_security_headers`, `test_internal_errors_show_a_reference_not_details` re-run. 500s show only a reference id. | PASS |
| CORS | No CORS headers are sent (same-origin only) | PASS by inspection |
| Rate limiting | Tests re-run. It was disabled only inside the fuzzing copy, so the fuzzer wasn't throttled. | PASS |
| Secrets | `.env` git-ignored; no keys in tracked files; production refuses weak keys and the test gateway | PASS |
| Dependencies | `pip-audit -r requirements.txt` | PASS (no known vulnerabilities) |
| SAST | `bandit -lll`: 0 high. `ruff` with security rules: clean. | PASS |

## 2. New findings in this pass

| ID | Severity | Finding | Status |
|---|---|---|---|
| STB-01 | High (availability) | Unauthenticated requests could trigger 500s with out-of-range integers (`/blog/?page=…`, any `<int:id>` URL). This is noise in error monitoring and a cheap way to flood logs. | **Fixed**: bounded URL converter, `sql_int`, `page_arg`. Tested and mutation-checked. |
| STB-11 | Medium (integrity) | A course-restricted coupon silently became site-wide when its course id was unknown | **Fixed**, tested |
| STB-05 | Medium (business control) | The safe, idempotent refund path existed but couldn't be reached. Admins had to refund by hand in the provider's dashboard and then "mark refunded". That split process is error-prone. | **Fixed**, tested |
| STB-06 | Low (information) | Staff saw links to areas they can't access (the server enforced it correctly) | **Fixed** |

## 3. Unresolved risks

None of these is Critical or High.

| Risk | Severity | Mitigation in place | Needs |
|---|---|---|---|
| No MFA for staff accounts | Medium | Lockout, rate limits, session revocation, audit log | Your decision: TOTP for the `admin` role is recommended |
| Registration reveals whether an email is registered | Low | Rate-limited | Accepted for usability, or switch to confirm-first registration |
| `style-src 'unsafe-inline'` in the CSP | Low | No script execution is possible through CSS; `script-src 'self'` | Remove the 145 inline styles |
| Old email address not told about an email change | Low | Needs the password plus a confirmation link sent to the new address | A notification email |
| Concurrent quiz submissions can exceed `max_attempts` by one | Low | n/a | Count attempts inside a write transaction |
| Staff-only fields accept very long values (STB-13) | Low | Staff only; output escaped | Field limits as forms are edited |

## 4. Not verified

- **External DAST** (e.g. OWASP ZAP) against a deployed HTTPS instance.
- **Penetration test.**
- **Live Stripe, PayPal, Zoom, SMTP and Mailchimp** with real credentials.
- **Reverse-proxy behaviour** (`TRUST_PROXY_HOPS`) behind real nginx.
- **HSTS and secure cookies over real TLS.** Only the configuration was tested.
