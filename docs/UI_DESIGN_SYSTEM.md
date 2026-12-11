# UI Design System: SumanAI Academy

**Source of truth:**
- `sumanai/static/css/site.css` holds the tokens and components.
- `sumanai/templates/_macros.html` holds the template components.
- `sumanai/static/js/app.js` holds the shared behaviour.

Pages compose these. They shouldn't add their own colours, spacing or one-off component styles.

## 1. Brand palette

The colours come from the **SumanAI Academy Logo Design Plan** (§2B). They are defined once, as palette tokens in `:root`, and components use the role tokens in §2, never the hex values.

| Palette token | Value | Used for | Contrast on white |
|---|---|---|---|
| `--deep-blue` | #1E3A8A | Brand: buttons, links, focus, admin bar, chart bars, logo ring and "SumanAI" | 10.4:1, any text |
| `--teal` | #14B8A6 | Progress bars, header strip (gradient from Deep Blue), logo links and "Academy" | 2.5:1, **not for text** |
| `--orange` | #F97316 | Star ratings, password-strength "Okay", logo nodes | 2.8:1, **not for text** |
| `--purple` | #8B5CF6 | Logo centre dot | 4.2:1, **not for small text** |
| `--white` | #FFFFFF | Cards, header, inputs | n/a |
| `--light-gray` | #F3F4F6 | Page background, soft surfaces | n/a |
| `--dark-gray` | #374151 | Secondary text (`--muted`) | 10.3:1 |
| `--near-black` | #111827 | Body text (`--ink`), code blocks | 17.7:1 |

**Text in teal, orange or purple** uses the darker shade of the same hue, which passes WCAG AA:
- `--teal-text` #0F766E: 5.5:1;
- `--orange-text` #C2410C: 5.2:1;
- `--purple-text` #6D28D9: 7.1:1.

The exact brand values are still used for fills, bars, icons and the logo. Logotypes are exempt from the contrast rule (WCAG 1.4.3).

