# DocsDue

DocsDue is a working prototype for small UK accountancy practices. It works out which documents a client has not yet sent for a job (for example a quarterly VAT return), shows the evidence behind each finding, and drafts a chase message that a person must approve before it can leave the practice's own mailbox.

Status as of 29 November 2026. Every claim below names the file or test it rests on. Where something is not proven, this page says so.

## The short version

- **Synthetic data only.** Every client, document and email address in this repository is made up (`tests/test_engine.py::test_all_data_synthetic`, `tests/test_public_site.py::test_the_snapshot_is_synthetic_and_holds_no_secret`). Do not put real client documents through it.
- **The public demo is sample-only.** It replays a fixed, recorded synthetic dataset. Its banner reads exactly "Interactive demo using sample data. Changes reset. No real documents or emails." (`src/public/pages.py`, `tests/test_sample_demo.py::test_the_banner_is_exactly_the_agreed_sentence_and_nothing_else`). Every demo screen carries a "Sample data" label (`tests/test_sample_labels_browser.py::test_every_demo_screen_shows_the_sample_data_label`). Uploads are refused and nothing is stored or sent (`tests/test_sample_demo.py::test_the_demo_cannot_write_anywhere_and_has_no_email_transport`).
- **Nothing sends email.** The chase module has no send function (`tests/test_chase.py::test_no_send_function`). The only email transport is a test fake that refuses any address other than this machine (`src/dispatch/transport.py`, `tests/test_dispatch.py::test_the_transport_refuses_to_leave_this_machine`), and `MDA_SEND_MODE` has no live mode. An approved draft is handed to the person's own mail app (a pre-filled Gmail compose window, `mailto:` or copied text), and that person presses Send.
- **Live model extraction is gated.** No model runs until an operator approves a model configuration with `python -m extraction.ops approve-config`. That command accepts only a recorded evaluation of exactly that model, prompt and schema, and it needs a named approver (`src/extraction/ops.py`, `tests/test_extraction_api.py::test_approve_config_refuses_evidence_that_does_not_match`, `tests/test_extraction_api.py::test_approve_config_records_the_exact_report_it_rests_on`). One configuration was approved on 12 October 2026, on a synthetic evaluation run (`evals/m4/approvals/gemini-3.5-flash-lite__20261012.json`). The offline test suite never calls a model provider.
- **Rules decide, the model reads.** The checklist is plain Python over versioned templates (`src/requirements/`, `rules/`), with no model in the decision. The model only extracts values, and each value must be quoted from the document's own text (`src/extraction/verify.py`).
- **No tax advice, no filing.** Checklists list records to collect. They are not advice, and a qualified accountant decides what a client needs.

## What is built, and the tests that show it

| Part | Where | Tests (examples) |
|---|---|---|
| Checklist engine with versioned templates (VAT quarterly; Self Assessment and limited-company year-end as fixtures) | `src/requirements/`, `rules/` | `tests/test_checklist_units.py`, `tests/test_checklist_safety.py`, `tests/test_checklist_api.py` |
| Identity and tenant isolation on PostgreSQL 16 (forced row-level security, audit log) | `db/migrations/`, `src/mdb/`, `src/api/` | `tests/test_isolation.py`, `tests/test_db_security.py`, `tests/test_migrations.py` |
| Secure intake: quarantine, ClamAV scan, sandboxed parsing, file-type checks | `src/intake/` | `tests/test_intake_formats.py`, `tests/test_intake_sandbox.py`, `tests/test_scanner_clamav.py` |
| Client upload links and an upload page that works without JavaScript | `src/api/client_pages.py`, `src/api/templates/` | `tests/test_links_api.py`, `tests/test_upload_page_browser.py` |
| Evidence-backed extraction with bounded provider failover | `src/extraction/` | `tests/test_extraction_units.py`, `tests/test_extraction_worker.py`, `tests/test_provider_faults.py` |
| Chase drafts and approval bound to the exact message, recipient and checklist version | `src/drafts/`, `src/api/staff_pages.py` | `tests/test_drafts_api.py`, `tests/test_staff_ui_browser.py` |
| Hand-off to the person's own mailbox; "did you send it?" reports; four-eyes option | `src/drafts/handoff.py` | `tests/test_handoff_api.py`, `tests/test_handoff_ui_browser.py` |
| Review screen: queue, evidence review, chase draft with a proof chain | `src/api/static/review/` | `tests/test_review_queue.py`, `tests/test_review_ui_browser.py` |
| Public demo site (a separate read-only app) with draft legal pages | `src/public/` | `tests/test_public_site.py`, `tests/test_sample_demo_browser.py`, `tests/test_public_legal.py` |
| Evaluation kit with frozen synthetic sets and failure accounting | `src/evalkit/`, `data/eval/` | `tests/test_evalkit_metrics.py`, `tests/test_evalkit_manifest.py` |

Older scaffolds are still here and still tested, but they are not the main path: the original pipeline and Streamlit board (`src/pipeline.py`, `src/dashboard/app.py`), invoice-to-bank matching (`src/reconcile/`, not wired into the pipeline), a Companies House client (`src/companies_house/ch.py`, tested against a fixture only and never called live), and a legacy Supabase schema (`db_schema.sql`, marked do-not-deploy).

