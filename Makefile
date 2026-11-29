# M0 + M1 + M2 + M3a test interface. Every target runs real checks and exits non-zero on failure.
# Evidence is written to artifacts/milestones/M0/. No network access or secrets are required to RUN the checks
# (`make setup` needs PyPI to download the locked packages).
SHELL       := /bin/bash
.SHELLFLAGS := -eo pipefail -c
PYTHON ?= python3.12
VENV   ?= .venv
PY     := $(VENV)/bin/python
EVIDENCE := artifacts/milestones/M0
SETUP_LOG := $(EVIDENCE)/setup_transcript.txt

# M2 needs PostgreSQL 16 SERVER binaries (initdb, pg_ctl) for its throwaway test cluster; it fails loudly if they are missing.
.PHONY: test-public test-public-db test-public-ui demo-snapshot sample-demo product-shots demo-public evidence-m10 negative-check-m10 verify-m10 test-review test-review-ui demo-dense evidence-m9 negative-check-m9 verify-m9 test-handoff test-handoff-ui evidence-m8 negative-check-m8 verify-m8 test-dispatch test-send-races evidence-m7 negative-check-m7 verify-m7 test-approval test-ui demo evidence-m6 negative-check-m6 verify-m6 test-checklist test-checklist-properties eval-checklist-dev eval-checklist-heldout evidence-m5 negative-check-m5 verify-m5 test-extraction test-provider-faults evidence-m4 negative-check-m4 verify-m4 test-links test-preview test-link-faults test-upload-page evidence-m3b negative-check-m3b verify-m3b verify-m3 test-intake test-upload-faults test-scanner evidence-m3a negative-check-m3a verify-m3a setup-clamav migrate-test test-isolation test-api-persistence evidence-m2 negative-check-m2 verify-m2 setup test-baseline audit-m0 negative-check-m0 verify-m0 eval-regression-offline eval-metrics-test eval-live evidence-m1 floor-check-m1 guards-m1 negative-check-m1 verify-m1

# Create the virtualenv and install the hashed lockfile (refuses unhashed or mismatched packages).
# The full transcript, including `pip check` and the resulting package list, is saved as evidence. Re-running rewrites it.
setup:
	mkdir -p $(EVIDENCE)
	( set -x; $(PYTHON) --version; $(PYTHON) -m venv $(VENV); $(VENV)/bin/pip install --require-hashes -r requirements-dev.lock; \
	  $(PY) --version; $(VENV)/bin/pip check; $(VENV)/bin/pip list --format=freeze ) 2>&1 | tee $(SETUP_LOG)

# Run the existing offline suite and offline evals in a throwaway copy, keys scrubbed, network namespace isolated when possible.
# Fails if ANY step (report generation, pytest, either eval, engine CLI) exits non-zero.
test-baseline:
	$(PY) scripts/m0_audit.py baseline

# Read-only audit: eval manifest (hash/MIME/loader modality), recomputed denominators, rule vocabulary, report provenance.
audit-m0:
	$(PY) scripts/m0_audit.py audit

# Corrupt a throwaway copy and require the verifier to catch each planted error.
negative-check-m0:
	$(PY) scripts/m0_audit.py negative-check

# Fresh baseline + audit + negative check, then check the M0 deliverables and that docs/STATUS.md cites real paths and test IDs.
verify-m0: test-baseline audit-m0 negative-check-m0
	$(PY) scripts/m0_audit.py verify

# ------------------------------------------------------------------------------------------------ M1: honest evaluation and failure accounting
# Everything below except eval-live is offline: no network, no keys. Evidence goes to artifacts/milestones/M1/ and evals/m1/.
M1_EVIDENCE := artifacts/milestones/M1
EVALKIT := PYTHONPATH=src $(PY) -m evalkit

# Manifests valid and frozen; the regex baseline on the frozen 53 documents equals its committed snapshot; oracle self-test reaches 100%.
eval-regression-offline:
	$(PY) scripts/m1_audit.py regression-offline

# Hand-calculated confusion matrices, injected faults (timeout, malformed JSON, unsupported formats), reconciliation, bytes-to-adapter, guards.
eval-metrics-test:
	mkdir -p $(M1_EVIDENCE)
	$(PY) -m pytest tests/test_evalkit_metrics.py tests/test_evalkit_manifest.py tests/test_provider_capabilities.py -q -p no:cacheprovider --junitxml=$(M1_EVIDENCE)/eval_metrics_junit.xml 2>&1 | tee $(M1_EVIDENCE)/eval_metrics_test.log

