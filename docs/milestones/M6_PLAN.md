# M6 plan: a working staff screen and safe draft approval

Status: **built, 12 Oct 2026.** Each design decision below is listed with its reason, so it can be revisited. Nothing here is public-facing: the screen runs only against the local build.

## What the brief asks for (M6)

- **Build:**
  - a staff job board with outstanding, review and pending filters;
  - file evidence, correction and reject;
  - a draft editor and an audit timeline;
  - states and labels that read without colour;
  - empty, loading and error states; keyboard and mobile support;
  - draft templates built from structured facts;
  - review-only copy and export that works before any live sending.
- **Tests:** `make test-ui`, `make test-approval`, `make verify-m6`.
  - Automated browser tests, with screenshots at 390 px and desktop width.
  - Approval cases: a stale checklist, an edited recipient or body, concurrent approvals, a revoked role, the wrong practice, an empty outstanding list.
  - No send path in demo mode.
  - Accessibility checks, plus manual keyboard and screen-reader spot checks.
- **Acceptance:** a reviewer can inspect evidence, resolve ambiguity, produce a specific draft and record an authenticated approval. The approval version and hash invariants are enforced. Invariant 3: every approval binds the tenant, job, recipient, body hash, draft version and checklist version, and any edit, document arrival, contact change or rule change makes it stale.

## Decisions taken

| # | Decision | Taken | Why |
|---|---|---|---|
| 1 | UI stack | A **server-delivered HTML shell plus one small vanilla-JS file** over the existing JSON API. Same origin, strict CSP (`script-src 'self'`), no framework, no build step, no CDN. | The DECISIONS default is "server-rendered", and the M3b upload page already proved the pattern with axe and Playwright. A framework adds a supply chain the brief warns about. |
| 2 | Staff sign-in for the local demo | **A local demo script** generates a throwaway key pair and JWKS, starts the API against them, and prints one sign-in link per synthetic user. The token travels in the URL **fragment**, so it is never sent to the server or logged, and is kept in `sessionStorage` only. The API never mints tokens. | There is no identity provider yet (R28), and a token-minting endpoint in the API would be a standing risk. Production keeps using the real issuer. |
| 3 | Drafts | **Deterministic text built only from the checklist's `missing` items:** their `request` text, built from structured facts, plus the client name, the job period and the practice name. **No model rewrite in M6.** | The brief marks a rewrite as optional, and "drafts cannot add invented obligations". Leaving the model out removes that risk and needs no paid model. |
| 4 | Editing | A person may edit the subject and body. **Every save is a new immutable draft version.** The body hash is computed by the database. The recipient is fixed to the client's contact email; **no CC in M6**. | Invariant 3, and the brief's "drafts cannot add recipients". |
| 5 | Approval | A reviewer or admin (admins need MFA, as everywhere). **One approval per draft version**, so a concurrent second approval gets 409. The approval records the draft version, body hash, recipient, checklist snapshot and checklist version the approver saw. It is **valid only while all of these are still current**: the latest version, the same checklist version, the same contact email, and the approver still an active reviewer or admin. Whoever wrote the draft may approve it; four-eyes approval is left as an open product decision. | Invariant 3. Four-eyes may suit a practice but was not asked for. |
| 6 | No sending | **Export only:** a plain-text message for the person to copy into their own mail client, refused unless the approval is valid, and audited. **There is no send path in M6 at all**, which a test proves. | Brief: "review-only copy/export is functional before live sending". |
| 7 | Timeline | A per-job timeline built from the existing tables: uploads, extraction outcomes, reviews, links, decisions, drafts, approvals and exports. | Brief: "audit timeline". |
| 8 | Manual checks | The automated browser and axe tests run. **The manual keyboard and screen-reader spot checks are a human acceptance step, recorded as not done.** | They need a person. |

## Build order

1. **Migration 0009 (drafts):**
   - **`chase_drafts`:** immutable versions with a database-computed body hash. Each version records the snapshot and checklist version it was built from, the recipient, and the items it requests.
   - **`draft_decisions`:** approve or reject; a reject needs a reason. A unique index allows one approval per version.
   - **`draft_exports`:** each export, audited.
   - Forced row-level security and append-only triggers.
2. **Draft logic:** `src/drafts/` with generation (pure), validity (pure, every reason it is stale) and rendering of the export.
3. **API:**
   - `POST /jobs/{id}/drafts` (from the current checklist version; 409 `nothing_to_request`, 422 `no_contact_email`)
   - `GET /jobs/{id}/drafts` and `GET /drafts/{id}`
   - `POST /drafts/{id}/versions` (edit)
   - `POST /drafts/{id}/approvals`
   - `POST /drafts/{id}/rejections`
   - `GET /drafts/{id}/export`
   - `GET /jobs/{id}/timeline`
   - `GET /jobs/board` (each job with its checklist summary)
4. **Staff screen:** `/staff`
   - **Board:** filters (outstanding, needs review, still being read) and text state labels.
   - **Job page:** checklist items with reasons, evidence and candidates. Accept and reject with a reason. Questions, waive or not applicable, confirm a set, and previews of the file evidence.
   - **Draft panel:** generate, edit, approve, export, with the stale reasons shown.
   - **Timeline.**
5. **Demo:** `scripts/demo.py` builds a local synthetic database, publishes templates, creates jobs and documents through the real workers (fake provider), starts the server and prints sign-in links. Local only.
6. **Evidence:**
   - `make test-approval` (API and database), `make test-ui` (Playwright, axe, screenshots at 390 px and 1280 px, keyboard).
   - A lifecycle transcript, a negative check and `make verify-m6`.
   - M0–M5 regressions, docs and a PR, merged when green.

## Not in M6

- Sending of any kind (that is M7, with a fake provider only).
- Reminders (M8).
- A model rewrite of drafts.
- CC recipients.
- Four-eyes approval.
- A hosted or public screen.
- Real identity-provider integration (R28).
