# DocsDue UX plan: the one execution plan

**Date:** 14 Oct 2026. **Status:** locked at the commit that adds this file. Any change after that is recorded in section 12.

**Inputs:**
- the founder's briefs (4:26, 4:45, 4:46, 4:48 and 4:50 PM);
- the research brief (recommendations R1–R12, sections 5–10);
- [UX_10_OF_10.md](UX_10_OF_10.md): the merged, ranked list, with every conflict and my call (C-1 to C-17).

This file holds the decisions. That one holds the reasons item by item.

**Product name:** DocsDue (confirmed 4:48 PM), held in one constant (section 11, PR N).

**Honesty:** a demo on a fixed synthetic dataset. Never "production-ready". No customers, logos, testimonials, badges, certifications or compliance claims. Never say the product sends email.

## 1. What we take from Linear, Stripe and Apple, and how it changes for accountants

| Borrowed | From | Adapted for a UK practice |
|---|---|---|
| Density with calm: many rows, few colours, hairlines instead of boxes | Linear | A row carries client, period, deadline and state in two lines. The colour budget goes on "needs you" and "blocked" only. |
| Instant response: no spinner for anything under 1 s | Linear | Selection and filtering are local and immediate. Decisions confirm on the server's answer, because approvals carry fingerprints (C-3). |
| Command palette and shortcut sheet | Linear, Stripe | Ctrl/⌘ K and ?. Every single-key shortcut can be switched off (WCAG 2.1.4). A never approves (C-6). |
| Precise microcopy: the button says the outcome | Stripe, Apple | "Approve this message", "Confirm and exclude document", "Accept anyway…". |
| Colour built on contrast | Stripe | Every pair in section 3 is measured. Colour is never the only cue. |
| Considered empty states | Stripe, Apple | "Nothing needs a decision", the next deadline and the counts. No illustration. |
| No decoration without a job | Apple | No gradients, glass, illustrations or icon garnish. A mark exists only to carry state or a destination. |
| **New, for accountants:** evidence and audit trail first | — | Every finding shows the document's own words and the page. Every message shows its proof chain. |
| **New:** numbers legible | — | Tabular lining figures everywhere. Values at 18 px. Dates in UK form. |
| **New:** busy-season speed | — | A deadline on every row. J/K with nothing moving. A queue that can say "done". |

## 2. Type

