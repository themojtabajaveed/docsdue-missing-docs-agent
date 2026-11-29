# Milestone 3a: secure intake (validation, quarantine, scanning, sandbox, state machine, durable jobs)

Branch `m3-intake`. Scope: the first half of brief M3 as re-grounded on `docs/MASTER_BUILD_BRIEF.txt` and split by the founder on 12 Oct 2026. M3b (scoped client upload links, the mobile upload page, the evidence preview) is not built. Everything below was run on this host against a **real throwaway PostgreSQL 16** (unix socket), a **real ClamAV 1.5.4 daemon** with its real signature database (unix socket), a real API server process on 127.0.0.1 and synthetic files built in code. No hosted service, no real document, no paid resource. Evidence: `artifacts/milestones/M3a/`. Regenerate and check with `make verify-m3a`.

## Five-line founder summary

1. A received file is now only held: it lands in a separate quarantine the API can write but never read, is scanned by ClamAV, checked by content inside a locked-down parser process, and only then is a copy released that staff can open.
2. PDF, PNG, JPEG and safe CSV are accepted; archives, Office files, programs, encrypted or scripted PDFs, disguised files (one format hidden in another) and anything over the limits are refused with a plain-English reason, across 71 synthetic hostile and ordinary files, all reaching their named outcome.
3. The database itself enforces the document states (quarantined, clean, rejected, duplicate, needs attention), 20 files per job and one durable job per upload; real crashes of the worker and the API, a database crash-restart, a dead scanner and re-delivered work lose nothing and process nothing twice.
4. The tests were checked against a sample of 53 deliberately planted defects (a skipped scan, a parser with network access, a leaked secret, a missing hash check, a weakened state machine and so on); each was caught. That is a sample, not coverage.
5. Not done: client upload links, the mobile page and the preview (M3b); a private bucket and encryption at rest (hosting decision); production uploads stay refused by the database until hosting exists.

## What was built

| Area | What |
|---|---|
| Validation | `src/intake/formats.py`: type by signature and structure only; refusals for archives, Office/OLE/RTF, executables and scripts, other image/video types, encrypted PDFs, active PDF content (raw name scan with `#xx` decoding plus a structural walk that resolves compressed object streams), polyglots (data after the end marker, an embedded archive, executable, script or document), 20 MB, 20 pages, 40 megapixels; CSV must be rectangular UTF-8 within 5 MB / 100,000 rows / 200 columns. Every reason has an actionable message (`REASONS`). |
| Safe CSV | `src/intake/csvsafe.py`: the M2 neutraliser (shared with the export) plus the intake rule that plain numbers stay numbers; a CSV without formula cells is released byte-for-byte. |
| Sandbox | `src/intake/sandbox.py`, `src/intake/_child.py`: `python -I` child; memory, CPU, file-size, descriptor and core limits; empty network namespace; loads the parser code, then drops root to `nobody` before reading input; empty environment; wall-clock kill. `sandbox.self_test()` runs known files at worker start; the worker refuses to start if a verdict is wrong. |
| Scanner | `src/intake/scanner.py`: clamd INSTREAM client over a unix socket; fail closed; signature age limit 3 days. `scripts/setup_clamav.sh`, `make setup-clamav`. |
| Database | `db/migrations/0005_intake.{up,down}.sql`: `uploads` (state machine, invariants, 20-per-job limit, production refusal, audit), `intake_jobs` (durable queue), definer functions owned by the new NOLOGIN role `mda_queue` (enqueue, claim across tenants with lease and SKIP LOCKED, queue health), the `Intake worker` service user; staff lose `INSERT` on `storage_objects`. |
| Worker | `src/intake/worker.py` (`python -m intake.worker [--once]`): claim, replay no-op, per-practice duplicate, hash check, scan, sandboxed validation, write-once release, one fenced transaction; backoff, dead job and needs_attention. |
| Operator | `src/intake/ops.py` (`python -m intake.ops health|retry|sweep`). |
| API | `POST /v1/tenants/{t}/jobs/{j}/uploads` (202; identical retry 200; 409 at 20 files), `GET /v1/tenants/{t}/uploads/{id}`, `GET /v1/tenants/{t}/jobs/{j}/uploads`, each with a message (`src/intake/messages.py`); write-only quarantine handle (`src/intake/quarantine.py`); `MDA_QUARANTINE_DIR` required and separate from the store. The M2 `PUT .../objects` route is removed. |
| Interface | `make test-intake`, `make test-upload-faults`, `make test-scanner`, `make evidence-m3a`, `make negative-check-m3a`, `make verify-m3a`, `make setup-clamav` |
| Docs | `docs/MASTER_BUILD_BRIEF.txt` (verbatim), ADR-008, STATUS sections 12 to 13, RISK_REGISTER R14/R25/R27 updated and R32 to R35 added, ARCHITECTURE, README |