# LIVE provider run. Refuses unless: PROVIDER is name:model with a pinned model from evals/m1/approved_providers.json, DATASET is a manifest,
# and CONFIRM_SYNTHETIC=1 states that every document is synthetic. Held-out manifests also need FINAL=1 (scored once; recorded in the ledger).
eval-live:
	@test "$(CONFIRM_SYNTHETIC)" = "1" || { echo "REFUSED: set CONFIRM_SYNTHETIC=1 to confirm every document in DATASET is synthetic" >&2; exit 2; }
	@test -n "$(PROVIDER)" || { echo "REFUSED: PROVIDER=<name:model> is required; there is no default provider" >&2; exit 2; }
	@test -n "$(DATASET)" || { echo "REFUSED: DATASET=<path to a frozen manifest> is required" >&2; exit 2; }
	$(EVALKIT) run --dataset "$(DATASET)" --provider "$(PROVIDER)" --confirm-synthetic $(if $(FINAL),--final) $(if $(REPEAT_REASON),--repeat-reason "$(REPEAT_REASON)") $(if $(PRICES),--prices "$(PRICES)") $(if $(SCHEMA),--schema "$(SCHEMA)")

# Deliberate regeneration of the committed evidence runs (regex baseline + oracle on all three sets), the regression snapshot and the legacy-eval hash list.
evidence-m1:
	$(PY) scripts/m1_audit.py produce

floor-check-m1:
	$(PY) scripts/m1_audit.py floor-check

guards-m1:
	$(PY) scripts/m1_audit.py guards

negative-check-m1:
	$(PY) scripts/m1_audit.py negative-check

verify-m1: eval-metrics-test eval-regression-offline floor-check-m1 guards-m1 negative-check-m1
	$(PY) scripts/m1_audit.py verify

# ------------------------------------------------------------------------------------------------ M2: persistent identity and tenant isolation
# Real PostgreSQL 16 in a throwaway cluster (unix socket only, nothing listens on the network), real runtime roles, real signed tokens. No mocks of the database layer.
# Evidence goes to artifacts/milestones/M2/. A skipped test is a failure of the milestone, so pytest is run with -p no:cacheprovider and verify-m2 rejects skips.
M2_EVIDENCE := artifacts/milestones/M2
M2_PYTEST := $(PY) -m pytest -q -p no:cacheprovider -rs

# Migration runner and schema lifecycle: upgrade, idempotence, atomic failure, drift, concurrency, rollback + forward recovery, production guard, provisioning.
migrate-test:
	mkdir -p $(M2_EVIDENCE)
	$(M2_PYTEST) tests/test_migrations.py --junitxml=$(M2_EVIDENCE)/migrate_test_junit.xml 2>&1 | tee $(M2_EVIDENCE)/migrate_test.log

# Isolation attack matrix (API layer AND database layer, real runtime roles), role/policy structure, deployment separation, actor recording,
# JWT/MFA/revocation, SQL-construction lint and secret hygiene. Writes the attack matrix that verify-m2 audits for coverage.
test-isolation:
	mkdir -p $(M2_EVIDENCE)
	MDA_MATRIX_OUT=$(M2_EVIDENCE)/isolation_matrix.json $(M2_PYTEST) tests/test_isolation.py tests/test_db_security.py tests/test_api_auth.py tests/test_static_guards.py --junitxml=$(M2_EVIDENCE)/isolation_junit.xml 2>&1 | tee $(M2_EVIDENCE)/isolation.log

# API behaviour for authorised users (validation, search, export, files, error hygiene) and restart/crash survival of data, audit log and files.
test-api-persistence:
	mkdir -p $(M2_EVIDENCE)
	$(M2_PYTEST) tests/test_api_functional.py tests/test_persistence.py --junitxml=$(M2_EVIDENCE)/api_persistence_junit.xml 2>&1 | tee $(M2_EVIDENCE)/api_persistence.log

# Real CLIs end to end (provision, migrate, declare environment, seed, rollback, forward recovery) + a dump of roles, RLS flags and policies as they exist.
evidence-m2:
	$(PY) scripts/m2_audit.py lifecycle

