# UI Consistency Report: SumanAI Academy

**Date:** 2026-11-29.
**Method:**
- Chromium (Playwright) visited every distinct page type each identity can reach, by following the app's own links: 434 page types in total.
- Each page type was checked at 1440, 1280, 768 and 390 px.
- Before-and-after screenshots were taken of the layout fixes.
- A dead-end scan checked every admin link and form against the permission map.

## 1. Design system: single source of truth

`sumanai/static/css/site.css` holds the tokens and components:
- colours, radii, spacing, type scale;
- buttons, cards, tables, forms, pills, flash messages;
- layout primitives (`.row`, `.stack`, `.grid`);
- the admin and student shells.

Pages compose these classes. [CODEBASE_STRUCTURE.md](CODEBASE_STRUCTURE.md) documents the layers.

**Change in this pass: `.row` became container-responsive.** It's the shared two-column form layout.
- It now decides between two columns and one by the width of its *container*, not the viewport.
- The same form sits side by side on a wide page and stacks in a narrow side card.
- It never goes beyond two columns, and its children can shrink (`min-width: 0`).

This fixed STB-07 everywhere the component is used, rather than on one page.

## 2. Findings

| ID | Category | Issue | Resolution | Verification |
|---|---|---|---|---|
| STB-07 | Responsive layout | Forms with a pair of date-time fields in a narrow card overflowed at 1280 and 1440 px (Site notices: page 1,556 px wide at 1440) | `.row` made container-responsive (see above). The first attempt, `minmax(0,1fr)`, fixed the overflow but made the fields unreadable, so it was replaced. | Screenshots before and after; full browser pass, 0 overflow |
| STB-06 | Navigation | 21 links and buttons across 4 staff roles led to "Access denied" | Gated with `can('<permission>')`; back links fall back to a page the role can open | Dead-end scan 0; parametrized test |
| STB-05 | Interaction | The Refund action was missing from Orders; only "Mark refunded" was shown | Primary **Refund** button (outline button), with "Mark refunded (manual)" as a secondary link-button. The confirmation states the amount, student and gateway. | Test; visual check |
| STB-03 | Data display | The "Course / cohort" column was blank for, or omitted, non-course orders | The column is now "Item", with a name for every kind of order | Test |
| STB-11 | Form feedback | The coupon "Applies to" select couldn't show a validation error | Field error added, using the same `.field-error` pattern as the `field()` macro | Test |

## 3. Consistency checks

| Check | Result |
|---|---|
| **Layouts.** Admin pages use `admin/_layout.html`: top bar, grouped sidebar, no public chrome. The student's own pages use `student/_layout.html`. Public pages use `base.html`. | PASS (tests in `test_hardening`) |
| **Navigation is role-filtered.** The menu lists only what the role can open. | PASS (`test_admin_menu_only_lists_what_the_role_can_open`) |
| **Links lead somewhere usable.** No link or form ends in 403 for the role that sees it. | PASS (dead-end scan and test, 4 roles) |
| **Active navigation state.** `aria-current="page"` is set in the student and admin menus. | PASS (test) |
| **Deletes confirm.** Destructive actions use `data-confirm`. | PASS by inspection of the forms the fuzzer deferred as destructive |
| **Errors look the same everywhere.** Validation shows `.field-error` next to the field; page-level messages use flash messages (`aria-live`, `role="alert"` for errors). 400/403/404/405/413/429/500 errors share one template. | PASS |
| **Empty tables say so.** Tables show a "No … yet" row. | PASS by inspection of crawled pages |
| **Pagination is consistent.** Every paginated list uses `page_arg()`, so junk or huge values show page 1, never an error. | PASS (test) |
| **Responsive behaviour.** At 390 px the menu slides in and tables scroll inside their card. | PASS (browser, 4 widths) |
| **Assets and console.** No broken images, failed requests or console errors. | PASS (browser) |

## 4. Remaining inconsistencies

These are known and not fixed.

- **145 inline `style` attributes remain**, mostly data-driven widths such as progress bars, plus a few one-off alignments. They work, but they bypass the tokens, and they're why the CSP still allows `'unsafe-inline'` for styles.
- **No dark mode.**
- **No modal component exists.** Pop-ups are native `<details>` or browser confirms, so there was nothing to standardise.
- **Native date-time pickers differ between browsers.** Only Chromium was checked. Firefox and Safari are **NOT VERIFIED**.
- **No breadcrumbs.** Pages use "← Parent" back links consistently instead; I kept that pattern.