## Files touched

New: `src/intake/` (`formats.py`, `csvsafe.py`, `sandbox.py`, `_child.py`, `scanner.py`, `worker.py`, `ops.py`, `quarantine.py`, `messages.py`), `db/migrations/0005_intake.*`, `scripts/m3a_audit.py`, `scripts/setup_clamav.sh`, `tests/intake_fixtures.py`, `tests/sandbox_probes.py`, `tests/clamav_support.py`, `tests/fault_driver.py`, `tests/test_intake_formats.py`, `tests/test_intake_sandbox.py`, `tests/test_intake_scanner.py`, `tests/test_scanner_clamav.py`, `tests/test_intake_db.py`, `tests/test_intake_api.py`, `tests/test_upload_faults.py`, `docs/milestones/M3a.md`, `artifacts/milestones/M3a/`.
Modified: `src/api/app.py` (intake routes replace the direct upload), `src/api/config.py` (`quarantine_dir`), `src/api/export.py` (imports the shared neutraliser), `src/evalkit/inputs.py` (shared PNG/JPEG/PDF checks, identical reasons and details: `make verify-m1` and the M1 floor-check re-execution pass), `src/mdb/roles.py` (`mda_queue`), `scripts/m2_audit.py` (two mutations retargeted to `csvsafe.py`; regression), M2 tests that used the removed route or listed the schema (`tests/test_api_functional.py`, `tests/test_isolation.py`, `tests/test_db_security.py`, `tests/test_api_auth.py`, `tests/test_persistence.py`, `tests/test_migrations.py`, `tests/test_static_guards.py`, `tests/mda_support.py`, `tests/conftest.py`): same test names and intent, stricter where the schema grew.
Not modified: any M1 evidence run, the legacy pipeline, `n8n/`, `db_schema.sql`.

Preserved behaviour: authorise before reading a byte, the 20 MB limit, filename and Content-Type hygiene, attachment-only downloads with the hash re-checked, production refusal, the whole M2 isolation matrix (now also snapshotting `uploads` and `intake_jobs`).

## Verified

| Command | Result |
|---|---|
| `make test-intake` | 292 passed, exit 0 (`intake_junit.xml`): formats (70 fixtures), sandbox (every fixture again in the real sandbox, probes for network, privilege, secrets, limits), scanner client (fake daemons), database state machine and queue as the real roles, API flow end to end; wrote `intake_matrix.json`: 71 rows (70 fixtures + EICAR), 12 accepted, 59 refused, all as named |
| `make test-upload-faults` | 17 passed, exit 0 (`upload_faults_junit.xml`); also passed 3 more times in a row on this host (timing-sensitive tests: leases, a database crash-restart) |
| `make test-scanner` | 7 passed, exit 0 (`scanner_junit.xml`): real clamd, ClamAV 1.5.4, daily signatures 28150 |
| `make evidence-m3a` | PASS, 43 real steps (`lifecycle_transcript.txt`): uvicorn API process, real HTTP uploads, `python -m intake.worker --once` with real ClamAV, scanner outage and recovery, `intake.ops`, `mdb.audit verify`, rollback and forward recovery of 0005, schema dump |
| `make negative-check-m3a` | exit 0; 53 of 53 sampled planted defects detected, control passes (`negative_check.json`) |
| `make verify-m3a` | PASS (`verify_transcript.txt`, `verify.json`); floors 292 / 17 / 7 tests, 53 mutations, 43 lifecycle steps, 71 matrix rows |
| `make verify-m2` (regression) | PASS: 25 / 114 / 89 passed, 66 of 66 planted defects detected, lifecycle PASS. The isolation floor rises from 111 to 114 (three new settings tests for the quarantine directory); M2 evidence regenerated on this branch |
| `make verify-m1` (regression) | PASS (the shared PNG/JPEG/PDF checks re-execute the committed runs identically) |
| `make verify-m0` (regression) | PASS: offline baseline 215 passed, 7 known-gap expected failures; the new database, sandbox and ClamAV suites join the baseline's documented exclusion list and run under `make verify-m3a` |
| Whole suite, one run on the final code (`pytest tests`) | 657 passed, 7 xfailed (the pre-existing known gaps), 0 failed |
| Fresh clone of the final commit: `make setup` + `make verify-m3a` | see the PR description |

## Findings during the work

