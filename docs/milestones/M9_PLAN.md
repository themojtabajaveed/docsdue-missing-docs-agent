# M9 plan: the accountant review UI (split-triage queue, evidence review, chase draft with proof chain)

Status: **plan for a working build** (not just a clickable mockup).
- Scope: building on a branch.
- Merge, deploy and publish are outside this plan.
- Demo-ready and local only. Nothing is deployed.

**Spec:** the four mockups agreed in the design consultation (revised queue, revised evidence review, draft before approval, draft after approval), plus the written scope. Where a mockup and the written scope differ, section 9 lists the call I made.

## 1. What gets built

A new accountant screen at **`/review`**, wired to the real M5–M8 API. The M6 staff screen at **`/staff`** stays as it is and remains the fallback for everything the new screen does not cover: templates, questions, aliases, links and the admin policy.

The screen follows the same safety pattern as `/staff`:
- one HTML shell, one script and one stylesheet, served from this origin;
- a strict CSP: `script-src 'self'` plus `font-src 'self'`, no inline script, no third party;
- every API string inserted with `textContent`;
- the sign-in token arrives in the URL fragment, moves to `sessionStorage` and leaves the address bar.

### Screen 1: split-triage queue (the default home)

**Lane column.** The left column counts four lanes, and each lane is a filter:

| Lane | A job is in it when (first rule that matches, in this order) |
|---|---|
| **Not delivered** (red) | its most recent chase bounced (the M8 `delivery.not_delivered` flag) |
| **Needs decision** (amber) | any of: a checklist item is `unclear`; a document could not be read; a template question is unanswered; the latest draft waits for approval or its approval went stale; or something is missing and no chase has been drafted yet |
| **Ready to send** | the latest draft is approved and still valid, and nothing has been handed off yet |
| **Waiting on client** | the latest chase was handed off or reported sent, and items are still missing |

Two more groups are not lanes:
- **Complete** (green): nothing is missing or unclear.
- **Being read** (neutral): documents are still being checked, so there is nothing to decide yet.

Both appear under All, and Complete also has its own filter.

**Job list.** A dense list:
- Rows are about 40 px high, with 13–14 px text and tabular figures.
- Each row shows client, job, period, a one-line exception chip, due date, age and owner initials.
- Rows are sorted by severity first (in the order: not delivered, unreadable or unclear, wrong period or wrong client, missing with no chase, approval stale or awaiting approval, ready to send, waiting on client, being read, complete), then by due date, then by age, oldest first.

**Filters:** All, Needs review (anything not complete), Complete, Owner (everyone or one person), plus a search over client and job.

**Preview.** The right pane previews the selected job:
- the top finding;
- Requested against Document date, with the source file and page;
- **Review evidence** (primary) and **Open client file** (the `/staff` job page);
- chase readiness: checklist version, the outstanding items and the draft state. **Open in Gmail** is disabled until the exact message is approved, with a note saying so.

**Keyboard:**

| Key | Action |
|---|---|
| `J` / `K` | next / previous job |
| `Enter` or `R` | review evidence |
| `D` | chase draft |
| `/` | search |
| `1`–`4` | lanes |
| `0` | all |
| `Esc` | back |
| `?` | key help |

Single keys only **navigate**. A decision always needs a typed reason, so no single key decides anything.

**Bulk actions:** select rows, then **Export selected (CSV)**, built in the browser from data already shown, with formula cells neutralised. There is no bulk decision and no bulk send. A test asserts that no bulk control calls a hand-off or send endpoint.

### Screen 2: evidence review

**Document pane (left):**
- The page-1 preview PNG, rendered in the M3b sandbox.
- A pinned evidence callout: the extracted field's quote and page, in an amber block like the mockup.
- **Honest limit:** extraction records the page and the quoted text, not coordinates, so the pin quotes the text instead of drawing a box on the image. The screen says so.

**Finding pane (right):**
- the finding as a sentence, with its chip;
- **Expected** (job period, or client name) against **Observed** (the extracted value);
- "Evidence: <quote>, page n".

**Verbs.** Each verb maps onto an existing endpoint and has a required reason field (at least 3 characters, as the API requires):

| Verb | Existing API call | Shown when |
|---|---|---|
| **Confirm finding** (primary) | `POST /jobs/{id}/requirements/links` with `action: reject`: the document does not count for this item | a candidate document has a problem |
| **Edit** | `POST /documents/{id}/reviews`, `correct` on the relevant field (document date, addressee, statement dates) | the problem comes from an extracted value |
| **Reject finding · accept anyway** | `POST …/requirements/links` with `action: accept` | any problem except `outside_period`. For a date outside the period, Reject points to Edit, as M6 does: a misread date gets corrected, not overridden. |
| **Waive item** / **Not applicable** | `POST …/requirements/decisions` | always, as a secondary action |