# Break each control on purpose in a throwaway copy (policies, grants, auth, export, filenames, SQL construction) and require the tests to notice.
negative-check-m2:
	$(PY) scripts/m2_audit.py negative-check

verify-m2: migrate-test test-isolation test-api-persistence evidence-m2 negative-check-m2
	$(PY) scripts/m2_audit.py verify

# ------------------------------------------------------------------------------------------------ M3a: secure intake (validation, quarantine, scanning, sandbox, state machine, durable jobs)
# Needs, besides the M2 requirements, ClamAV with a fresh signature database: `make setup-clamav` (root; network to the Ubuntu mirrors and database.clamav.net).
# Evidence goes to artifacts/milestones/M3a/. A skipped intake or scanner test is a failure of the milestone.
M3A_EVIDENCE := artifacts/milestones/M3a

setup-clamav:
	MDA_CA_BUNDLE=$${MDA_CA_BUNDLE:-$$( [ -r /root/.ccr/ca-bundle.crt ] && echo /root/.ccr/ca-bundle.crt )} sh scripts/setup_clamav.sh

# Format validation (every fixture), parser sandbox, scanner client (fail closed), the database state machine and queue, and the API flow end to end.
test-intake:
	mkdir -p $(M3A_EVIDENCE)
	MDA_INTAKE_MATRIX_OUT=$(M3A_EVIDENCE)/intake_matrix.json $(M2_PYTEST) tests/test_intake_formats.py tests/test_intake_sandbox.py tests/test_intake_scanner.py tests/test_intake_db.py tests/test_intake_api.py --junitxml=$(M3A_EVIDENCE)/intake_junit.xml 2>&1 | tee $(M3A_EVIDENCE)/intake.log

# Real crashes at chosen points, lost connections and responses, scanner/sandbox outages, damaged quarantine copies, competing workers, lost leases, database restart.
test-upload-faults:
	mkdir -p $(M3A_EVIDENCE)
	$(M2_PYTEST) tests/test_upload_faults.py --junitxml=$(M3A_EVIDENCE)/upload_faults_junit.xml 2>&1 | tee $(M3A_EVIDENCE)/upload_faults.log

# The real clamd with the real signature database: EICAR detected, ordinary files clean, fresh signatures, a stopped daemon fails closed.
test-scanner:
	mkdir -p $(M3A_EVIDENCE)
	$(M2_PYTEST) tests/test_scanner_clamav.py --junitxml=$(M3A_EVIDENCE)/scanner_junit.xml 2>&1 | tee $(M3A_EVIDENCE)/scanner.log

# Real CLIs, a real API server process, a real clamd and real HTTP uploads of hostile files, a scanner outage and recovery, rollback and forward recovery.
evidence-m3a:
	$(PY) scripts/m3a_audit.py lifecycle

# Plant defects in formats, sandbox, scanner, worker, migration and API one at a time in a throwaway copy; require the tests to notice each one.
negative-check-m3a:
	$(PY) scripts/m3a_audit.py negative-check

verify-m3a: test-intake test-upload-faults test-scanner evidence-m3a negative-check-m3a
	$(PY) scripts/m3a_audit.py verify

# ---------------------------------------------------------------------------------------------- M3b: client upload links, the upload page, previews
# Evidence goes to artifacts/milestones/M3b/. The browser tests need Playwright's Chromium (preinstalled here; elsewhere: python -m playwright install chromium).
M3B_EVIDENCE := artifacts/milestones/M3b

# Links enforced by the database (as the real roles) and over HTTP (staff API, the client page, streaming limits, the access code and its lockout).
test-links:
	mkdir -p $(M3B_EVIDENCE)
	$(M2_PYTEST) tests/test_links_db.py tests/test_links_api.py --junitxml=$(M3B_EVIDENCE)/links_junit.xml 2>&1 | tee $(M3B_EVIDENCE)/links.log

# Previews rendered in the sandbox at release time: caps, metadata stripping, CSV neutralising, failures that never hold a file back, isolation, audit.
test-preview:
	mkdir -p $(M3B_EVIDENCE)
	$(M2_PYTEST) tests/test_preview.py --junitxml=$(M3B_EVIDENCE)/preview_junit.xml 2>&1 | tee $(M3B_EVIDENCE)/preview.log