- The shared neutraliser treats a leading `-` as a formula trigger, so every negative amount in a bank CSV would have become text (`'-12.50`). Intake now keeps plain numbers as numbers (R35); found by a test written for the formula case.
- Pillow refuses images above about 179 megapixels with its own error before our 40-megapixel check; intake now reports both as `too_large`, and a 64-megapixel fixture checks our own limit.
- psycopg2 returns UUID columns as strings and the object store accepts only real UUIDs; the worker failed closed (`retry:quarantine_unreadable`) until the claim converted them.
- Prose with a comma parsed as a two-column CSV; CSV must now be rectangular.
- The queue role needed the request-context functions to stamp the actor on the job it creates; the first migration run failed closed with a permission error.
- The M0 baseline (which runs the offline suite under `unshare -rn`) showed that 'root' inside a user namespace cannot drop to `nobody` (setgroups is denied); the child crashed with an unhandled error, which the parent treated as a generic crash. It now refuses explicitly as `isolation_unavailable` (still fail closed), with a test that runs the sandbox under `unshare -r`. The database-backed, sandbox and ClamAV suites joined the M0 baseline's exclusion list (they need a real cluster, real namespaces or the system clamd) and run under `make verify-m3a`.
- The first fresh-clone verify failed (151 tests): the clone sat under a private (0700) directory and the child, already `nobody`, could not import its own code or the virtualenv. The child now loads the parser code before dropping root, and the worker runs a sandbox self-test before taking jobs; a test runs the sandbox from a private copy of the code.
- The first negative-check run had an invalid control: the sandbox child, running as `nobody`, could not read the code in the throwaway copy (a 0700 temporary directory). The copies are now made readable; the control passes and runs the same selection first.
- Three planted defects were first undetected because no fixture exercised that one layer alone (the action-type check, the file-specification check, a `needs_attention` to `clean` jump); each got a fixture or a test. A fourth (the API pre-check for identical retries) is behaviourally invisible because the database constraint holds; that mutation now targets the constraint itself.

## Mocked versus live evidence

| Evidence | Kind | What it shows | What it does not show |
|---|---|---|---|
| State machine, queue, limits, grants, RLS | **Real** PostgreSQL 16 as the real runtime roles | The rules hold with the API bypassed | A hosted database, backups |
| Malware detection | **Real** clamd with the real signature database (EICAR, ordinary files) | The scanner is wired and fails closed | Detection of real-world malware beyond the test signature (R32) |
| Most intake tests | Real worker, real sandbox, real database; a scriptable stand-in scanner | Ordering, retries, outcomes for every fixture | ClamAV behaviour (covered by the real-clamd tests and the lifecycle) |
| Lifecycle transcript | Real CLIs, a real uvicorn API process, real HTTP, real clamd, a real scanner outage | End-to-end behaviour across processes | A browser, a reverse proxy, TLS |
| Crash tests | A separate process killed with `os._exit` at the chosen point | No loss, no double processing | Disk failure, partial writes inside the filesystem |
| Sandbox | Real namespaces and limits on this kernel | The parser has no network, no secrets, no root | A kernel exploit (R33) |

## Known gaps

1. M3b is not built: no scoped, expiring, revocable client links, no mobile upload page, no evidence preview. Only signed-in staff can upload.
2. Quarantine and object store are local directories: no encryption at rest, no backup, no retention or deletion (M9, per-tenant, no default) (R27).
3. ClamAV is signature-based: a clean scan is not proof of safety; nobody is alerted when signatures go stale (the worker refuses them) (R32).
4. The sandbox is process isolation, not a VM; no seccomp, no separate mount namespace (R33).
5. Active-content and polyglot detection is heuristic; some benign PDFs (with attachments or JavaScript forms) are refused (R34).
6. Production uploads are refused by the database until hosting exists (founder decision). The legacy pipeline does not read from intake yet (R14, R19).
7. The tests need PostgreSQL 16 server binaries and ClamAV with fresh signatures on the host; there is no CI (R30).

## Public-post fact sheet (nothing is posted automatically)

Concept: *Uploads now survive retries and worker restarts. Unsafe or unsupported files go to a visible review state, never disappear.*

Safe to say, as of this milestone:
- Every uploaded file is held in quarantine until it has been scanned for malware and checked by content in an isolated process with no network access; only then can staff open a copy.
- 71 synthetic test files, ordinary and hostile (archives, Office files, programs, password-protected and scripted PDFs, files hiding another format, oversized files, the standard antivirus test file), each reached its intended outcome with a plain-English reason.
- Killing the worker in the middle of a job, killing the API during an upload, restarting the database and taking the scanner offline lost no file and processed none twice.
- Everything is synthetic; no real client documents were used.

Do not say:
- "53 of 53 defects caught" as coverage: it is a sample of planted defects.
- That uploads are "virus-free", "secure" or "safe": the scan is signature-based (R32) and the sandbox is not a VM (R33).
- That clients can upload yet: client links and the upload page are M3b.
- That any hosting, bucket, encryption at rest or retention policy is in place.