Each change sends the `checklist_version` it saw, so a stale screen gets a 409 and reloads.

The on-screen note reads: **"This decision does not approve an email."**

**Structured chase facts:**
- checklist item (label), period, item state;
- `checklist <first 12 of the inputs sha256> · item <item key>`, in monospace;
- **"Drafts use checklist facts only. Document text stays in the evidence view. It is not copied into the chase message."**

**Missing item with no candidate:** the item's explanation and any gaps, Waive or Not applicable, and **Review chase draft**.

### Screen 3: chase draft, both states

**Message card:**
- To, Subject and body, exactly as the M6 composer produced them from structured checklist facts. The composer is unchanged and never quotes document text.
- "Built only from checklist <version> · items <keys>".

**Before approval:**
- **Approve this exact message**: the existing approval endpoint, binding the message fingerprint and checklist version. The note reads "Review recipient, subject and body together. Approval does not send."
- **Edit draft**: the existing versions endpoint. It makes a new version that needs approval.
- **Open in Gmail** is **disabled**.

**After approval:**
- **Open in Gmail** (primary): the existing hand-off endpoint. It shows a "Gmail is ready" link, as in M8. Mail app and Copy text are secondary.
- **Edit (requires reapproval)**.
- The M8 "Did you send it?" report.

**Proof-chain stepper:**

| Step | What it shows |
|---|---|
| Draft | checklist version and items |
| Approved | who, when, and the full message fingerprint in monospace |
| Opened in Gmail | who and when, or "Not opened" |
| Reported sent | who, when and what, or "Not reported" |

The copy, verbatim: **"Opening Gmail is not proof of sending. Reported sent is an explicit user report, not a delivery receipt."**

**Stale approval.** Any edit, document arrival, contact change or role change makes the approval stale (the existing M6 rules). The screen then shows the reasons, Gmail locks again, and **Make a new draft** appears.

**Chips:**
- top right, always: "Not sent", because the system never sends;
- red "Not delivered" after a reported bounce;
- four-eyes refusals (R44) shown as the API words them.

## 2. Visual system

- **Surface:** warm paper (about `#F7F5F0`), white cards, hairline rules (`#E3DED5`), ink text (`#1B1B19`).
- **One primary action per screen:** ink fill, white text.
- **Colour is for status only:**

  | Colour | Means |
  |---|---|
  | amber | needs a decision |
  | red | blocked, or not delivered |
  | green | complete only, including the done steps of the proof chain |
  | neutral grey | Not sent, Draft, Being read, Waiting on client |

- **Slim icon rail:** Queue, Clients, Drafts, History, each with a text label (not icons alone). Clients and History open the `/staff` fallback in M9. Drafts lists the drafts across jobs, using the queue data.
- **Type:** IBM Plex Sans for the UI, Source Serif 4 for client names and case headings only, IBM Plex Mono for fingerprints and versions.
  - All three are SIL Open Font License 1.1, **self-hosted** as WOFF2 from the Fontsource npm packages, with their licence files committed beside them. The browser fetches nothing from another origin.
- **Accessibility:**
  - states written as words, never colour alone;
  - visible focus ring, skip link, focus moved on navigation;
  - axe-core with no serious or critical issue at 390 px and 1280 px.

## 3. Backend changes: two new READ-ONLY endpoints, nothing else

Both run in a read-only transaction (`tenant(p, tid)` with `read`), use the existing role and RLS rules, and are flagged in the PR description.

**1. `GET /v1/tenants/{tid}/queue`.** One row per job:
- client, title, period and template;
- checklist summary and item states (computed by the engine without storing a snapshot, as `/board` does);
- the **lane**, **severity rank** and **one-line exception** (code, plus short text derived from item states and candidate problems);
- **due date**;
- **age**: days since the job's latest recorded activity (upload, decision, draft, hand-off or report);
- **owner**: the job's creator, as a name and initials via `mda.member_name`;
- latest draft status and hand-off outcome, and the delivery flag.