## Screenshots

Taken on 29 November 2026, at 1280 px and 390 px, with the sample-data labels visible: see `docs/screenshots/`. They were captured from a local build of an earlier candidate tree (tree `99ee3e99`); between that tree and this one, `src/` differs only by one docstring in `src/public/legal.py`, so the screens render the same. A script for a short screen recording is in `docs/WALKTHROUGH_STORYBOARD.md`.

## Run it

Needs Python 3.12 (`.python-version`). Most of the suite also needs PostgreSQL 16 server binaries, ClamAV and Playwright's Chromium. The exact versions of a passing run are listed under "Test results" below.

    make setup                                   # virtualenv in .venv from the hashed lockfile
    .venv/bin/python -m pytest tests -q          # the offline suite: no network, no keys
    make demo-public                             # the sample-only public demo at http://127.0.0.1:8080
    make demo-dense                              # the staff review screen on twenty fictional jobs (this machine only)
    make setup-clamav                            # ClamAV and its signatures (root; network to the Ubuntu mirrors and database.clamav.net)

### Before running the tests: ClamAV and fresh signatures

`tests/test_scanner_clamav.py` runs a real ClamAV daemon. It needs ClamAV installed (`clamd` on the `PATH` or at `/usr/sbin/clamd`) and a signature database built less than 3 days before the tests run. The scanner refuses older signatures (`src/intake/scanner.py`, `max_signature_age = 3 days`).

    make setup-clamav                            # installs ClamAV if missing, then downloads fresh signatures (runs scripts/setup_clamav.sh; needs root)

Run it again whenever the signatures are 3 days old or more. Otherwise the scanner fails closed. With stale signatures it raises `ScannerUnavailable` ("stale_signatures: signatures are N days old (limit 3)"), and a file waiting for a scan stays in quarantine. Without ClamAV the test harness stops with "clamd is not installed: run scripts/setup_clamav.sh". Either way the scanner tests fail. They fail rather than skip, because a skipped scanner test is not evidence (`tests/clamav_support.py`). Behind a TLS-intercepting proxy, set `MDA_CA_BUNDLE` to its CA bundle first.

`make eval-live` is the only target that calls a model provider. It refuses to run without an approved provider, a frozen manifest and `CONFIRM_SYNTHETIC=1`, and it needs your own key in the environment.

## Test results

Full offline suite in a fresh clone of candidate commit `acea2dd549ef1f898c6d2573cd32c0183702de60` (tree `23494ea2bf715eb3f6d17782b29fc30020080915`), on 29 November 2026, after `make setup` and `make setup-clamav`:

    1622 passed, 6 xfailed, 20 warnings in 1009.65s (0:16:49)
    # command: .venv/bin/python -m pytest tests -q -rfE -p no:cacheprovider --durations=5
    # interpreter: Python 3.12.3; pytest 9.1.1; playwright 1.56.0
    # chromium: 141.0.7390.37 (Playwright build 1194)
    # clamd: ClamAV 1.5.4/28196/Sun Nov 29 06:25:42 2026 (signatures built that day)
    # postgres: 16.15; key variables: PLAYWRIGHT_BROWSERS_PATH, PLAYWRIGHT_SKIP_BROWSER_DOWNLOAD only (no provider keys)

In a second fresh clone of the same commit, every target in "Milestone audit targets" below, plus `make setup`, `make setup-clamav` and `make audit-a11y`, exited 0.

The commit that holds this README differs from `acea2dd` in the wording of Markdown files only. The tested code is unchanged, which you can check: in this commit, `git rev-parse HEAD:src HEAD:tests HEAD:scripts HEAD:Makefile` prints `f872b628…`, `e4ff859a…`, `f74d0a6c…` and `e29b51c2…`, the same objects that were tested.

The 6 expected failures are strict characterisation tests of confirmed defects in the older pipeline and its scaffolds (`tests/test_known_gaps.py`, risks R1, R2, R4, R5, R6 and R7 in `docs/RISK_REGISTER.md`). They are marked to fail until each defect is fixed.

### What the tests do not prove

- **Real documents.** No test uses a real client document. Accuracy on real documents is unmeasured.
- **Model accuracy beyond one run.** The recorded live evaluations are single runs of one model on synthetic sets (`evals/REPORT.md`, `evals/m4/runs/`). They say nothing about other models, other dates or real documents.
- **Email delivery.** No real email is ever sent. A "reported sent" status is what a person typed, not a delivery receipt.
- **Browsers.** The browser tests use Chromium only. Firefox and Safari are untested.
- **The deployed demo.** The demo is reported to be live at docsdue.uk. The tests run against a local server and do not check the deployed site.
- **Legal pages.** The privacy, terms, cookies and refunds pages are drafts. No solicitor has reviewed them (`src/public/legal.py`).
- **Security review.** There has been no external penetration test or audit. The isolation and abuse tests are the project's own.
- **Load.** There is no load or soak testing.
- **Every environment.** The pass above was in one Linux environment. `tests/test_demo_modes.py` simulates macOS demo settings but does not run on a Mac.