# A link revoked mid-upload, an API crash after the quarantine write on the link path, a worker crash after writing previews.
test-link-faults:
	mkdir -p $(M3B_EVIDENCE)
	$(M2_PYTEST) tests/test_link_faults.py --junitxml=$(M3B_EVIDENCE)/link_faults_junit.xml 2>&1 | tee $(M3B_EVIDENCE)/link_faults.log

# Real Chromium against a real uvicorn server: axe-core (pinned, checksummed) at 390 px and desktop, keyboard, no sideways scroll, no-JavaScript flow, CSP.
test-upload-page:
	mkdir -p $(M3B_EVIDENCE)/browser
	MDA_BROWSER_OUT=$(M3B_EVIDENCE)/browser $(M2_PYTEST) tests/test_upload_page_browser.py --junitxml=$(M3B_EVIDENCE)/upload_page_junit.xml 2>&1 | tee $(M3B_EVIDENCE)/upload_page.log

evidence-m3b:
	$(PY) scripts/m3b_audit.py lifecycle

negative-check-m3b:
	$(PY) scripts/m3b_audit.py negative-check

verify-m3b: test-links test-preview test-link-faults test-upload-page evidence-m3b negative-check-m3b
	$(PY) scripts/m3b_audit.py verify

# The whole of M3: part a (intake) and part b (links, page, previews).
verify-m3: verify-m3a verify-m3b



# ---------------------------------------------------------------------------------------------- M4: evidence-backed extraction with bounded failover
# Evidence goes to artifacts/milestones/M4/. Offline: the provider is a loopback fake (tests/fake_provider.py); no key, no network, no model.
M4_EVIDENCE := artifacts/milestones/M4

# Normalisation (with property tests), the strict v3 schema, evidence checks, adapters, the chain; the database rules as the real roles; the worker
# end to end; the staff API and the eval gate; the eval kit on v3 (harness only).
test-extraction:
	mkdir -p $(M4_EVIDENCE)
	$(M2_PYTEST) tests/test_extraction_units.py tests/test_extraction_db.py tests/test_extraction_worker.py tests/test_extraction_api.py tests/test_evalkit_v3.py \
	  --junitxml=$(M4_EVIDENCE)/extraction_junit.xml 2>&1 | tee $(M4_EVIDENCE)/extraction.log

# 429 per minute and per day, Retry-After, 401/403/404, model mismatch, resets, timeouts, truncated bodies, malformed output, budgets, a real crash.
test-provider-faults:
	mkdir -p $(M4_EVIDENCE)
	$(M2_PYTEST) tests/test_provider_faults.py --junitxml=$(M4_EVIDENCE)/provider_faults_junit.xml 2>&1 | tee $(M4_EVIDENCE)/provider_faults.log

evidence-m4:
	$(PY) scripts/m4_audit.py lifecycle

negative-check-m4:
	$(PY) scripts/m4_audit.py negative-check

verify-m4: test-extraction test-provider-faults evidence-m4 negative-check-m4
	$(PY) scripts/m4_audit.py verify

# ---------------------------------------------------------------------------------------------- M5: configurable checklist and precise missing-item decisions
# Evidence goes to artifacts/milestones/M5/. Deterministic: no model, no key, no network (the lifecycle uses the loopback fake provider).
M5_EVIDENCE := artifacts/milestones/M5

# Templates, periods, names and every brief scenario; the named safety suite; the eval harness; the tables as the real roles; the staff API.
test-checklist:
	mkdir -p $(M5_EVIDENCE)
	$(M2_PYTEST) tests/test_checklist_units.py tests/test_checklist_safety.py tests/test_checklist_eval.py tests/test_checklist_db.py tests/test_checklist_api.py \
	  --junitxml=$(M5_EVIDENCE)/checklist_junit.xml 2>&1 | tee $(M5_EVIDENCE)/checklist.log

# Hypothesis properties of the engine (thousands of generated packs).
test-checklist-properties:
	mkdir -p $(M5_EVIDENCE)
	$(M2_PYTEST) tests/test_checklist_properties.py --junitxml=$(M5_EVIDENCE)/checklist_properties_junit.xml 2>&1 | tee $(M5_EVIDENCE)/checklist_properties.log

# The labelled checklist sets: dev any time; held-out once per engine version (FINAL), recorded in evals/m5/heldout_ledger.json.
eval-checklist-dev:
	PYTHONPATH=src $(PY) -m requirements.evalset run --set dev_v1