The due date is derived **only for VAT jobs**, as the period end plus one calendar month and seven days. That is the usual HMRC deadline for online VAT returns ([GOV.UK: VAT Returns, deadlines](https://www.gov.uk/vat-returns/deadlines)). It is labelled "VAT due (derived)" and is not stored. Other templates show no due date.

The classification is a **pure function** (`src/api/queue.py`) with unit tests.

**2. `GET /v1/tenants/{tid}/drafts/{did}/proof-chain`.** The four steps with who and when:
- the draft's creation and checklist version;
- the approval decision: approver name, time, full `message_sha256`;
- the first and latest hand-off: who, when, how many times opened;
- staff send reports, including any correction and any "not delivered".

Everything comes from tables M6 and M8 already write.

**Not changed:**
- approval, fingerprint, staleness or hand-off semantics;
- the M6 checklist-only draft rule and `drafts/compose.py`;
- any migration;
- any existing endpoint's behaviour.

## 4. Demo density: about 20 synthetic jobs

`python scripts/demo.py --dense` adds 17 fictional VAT jobs to the existing three. They go through the same path as today: the API, the real intake and extraction workers, the FakeScanner and the loopback fake model. Each is driven into a real state through existing endpoints:
- wrong period, wrong client, unreadable document (the fake model scripted to fail), missing statement month, missing invoices;
- awaiting approval, ready to send (approved), waiting on client (handed off and reported sent), not delivered (a reported bounce);
- complete (documents accepted, sets confirmed);
- still being read.

Some jobs are created by the admin, so the owner filter has two people.
- The three original jobs and the approved Fenwick message are unchanged: `--dense` only adds.
- Without `--dense` the demo is byte-for-byte as today. The M6 and M8 demo checks assert that.
- All names and addresses are fictional `.example.test` addresses. There is no real client data.

## 5. Tests and verification

| Test | What it covers |
|---|---|
| `tests/test_review_queue.py` | the pure classification (lanes, severity order, exception chips, VAT due-date derivation, age) and the queue endpoint against a real database: tenancy, roles, a read-only member can read, and **no rows written** (snapshot and audit counts unchanged) |
| `tests/test_review_proof_chain.py` | the proof-chain endpoint through draft → approve → hand-off → report; an edit makes a new unapproved version; another practice gets 404 |
| `tests/test_review_ui_browser.py` (Chromium, 390 px and 1280 px) | see the list below |

The browser tests cover:
- **queue:** the split queue is the home screen and fills from the real API; `J`/`K` selection; the lane and filter counts; search;
- **review:** Confirm finding needs a reason and records it through the API;
- **draft:** Open in Gmail is **disabled before approval**, enabled after, and **disabled again after an edit**;
- **proof chain:** it shows who, when and the full fingerprint;
- **bulk:** export contains no send control;
- **safety:** a hostile file name renders as text; the CSP is present; no request goes to another origin (fonts included);
- **accessibility:** axe finds no serious or critical issue; screenshots are written to `artifacts/milestones/M9/browser/`.

**Make targets:** `make test-review`, `make test-review-ui`, `make evidence-m9` (a lifecycle transcript over the two new endpoints) and `make negative-check-m9` (planted defects in the classifier, the proof chain and the UI's Gmail lock). `make verify-m9` runs all four.

**Regressions:** verify-m0 to verify-m8 and the full suite, in a clean worktree, before the PR.

## 6. Docs

M9.md, ADR-015 (the review UI and its two read-only endpoints), STATUS sections 27–28, the README run instructions (`--dense`, the `/review` sign-in links), and the risk register (a new risk if one arises).

## 7. Order of work, each step tested before the next

1. This plan, pushed.
2. The pure classifier and the `/queue` endpoint, with tests.
3. The `/proof-chain` endpoint, with tests.
4. The `/review` shell: self-hosted fonts, CSP, router, sign-in.
5. The queue screen.
6. The evidence review screen.
7. The chase draft screen.
8. `--dense` seeding.
9. Browser tests and axe; the M9 audit and Makefile targets.
10. Docs; the full verify chain in a clean worktree.
11. **One PR, then stop** for the founder's merge approval.

## 8. Not in M9

- Client-facing screens.
- Any change to sending, approval or the draft rule.
- Deployment or hosting.
- Real client data.
- Per-accountant mailbox connection.
- Assigning owners: there is no owner column, so ownership is shown read-only as the job's creator.

## 9. Where the mockups and the written scope differ (my call)

- **Lane column.** The scope asks for a left counts column; the queue mockup has none. I add it as a narrow column inside the queue panel, and the mockup's filter row stays above.
- **Due date.** The mockup shows "Due 16 Oct" for every job, which is fictional. The build shows the derived VAT due date (section 3), or nothing.
- **"Unreadable page".** The engine knows a *document* could not be read, not which page, so the chip says "Unreadable document".
- **"Checklist v12 · item PI-01".** The real checklist version is a content hash and items have keys, so the screen shows `checklist f664236010fd · item purchase_invoices`.
- **Green "Approved" chip.** The visual rule keeps green for completion only. A finished proof-chain step is a completion, so the Approved chip and the completed steps stay green, as in the mockup.