**Families.** All are self-hosted under SIL OFL 1.1, with no third-party origin:
- **IBM Plex Sans** (400, 500, 600) for the interface;
- **Source Serif 4** (400, 600) for public headings and one heading per app screen (the client's name);
- **IBM Plex Mono** (400) for fingerprints and versions only.

No 700 weight is loaded, so the browser never fakes bold.

**App scale.** The root is 100% (16 px), so the browser's text-size setting works (UX_10_OF_10 A3). Sizes are in rem.

| Token | Size | Line height | Weight and case | Use |
|---|---|---|---|---|
| `--fs-label` | 0.75rem / 12 px | 16 px | 600, uppercase, +0.06em | Column heads, labels in key–value lists. Never content. |
| `--fs-meta` | 0.8125rem / 13 px | 18 px | 400 | Row second line, hints, captions |
| `--fs-ui` | 0.875rem / 14 px | 20 px | 500 controls, 600 row names | Buttons, inputs, rows |
| `--fs-body` | 0.9375rem / 15 px | 22 px | 400 | Paragraphs in panes, at most 68ch |
| `--fs-msg` | 1rem / 16 px | 26 px | 400 | The chase message body: what the client will read |
| `--fs-h3` | 1.0625rem / 17 px | 24 px | 600 | Section heads in panes |
| `--fs-figure` | 1.125rem / 18 px | 24 px | 600, tabular | Expected / Observed values and lane counts |
| `--fs-h2` | 1.25rem / 20 px | 26 px | 600; serif 600 for the client's name | Detail heading |
| `--fs-h1` | 1.75rem / 28 px | 32 px | 600 | Page title |

**Site scale** (as built in #19; unchanged): small 14/21, body 17/27, lede 19/29, h3 18/24 sans 600, h2 24–30 serif 400, h1 30–40 serif 400, display 34–52 serif 400 at −0.015em, eyebrow 13 px 600 +0.08em uppercase in the accent.

**Measure:** 38rem on the site (about 66 characters at 17 px), 68ch for app paragraphs.

**Figures:**
- `font-variant-numeric: tabular-nums lining-nums` across the app, and on the site for dates, counts and tables;
- amounts are right-aligned: "£1,234.56", with a negative as "−£12.00" (U+2212);
- dates are "7 Aug 2026" in lists and "7 August 2026" in sentences;
- times are 24-hour ("09:02"), and deadlines are in UK time;
- fingerprints are grouped in fours ("7533 660b a4aa") so they can be read aloud.

**Case:** sentence case for every heading and button. Uppercase only for 12 px labels.

## 3. Palette: exact values and measured contrast (WCAG 2.x relative luminance)

| Token | Value | Job | Measured contrast |
|---|---|---|---|
| `--paper` | #F6F4EF | Page | ink 15.66 · muted 6.96 · accent 8.83 |
| `--paper-2` | #EFECE6 | Sunken: lanes column, selected row, disabled fill | ink 14.60 · muted 6.49 |
| `--surface` | #FFFEFB | Cards, panes, inputs | ink 17.06 · muted 7.59 · accent 9.62 |
| `--doc` | #FFFFFF | Document page previews only | — |
| `--rule` | #E2DDD3 | Hairlines between rows and sections (decorative) | 1.23 on paper: never the only boundary of a control |
| `--rule-strong` | #CFC8BB | Card and pane borders, secondary button borders (the text identifies the button) | 1.51 |
| `--field` | #857F73 | Borders of inputs, selects and checkboxes | 3.94 on surface · 3.62 on paper · 3.37 on paper-2: passes 1.4.11 (3:1) |
| `--ink` | #1C1B19 | Text, primary buttons, the selected-row bar | 15.66 on paper · 17.21 behind white text |
| `--ink-2` | #33312C | Lede and strong secondary text | 11.82 |
| `--muted` | #57534B | Meta, hints, captions | 6.96 on paper · 6.49 on paper-2 |
| `--faint` | #77726A | Disabled text only (exempt from contrast rules) | 4.34: never meaningful text |
| `--accent` | #24466B | **The one accent:** focus ring, current location (nav underline), the demo's own voice (banner, demo notes) | 8.83 on paper · 8.24 on accent-soft |
| `--accent-soft` / `--accent-rule` | #E7EDF4 / #C3D0DF | Demo banner background and border | — |
| Blocked | text #8A2618 on #F8E0DC | Not delivered; errors | 7.04 · mark on paper 8.06 |
| Needs you | text #6E4A00 on #FBEFD4; mark #A87412 | Needs a decision | 6.96 · mark on paper 3.69 (≥ 3:1) |
| Waiting | text #4A4740 on #EBE8E2; ring in muted | Waiting on the client, ready to send, draft | 7.58 |
| Done | text #22532B on #E2EEE3; tick #22532B | Complete only | 7.51 · tick on paper 8.16 |

**Rules:**
- The primary action is ink, never the accent. The accent marks where you are, not what to press.
- The focus ring against an ink button is only 1.77:1, so the ring is always **offset 2 px onto the surrounding surface**, where it measures 8.8:1. It is never drawn on an ink fill.
- Red only for blocked, not delivered and errors. Green only for done. Amber only for "needs a decision".
- No gradients. No #000 text, no white text on paper.

## 4. Space, radius, elevation, motion

**Spacing** (4 px base):

| Token | `--s1` | `--s2` | `--s3` | `--s4` | `--s5` | `--s6` | `--s7` | `--s8` | `--s9` |
|---|---|---|---|---|---|---|---|---|---|
| px | 4 | 8 | 12 | 16 | 24 | 32 | 48 | 72 | 104 |

In the app:
- 8 between related controls;
- 16 inside a card;
- 24 between cards and between the two button groups of an action bar;
- 32 page padding at 1024 px and up, 16 at 390 px.

**Radius:**
- 4 px for chips, kbd and status marks;
- 6 px for buttons and inputs;
- 10 px for cards, panes, dialogs and screenshot frames;
- round only for step numbers and the "waiting" ring.

**Elevation:**
- **Level 0 is everything at rest:** hairline borders and no shadow. That covers cards, buttons and screenshots.
- **Level 1 is for floating layers only** (palette, shortcut sheet, toast, menus): `0 1px 2px rgb(28 27 25 / .06), 0 12px 32px -8px rgb(28 27 25 / .22)`, with a modal backdrop of `rgb(28 27 25 / .32)`.
- There is no third level.

**Motion:**

| What | Duration | Easing | Property |
|---|---|---|---|
| Selection, filtering, search results, status-line text | 0 ms | — | — (instant) |
| Hover and press colour or border | 120 ms | cubic-bezier(.2, 0, 0, 1) | colour, border-colour |
| Floating layer in | 160 ms | cubic-bezier(.2, 0, 0, 1) | opacity 0→1, translateY 4px→0 |
| Floating layer out | 120 ms | cubic-bezier(.4, 0, 1, 1) | opacity |
| Skeleton (shown only from 1 s) | 1.6 s loop | ease-in-out | opacity .55↔1 |

With `prefers-reduced-motion: reduce`, there are no transforms, pulses or spinners ("Loading…" is text), and fades last at most 120 ms.

**Never:** parallax, scroll-linked effects, bounce, count-up numbers, blur or glass.

## 5. Components

**App:**
1. **Shell:** the rail, with four destinations, drawn marks, and an accent bar on the current one; the status line (`role=status`: info, progress, error); the page.
2. **Lane list:** name, tabular count, status mark. States: hover, pressed, focus, and zero (muted count).
3. **Filter bar:** owner select, search with clear, an "Include complete" switch.
4. **Queue row:**
   - Line 1: the client, in Plex Sans 600 with an ellipsis, then the status mark and word.
   - Line 2: "VAT Jan–Mar 2026 · due 7 May 2026 · deadline passed · RA".
   - A checkbox with a 24 px hit area.
   - States: hover, selected (ink inset bar), focus (accent ring inset), checked.
5. **Status mark and word:** four tiers, drawn in CSS (square, diamond, ring, tick). The word is always present.
6. **Detail pane:** serif client name, the job line, the deadline line, the status, a "Why" sentence, the compare block, the document list, the proof-chain line, and a sticky action bar.
7. **Compare block** (Expected | Observed): 12 px labels, 18 px values, then a sentence with the difference.
8. **Document list for an item:** file name (cut in the middle), verdict word, reason.
9. **Evidence pin:** the quote at 17 px 600, then "page 1 · its position on the page is not recorded".
10. **Page viewer:** the image on `--doc`, fit to width; zoom comes in a later PR.
11. **Proof chain:** in full (four steps; who and when; short fingerprint with "Show full") and as a one-line compact form; print styles.
12. **Message card:** To, Subject, Body (16/26), the checklist items it was built from, the approval controls.
13. **Action bar:** a quiet group on the left; secondary then primary on the right; the reason for a disabled primary shown beside it.
14. **Buttons:**
    - primary: ink fill, white text, 500 weight, 36 px tall in the app and 46 px on the site;
    - secondary: surface fill with a rule-strong border;
    - quiet: no border, an underline on hover, 24 px minimum height.
    - There are no red buttons. A risky action is quiet, ends in "…", and opens a reason form.
15. **Reason form:** label, input with a field-colour border, the error inline, submit and cancel.
16. **kbd:** Plex Mono 12 px, a 1 px rule with a 2 px bottom edge.
17. **Command palette:** a modal `<dialog>` containing:
    - a combobox input;
    - a grouped listbox: Go to, Jobs, Clients, Actions;
    - the shortcut shown beside each result;
    - a polite live region for the result count.
    - Esc closes it and focus returns to where it was.
18. **Shortcut sheet:** a `<dialog>` with the keys in two columns and the single-key switch.
19. **Toast** (P2): bottom centre, 10 s, with an Undo button for local actions only.
20. **Banners:** demo (accent); offline and sign-in ended (ink on paper-2 with a field-colour border); error (blocked red).
21. **Skeleton:** two-line rows and three detail blocks, in paper-2.
22. **Empty block:** one sentence and one action. No illustration.
23. **Error block:** what happened, whether anything was lost, what to do, and "Try again".
24. **Tables** (Drafts, History): 12 px heads, 14 px cells, tabular numbers.

**Site:** header and nav; split hero; a real evidence card; ruled steps with numbers in the margin; the honesty box; GOV.UK form fields; error summary; closed notice; thanks; error page; footer; the trust page (P2).

## 6. Layout and button placement

| Width | App queue | Evidence review | Chase draft |
|---|---|---|---|
| 1440 | rail 76 · lanes 184 · list 400 · detail fluid | document 1fr · finding 1fr, with the action bar sticky in the finding column | message 1.45fr · proof chain and source 1fr |
| 1024 | rail 76 · list 360 · detail fluid; lanes as a row above the list | still side by side (today it stacks below 1100 px) | still side by side |
| 390 | one column; the rail is a sticky top bar (a bottom tab bar comes in P2) | finding, then document, then a sticky bottom action bar | status sentence, message, sticky bottom action bar, proof chain |

**Placement** (reasons in UX_10_OF_10 section 5 and C-9):

| Screen | Left: quiet, rare or risky | Right: secondary | Right: primary |
|---|---|---|---|
| Queue detail | — | Open client file | The lane's next step: Review evidence / Open draft |
| Evidence, something flagged | Accept anyway… · Waive item… · Not applicable… | Correct the date… (or the name) | Confirm and exclude document |
| Evidence, nothing flagged | Reject document… · Waive item… · Not applicable… | Correct… | Accept document… |
| Draft awaiting approval | — | Edit draft | Approve this message |
| Draft approved | Edit (needs approval again) | Copy text · Open in mail app | Open in Gmail |
| Did you send it? | It bounced… · Not sent | I changed it before sending… | Yes, I sent it unchanged |
| Pilot form (site) | — | — | Send request, left-aligned under the last field |

**Rules:**
- The DOM order follows the visual order, left to right.
- A disabled primary shows its reason beside it and points to it with `aria-describedby`.
- The two groups sit at least 24 px apart.
- At 390 px the bar is full width, with the primary bottom-most and every target at least 48 px.

## 7. Keyboard map (WCAG 2.1.4-safe)

**The rule, verified:** WCAG 2.2, 2.1.4 Character Key Shortcuts (Level A):

> If a keyboard shortcut is implemented in content using only letter (including upper- and lower-case letters), punctuation, number, or symbol characters, then at least one of the following is true: **Turn off** — A mechanism is available to turn the shortcut off; **Remap** — A mechanism is available to remap the shortcut to include one or more non-printable keyboard keys (e.g., Ctrl, Alt); **Active only on focus** — The keyboard shortcut for a user interface component is only active when that component has focus.

w3.org is blocked from this environment, so the wording was read from the W3C's machine-readable WCAG data, as packaged on npm (`wcag-guidelines-mcp` 2.0.0, `data/wcag.json`). It matches the Recommendation as published.

**What follows from it:**
- "?", "/" and the digits count as character keys, as do letters.
- Ctrl/⌘/Alt combinations, Enter, Esc and the arrow keys do not.
- **Today's J, K, R, D, /, 0–4 and ? have no off switch: that is a failure we fix in P1.4.**

| Key | Where | Does | In 2.1.4 scope | Can be switched off |
|---|---|---|---|---|
| Ctrl K / ⌘ K | anywhere | Opens the palette | no (modifier) | stays on |
| Esc | anywhere | Closes a dialog, then clears the search, then returns to the queue | no | stays on |
| ↑ ↓ · Home End | the job list, when focused | Move, first, last | no | stays on |
| Enter | a row | Review evidence | no | stays on |
| J / K | queue | Next / previous job | yes | **yes** |
| / | not while typing | Search | yes | **yes** |
| ? | not while typing | Shortcut sheet (also a visible "Keys" button and a palette entry) | yes | **yes** |
| 1–4 · 0 | queue | A lane · all lanes | yes | **yes** |
| R · D | queue, evidence | Review evidence · chase draft | yes | **yes** |
| X | queue | Select the row for export | yes | **yes** |
| G then Q / C / D / H | anywhere | Go to Queue / Clients / Drafts / History (within 1.5 s) | yes | **yes** |
| E | draft | Open the editor | yes | **yes** |
| A | draft | **Moves focus to Approve; never approves.** Enter approves. | yes | **yes** |

**Not mapped:**
- S (there is no snooze feature, C-5);
- Ctrl+Z (audited decisions are not undone, C-4);
- Delete and Backspace (no destructive key).

**Rules:**
- No shortcut fires while typing (input, textarea, select, contenteditable) or during IME composition.
- None fires while a dialog is open, except Esc.
- None fires with Ctrl, Alt or Meta, except the palette.
- The switch is kept in `localStorage` with try/catch and defaults to on.
- When it is off, the hint line says: "Single-key shortcuts are off. Ctrl K still opens the palette."

## 8. States and edge cases

The full list, with the design for each, is in UX_10_OF_10 section 4. The timing rules:

| Wait | What the screen shows |
|---|---|
| 0–1 s | Nothing new. The previous view stays; there is no blank flash. |
| 1–10 s | A skeleton shaped like the layout |
| over 3 s on the first load of the demo | The cold-start notice, in the accent (C-10) |
| over 10 s | "Still waiting for the demo server. Nothing is lost.", with "Try again" |
| error | What happened, whether anything was lost, what to do, and "Try again". A raw code only under "Details". |
| offline | A banner. Retries on `online`. |
| 401 | "Your sign-in has ended", with the path back (staff product) |
| unknown job in the demo | "This job is not in the demo dataset", with a way back |

**Tests use Playwright route interception, with no server change:**
- zero jobs, and zero needing a person;
- 600 jobs;
- 120-character names and a U+202E file name;
- 401 and 500 responses;
- held (slow) routes;
- offline.

## 9. Copy for UK accountants

**Rules:**
- Plain, exact, calm, UK spelling.
- Numbers and dates over adjectives ("18 days before the quarter starts").
- Say what happened, why, and what to do.
- Outcome verbs on buttons.
- One noun per idea, everywhere: lanes, chips, palette and CSV all say "Needs a decision", "Waiting on the client", "Ready to send", "Not delivered".
- No exclamation marks, and no "Oops".

**Never in the product:**
- AI-powered, smart, magic, seamless, effortless, streamline, revolutionise, busywork;
- "our system detected";
- internal words on screen: derived, computed, triage, candidate, exception, sha256 (say "fingerprint").

| Today | Plan |
|---|---|
| Split triage is the default. Select a row without losing the queue. | (removed; the layout says it) |
| 20 of 20 jobs shown. Computed now from the checklist; nothing in this view is stored. | 20 jobs. Worked out from each client's checklist when you open the queue. |
| VAT Q1 2026 / Reviewer Alder / VAT due 7 May 2026 (derived) | VAT Jan–Mar 2026 · Reviewer Alder · due 7 May 2026 (1 month and 7 days after the quarter) |
| Selected 05 / 20 | 5 of 20 |
| Reject | Accept anyway… (it asks for a reason) |
| sha256: 7533660ba4aa… | Fingerprint of the exact message: 7533 660b a4aa · Show full |
| Not available: not found | This job is not in the demo dataset. |
| Know which client documents are still missing, and chase them without the busywork. | See which documents each client still has to send for their VAT return, with the evidence for every gap. |

**To clients** (the chase email, written by the server's composer): warm, short and specific. It lists what is missing with the months, gives the date it is needed by and why, and is signed by a named person. It never blames.

## 10. Challenge: what would still look generic, and the fix

I re-read the plan above as a sceptical designer. Here is everything that would still read as a template, and the concrete alternative now part of the plan.

| What would look generic | Why it reads as template | The fix (now in the plan) |
|---|---|---|
| **Hero layout:** headline, two buttons, then a huge screenshot | Every SaaS landing page since 2015 | **Split hero at 1024 px and up.** On the left, the headline and actions. On the right, **one real finding at 1:1 and readable**: "Invoice dated 14 December 2025, 18 days before the quarter starts", with the quote and page. The full queue screenshot moves to "How it works". |
| **Card grids:** three feature cards with icons | Template marketing | None anywhere. "How it works" stays a **ruled ledger**: hairlines, numbers in the margin, one real slice per step. |
| **Icon sets** (Heroicons and the like), and the current Unicode glyphs (♣ for Clients) | Recognisable stock, and font fallbacks differ | **Four drawn marks** on a 16 px grid, with 1.5 px strokes to match Plex's weight: an in-tray (queue), two heads (clients), an envelope (drafts), a ledger with a clock hand (history). Inline SVG, with no icon font. No icons inside buttons. |
| **Chip colours:** a pastel pill for every state | The generic dashboard look; today eight states are amber | **Shape, word, then colour.** A square, diamond, ring or tick drawn in CSS. A fill only for blocked and needs-you. Waiting and done are ink text on paper. |
| **Default shadows** (`0 10px 30px rgba(0,0,0,.1)` on every card) | The template tell | **No shadow at rest.** Hairlines only; one level for floating layers. Screenshots get a hairline frame, not a drop shadow. |
| **Button styles:** pills, gradients, icon plus text | Template | A 6 px radius; ink primary and outlined secondary; quiet risky actions with "…". **A kbd hint inside the primary** on desktop ("Approve this message  A") when single-key shortcuts are on: functional, and Linear-like without copying. |
| **Copy clichés:** "busywork", "without the hassle", "streamline" | Marketing voice, which accountants distrust | Banned list (section 9). Every claim is a fact about the screen ("Every finding shows the words it was read from"). |
| **Empty states:** illustration and "Nothing here yet!" | Template, and cute | **A ledger line:** "Nothing needs a decision. 3 ready to send · 2 waiting on clients · next deadline 7 Nov 2026." No illustration, and one action. |
| **Charts:** a donut of statuses, sparkline KPIs | Dashboard furniture with no decision behind it | **No charts in P1–P2.** Counts as tabular numbers in the lanes. If deadline load ever needs a picture, it is a week-by-week **deadline strip** of dates and counts, not a donut. |
| **Avatar circles** with initials | Generic SaaS identity | Initials as text in the row ("RA"), with the name in the accessible name and on hover. No coloured circles. |
| **Eyebrow labels over every section** | Template rhythm | One eyebrow, on the hero only (already true). |
| **Logo mark:** a geometric glyph | The founder bans fake logos | A **typographic monogram** made from the name constant ("DD" in Source Serif 600 on ink) for the favicon only. The wordmark is the name set in the house serif. |
| **Status dots that pulse** | Template "live" garnish | Motion only for the cold-start notice. Nothing else animates. |

## 11. Phases and PRs

The stack bases each PR on the one before it, starting from the UX branch (#19). That way each diff stays small and they merge in order without conflicts. Each one is labelled `[UX P<phase>.<n>]`.

**Each PR passes before it is opened:**
1. `make verify-m10` on a clean checkout;
2. the relevant browser tests;
3. `scripts/ux_check.py`: axe 4.10.3 (wcag2a, wcag2aa, wcag21aa, wcag22aa) and a recorded Tab walk that checks a focus indicator is visible and nothing is hidden behind a sticky bar;
4. before and after screenshots at **1440, 1024 and 390 px**, into `artifacts/ux/<pr>/`;
5. a list of what could not be verified.

| PR | Contents (UX_10_OF_10 items) | Type |
|---|---|---|
| **N** | The product name as one constant, used by every template, title, metadata, the demo shell, scripts and tests. A test fails on the display name hard-coded anywhere else (C-15). | refactor |
| **P1.1** Evidence beside every issue (R1) | E1 why-flagged sentence · E2 outcome labels and placement · E3 side by side at 1024 px, sticky decision bar · E4 one-line pin · E5 what could not be read · Q6 document list · plain words in these panes | V |
| **P1.2** Proof chain on every item (R2) | Q3 compact chain in the queue detail · M1 status sentence · M2 short fingerprint · M4 reason beside a disabled primary · M5 layout after approval | V + B (reads the existing proof-chain API) |
| **P1.3** Instant (R3) | Q8 two-row updates · neighbour prefetch · S2 indicators delayed to 1 s · `content-visibility` · J/K measured at 600 rows | B |
| **P1.4** Keyboard-first (R4) | Q4 palette · ? sheet · A1 off switch · G sequences · X select · A focuses Approve | B |
| **P1.5** Triage that ends (R5) | Q9 done-for-now · Q1 deadline on every row · Q7 period names · Q10 legible meta | V + B |
| **P1.6** Honest states (R6) | S1 error block · S3 offline · S4 sign-in ended · S5 not in the demo · S6 empty lane and search | B |
| **P1.7** WCAG 2.2 AA (R9) | A2 24 px targets · A3 root 100% · A4 focus never hidden · A5 forced colours · A6 inline form errors · A7 320 px reflow · Q5 shape marks | V |
| **P2.1** Trust page (R10) | L4 "What DocsDue does and does not do" · L5 dated changes | V |
| **P2.2** Identity (R12) | L6 favicon, social card, wordmark · M6 print styles | V |
| **P2.3** Phone layout (R11) | W1 bottom tab bar and bottom action bar | V |
| **P2.4** Undo, local only (R8) | W2 toast | B |
| **P2.5** Draft from facts (R7) | M3 checklist item beside each line of the message, by label | V |
| **then** | L1–L3 hero, headline, legible slices · Q11–Q14 · K1–K2 · E6 zoom · pilot P1–P4 · S7 · W3 | mixed |

**What cannot be verified here, and will be reported each time:**
- real screen readers (VoiceOver, NVDA, JAWS);
- Safari, Firefox and real phones (only Chromium is installed);
- Render's cold start and its proxy;
- w3.org directly;
- any real accountant's judgement. This plan is a hypothesis for a pilot to test.

## 12. Changes after locking

1. **D1** (realistic demo deadlines) goes in as its own commit and PR, separate from the UX PRs. The stack becomes: #19 → **D1 data** → N → P1.1 … The data PR also marks overdue jobs as overdue (display only; no behaviour or safety rule changes).
2. **P2.3:** the chase draft's buttons now follow section 6 at every width: secondary first and primary last. The evidence page already did. The phone's held bar contains only the decision; the quiet verbs stay in the card, so the held bar stays short.
3. **P2.4:** the toast lives after the page, so the palette ("Undo: …") is the quick keyboard route to Undo. Section 7 is unchanged: no key was added, and Ctrl+Z stays unmapped.
4. **P2.5:** the labels are CSS generated content, not text, so the message stays exactly what is approved and fingerprinted. They match by exact request text ("by label", the medium option of M3).
