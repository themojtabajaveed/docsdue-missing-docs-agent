# Accessibility audit: WCAG 2.2 AA, public DocsDue site and demo

**Date:** 14–15 Oct 2026. **Scope:**
- every public page, the five legal pages and every state of the pilot form (empty, errors, failure, closed, thanks);
- the 404 and maintenance pages;
- the demo's four screens: queue, clients, evidence review, chase draft.

**Status:** an automated and scripted audit, run on the compliance branch, which sits on the M10 base. **It is not a full manual audit and not a conformance claim.** The public statement, `/accessibility`, says the same and lists the open findings below.

## How it was run

- `make audit-a11y` (`scripts/a11y_audit.py`) runs the real app under uvicorn on loopback, with synthetic data.
- **Browser:** Chromium at **320, 390 and 1280 CSS px**. That makes 17 pages and states, 51 runs, and 376 keyboard stops walked. Evidence: `artifacts/compliance/a11y/report.json`.
- **axe-core 4.10.3**, pinned and checksummed in `tests/vendor/`, with every rule tagged `wcag2a`, `wcag2aa`, `wcag21a`, `wcag21aa`, `wcag22a` and `wcag22aa`. Violations of **any** impact are recorded, plus "incomplete" items for a person to review.
- **Keyboard walk:** each Tab stop is checked for a visible focus indicator (2.4.7) and for whether another element covers it (2.4.11).
- **Target size:** every pointer target under 24×24 px, with 2.5.8's spacing and inline exceptions applied. Targets hidden by a scrolling ancestor are left out, and each target is measured at its own size.
- **Reflow:** sideways scrolling at 320 px (1.4.10). Because 1280 px at 400% zoom is 320 px, this also covers the zoom side of 1.4.4.
- **Text spacing:** 1.4.12's overrides are applied, then the page is checked for sideways scrolling and clipped boxes. Clipping before the overrides is recorded too.
- **WCAG text:** w3.org is blocked from this environment. The success-criterion wording was read from the W3C's data as packaged on npm (`wcag-guidelines-mcp` 2.0.0, tarball sha256 `9c293fc3…4fb6dc`).

## Result

| Area | axe violations | Keyboard | Targets | Reflow (320) | Text spacing |
|---|---|---|---|---|---|
| Landing, pilot (all five states), privacy, terms, cookies, refunds, accessibility, 404 | **0** | Visible, never covered | Pass | Pass | Pass |
| Maintenance page | **0** since 15 Oct (was 1: `target-size`, F2, fixed) | Pass | Pass (was: fail, 2 links) | Pass | Pass |
| Demo queue, clients, review, draft | 0 | Visible, never covered | Pass | Pass | Names clipped (F3) |

The legal pages are also gated at every WCAG A/AA rule, with **zero** violations allowed at 390 and 1280 px, by `tests/test_public_legal_browser.py`.

## Open findings (ranked)

