# Architecture

Reconciled with the code at M0 (base commit `3ca70a0`). Status labels follow `docs/STATUS.md`, which lists test IDs and known gaps for each row:
**[built]** = exists and has offline tests; **[scaffold]** = exists locally but is not a safe or complete implementation; **[planned]** = not in the repo.

This describes what the repo contains today. The target pilot architecture (API, worker, Postgres, private storage, authenticated UI) is proposed in `docs/DECISIONS.md` ADR-001. Since M2 the **identity, tenancy, storage-policy and audit foundation** of it is built (below, ADR-007); since M3a the **intake worker, quarantine and validation** are built (ADR-008), since M3b **client upload links, the client upload page and sandboxed previews** (ADR-009), and since M4 **evidence-backed extraction from released files** (ADR-010). Since then: the **checklist engine and its tables** (M5, ADR-011), the **staff screen with drafts and exact-message approval** (M6, ADR-012), **send intents through a loopback test transport only** (M7, ADR-013), **hand-off to the accountant's own mailbox** with four-eyes and "not delivered" (M8, ADR-014) and the **accountant review screen** `/review` (M9, ADR-015). The components below that are labelled [scaffold] are the pre-M2 prototype; `docs/STATUS.md` is the current, test-referenced state.

    Client upload link /u/<token> (no account; server-rendered page)    [built, M3b]  src/api/client_pages.py: role mda_link calls definer
      expiring, revocable, capped, optional access code with lockout                  functions only; files join the intake below (ADR-009)
    Staff upload API -> quarantine -> intake worker                       [built, M3a]  src/intake/: ClamAV scan (fail closed), sandboxed
      (scan, sandboxed validation, durable queue, state machine)                       content validation, released copy only when clean (ADR-008)
      + previews rendered in the sandbox at release (PNG pages / CSV rows) [built, M3b]  staff-only, audited views; never block a file
            |
      n8n intake workflow  --> file storage                               [scaffold] n8n/missing_docs_intake.json, never run in n8n,
            |                                                                         shell-injection risk (R6): do not import
      Extraction from released files (src/extraction/)                   [built, M4]  text layer in the sandbox; prompt v3 asks for original text,
        approved, pinned configs only; bounded failover; database budget                page and quote; our code interprets and verifies against the
        -> fields with evidence: verified | needs_review | absent; review               document's own text; review with versions and reasons (ADR-010)
      Legacy extractor: provider adapters (Gemini, Groq, OpenAI-compatible) [built]  used by the M1 eval kit and the legacy pipeline; the pipeline now
        -> structured JSON + per-field confidence                                       validates replies (R3); models pinned (R8)
            v
      Local JSON state: outputs/<client>.json, outbox/<client>.json       [scaffold]  git-ignored, overwritten per client
      Postgres (Supabase) schema draft + REST sync                        [scaffold]  db_schema.sql, src/db_sync.py; deployed state unknown
            |
      Checklist engine: rules/*.yaml + src/checklist/engine.py            [built]
            |
      Rule-based validator (wrong year / wrong client / not a business
      doc): src/validate.py                                               [built, used by the eval runner only; NOT in the pipeline (R1)]
            |
      Reconciler: invoices vs bank lines, duplicates                      [built as a module with 6 cases; NOT wired into the pipeline]
            |
      Chase drafter: deterministic templates from the missing-items list  [built]  no LLM in the draft path
            |
      Human approval gate (typed name; local outbox file)                 [scaffold] not authenticated; not bound to body/version (R5)
            |  approved
      Email send                                                          [planned]  chase.py has no send function by design
      Reminders at day 3 / 7 / 14                                         [partial]  due-date logic only; no scheduler process
            |
      Streamlit dashboard + audit of approvals                            [scaffold] local only; Reject records nothing (R20)

## Components

**Rules (`rules/`)** [built]. YAML per client type (sole trader SA, limited-company year end, quarterly VAT). Declarative so an accountant can read them. Each rule links to a public source. Not versioned; five rule doc_types cannot be produced by the extractor (R2).

**Checklist engine (`src/checklist/engine.py`)** [built]. Inputs: profile (type, flags, period) and classified documents. Output per rule: `complete | missing | unclear` plus detail. Handles monthly coverage by `YYYY-MM` label, conditional rules and the VAT-number check. It does not look at document dates against the period, and the declared `not_proforma` check is not enforced.

**Extractor (`src/extract/`)** [built, partly verified]. One prompt (v2) and a provider-agnostic layer with retry, failover and a circuit breaker, tested with fake providers. The only recorded live result is a 53-document synthetic run answered entirely by primary Gemini. Model output is parsed as JSON but not schema-validated. Providers are not allowlisted per data purpose (R13). The regex baseline is not AI and exists as a floor and an offline harness.

**Validator (`src/validate.py`)** [built, not wired]. Plain rules that flag wrong year, wrong client and non-business documents after extraction. The eval runner scores it; the pipeline does not use it.

**Reconciler (`src/reconcile/reconcile.py`)** [built, not wired]. Matches invoice totals/dates to bank lines and reports unmatched items and duplicates. Informational only. Uses binary floats for money (R15).

**Chase drafter and approval (`src/chase/chase.py`, `src/approve.py`)** [built / scaffold]. Drafts come from the structured missing-items list only; the template cannot invent requirements. Approval is a state machine in a local file; the approver is a typed name. The module has no send function.

**Scheduler** [partial]. `due_reminders()` computes which reminders are due and re-checks what is still missing. Nothing runs it.

**Audit** [scaffold]. Approval entries with timestamps in `outbox/<client>.json`; naive local time, overwritten per client (R12). The schema draft has an `audit_log` table that nothing populates beyond one sync row.

**Dashboard (`src/dashboard/app.py`)** [scaffold]. Streamlit; shows the checklist, the draft and the eval report. A local demo tool and not a security boundary.

**Identity, tenancy and audit foundation (`src/mdb/`, `src/api/`, `db/migrations/`)** [built, M2; throwaway-PostgreSQL tests; no identity provider or hosting chosen]. PostgreSQL schema `mda` with tenants, users, memberships (admin/reviewer/read_only, revocable), clients, jobs, storage-object metadata and an audit log that is append-only for runtime roles while its protective triggers are enabled (owner/superuser gap: R31); row-level security is forced on every table and driven by transaction-local identity settings written by the API (ADR-007, R26). FastAPI app (`src/api/app.py`) verifies RS256/ES256 JWTs, opens each request as `mda_authenticated` inside one tenant, and exposes tenant-scoped clients, jobs, search, CSV export, files, members and audit. Seven database roles, none privileged. Files sit behind an `ObjectStore` interface (local directory backend, R27). `make verify-m2` runs the proof. Not built: intake validation (M3), the worker, the UI, the product tables (checklist, extraction, chase) in the new schema (R19).

**Secure intake (`src/intake/`, `db/migrations/0005_intake.*`)** [built, M3a; real PostgreSQL, real ClamAV, real sandbox in tests; no hosting chosen]. Staff uploads land in a quarantine directory the API can write but not read, with an `uploads` row whose states (quarantined, clean, rejected, duplicate, needs_attention) the database enforces, and one durable `intake_jobs` row created in the same transaction. The worker claims jobs across tenants through a definer function (role `mda_queue`, lease, SKIP LOCKED), then works inside one tenant under row-level security: per-practice duplicate check, hash check, ClamAV scan (fail closed), content validation in a `python -I` child with no network namespace, no secrets, no root and resource limits, and a write-once release into the object store recorded in one fenced transaction. Not built: client links, mobile page, preview (M3b); bucket and encryption at rest (R27); retention (M9).

**Client upload links and previews (`src/api/client_pages.py`, `src/intake/preview.py`, `db/migrations/0006_links_previews.*`)** [built, M3b; real PostgreSQL, real Chromium with axe-core, real sandbox in tests; no hosting chosen]. A link row holds the SHA-256 of a 256-bit token, its expiry (at most 30 days), its file cap (at most the job's remaining capacity) and an optional salted, hashed access code with a 5-try lockout. A client request runs as `mda_link`, which has no table privilege: four definer functions owned by `mda_linkdef` resolve and lock the link, scope the transaction to its tenant, sign it as the `Client via upload link` user and record the upload into the M3a intake. The page is Jinja2-rendered HTML with one local stylesheet and no JavaScript, behind a CSP with no `script-src`; uploads stream through a bounded multipart parser. At release the worker renders previews from the released bytes in the sandbox (PDFium for PDF pages, Pillow re-encode for images, neutralised rows for CSV) and records them with the clean decision; a preview failure leaves the file clean with `preview_status = unavailable`. Staff view previews inline with `nosniff` and a sandbox CSP, hash re-checked, every view audited. Not built: rate limiting in front of the page, sending the link (M7), a staff UI to show previews (M6).

**Evidence-backed extraction (`src/extraction/`, `src/intake/textlayer.py`, `db/migrations/0007_extraction.*`)** [built, M4; real PostgreSQL, the real sandbox and a loopback fake provider in tests; no model config approved yet (R40)]. When an upload turns clean, a pending result and a durable job are created in the same transaction. The worker (same deployment as intake) reads the released copy's text in the sandbox, picks the tenant's approved configs in policy order (a config is usable only for this code's prompt hash and schema version: the eval gate), and runs a chain bounded by calls, a deadline and an atomic database budget, classifying every provider answer and resting a config after a daily quota (until UTC midnight) or a permanent failure (an hour). The strict v3 reply is interpreted by our code (UK dates, Decimal money with the written currency) and every value is checked against the document's own text; the decision (fields and result) commits in one transaction fenced on the lease. Attempts and raw replies are committed as they happen. Staff read results with their evidence, correct or confirm fields through `review_extraction` (owner `mda_review`; version checked, reason required, immutable history) and retry failures; admins choose the policy among configs the operator approved on matching eval evidence (`extraction.ops approve-config`). The eval kit runs the same path with `--schema v3`. Not built: OCR (pictures and scans always go to review), acceptance against requirements (M5), a staff screen (M6), retention of raw replies (M9).