## Milestone audit targets (optional)

Each milestone has its own verify target (for example `make verify-m2`). It runs that milestone's tests, regenerates its evidence into a local, git-ignored `artifacts/` folder, plants known defects in a throwaway copy to prove the checker can fail, and then checks the docs against the evidence. **In this copy the audits check less than in the private repository.** Three checks need internal documents that are not included. Two are skipped with a printed note: `make verify-m0` skips its section checks of docs/PILOT_DISCOVERY.md, and `make verify-compliance` skips its existence and content checks of docs/milestones/LEGAL_RISK_NOTES.md. One requirement is dropped silently: `make verify-m3a` no longer lists docs/MASTER_BUILD_BRIEF.txt as a required file and prints nothing about it. `make verify-m5` re-scores the committed checklist evaluation in memory and writes no tracked file. `make eval-checklist-dev` reruns that evaluation and rewrites two tracked files, `evals/m5/runs/dev_v1__417987b762b6/report.json` and `evals/m5/runs/dev_v1__417987b762b6/report.md`. Only the run timestamp in each changes, so a clone shows them as modified afterwards. This is expected. You can review the change with `git diff evals/m5/runs` and keep or discard it as you prefer. They need the same prerequisites as the test suite (PostgreSQL 16, ClamAV with fresh signatures, Playwright's Chromium). None calls a model provider.

| Target | What it checks |
|---|---|
| `make verify-m0` | the offline baseline in a throwaway copy with keys scrubbed (and the network cut off where the host allows it), the eval audit, and that `docs/STATUS.md` cites real paths and test IDs |
| `make verify-m1` | the evaluation kit: metric maths, injected faults, frozen manifests, the regex baseline floor, the live-run guards |
| `make verify-m2` | migrations, tenant isolation and API persistence on a throwaway PostgreSQL 16 |
| `make verify-m3a` | secure intake: formats, sandbox, the real ClamAV scanner, upload faults |
| `make verify-m3b` | client links, previews, link faults and the upload page in Chromium. The API must be run as `uvicorn --factory api.app:app_from_env --no-access-log` because the link token is in the URL path. `make verify-m3` runs m3a then m3b |
| `make verify-m4` | evidence-backed extraction and provider faults. Approval of a live config is `python -m extraction.ops approve-config` on a dev eval made with `make eval-live ... SCHEMA=v3` |
| `make verify-m5` | the checklist (`GET .../jobs/{id}/requirements`) and its properties. Templates are published with `python -m requirements.ops publish-builtins` |
| `make verify-m6` | drafts, approval and the staff screen (the local demo is `scripts/demo.py`) |
| `make verify-m7` | send intents through the loopback test transport and send races |
| `make verify-m8` | hand-off to the person's own mailbox, send reports, four-eyes |
| `make verify-m9` | the review screen (`scripts/demo.py --dense`, then open the printed `/review` link) |
| `make verify-m10` | the public demo site (`python -m public.serve` with `MDA_PUBLIC_DEMO=1`, as `make demo-public` runs it), including the sample-label and loading-line browser tests |
| `make verify-compliance` | the draft legal pages and their accessibility in Chromium |

## Not included in this copy

This public copy leaves out the internal run records (the committed artifacts folder), the build brief, pilot-discovery notes, hand-off and release notes, a legal-notes draft and a patch file. The pytest suite never reads them. Three audit checks depended on them, so the audits here check less than in the private repository. Two are skipped with a printed note: `scripts/m0_audit.py` (the docs/PILOT_DISCOVERY.md section checks) and `scripts/compliance_audit.py` (the docs/milestones/LEGAL_RISK_NOTES.md checks). The third requirement is dropped silently: `scripts/m3a_audit.py` no longer lists docs/MASTER_BUILD_BRIEF.txt as a required file and prints nothing. The only other changes for this copy: two browser test files (`tests/test_sample_labels_browser.py`, `tests/test_queue_detail_loading_browser.py`) moved from the m0 offline baseline, where Chromium cannot reach the loopback, to `verify-m10`; `make verify-compliance` now runs `make audit-a11y` itself, and `audit-a11y` creates its own output folder; and two test fixture values changed (the redaction test builds its fake key at run time, and an approver name is synthetic). No assertion was changed. The audit targets regenerate their own evidence into `artifacts/`.

## Repository map

    src/            product source (API, review and staff screens, public demo, intake, extraction, checklist, drafts)
    tests/          the offline test suite and its fixtures (vendored axe-core for accessibility checks)
    rules/          the original checklist rules, each citing a gov.uk source
    data/           synthetic clients, documents and frozen evaluation manifests
    db/             PostgreSQL migrations and the public demo's SQL
    evals/          committed evaluation reports and run records
    scripts/        setup, data generation, demo and audit tooling
    docs/           architecture, decisions, risks, status, compliance drafts, engineering milestone records

## Licence

No licence has been chosen yet. Until one is, all rights are reserved.