| # | Where | WCAG 2.2 | What | Evidence | Owner (file) | Suggested fix |
|---|---|---|---|---|---|---|
| ~~F1~~ **fixed** | Demo, all screens | **2.1.4** Character Key Shortcuts (A): was **fail** | J, K, R, D, `/`, `?` and 0–4 act on a single key. There is no way to turn them off or remap them, and they are not limited to a focused control. | `onKey()` in `src/api/static/review/app.js` (line 575 on this base); still the same at #22's tip (031b235) | Demo screens: `app.js` (UX plan P1.4) | An off switch, as UX_PLAN section 7 plans. If it is stored in `localStorage`, list it on `/cookies` (see `COOKIES_AND_TRACKING.md`). |
| ~~F2~~ **fixed** | Maintenance page | **2.5.8** Target Size (AA): was **fail** (axe `target-size`) | With `MDA_MAINTENANCE=1`, the guard answers **every** path except `/healthz` with the 503 page, including `/static/public.css` and the fonts. The page therefore renders unstyled, and the brand and "About" links are 17 px tall and touching. | `Guard.__call__` in `src/public/app.py` (`if self.s.maintenance and path != "/healthz"`); `GET /static/public.css` returns 503 `text/html` in maintenance | The M10 guard: `app.py` (#16/#17 owner) | Let GET `/static/` and `/review/static/` through during maintenance. **Note:** `scripts/m10_audit.py`'s planted defect "guard: maintenance leaves the demo open" matches that exact line, so update it in the same change. |
| F3 | Demo queue and clients lists at 390 px | **1.4.12** Text Spacing (AA): **to review** | Client names use one line with an ellipsis (`.rowbtn .l1 .name`). They are not clipped at default spacing, but with 1.4.12's spacing 5 names are cut in the queue and 2 in the clients list. The full name appears in the detail pane once the row is selected; the row has no `title` and no other full-text route. | `artifacts/compliance/a11y/report.json`: `default_clipped` is `[]`, and `spacing_clipped` lists the names | Demo screens: `app.css` / `app.js` | Let the name wrap to two lines, or put the full name in the row's accessible name or `title`. |
| ~~F4~~ **fixed** | Demo, menu rail | **4.1.2** Name, Role, Value (A): was **to review** (axe "incomplete": `aria-prohibited-attr`) | `<p class="mark" aria-label="DocsDue">DD</p>` puts `aria-label` on a paragraph, where ARIA does not allow it. Screen readers will probably read "DD". Not checked with a screen reader. | `src/api/static/review/index.html` line 15; the demo shell's replacement in `src/public/app.py` (#21 changes this line) | The demo shell's owner | `<p class="mark"><span aria-hidden="true">DD</span><span class="visually-hidden">DocsDue</span></p>`, or `role="img"` with the label |

`/accessibility` lists the open finding, F3, in plain words (`A11Y_KNOWN` in `src/public/legal.py`).

### Fixed since the audit (integration preview `docsdue/release-integration`, 15 Oct 2026)
- **F1 (2.1.4):** #35 added a switch for single-key shortcuts, in the keyboard sheet (`?`) and in the Ctrl/⌘ K palette. Every character-key shortcut in `onKey()` is behind it: J, K, R, D, X, A, E, `/`, `?`, 0–4 and the G sequences. Ctrl/⌘ K, Esc, Enter and the arrow keys are not character keys and stay on.
  - Checked by code read.
  - Checked in Chromium by `tests/test_public_legal_browser.py::test_with_single_key_shortcuts_off_no_character_key_does_anything`.
  - The choice is kept in `localStorage`, and `/cookies` says so.
- **F2 (2.5.8):** in maintenance, the page's own stylesheet and the fonts it names answer GET and HEAD; everything else stays 503.
  - Re-run of `make audit-a11y`: the maintenance page has 0 violations and 0 small targets at 320, 390 and 1280 px.
  - The planted defects in `scripts/m10_audit.py` cover it.
- **F4 (4.1.2), 16 Oct 2026 (`docsdue/logo-completion-d`):** the rail's "DD" text mark, a paragraph carrying `aria-label`, is replaced by the product's symbol (`src/brand.py`), an `aria-hidden` SVG, followed by the product's name as visually hidden text. `make audit-a11y` no longer reports axe's `aria-prohibited-attr` on any demo screen (it did on all four), and the statement says "Last tested on 16 October 2026".
- **The tick box below (2.5.8 margin):** at 640 px and narrower it is now 24×24 px itself, so it no longer depends on the spacing exception there. At 390 px, next to the bottom tab bar, the 15 px box had failed.

**When a finding is fixed,** remove it from `A11Y_KNOWN` and from the expected list in `tests/test_public_legal.py::test_the_accessibility_statement_says_how_it_was_tested_and_what_still_fails`, in the same PR.

## Passing, but close to the limit

**The queue's selection tick box is 15×15 px** on wider screens (24×24 px at 640 px and narrower since 15 Oct; see "Fixed since the audit"). At 1280 px it passes 2.5.8 only through the spacing exception, by **0.8 px**:
- its centre is 12.8 px from the row button, and the circle needs 12 px;
- measured at both 390 and 1280 px.

Any change to the gap fails it. UX plan item A2 (24 px hit areas) would remove the risk. Owner: `app.css`, `.rows input[type="checkbox"]`.

## axe "incomplete" items, reviewed by hand

| Item | Pages | Verdict |
|---|---|---|
| `color-contrast` on `#message` (the empty textarea) | Pilot, all states | **Pass.** Text `#1c1b19` on `#ffffff` is 17.21:1. |
| `color-contrast` on `.ico[aria-hidden]` (the rail's icon glyphs) | Demo | **Not applicable.** Decorative glyphs beside visible text labels. |
| `color-contrast` on `.done .n[aria-hidden]`, `.name.serif` | Demo draft, clients | **Pass.** Ink on paper is 15.66:1, ink on `#efece6` is 14.6:1. The step numbers are decorative duplicates. |
| `aria-prohibited-attr` on `.mark` | Demo | **Open:** F4 |

## Measured contrast (WCAG 2.x formula), public pages

| Pair | Ratio | Needed |
|---|---|---|
| Ink `#1c1b19` on paper `#f6f4ef` (body, links, focus ring) | 15.66 | 4.5 (text), 3 (ring) |
| Ink on white (inputs) / white on ink (primary button) | 17.21 | 4.5 |
| Muted `#57534b` on paper (footer, version line, hints) | 6.96 | 4.5 |
| Banner `#6e4a00` on `#fbefd4` | 6.96 | 4.5 |
| Error `#8a2618` on paper / on `#f8e0dc` | 8.06 / 7.04 | 4.5 |
| Success `#22532b` on `#e2eee3` | 7.51 | 4.5 |
| Input border `#8f897d` on white / on paper | 3.48 / 3.16 | 3 (1.4.11) |

## Success criteria checked on the public pages

| SC | Result | How |
|---|---|---|
| 1.1.1 | Pass | No images on the base's public pages. #19's screenshots carry alt text from their manifest. |
| 1.3.1, 4.1.2 | Pass | axe. Labels tie to their fields, the error summary links to the fields, and the providers on `/privacy` are a list. |
| 1.3.5 | Pass | The pilot form uses `autocomplete` `name`, `organization` and `email`. |
| 1.4.1 | Pass | Links are underlined, and errors are shown in text as well as a red border. |
| 1.4.3, 1.4.11 | Pass | See the contrast table above. |
| 1.4.4, 1.4.10 | Pass | No sideways scrolling at 320 px on any page. |
| 1.4.12 | Pass on the public pages; F3 on the demo | Text-spacing overrides |
| 2.1.1, 2.4.3 | Pass | The keyboard walk reached every control in DOM order, with the skip link first. |
| 2.1.4 | Pass. Public pages: no shortcuts. Demo: they can be switched off (F1, fixed). | Code read, plus a browser test |
| 2.4.1, 2.4.2, 3.1.1 | Pass | Skip link, a title on every page, `lang="en-GB"` |
| 2.4.4, 2.4.6 | Pass | Footer links name their pages; headings describe their sections. |
| 2.4.7, 2.4.11 | Pass | 2 px ink outline with a 2 px offset; nothing sticky covers focus. |
| 2.5.3 | Pass | Visible labels match accessible names. |
| 2.5.8 | Pass (the maintenance page since F2 was fixed) | axe `target-size` plus measurement |
| 3.2.2 | Pass | No change of context on input |
| **3.2.6 Consistent Help (A, new in 2.2)** | Pass | The contact address sits in the same place in the footer of every public page (added by #23). |
| 3.3.1, 3.3.2, 3.3.3 | Pass | Text errors per field, an error summary, and the fix to make ("Enter one email address, like name@firm.co.uk.") |
| 3.3.7 | Pass | What the visitor typed is kept after an error or failure. |
| 3.3.8 | Not applicable | No sign-in or CAPTCHA on the public site |
| 4.1.3 | Pass | `role="status"` for thanks and closed messages; `role="alert"` for errors |

## Not verified

- No screen-reader testing: VoiceOver, NVDA, JAWS or TalkBack.
- No voice control, and no Windows High Contrast (forced colours).
- Only Chromium: no Safari, Firefox or real phones.
- No user testing with disabled people.
- The demo's `app.css` sets a 14 px root, so a visitor's browser font-size preference does not enlarge the demo's text. Page zoom does, which is how 1.4.4 is met here. UX plan item A3 changes this.
- No check of the live site behind Render's proxy.

## Overlaps: reported, not edited

The following findings are in other sessions' files, so this pass reports them instead of changing them:

| Owner | Findings |
|---|---|
| The demo screens' owner (`src/api/static/review/*`, UX stack #19–#22) | F1, F3 and F4, plus the tick-box margin above |
| The M10 guard (`src/public/app.py`, #16/#17) | F2, with the planted-defect pattern to update |
| The public pages' styles (#19, `public.css`) | Nothing failing. Cosmetic only: on the M10 base, the longer consent label wraps below its tick box (`.field.check` uses `flex-wrap`); #19's `.check-row` fixes that. `.foot-legal` could share #19's `.foot-links` style. |
