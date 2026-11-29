# Decisions

Architecture decision records. Status is one of Proposed (needs founder confirmation), Accepted, or Superseded. Nothing here was priced against live vendor quotes: cost lines say what must be measured, not what it costs.

## ADR-001 Smallest architecture that meets the supervised-pilot scope

Status: **Proposed**. Needs founder confirmation of the UI stack before M6 and of hosting before M2. Does not affect M1.

### Context
The repo is a ~900-line Python prototype: a deterministic rules engine, provider-agnostic extraction, a chase drafter, a local approval step, a Streamlit scaffold and local JSON state. It has no authentication, no tenant model, no durable queue, no file storage and no JavaScript. The pilot scope (one practice, one operator, a capped number of VAT-pack jobs, review-only or manual send) needs persistent state, authenticated staff, safe uploads, asynchronous processing and an audit trail. `docs/STATUS.md` has the exact gaps.

### Decision
Keep the proven domain code and wrap it; add only what the scope forces.

```
 staff browser ──HTTPS──► API (FastAPI modular monolith)  ──► Postgres (one schema, tenant_id on every row, RLS)
 client phone ──upload link─►   │  authn/z, jobs, requirements,        ▲        ▲
                                │  reviews, drafts, approvals, audit    │        │
                                ▼                                       │        │
                         private object storage (quarantine → clean)    │        │
                                │                                       │        │
                                ▼                                       │        │
                    worker (one service, Postgres-backed queue + outbox, SKIP LOCKED)
                       scan/validate → extract (no tools, no secrets) → checklist → draft
                                │
                                └─► optional later: one sandbox-tested email adapter (M7)
```

- **Domain library, unchanged in behaviour**: `src/checklist/engine.py`, `rules/`, `src/extract/` (providers, prompt), `src/validate.py`, `src/chase/chase.py` drafting. Fixes come milestone by milestone (see `docs/RISK_REGISTER.md`), each behind a failing test first.
- **API**: FastAPI modular monolith, one deployment. Endpoints as in the build brief, adjusted only with reasons recorded here.
- **Worker**: one deployment polling a Postgres table (transactional outbox, `FOR UPDATE SKIP LOCKED`). No Redis, no broker, no second datastore.
- **Database and storage**: managed Postgres (Supabase is the current candidate because a project already exists; this is a hosting choice, not an architectural dependency) plus a private bucket. Isolation enforced at the database layer, tested with the runtime role, not only in the API.
- **Auth**: an established auth service; roles admin/reviewer/read-only; MFA for privileged users. Choice of service pending (blocks M2).
- **UI**: see alternatives; default below.
- **Streamlit**: stays as a local legacy/demo tool, never a public security boundary.
- **n8n**: not in the core path. At most an optional adapter later. The current workflow must not be imported (R6).
- **Model providers**: pinned model IDs, an approved allowlist per data purpose, bounded retries, caps per job/tenant/day; if every permitted provider fails the upload stays and goes to human review. Free-tier providers only ever see synthetic data.