eval-checklist-heldout:
	PYTHONPATH=src $(PY) -m requirements.evalset run --set heldout_v1 --final $(if $(REPEAT_REASON),--repeat-reason "$(REPEAT_REASON)")

evidence-m5:
	$(PY) scripts/m5_audit.py safety
	$(PY) scripts/m5_audit.py lifecycle

negative-check-m5:
	$(PY) scripts/m5_audit.py negative-check

verify-m5: test-checklist test-checklist-properties evidence-m5 negative-check-m5
	$(PY) scripts/m5_audit.py verify

# ---------------------------------------------------------------------------------------------- M6: the staff screen and safe draft approval
# Evidence goes to artifacts/milestones/M6/. Local only; review-only (there is no send path). The model is the loopback fake provider.
M6_EVIDENCE := artifacts/milestones/M6

# Drafts and approval over HTTP and as the real database roles: stale checklist, edited body, changed contact, concurrent approvals, revoked role,
# another practice, an empty outstanding list, no send path.
test-approval:
	mkdir -p $(M6_EVIDENCE)
	$(M2_PYTEST) tests/test_drafts_api.py tests/test_drafts_db.py --junitxml=$(M6_EVIDENCE)/approval_junit.xml 2>&1 | tee $(M6_EVIDENCE)/approval.log

# The staff screen in Chromium at 390 px and 1280 px: axe, keyboard, CSP, the flow from evidence to an approved export; screenshots.
test-ui:
	mkdir -p $(M6_EVIDENCE)/browser
	MDA_BROWSER_OUT=$(M6_EVIDENCE)/browser $(M2_PYTEST) tests/test_staff_ui_browser.py --junitxml=$(M6_EVIDENCE)/ui_junit.xml 2>&1 | tee $(M6_EVIDENCE)/ui.log

# The local end-to-end demo (synthetic data, this machine only).
demo:
	$(PY) scripts/demo.py

evidence-m6:
	$(PY) scripts/m6_audit.py lifecycle
	$(PY) scripts/m6_audit.py demo-check

negative-check-m6:
	$(PY) scripts/m6_audit.py negative-check

verify-m6: test-approval test-ui evidence-m6 negative-check-m6
	$(PY) scripts/m6_audit.py verify

# ------------------------------------------------------------------------------------------------ M7: send intents through the loopback test transport
# Evidence goes to artifacts/milestones/M7/. Sending is off by default; the only transport is the loopback fake mail provider (tests/fake_mail_provider.py).
M7_EVIDENCE := artifacts/milestones/M7

# Send intents over HTTP and the dispatcher: off by default, approved + still valid + allowlisted only, one intent per approval, a signed receipt.
test-dispatch:
	mkdir -p $(M7_EVIDENCE)
	$(M2_PYTEST) tests/test_dispatch.py --junitxml=$(M7_EVIDENCE)/dispatch_junit.xml 2>&1 | tee $(M7_EVIDENCE)/dispatch.log

# Crashes before/after acceptance, timeouts, 429/5xx/401, racing dispatchers, staleness before dispatch, forged/replayed/reordered webhooks, DB guards.
test-send-races:
	mkdir -p $(M7_EVIDENCE)
	$(M2_PYTEST) tests/test_send_races.py --junitxml=$(M7_EVIDENCE)/send_races_junit.xml 2>&1 | tee $(M7_EVIDENCE)/send_races.log

evidence-m7:
	$(PY) scripts/m7_audit.py lifecycle

negative-check-m7:
	$(PY) scripts/m7_audit.py negative-check

verify-m7: test-dispatch test-send-races evidence-m7 negative-check-m7
	$(PY) scripts/m7_audit.py verify

# ------------------------------------------------------------------------------------------------ M8: hand-off to the accountant's own mailbox
# Evidence goes to artifacts/milestones/M8/. The system sends nothing and contacts no mail service: it builds a Gmail compose link, a mailto: link or
# plain text from an approved chase, and records what staff say happened. Four-eyes (R44, optional per practice) and "not delivered" (R47).
M8_EVIDENCE := artifacts/milestones/M8

# The link builder (property tests), hand-offs, send reports, four-eyes and "not delivered" over HTTP and as the real database roles; the demo's
# developer-machine switch MDA_DEMO_NO_NETNS=1 (macOS simulated by removing os.unshare from the sandbox child).
test-handoff:
	mkdir -p $(M8_EVIDENCE)
	$(M2_PYTEST) tests/test_handoff_links.py tests/test_handoff_api.py tests/test_handoff_db.py tests/test_demo_modes.py --junitxml=$(M8_EVIDENCE)/handoff_junit.xml 2>&1 | tee $(M8_EVIDENCE)/handoff.log