**Not in the plan, kept for function:**
- red `--danger` #B91C1C, for errors and destructive actions;
- grey borders `--line` #E5E7EB and `--line-strong` #6B7280 (form borders, ≥ 3:1);
- hover and soft tints of the brand hues (`--brand-hover` #172554, `--brand-soft` #DBEAFE, `--accent-soft` #CCFBF1, `--warn-soft` #FFEDD5, `--highlight-soft` #EDE9FE).

All of these come from the same colour families as the palette.

## 2. Role tokens (`:root` in site.css)

| Group | Tokens |
|---|---|
| Ink and surfaces | `--ink` = near black · `--muted` = dark gray · `--bg` = light gray · `--card` = white · `--surface-2` = light gray · `--line` · `--line-strong` |
| Brand | `--brand` = deep blue · `--brand-hover` · `--brand-soft` (tints, avatar fallback, info pills) · `--brand-ink` = white |
| Status | `--accent` = teal text (success) / `--accent-soft` · `--warn` = orange text / `--warn-soft` · `--danger` / `--danger-soft` · `--highlight` = purple text / `--highlight-soft` (`.pill.purple`, level name) · `--grey-soft` |
| Shape | `--radius-sm` 6px · `--radius` 10px · `--radius-lg` 12px · `--radius-pill` |
| Depth | `--shadow-sm` · `--shadow-md` (menus, popovers) |
| Spacing (4px grid) | `--space-1` .25rem … `--space-8` 2rem |
| Type | `--font` Inter/system · `--mono` · `--text-xs` .75 · `sm` .875 · `base` 1 · `lg` 1.125 · `xl` 1.25 · `2xl` 1.5rem. `h1` is fluid: `clamp(1.6rem, 3vw, 2.125rem)`. |
| Layout | `--header-h` 64px · `--sidebar-w` 232px |

Text colours meet WCAG 2.2 AA: 4.5:1 for text and 3:1 for form-control borders.

## 3. Logo

- **Component:** `brand_logo(site.logo, name)` in `_macros.html`.
  - With a logo uploaded in **Admin → Logo & branding**, it renders that image.
  - Otherwise it renders the built-in lockup: `brand_mark()`, the plan's 100×100 icon, plus "SumanAI" (700, Deep Blue) and "Academy" (400, Teal).
- **Where it appears:** site header (40 px tall) and footer, admin bar (30 px, on a white chip so any logo reads on Deep Blue), certificates (72 px) and the offline page.
- **Sizing:** always a fixed height with the width following the image's proportions. SVGs exported without `width`/`height` have no size of their own and would otherwise collapse.
- **Font:** Montserrat isn't bundled, so the built-in lockup falls back to the system font. An uploaded logo has its lettering baked in.
- **Favicon:** the uploaded icon, or `static/favicon.svg` (the mark in Deep Blue, per the plan). The installed-app icons in `static/icons/` are fixed files rendered from the full-colour mark.

## 4. Typography

- One family (`--font`), weights 400, 600 and 700.
- **Heading levels:**
  - one `h1` per page (the page title);
  - `h2` for each section;
  - `h3` inside cards.
- Secondary text uses `.small` and `.muted`.
- Line height is 1.6 for body text and 1.25 for headings.

## 5. Components

| Component | Classes / macro | Rules |
|---|---|---|
| Buttons | `.btn` (primary), `.btn-outline`, `.btn-ghost`, `.btn-success`, `.btn-danger`, `.btn-sm`, `.link-btn` | **One primary button per view.** `.btn-danger` is only for irreversible actions. `.link-btn` is for minor row actions. A disabled or busy button gets `opacity .6` and `not-allowed`; the button pressed shows a spinner (`.is-busy`). |
| Cards | `.card`, `.card.flush`, `.card.soft` | Group related content; tables sit in `.card.flush.table-wrap`. |
| **Danger zone** | `.card.danger-zone` | The last section of a record page, for irreversible actions. Says what is erased and what is kept. Shows blocking reasons in place of the button. Needs a typed confirmation. |
| Tables | `.table-wrap` > `table` | Scroll horizontally inside the wrapper on small screens, never the page. Row actions go in a final `.row-actions` cell. Empty table: one row with `.empty-state` or muted text that says what to do next. |
| Forms | `.form`, `.row` (two columns when the container allows), `.stack`, `field()` macro, `.field-error`, `fieldset.type-choice` | Every input has a `<label>`. Errors appear under the field, and the values typed are kept on re-render. Help text is linked with `aria-describedby`. |
| Filters | `.filters.card` | One row of filter controls above a list; a GET form, so filters stay in the URL. |
| Pills | `.pill` + `green` / `amber` / `red` / `grey` | Status only. Always include the word; colour is never the only signal. |
| Flash messages | `.flashes` > `.flash.success` / `.error` / `.warning` / `.info` | Shown after every POST redirect. They name the record ("Course “X” … deleted"). |
| Stats | `.stats` > `.stat` / `a.stat-link` | Dashboard figures from live queries; linked figures go to the filtered list. |
| Empty state | `.empty-state` | Says what's missing and offers the next action, if the role can take it. |
| **Avatar** | `avatar(user, size, label)` macro → `.av` `.av-sm` (28) / `.av-md` (36) / `.av-lg` (72); `.person` for avatar plus name | Initials always render underneath; the photo sits on top. `img[data-avatar]` that fails to load is removed by `app.js`. Decorative (`aria-hidden`) unless a `label` is given. **Use it wherever a person is shown. Never use a raw `<img>`.** |
| Image upload | `input[type=file][data-image-preview][data-max-mb]` + a `<p id="<id>-error" class="field-error" role="alert" hidden>` | Checks type, size and decodability in the browser and previews from a `data:` URL. The server re-validates. |
| User menu | `details.user-menu` (admin), `.profile-link` (site header) | Avatar plus first name. The name is hidden under 600 px. |
| Admin shell | `admin/_layout.html`: top bar, sidebar grouped by task, built from the permission map | Menus offer only what the role may open. |

## 6. Interaction patterns

| Pattern | Implementation | Rule |
|---|---|---|
| **Submit feedback** | Global submit handler in `app.js` | Every POST form shows a busy state and ignores a second submit. Buttons are disabled after the form data is collected. They re-enable on `pageshow`, or after 10 s. Opt out with `data-no-busy`. |
| **Confirm destructive actions** | `<form data-confirm="…">` | The question names the record and the consequence ("Cancel “Week 3” and email every student in this cohort?"). Required on every delete, remove, cancel, refund or unenroll. A test (`test_destructive_actions_ask_for_confirmation`) checks it. |
| **Irreversible deletes** | Danger zone + typed confirmation + `data-confirm` | The server re-checks the typed value; the browser check is only convenience. |
| **Success only after commit** | POST → redirect → GET with a flash message | There are no optimistic messages. The page after the redirect shows the real state. |
| **Explain refusals** | A flash message or an inline `.flash.warning` | "Can't do X because Y. Do Z instead." Never a silent no-op, and never a button that would only lead to "Access denied". |
| Progressive enhancement | Pages work without JavaScript | JavaScript adds previews, checks, confirmations and busy states; the server enforces everything. |

## 7. Responsive standards

- **Breakpoints:**
  - 960 px: admin sidebar becomes a toggle;
  - 820 px: two-column grids stack;
  - 640 px: form rows stack;
  - 600 px: header name hidden;
  - 420 px: "View site" hidden.
- **Test widths:** 1440, 1280, 768 and 390 px. Pages must have **no horizontal page scroll** at any of them; wide tables scroll inside `.table-wrap`.
- **Media:** images are capped at `max-width: 100%`; so are file inputs.
- **Accessibility:** visible focus (`:focus-visible`, 3 px brand outline); `prefers-reduced-motion` turns off animations, including the busy spinner; touch targets come from button padding.