### Alternatives considered
| Option | For | Against | Verdict |
|---|---|---|---|
| Keep Streamlit and call Supabase directly | Nothing new to build | No real auth, no tenant boundary, unsafe HTML rendering, single process | Rejected for anything holding client data |
| **FastAPI + worker + Postgres + server-rendered UI (Jinja/HTMX)** | One language, no JS toolchain, smallest surface, reuses domain code directly, easy to test | Fewer ready-made components; richer interactions (evidence preview, side-by-side review) need care | **Recommended default** |
| FastAPI + small React/TypeScript UI (the brief's default) | Best fit for an evidence-review screen, accessibility libraries | Adds a second language, build chain and dependency surface; the repo has no front-end code today | Acceptable if the founder wants it; decide before M6 |
| Django (auth, admin, ORM, migrations, CSRF built in) | Much of M2 and the staff UI comes free; strong security defaults | Heavier framework; domain code would sit beside the ORM rather than in plain modules; departs from the brief's default | Serious alternative; worth a one-day spike at the start of M2 |
| Agent framework or n8n as the orchestrator | Fast demos | Rules must decide, not an agent; authorisation and job state must not live in a workflow tool | Rejected |

### Consequences
- One schema, one API deployment, one worker deployment, one database: operating cost is bounded by those four items plus model usage. **Actual prices have not been looked up**; M2 must measure them.
- The queue lives in the same database as the data, so restore drills cover both.
- Choosing the UI later does not block M1 to M5, which are domain, evaluation and database work.

## ADR-002 Reproducible environment: Python 3.12, hashed lockfile, make interface

Status: **Accepted** (founder confirmed Python 3.12 and the defaults).

- `.python-version` pins 3.12. `requirements.txt` keeps loose runtime ranges; `requirements-dev.txt` adds pytest; `requirements-dev.lock` is generated with `uv pip compile --python-version 3.12 --generate-hashes` and installed with `pip --require-hashes`.
- Targets `make setup`, `make test-baseline`, `make verify-m0` run real checks, exit non-zero on failure and write evidence to `artifacts/milestones/M0/`. `make setup` saves its full transcript (install, `pip check`, package list) as `setup_transcript.txt`; `make verify-m0` also runs a negative check that corrupts a throwaway copy and requires the verifier to catch each planted error.
- The baseline is green only if every step exits 0: report generation, pytest, both offline evals and the engine CLI, with a junit file that shows tests ran (`tests/test_m0_audit.py`).
- To update dependencies, edit `requirements*.txt`, regenerate the lock, and rerun `make verify-m0`.
- Not done: CI. A workflow file needs a runner decision and workflow-write permission on the repo token.

## ADR-003 M0 changes no product behaviour; known defects are pinned by strict xfail tests

Status: **Accepted**.

- The brief asks M0 to report failures rather than edit them away, and says a new bug starts with a failing regression test. Seven confirmed defects therefore have tests that state the correct behaviour and are marked strict xfail with a risk ID (`tests/test_known_gaps.py`).
- A fix flips the test to XPASS(strict), which fails the run, so the marker, the register entry and the status matrix must be updated in the same change.
- Existing tests were not modified, including the one that enshrines the Gemini model auto-swap (R8).

## ADR-004 Evidence is produced in a throwaway copy and committed

Status: **Accepted**.

- `make test-baseline` copies the working tree (tracked plus untracked-not-ignored files, without `artifacts/`) to a temporary directory, scrubs secret-like environment variables, runs inside `unshare -rn` when the host allows it, and records whether isolation was in effect (`network_isolated`).
- Committed `evals/*.json` are never overwritten by M0. Differences between them and a fresh offline run are written to `artifacts/milestones/M0/baseline_eval_drift.json`.
- Committing generated evidence means it records the commit it ran on (`baseline.json` has `repo.commit` and `repo.dirty`); `make verify-m0` regenerates it.

## ADR-005 Evaluation architecture: manifests, one status per document, rescoring from raw output

Status: **Accepted** (founder confirmed on 12 Oct 2026 during M1 review).

- A **manifest** (`data/eval/manifests/*.json`) is the unit of reproducibility: per document sha256, bytes, sniffed MIME, modality, labels, flags, review status, plus the period and client. `FROZEN.json` pins each manifest's content hash; changing a frozen set means a new version, not an edit.
- Three splits: `regression_v1` (the original 53, unchanged), `dev_v1` (126, for choosing prompts and thresholds), `heldout_v1` (248, scored once per provider and prompt; the ledger records every look and every repeat reason).
- **Every document ends as exactly one of processed, failed or unsupported**, with a reason. End-to-end rates divide by everything expected to be extractable (a failure counts against the system); conditional rates are shown beside them, never alone. Unsupported files are refused by a content-based pre-flight before any provider call, and the planted reason is checked.
- The runner writes the raw per-document record (`raw.jsonl`: reply or error, sha256 and MIME actually sent, latency, usage, provider events) and the **status and scores are recomputed from that file** (`rescore`), so a report cannot drift from its evidence. Error text is scrubbed of credentials before it touches disk.
- Field outcomes are five-way (correct value, wrong value, hallucinated, missed, correct null) plus no_prediction. Issue detection reports the full confusion matrix, per-class precision and recall, and "real problem called fine" as the safety number. Review rate and silent-error rate use a stated auto-accept definition with a provisional confidence floor of 0.6 that is **not tuned** and may only be set from dev results.
- Cost is computed only from prices the founder supplies; none are assumed. Latency is p50/p95 over real provider calls.
- Alternatives rejected: patching the legacy runner (its accounting is wrong in shape, not just in a line) and a shared "skip" bucket (the thing M1 exists to remove).

## ADR-006 Live evaluation is allowlisted, pinned and synthetic-only

Status: **Accepted** (12 Oct 2026): free-tier Gemini for a first dev-set run, with a pinned model ID and the key from the environment only.

- `make eval-live` refuses unless `CONFIRM_SYNTHETIC=1`, the provider is `name:model` with an explicit model ID (no auto-selection), the name is in `evals/m1/approved_providers.json`, and the dataset is a manifest. Held-out sets also need `FINAL=1`; a held-out run cannot override the threshold.
- The committed allowlist is `gemini` (free tier, synthetic data only, as the founder stated). `gemini_backup` (a second Google account used as extra free quota) was listed at M1 and removed by founder decision on 12 Oct 2026, consistent with ADR-010 decision 1. Groq and OpenAI are **not** listed; adding a name there is a founder decision.
- A live provider is given **only frozen manifests**: the file must sit in `data/eval/manifests`, be listed in `FROZEN.json` with a matching content hash, and every document path must stay under `data/`. A manifest that declares `synthetic: true` is not enough. This is checked before any credential is read.
- Live runs ignore `--out` and `--ledger` and always write to `evals/m1/runs` and the committed ledger. The first live run is on `dev_v1` only; held-out is not scored until prompts and the threshold are frozen.
- Missing credentials are reported by variable name only. Nothing in this repository stores or prints a key.

## ADR-007 Identity and tenancy: portable PostgreSQL, verified JWTs, row-level security driven by the request

Status: **Accepted** for the database and token approach (founder: "Portable Postgres + JWT", 12 Oct 2026). **Open:** which identity provider issues the tokens, and where the database is hosted.

- **Plain PostgreSQL 16, no vendor service.** Schema `mda`, plain SQL `NNNN_name.up.sql` / `.down.sql` migrations and a 200-line runner (`src/mdb/migrate.py`): one transaction per migration with its bookkeeping row, an advisory lock, SHA-256 drift detection of applied files, no gaps, a database may not be ahead of the code, destructive `down` needs `--confirm-destroy` and is refused on a production deployment. Any managed Postgres can host it.
- **Staff identity is a verified JWT from an external identity provider** (`src/api/auth.py`). Asymmetric algorithms only (RS256, ES256; `none` and shared-secret algorithms are refused), required `iss`/`aud`/`exp`/`iat`/`sub`, lifetime at most 12 h, `sub` must be the staff user's canonical UUID, keys from a JWKS file or an https JWKS URL (cached, rotation-aware; the fetch runs outside the lock; cached keys are served for at most one hour past a 5-minute TTL if the provider is down, then it fails closed; RSA keys under 2048 bits are refused). Clock leeway is 30 s on `exp`/`iat`, so a token is honoured up to 30 s past its expiry. MFA is recognised only from `amr` containing `mfa`. The API never issues tokens.
- **Authorization lives in the database.** The API connects as `mda_authenticator` (no privileges, NOINHERIT) and in each transaction does `SET LOCAL ROLE mda_authenticated` plus transaction-local `app.actor_id`, `app.tenant_id`, `app.mfa`, `app.token_iat`. Every table has row-level security **enabled and forced** with explicit policies. The `memberships` table is the source of truth (roles admin, reviewer, read_only; revoking takes effect on the next statement). `mda.actor_role(tenant)` returns no role when the membership is revoked, the user is disabled, the session was issued before the user's revocation watermark (or has no timestamp), or an admin session lacks MFA. Tenant data policies require both `tenant_id = app.tenant_id` and a role in that tenant, so a user in two practices only ever sees the one named in the request.
- **Seven roles, none privileged:** `mda_owner` (owns objects, runs migrations, can read nothing but its one bootstrap row), `mda_authenticator`, `mda_authenticated`, `mda_anon` (no privileges), `mda_service` (internal worker; not BYPASSRLS; must act as a registered service user inside one tenant), and two NOLOGIN definer owners: `mda_policy` (reads memberships/users for policy lookups) and `mda_audit` (the only role that can insert audit events). No DELETE or TRUNCATE is granted to anyone; no function is executable by PUBLIC.
- **Every write names an actor.** A trigger stamps `created_by`/`updated_by`/timestamps from the session (a payload cannot choose them), refuses writes with no actor, and refuses changes to `id`, `tenant_id` and creation columns. Composite foreign keys make a cross-tenant reference impossible. The audit log (`audit_events`) is append-only for the runtime roles while its protective triggers are enabled (the owner and a superuser can disable them; R31), is hash-chained per tenant (`prev_hash`, `row_hash`; `mda.verify_audit_chain()`, `python -m mdb.audit verify`), is written only by definer functions that fix the action, entity and detail shape (staff cannot choose them; only the internal service can record free-form events, tagged `source = 'service'`), records which columns changed but never their values, and is readable by tenant admins only.
- **Demo and real data cannot mix.** A one-row, immutable `deployment` table declares demo, staging or production; the database refuses real tenants in demo/staging and synthetic tenants in production, and refuses any tenant before the environment is declared. Uploads are refused by a database trigger on a production deployment until intake validation exists (M3).
- **Files:** `ObjectStore` interface; the local backend builds keys from `(tenant UUID, object UUID)` only (never a caller-supplied path), 0700/0600 permissions, write-once, no symlinks. The database row (RLS) decides access before the store is touched; files are served as `application/octet-stream`, attachment, `nosniff`, with the SHA-256 re-checked on download. A private cloud bucket replaces the backend when hosting is chosen.
- **Rejected alternatives:** a BaaS with the database exposed to browsers (couples policy to a vendor and puts the database behind a public key, the opposite of the brief's least-privilege rule); Alembic or Django migrations (heavier than needed and hide the SQL a reviewer must read); per-tenant schemas or databases (operationally heavy for a small-firm pilot, and RLS tested against runtime roles gives the same boundary here); session cookies minted by this app (the brief asks for an established auth service).
- **Known limit (R26):** the database trusts the identity settings the API process writes. Arbitrary SQL execution inside the API would allow impersonation; the mitigations are bind-parameter-only SQL (enforced by a lint test over `src/api` and `src/mdb`), a login with no privileges of its own, and the requirement that a claimed identity still holds an active membership, MFA for admin and a valid session timestamp.

## ADR-008 Intake: quarantine first, a database-enforced state machine, a Postgres queue, ClamAV and a sandboxed parser

Status: **Accepted** for M3a (founder decisions of 12 Oct 2026: revised M3 scope with the split into M3a and M3b; ClamAV, fail closed; production uploads stay refused until hosting exists; retention and deletion move to M9 as a per-tenant setting with no default; supported files are PDF, PNG, JPEG and safe CSV). M3b (scoped client links, the mobile upload page, the evidence preview) is not built yet.

- **Receipt is not acceptance (brief invariant 1).** `POST /v1/tenants/{t}/jobs/{j}/uploads` authorises before reading a byte, enforces the size limit while streaming, writes the bytes to a separate **quarantine** directory and records an `uploads` row in one transaction, then answers `202` with the state. The API holds a write-only quarantine handle (`src/intake/quarantine.py`): it can deposit and withdraw, never read, and it never parses a file (a static test enforces both). Nothing can download a file until the worker releases a copy into `storage_objects`; staff lost the M2 right to insert there.
- **The state machine lives in the database** (migration 0005): created `quarantined`; then `clean` (with a released object in the same job, a detected type and a scan record), `rejected` (with a reason), `duplicate` (with the original) or `needs_attention` (with a reason); `clean`, `rejected` and `duplicate` are final; `needs_attention` goes back to `quarantined` only by an operator retry, or to `rejected`. Triggers and CHECKs enforce every transition and invariant whoever writes; uploads are never deleted; every change is audited. At most 20 live files per job (brief section 6), counted under a per-job lock.
- **Durable jobs without new infrastructure (brief section 5: a Postgres-backed queue).** One `intake_jobs` row per upload, created by a trigger in the upload's own transaction. Workers claim with `FOR UPDATE SKIP LOCKED` and a lease (definer function owned by the new NOLOGIN role `mda_queue`, which can read and write the queue table only), then work inside that one tenant under row-level security as the `Intake worker` service user. Every write is fenced on the lease. A crashed worker's lease expires and the job is claimed again; the released object's id is derived from the upload id, so a retry after a crash writes the same object and the final transaction records it once. Environmental failures back off exponentially; after `max_attempts` the upload is `needs_attention`, visible with a plain-English message. `python -m intake.ops` gives the operator health, retry and an orphan sweep.
- **Order of checks.** Replay (already decided: do nothing), same practice already has these bytes (`duplicate`, never compared across practices: invariant 5), quarantine bytes match the recorded hash, **malware scan first**, then validation in the sandbox. The scanner is ClamAV over its unix socket (INSTREAM; a 120-line client, no extra dependency). Only "OK" and "FOUND" are answers; anything else, or signatures older than 3 days, keeps the file quarantined (R32).
- **Validation by content, in a sandbox.** `src/intake/formats.py` decides PDF/PNG/JPEG/CSV by signature and structure only, refuses archives, Office/OLE, executables and scripts, encrypted PDFs, active PDF content (raw name scan plus a structural walk through compressed object streams), polyglots and anything over 20 MB / 20 pages / 40 megapixels; CSV must be rectangular UTF-8 within 5 MB, 100,000 rows and 200 columns. It runs only in `src/intake/sandbox.py`: a `python -I` child that limits its own memory, CPU, file size and descriptors, enters an empty network namespace, loads its parser code and then drops to `nobody` before reading input (so neither the code, the virtualenv, the quarantine nor the store needs to be readable by the parser), with an empty environment and a wall-clock kill (R33). The worker refuses to start unless a self-test of known files through the sandbox gives the right verdicts. Limit hits and parser crashes refuse the file (`too_complex`); a sandbox that cannot run is an environmental failure (retry, fail closed).
- **Safe CSV.** A released CSV has every formula-like cell neutralised with a leading apostrophe; plain numbers (`-12.50`) stay numbers (R35); a CSV with nothing to neutralise is released byte-for-byte; the original stays in quarantine.
- **Rejected alternatives:** a separate queue service (Redis, RabbitMQ, Celery): more infrastructure than a small-firm pilot needs, and two sources of truth for an upload's state; scanning or parsing in the API process: the API would hold untrusted bytes in a privileged process; `python-magic`/libmagic for type detection: a broad guesser where an explicit four-type allowlist is simpler to reason about and test; a paid or cloud scanning API: excluded by the no-paid-resources rule and it would send client files to another processor; an unmaintained clamd Python library: a small, tested client is less surface.
- **Known limits:** R32 (signature scanning), R33 (process isolation is not a VM), R34 (heuristic active-content and polyglot detection), R35 (numbers in CSV). The quarantine and object store are local directories until hosting is chosen (R27). The evaluation pre-flight shares the PNG/JPEG/PDF checks but is not an intake path (R25).

## ADR-009 Client upload links, the accessible upload page, and sandboxed evidence previews

Status: **Accepted** for M3b (founder decisions of 12 Oct 2026: links expire after 14 days by default and 30 at most, allow up to the job's remaining capacity (at most 20 files), and their token is shown once; an optional per-link access code, sent separately, stored hashed, locked after 5 wrong tries; the page shows the practice name and the requested period only; previews are rendered at release time in the worker; Playwright (dev only) and a pinned, committed axe-core for the accessibility checks).

- **The link is the credential, and the database decides.** A link is a 256-bit random token (`secrets.token_urlsafe(32)`) in the URL path (never a query string, so it is not in a form-action or a Referer: the page also sends `Referrer-Policy: no-referrer` via its meta tag); only its SHA-256 is stored (`upload_links.token_hash`), and staff cannot read the hash back (column grants). A client request connects as `mda_authenticator` and does `SET LOCAL ROLE mda_link`, a NOLOGIN role with **no table privilege at all**: it can only execute four definer functions owned by `mda_linkdef` (`link_view`, `link_unlock`, `link_add_upload`, `link_status`), which resolve the token, check expiry, revocation, the lockout and the caps under a row lock, scope the transaction to the link's tenant and sign it as the `Client via upload link` service user. Unknown, expired and revoked links get the same answer and the same page. Revocation is final and the counters only go up (trigger); links are refused on a production deployment, like uploads.
- **Limits from the brief and the founder.** Expiry 1 to 30 days (default 14), enforced by a CHECK; `max_files` defaults to the job's remaining capacity and may not exceed it (trigger, `54000`); the per-job 20-file limit from M3a still holds underneath. Per request: 20 MB per file, 10 files and 100 MB per send, at most 8 multipart headers per part of at most 1 KB each, all enforced **while the body streams in** (`python_multipart`'s streaming parser), never after buffering. Each file is recorded and quarantined as soon as it has arrived, so a later problem in the same send does not lose the earlier files; the page says which arrived.
- **The access code.** Optional per link: 8 characters from an alphabet without look-alikes (no 0/O, 1/I/L), shown to staff once next to the link, to be sent by a separate channel; stored as SHA-256 of a 16-byte salt and the code. A correct code creates a one-hour browser session: a random value in an `HttpOnly`, `Secure`, `SameSite=Strict` cookie scoped to the link's path, stored hashed (`link_sessions`). Guesses are serialised per link, so five wrong ones lock it exactly, even in a burst; a locked link stays locked (staff send a new one). A 256-bit token is not guessable; the code protects against a forwarded or overheard link, not against guessing tokens.
- **The page.** Server-rendered by FastAPI with Jinja2 (autoescape on), no JavaScript, no third-party asset, one local stylesheet, CSP `default-src 'none'; style-src 'self'; img-src 'self'; form-action 'self'; frame-ancestors 'none'; base-uri 'none'` (no `script-src`), `noindex`. It shows the practice name and the period, never the client name or the job title (the link functions cannot even read the job title: column grants). Labels, hints, an error summary that links to the field, states in words (never colour alone), visible focus, 390 px without sideways scrolling, and the whole flow works with JavaScript off. Checked in real Chromium with a pinned axe-core 4.10.3 (committed under `tests/vendor/`, its SHA-256 checked before injection; MPL-2.0 licence alongside): zero serious or critical findings is the gate.
- **Previews at release time, in the sandbox.** After a file passes validation, the worker renders previews from the **released** bytes in the same sandbox as the parser (`src/intake/preview.py`, with a larger memory and time budget): PDF pages through PDFium (`pypdfium2`, forms never initialised, at most 20 pages, long side at most 1600 px), images decoded and re-encoded by Pillow (EXIF orientation applied, all metadata and trailing data dropped), CSV as the first 50 rows and 50 columns of neutralised cells (JSON). Output is always fresh PNG or parsed cells; the parent re-checks the kind, the dimensions and the PNG signature. Preview objects are written under ids derived from the upload id and recorded in the same fenced transaction as the clean decision, so a crash and a retry converge on one set (the bytes already stored are kept). **A preview never holds a file back:** if the sandbox is down, the render fails or exhausts its limits, or the store write fails, the upload is still clean with `preview_status = 'unavailable'` and a reason.
- **Previews are for staff only.** `GET /v1/tenants/{t}/uploads/{u}/previews` lists them; `.../previews/{page}` serves one inline as `image/png` (or JSON rows) with `X-Content-Type-Options: nosniff`, CSP `default-src 'none'; sandbox` and `no-store`, after re-checking the stored hash; every view is audited (`audit_preview`, owned by `mda_audit`, refuses a page that does not exist in the caller's tenant). Row-level security keeps previews in their tenant. Clients never see previews; the original PDF is never sent to a browser for viewing.
- **Logs.** The client routes never log the token; uvicorn must run with `--no-access-log` (the token is in the path); a reverse proxy in front must not log paths under `/u/` either (R38).
- **Rejected alternatives:** a React or other client-side page: a build step and JavaScript the page does not need, and a larger attack surface; signed URLs without a database row: no revocation, no cap, no lockout; the token in a query string: logged and sent in Referer more often; rendering previews on demand in the API: untrusted bytes in the API process and a slower first view; `pdf.js` in the staff browser: it would send the original PDF to the browser; a hosted accessibility service: paid and sends the page out; axe-core from a CDN at test time: unpinned and online.
- **Known limits:** R36 (anyone holding an active link can send files to that job until it expires, fills or is revoked), R37 (previews are rendered by native code, PDFium and Pillow, inside the process sandbox of R33), R38 (the token is in the URL path: proxies and browser history can keep it), R33 and R27 still apply.

## ADR-010 Evidence-backed extraction: the model reports, deterministic code interprets and checks, a registry decides which model may run

Status: **Accepted** for M4 (founder decisions of 12 Oct 2026, all ten recommendations accepted: (1) one approved config, Gemini pinned to `gemini-3.5-flash-lite`, synthetic only, `gemini_backup` dropped, Groq and OpenAI not approved, no cross-vendor fallback; (2) a field may be marked `verified` only by deterministic checks, which is not document acceptance; (3) no OCR, so pictures and scans always go to review; (4) a config is activated only on a dev_v1 eval of exactly that model, prompt hash and schema version plus the founder's approval naming the run, with no numeric threshold yet; (5) caps of 3 calls and 90 s per document, 60 calls per job per day and 300 per practice per day, which a practice may lower; (6) the schema v3 fields; (7) one worker deployment; (8) raw replies in the database, at most 64 KB, admins only; (9) Hypothesis as a dev-only dependency; (10) the live v3 run is optional and the founder's own).

- **What the model is asked for.** Prompt v3 (`src/extraction/prompt.py`) frames the document as untrusted data between fixed markers (look-alike markers inside the document are defused, so it cannot close its own frame) and asks only for what is visible: per field the **original text**, the page and a verbatim quote, plus a document type from the fixed vocabulary. It interprets nothing: no date conversion, no amount conversion, no currency assumption. Confidence numbers are recorded for analysis and gate nothing.
- **Strict parse** (`schema.py`): exactly the agreed keys (a reply that obeys an injected instruction usually adds one and is refused whole), types and sizes bounded, the page within the document, at most 64 KB. A reply outside the contract is a failed attempt, never partly used.
- **Our own interpretation** (`normalise.py`): UK dates read day/month; a numeric date that is also a different valid month/day date is `ambiguous_date` with both readings kept (the 5/6 April boundary is where this matters); a month/day-only date is `not_uk_order`; two-digit years are flagged. Money is `Decimal` with the currency that is written; no currency is `currency_unknown` (never GBP by default); a `1,234`/`1.234` style amount keeps both readings. Property tests (Hypothesis) check round trips and that parsing never raises or returns a float.
- **Deterministic verification** (`verify.py`) against the document's **own** text layer, read from the released copy in the sandbox (`intake/textlayer.py`): the quote must be on the cited page, the value inside the quote, the reading unambiguous, the currency known, no link, e-mail address or instruction-like text in a value, a statement period in order. Only then is a field `verified`; otherwise `needs_review` with its flags; a picture or scan has no text layer, so nothing in it can be verified. A document is `extracted` only if every reported field is verified. Verified means *present in the document*, not *the right field* (R39); acceptance against a requirement is M5.
- **Which model may run is data, not code.** `model_configs` (migration 0007) is the deployment's registry: provider, pinned model, key variable name, prompt version and hash, schema version, purpose, the eval run and the SHA-256 of its report, who approved it. Only the operator (`python -m extraction.ops approve-config`, as the system principal) creates one, and only on an eval report that matches it exactly (dev_v1, synthetic, not final, live, same provider, model, prompt hash and schema version). A report produced against a loopback test server needs an explicit flag and marks the config `test_endpoint` (the database refuses such a config on production). A config for real documents cannot be created before the security gate. Identity fields are immutable; retirement is final. At run time the worker uses a config only if its prompt hash and schema version are the running code's: changing the prompt makes every config unusable until it has its own evidence (the eval gate). A tenant's policy (admins, MFA) lists one to three approved configs for its kind of data, in order, within the caps; the chain can only walk that list.
- **Bounded failover** (`chain.py`, `providers.py`): every provider answer is classified (ok, rate limited, daily quota, auth, model not found, bad request, server error, timeout, network, malformed, model mismatch). Retry-After (header or Gemini RetryInfo) is honoured, otherwise exponential backoff with full jitter, but only when the wait fits both a 30 s cap and the document's deadline; a wait that does not fit moves on (no clipped hammering). Auth, unknown model and a reply from another model are permanent: no retry, the config rests an hour; a daily quota rests it until UTC midnight. A model that cannot take the input (a picture for a text-only model) is skipped without a call. Every call is first reserved in the database (`reserve_extraction_call`, row locks, exact under concurrency) and every attempt and raw reply is committed as it happens, so a crash cannot hide spending or evidence. If nothing produces a valid reply the result is `failed_recoverable` with the reason; transient reasons are retried by the queue with backoff first. The upload itself is never touched.
- **Results, review and history.** One `extraction_results` row per released document version, created `pending` in the same transaction that makes the upload clean, with a database state machine and a version that moves by exactly one. `extraction_fields` keep the original text, page, quote, evidence flag, our reading and the alternatives; the worker writes them only while the result is pending. Afterwards only `review_extraction` (owned by the new NOLOGIN role `mda_review`) changes a field: reviewer or admin, the version they loaded (409 otherwise), a reason, and every change kept in immutable `field_reviews` with the old and new value. What the model reported and its flags are never overwritten.
- **One worker deployment** (decision 7): `python -m intake.worker` runs intake and extraction. The model has no tools; its reply is data.
- **Rejected alternatives:** letting the model normalise dates and amounts (its interpretation would be unexplained and untestable); gating on self-reported confidence (not calibrated, brief section 4); OCR now (a system dependency whose output would itself need verification; deferred); a code-level allowlist (approval needs evidence and an audit trail, which a table gives); cross-vendor fallback (excluded by the brief for confidential data and by decision 1); retrying until success (cost and rate-limit storms); storing raw replies in the object store (row-level security and admin-only reads are simpler in the database at this size).
- **Known limits:** R39 (verified is not correct), R40 (no approved config until the founder's live v3 run), R41 (document text goes to the provider; raw replies stored), R33 (the sandbox is process isolation).

## ADR-011 The checklist: deterministic decisions over recorded inputs, people accept documents, sets are confirmed, results are content-addressed

Status: **Accepted** for M5 (12 Oct 2026): the thirteen recommendations in `docs/milestones/M5_PLAN.md`.

- **Who decides what is required.** Built-in templates (`src/requirements/templates/*.yaml`, reviewed like code) and practice copies an admin publishes. Both are immutable, validated versions. Every item cites a gov.uk source, and automatic matching may only name document types the extractor can return. Types it cannot return are reviewer-assigned, never unsatisfiable (R2). Wording that states a tax outcome is refused (R10). VAT quarterly is the supported pilot workflow. Self Assessment and limited-company year-end are kept for regression, and every template says it is not practitioner-reviewed.
- **How a document counts.** By default, only when a person accepts it for an item. An admin (with MFA) may switch on automatic acceptance for the practice, with a reason. A document is then accepted only if all of these hold:
  - it is the right type;
  - every value needed is checked against the document's own text;
  - the addressee tidies to the client's name or an alias (exact match, never fuzzy);
  - it is dated inside the period. An ambiguous date must be inside on every reading.

  Issuer-type documents (sales invoices) and items whose date cannot be checked always need a person.
- **States.** `complete`, `missing`, `unclear` (with reason codes), `not_applicable`, `waived`.
  - Unknown stays unclear: an unanswered question, a period of the wrong shape, an ambiguous date across the boundary, a statement with no period, or documents not yet read.
  - A set ("all sales invoices") is complete only when a practitioner confirms it.
  - A day that nothing received covers is missing, even before review. That is what is chased.
- **Periods.**
  - The job's dates are authoritative.
  - A tax year must be 6 April to 5 April.
  - A VAT quarter is three whole months; any other length needs a recorded reason.
  - A company period is at most 18 months.
  - Coverage is worked out to the day and per bank account. With more than one account, a person assigns each statement.
- **History and versions.** Every practitioner input is append-only with a reason where one is required: answers, links, decisions, manual items, aliases and the policy. A link or decision counts only for the exact item definition it was made on (its hash). A template upgrade is explicit, and it keeps decisions only on identical items, with a notice for the rest.
- **Content-addressed results.** The engine (`src/requirements/engine.py`) is a pure function of the inputs. The canonical JSON of the inputs is hashed: that hash is the checklist version, and staff writes must send the version they saw (409 otherwise). Results are stored as immutable snapshots keyed by that hash, so a stale result cannot be served after any input changes, including a rule change. M6 approvals will bind to a snapshot.
- **Changes from the plan, with reasons.** The plan proposed a trigger-maintained "needs recompute" counter, with functions owned by a new `mda_checklist` role. The content hash makes the counter unnecessary: no trigger path can be forgotten, and no new privileged role or SECURITY DEFINER function exists. Writes go through row-level security and column grants only.
- **Measured.** On the held-out checklist set (120 synthetic jobs), with people reviewing (the default policy), the gate is at least 0.95 precision and recall on "missing" and zero false completes. The named safety suite has 23 scenarios, each run under both policies. One recorded known limit: with automatic acceptance on, a value that was checked against the page but is still wrong is trusted (R39).
- **Known limits.** R39 (verified is not correct). R23 (labels by construction). The issuer of a sales invoice is not extracted (v4 prompt work). Bank account numbers are not extracted. Completeness cannot see invoices that were never sent.

## ADR-012 The staff screen and draft approval: a plain script over the API, drafts from structured facts only, approval bound to what would be sent

Status: **Accepted** (12 Oct 2026). The individual decisions and their reasons are listed in `docs/milestones/M6_PLAN.md`.

- **Screen.** One HTML shell and one vanilla script (`src/api/static/staff/`), served from the API's own origin.
  - CSP: `script-src 'self'`, no inline script, no third party, no build step.
  - All data comes from the JSON API, and every string from a document or a client is inserted as text, never as HTML.
  - The sign-in token arrives in the URL fragment (never sent to the server, so never logged), lives in `sessionStorage`, and is removed from the address bar at once.
  - Keyboard: a skip link, focus moved to new content on every navigation, a visible focus ring, and states written as words.
- **Sign-in for the demo.** `scripts/demo.py` signs tokens with a key generated for that run and prints one link per synthetic user. The API itself never mints tokens. A real identity provider is still open (R28).
- **Drafts.** Built only from the checklist's `missing` items: their structured request text, the client's name, the period and the practice's name. No model writes or rewrites a draft, and nothing a document says reaches it (tested with an injection document).
  - Each edit is a new immutable version.
  - The recipient is the client's contact address, and an edit cannot change it. There is no CC.
  - The database computes the hash of exactly what would be sent (recipient, subject and body).
- **Approval.** One decision per draft version. Admins need MFA, read-only members cannot decide, and a concurrent second approval is a conflict. An approval records the message hash, recipient and checklist version, and the database refuses any that do not match the draft.
  - It is usable only while all of these hold: the draft is the latest version, the checklist version is unchanged, the contact address is unchanged, and the approver is still an active reviewer or admin.
  - Any document arrival, decision, answer, alias or rule change moves the checklist version, so it stales the approval (invariant 3).
- **No sending.** The only way out is an export for a person to send from their own email account. It is refused unless the approval is valid, and it is audited.
  - No route sends, and no module imports a mail or messaging library (tested).
  - The job timeline records "exported for manual sending (not sent by the system)".
- **Known limits.**
  - Four-eyes approval (the author may also approve) is a founder decision.
  - The manual screen-reader check is a human acceptance step and has not been done.
  - The demo uses a fake scanner and a fake model.
  - Previews show page 1 only.

## ADR-013 Sending: an outbox through a loopback test transport only, off by default, re-checked at dispatch

Status: **Accepted** (12 Oct 2026). The individual decisions and their reasons are listed in `docs/milestones/M7_PLAN.md`.

- **No real provider.** The only adapter, `FakeTransport`, refuses anything but `http://127.0.0.1` or `http://localhost`.
  - `MDA_SEND_MODE` is `off` (the default) or `fake`; any other value is an error, and there is no live mode in code.
  - Adding a real provider, an account and a live mode is a separate change that needs the founder's authorisation.
- **What may be sent.** A send intent is created only when all of these hold:
  - the draft's approval is still valid (M6 rules);
  - the request names the approved message hash and checklist version;
  - the recipient is on the practice's send allowlist (admin with MFA, audited, revoke-only).
  - The database refuses an intent that does not equal the approved message and recipient. There is one intent per approval, so a double click returns the same one.
- **Dispatch.** The worker claims an intent across practices through `mda.claim_send_intent` (SKIP LOCKED, owned by `mda_queue`), then in the practice's transaction:
  - it locks the job's checklist row and re-checks everything (staleness, allowlist, mode), cancelling with a `stale_before_dispatch` reason if anything changed;
  - it commits a lease, then calls the provider outside any transaction, with the intent id as the idempotency key;
  - it records the answer only if it still holds the lease (a fence).
- **Unknown outcomes.** A timeout or dropped connection after the request is `unknown`. So is an expired lease, meaning a worker died. Both are reconciled by asking the provider by idempotency key, never by sending again.
  - 429 and 5xx are retried after Retry-After, under the same key.
  - 401, 403 and other 4xx are final, and escalated by an audit event.
- **Webhooks.** `POST /v1/webhooks/mail`: HMAC-SHA256 over `<timestamp>.<body>` with `MDA_MAIL_WEBHOOK_SECRET` (never logged), within 5 minutes, compared in constant time.
  - It runs as `mda_link`, and `mda.record_send_event` refuses unless the API has marked the signature as checked.
  - Events are deduped by provider event id and move a status only forward (accepted → delivered or bounced; delivered → bounced). An event that cannot is kept, marked not applied.
- **Words.** `accepted` is "handed to the provider, not proof of delivery", and `delivered` is "the provider says so, not proof it was read". Nothing says "read".
- **Known limits.** No real provider (R46). A bounce is a status, not an alert (R47). One webhook secret, with no rotation.

## ADR-014 Hand-off to the accountant's own mailbox: links built from the approval, staff reports, four-eyes optional, "not delivered" flagged

Status: **Accepted** (13 Oct 2026): `docs/milestones/M8_PLAN.md` revision 3 (decisions D1–D8) and the R44 and R47 decisions in its section 8a.

- **No system send.** An approved chase is handed to the accountant as one of three:
  - a Gmail compose URL (`mail.google.com/mail/?view=cm&fs=1&to&su&body`, undocumented by Google);
  - a `mailto:` URI (RFC 6068);
  - plain text.

  The accountant sends it from their own mailbox. The server never contacts a mail service, and needs no credentials.
- **Built from the approval.**
  - The server builds each link only while the M6 approval is valid, under the job's checklist lock, from the approved recipient, subject and body, after re-checking the message hash.
  - Every field is percent-encoded, and the recipient must be one plain address. A message that cannot be carried safely, or is too long, gets Copy text instead.
- **One message per approval.**
  - Every hand-off is recorded, and the M6 export counts as one.
  - The database refuses a system send (M7) for a handed-off approval, and a hand-off for an approval with a system send.
  - Re-opening a link is allowed, counted and warned about.
- **What is known is what staff say.**
  - Staff report "sent unchanged", "sent with changes" (with a note), "not sent" or "not delivered" (with a note).
  - There is one report and one correction (with a note) per approval, plus one "not delivered".
  - Nothing ever shows as sent without "reported by".
- **R47.** No automatic retry. A bounce, reported by staff or by the M7 transport's provider event, marks the chase failed and flags the job "not delivered" on the board and the job page. The flag stays until a newer chase is handed off or sent.
- **R44.** Four-eyes is an optional per-practice setting, off by default (a single approver). An admin with MFA switches it, with a reason, and the change is audited.
  - **When on:** the author of a draft version cannot approve it. This is enforced by the API and by a database trigger.
  - **When switched on later:** an approval its author gave earlier is stale for good. The database records when it was last switched on, so switching it off does not revive the approval.
- **A colleague's role and name.** `mda.member_role` and `mda.member_name` (definer functions owned by `mda_policy`) let any member see whether a colleague's approval still counts and whose it was, inside their own practice only. This fixes an M6 defect: reviewers saw admins' approvals as stale.
- **Later phase (M9, not built).** Per-accountant mailbox connection (OAuth `gmail.send`, or Microsoft Graph `Mail.Send`), designed in M8_PLAN section 9. It reuses the hand-off and send exclusion and the M7 dispatcher.

## ADR-015 The accountant review screen: a split-triage queue over the existing API, two read-only views, no new write path

Status: **Accepted for the build** (13 Oct 2026). The four agreed mockups are the spec (`docs/milestones/M9_PLAN.md`). Merging, deploying and publishing were outside this decision.

- **A second screen, not a replacement.** `/review` is a new accountant screen. `/staff` (M6) is unchanged and stays the fallback for templates, aliases, links and the admin policy. Same safety pattern: one shell, one script, one stylesheet, strict CSP (`script-src 'self'`, `font-src 'self'`, nothing from another origin), every API string inserted as text, the sign-in token moved out of the address bar.
- **Two read-only views, computed on request.** `GET /queue` and `GET /drafts/{id}/proof-chain` run in a read-only transaction under the existing roles and row-level security. They store nothing: no snapshot, no audit row. A test counts every table before and after.
- **The lane is a pure function** (`src/api/queue.py`) of what the API already computes: the engine's checklist, the latest draft's status and hand-off outcome, and the M8 delivery flag. First match wins: not delivered, then needs decision, then ready to send, then waiting on client; "being read" and "complete" sit outside the lanes. Severity, then the derived due date, then age order the list.
- **No new write path.** Every button calls an M4–M8 endpoint unchanged: evidence links, decisions, facts, document reviews, extraction retry, drafts, versions, approvals, hand-offs, send reports. Approval, the message fingerprint, staleness, hand-off and the checklist-only draft rule are untouched. Single keys only navigate; every decision needs a typed reason. The only bulk action is a CSV export built in the browser.
- **Gmail locks to one exact message.** Open in Gmail is enabled only while the latest version is approved and still valid; an edit is a new version and locks it again. The proof chain shows the full fingerprint and says that opening is not sending and a report is not a receipt.
- **The VAT due date is derived for display** (period end + 1 calendar month + 7 days, the usual HMRC deadline for online returns), labelled "(derived)", never stored, and shown for VAT templates only (R51).
- **Self-hosted fonts:** IBM Plex Sans, Source Serif 4 and IBM Plex Mono, SIL OFL 1.1, with their licences beside them.

## ADR-016 The public demo site: a separate read-only app over a pre-computed synthetic dataset, a pilot form, deployment as files only

Status: **Accepted for the build** (14 Oct 2026). Deploying, buying the domain and signing up for hosting were outside this decision.

- **A separate app, not a flag in the staff API.** `src/public/` is its own FastAPI app, started only with `MDA_PUBLIC_DEMO=1`. It contains none of the staff API, sign-in, uploads, client links, workers or model providers. A test pins its exact route list and asserts that no staff, worker, provider or mail module is even imported. A forgotten flag or route cannot expose the real system.
- **Pre-computed, read-only demo data.** `scripts/build_demo_snapshot.py` records the review screen's GET answers from the 20-job dense demo, run through the real pipeline locally.
  - The public app serves them verbatim and refuses every write with 403.
  - No database, model or cost is involved in the demo. Visitors cannot affect one another, and "reset" is the file.
  - The trade-off is a frozen dataset, dated on screen (R57).
- **The same screen, in demo mode.** The M9 `app.js` reads `<meta name="mda-demo">`: no sign-in, every state-changing control disabled and labelled "Demo only: nothing is saved or sent", and Gmail never opens. Without the tag nothing changes.
- **Pilot requests.**
  - Stored in the site's own Postgres, in schema `docsdue`, outside Supabase's API-exposed schema, with row-level security on.
  - The site's login can only add and count, through two definer functions. Reading is the operator's job, from the command line.
  - No IP address or cookie is stored. Spam protection is a honeypot, a signed time token, a per-address limit and site-wide caps.
  - The form is closed until a database and the operator's name and contact are set, so the privacy notice is never anonymous.
  - Nothing is emailed.
- **Hardening in one place.** One ASGI guard sets the headers (strict CSP, HSTS, frame denial and the rest) and handles the maintenance switch, allowed methods, the 16 KiB body cap (declared and streamed) and in-memory per-IP buckets. Behind Render it uses the last `X-Forwarded-For` entry, and only with `MDA_TRUST_PROXY=1`.
- **Deployment as files.** `render.yaml` (free plan, manual deploy, secrets typed in by hand), a hashed `requirements-public.txt` (15 packages, audited), `.env.example` with placeholders, and `docs/DEPLOY_DEMO.md` (the founder's steps and approvals).

## Open decisions for the founder

| Decision | Needed by | Default if unanswered |
|---|---|---|
| First supported workflow and pilot sponsor (VAT quarterly pack proposed) | M10; shapes M5 templates | VAT quarterly pack, three synthetic clients |
| Hosting region, **identity provider** (issuer of the JWTs), approved subprocessors. Database and token approach decided in ADR-007 (portable Postgres + JWT) | Before any real document; IdP before M6 (UI sign-in) | Developer-run local IdP for demos; no real staff accounts |
| UI stack: server-rendered vs React; Django spike | M6 (spike at M2) | Server-rendered |
| Paid model policy, per-job and monthly cost cap | M4 | Synthetic-only on free tiers |
| Review-only vs separately authorised live sending, sending account | M7 | Review-only (copy/export) |
| Product name and spelling | any customer-facing copy | Keep "Missing-Docs Agent" as a provisional name |
| Data-processing terms, transfer assessment, retention | before any real document | Real uploads stay disabled (production refuses uploads, ADR-008); retention is a per-tenant setting with no default, built in M9 |
| Pinned Gemini model ID for the first live dev-set run | Before that run | Done for M1 (`gemini-3.5-flash-lite`, prompt v2) |
| Live v3 dev-set run and approval of the first extraction config (ADR-010) | Before extraction does anything | Extraction stays visibly unavailable (`failed_recoverable`) and staff read documents themselves |

## Decided at M1 review (12 Oct 2026)

- First live evaluation: free-tier Gemini, dev set only, never held-out, key from the environment only.
- Cost stays "not computed" for now; no prices are assumed.
- Label review: the founder reviews, a second person spot-checks a sample. Ambiguous dates are "unclear" and are never auto-completed (same tri-state as the product).
- The 0.6 auto-accept floor stays provisional, may be tuned on dev only, and held-out runs cannot override it.

## Decided at M2 start (12 Oct 2026)

- Database and authentication approach: **portable PostgreSQL with externally issued JWTs, no vendor commitment** (ADR-007). Object storage: a local store behind an interface for now; a private bucket once hosting is chosen.
- Still open: the identity provider that issues tokens, the hosting region and the subprocessor list. M2 works with any provider that can issue RS256/ES256 tokens with the claim contract in `src/api/auth.py`.

## Decided at M3 start (12 Oct 2026)

- M3 scope re-grounded on the committed brief (`docs/MASTER_BUILD_BRIEF.txt`, internal and not in this public copy): scoped links, durable processing jobs, an accessible mobile upload page, an evidence preview, 20 files per job and a network-less parser sandbox are in; retention and deletion move to M9.
- Split: **M3a** = validation, quarantine, scanning, the sandbox, the state machine, durable jobs and the fault tests; **M3b** = scoped links, the mobile upload page (minimal server-rendered FastAPI page, no React, no build step) and the preview (raster render of PNG/JPEG and PDF pages inside the sandbox with pypdfium2).
- ClamAV approved, fail closed. Production uploads stay refused through M3, until hosting exists.
- Supported files: PDF, PNG, JPEG and safe CSV (formula cells neutralised, size-capped). Retention: no default; the pilot practice sets it.