# The hand-off buttons in Chromium at 390 px and 1280 px (axe, keyboard); requests to mail.google.com are answered locally, nothing leaves the machine.
test-handoff-ui:
	mkdir -p $(M8_EVIDENCE)/browser
	MDA_BROWSER_OUT=$(M8_EVIDENCE)/browser $(M2_PYTEST) tests/test_handoff_ui_browser.py --junitxml=$(M8_EVIDENCE)/handoff_ui_junit.xml 2>&1 | tee $(M8_EVIDENCE)/handoff_ui.log

evidence-m8:
	$(PY) scripts/m8_audit.py lifecycle

negative-check-m8:
	$(PY) scripts/m8_audit.py negative-check

verify-m8: test-handoff test-handoff-ui evidence-m8 negative-check-m8
	$(PY) scripts/m8_audit.py verify


# ------------------------------------------------------------------------------------------------ M9: the accountant review screen (/review)
# Evidence goes to artifacts/milestones/M9/. Demo-ready on this machine only, not deployed. Two new READ-ONLY endpoints (GET /queue, GET
# /drafts/{id}/proof-chain); every action on the screen uses the existing M5-M8 endpoints. The system still sends nothing.
M9_EVIDENCE := artifacts/milestones/M9

# Lanes, severity, the derived VAT due date and the sort (pure), then the two read-only endpoints as the real database roles: tenancy, roles, no rows written.
test-review:
	mkdir -p $(M9_EVIDENCE)
	$(M2_PYTEST) tests/test_review_queue.py --junitxml=$(M9_EVIDENCE)/review_junit.xml 2>&1 | tee $(M9_EVIDENCE)/review.log

# The review screen in Chromium at 390 px and 1280 px: queue, evidence review, chase draft and proof chain; axe, keyboard, CSP, nothing leaves the machine.
test-review-ui:
	rm -rf $(M9_EVIDENCE)/browser; mkdir -p $(M9_EVIDENCE)/browser
	MDA_BROWSER_OUT=$(M9_EVIDENCE)/browser $(M2_PYTEST) tests/test_review_ui_browser.py --junitxml=$(M9_EVIDENCE)/review_ui_junit.xml 2>&1 | tee $(M9_EVIDENCE)/review_ui.log

# The local demo with seventeen more fictional jobs in every queue state (synthetic data, this machine only).
demo-dense:
	$(PY) scripts/demo.py --dense

evidence-m9:
	$(PY) scripts/m9_audit.py lifecycle
	$(PY) scripts/m9_audit.py demo-check

negative-check-m9:
	$(PY) scripts/m9_audit.py negative-check

verify-m9: test-review test-review-ui evidence-m9 negative-check-m9
	$(PY) scripts/m9_audit.py verify

# ------------------------------------------------------------------------------------------------ M10: the public demo website
# Evidence goes to artifacts/milestones/M10/. A separate, read-only public app over a pre-computed synthetic dataset, plus a pilot request form.
# Demo only: NOT deployed (render.yaml and docs/DEPLOY_DEMO.md are files only). The public site makes no model call and sends no email.
M10_EVIDENCE := artifacts/milestones/M10

# The site over HTTP without a database: routes, headers, banner, honest claims, the read-only dataset, the form, limits and every abuse case.
test-public:
	mkdir -p $(M10_EVIDENCE)
	$(M2_PYTEST) tests/test_public_site.py tests/test_product_name.py tests/test_public_legal.py tests/test_sample_demo.py tests/test_brand.py --junitxml=$(M10_EVIDENCE)/public_junit.xml 2>&1 | tee $(M10_EVIDENCE)/public.log

# The site's storage on a real PostgreSQL 16: the SQL, the least-privilege login, caps under a race, the operator's command line.
test-public-db:
	mkdir -p $(M10_EVIDENCE)
	$(M2_PYTEST) tests/test_public_db.py --junitxml=$(M10_EVIDENCE)/public_db_junit.xml 2>&1 | tee $(M10_EVIDENCE)/public_db.log

# The site in Chromium at 390 px and 1280 px: axe, keyboard, the demo with every action off, the form's states, waking up, no cookie.
test-public-ui:
	rm -rf $(M10_EVIDENCE)/browser; mkdir -p $(M10_EVIDENCE)/browser
	MDA_BROWSER_OUT=$(M10_EVIDENCE)/browser $(M2_PYTEST) tests/test_public_ui_browser.py tests/test_sample_demo_browser.py tests/test_brand_browser.py tests/test_sample_labels_browser.py tests/test_queue_detail_loading_browser.py --junitxml=$(M10_EVIDENCE)/public_ui_junit.xml 2>&1 | tee $(M10_EVIDENCE)/public_ui.log

# Rebuild the public demo's fixed dataset from the dense demo (synthetic; the real pipeline). Review the diff before committing it.
demo-snapshot:
	$(PY) scripts/build_demo_snapshot.py

# The live public demo's dataset: the hands-on sample cases from docs/sample_demo/docsdue-fixture-test-manifest.csv, each from its fixture, recorded
# from the real API on a throwaway PostgreSQL 16 (scripts/build_sample_demo.py). Review the diff before committing it.
sample-demo:
	$(PY) scripts/build_sample_demo.py

# The landing page's pictures: real screenshots of the demo's own screens (Chromium over the synthetic snapshot, nothing leaves the machine).
# Re-run after a change to the review screens or the dataset, and look at every picture before committing it.
product-shots:
	$(PY) scripts/capture_product_shots.py

# Run the public site locally (http://127.0.0.1:8080); the pilot form stays closed without a database and the operator's details.
demo-public:
	cd src && MDA_PUBLIC_DEMO=1 ../$(PY) -m public.serve

evidence-m10:
	$(PY) scripts/m10_audit.py lifecycle

negative-check-m10:
	$(PY) scripts/m10_audit.py negative-check

verify-m10: test-public test-public-db test-public-ui evidence-m10 negative-check-m10
	$(PY) scripts/m10_audit.py verify

# ------------------------------------------------------------------------------------------------ Compliance pass (session D): legal pages, business details, consent
# Evidence goes to artifacts/compliance/. The legal pages are DRAFTS that no solicitor has reviewed; each page says so. Nothing is deployed.
COMPLIANCE_EVIDENCE := artifacts/compliance
.PHONY: test-compliance test-compliance-ui audit-a11y negative-check-compliance verify-compliance

# The legal pages, the business details (one constant each), the pilot form's fields and consent, and the public site's own tests beside them.
test-compliance:
	mkdir -p $(COMPLIANCE_EVIDENCE)
	$(M2_PYTEST) tests/test_public_legal.py tests/test_public_site.py --junitxml=$(COMPLIANCE_EVIDENCE)/legal_junit.xml 2>&1 | tee $(COMPLIANCE_EVIDENCE)/legal.log

# The legal pages in Chromium at 390 px and 1280 px (axe-core, every WCAG 2.0/2.1/2.2 A and AA rule), and no storage on the device anywhere.
test-compliance-ui:
	rm -rf $(COMPLIANCE_EVIDENCE)/browser; mkdir -p $(COMPLIANCE_EVIDENCE)/browser
	MDA_COMPLIANCE_OUT=$(COMPLIANCE_EVIDENCE)/browser $(M2_PYTEST) tests/test_public_legal_browser.py --junitxml=$(COMPLIANCE_EVIDENCE)/legal_ui_junit.xml 2>&1 | tee $(COMPLIANCE_EVIDENCE)/legal_ui.log

# WCAG 2.2 AA audit of every public page, pilot-form state and demo screen at 320, 390 and 1280 px: axe (any impact), keyboard focus,
# target size, reflow and text spacing. Evidence, not a gate; findings and owners: docs/compliance/ACCESSIBILITY_AUDIT.md.
audit-a11y:
	mkdir -p $(COMPLIANCE_EVIDENCE)
	$(PY) scripts/a11y_audit.py run --out $(COMPLIANCE_EVIDENCE)/a11y 2>&1 | tee $(COMPLIANCE_EVIDENCE)/a11y.log

# Plant defects one at a time in a copy of the tree (an invented address, a pre-ticked box, an EU-only claim, ...); each must fail a named test.
negative-check-compliance:
	$(PY) scripts/compliance_audit.py negative-check

verify-compliance: test-compliance test-compliance-ui audit-a11y negative-check-compliance
	$(PY) scripts/compliance_audit.py verify
