# Milestone 3b: client upload links, the accessible upload page, sandboxed evidence previews

Branch `m3b-intake`. Scope: the second half of brief M3 as split by the founder on 12 Oct 2026, built to the founder's five decisions of the same day (link expiry and capacity, the optional access code, what the page reveals, previews at release time, Playwright with a pinned axe-core). Everything below was run on this host against a **real throwaway PostgreSQL 16** (unix socket), a **real ClamAV 1.5.4 daemon**, a real API server process on 127.0.0.1, **real Chromium** (Playwright, dev-only) and synthetic files built in code. No hosted service, no real document, no paid resource. Evidence: `artifacts/milestones/M3b/`. Regenerate and check with `make verify-m3b`; all of M3 with `make verify-m3`.

## Five-line founder summary

1. Staff can now give a client a private upload link for one job: it expires (14 days by default, 30 at most), takes only as many files as the job has room for, can be revoked at any time, and can be protected by an 8-character code sent separately that locks the link after 5 wrong tries.
2. The client needs no account: the link opens a plain page that works on a phone at 390 px, with a keyboard and with JavaScript off, shows only the practice name and the period, and tells them in words what happened to each file; an automated accessibility check (axe-core) found no serious or critical problem on any of its eight pages.
3. Files sent this way go through the same quarantine, malware scan and sandbox as staff uploads; the client's browser can do nothing in the database except four narrow checks, and a dead link looks the same whether it never existed, expired or was revoked.
4. When a file is accepted, the worker draws a preview inside the sandbox (picture pages for PDFs and photos, safe rows for CSVs) that staff can view, every view recorded in the audit log; a preview that cannot be made never holds a file back.
5. The tests were checked against a sample of 48 deliberately planted defects (a link that never expires, a missing lockout, a cookie readable by scripts, a removed label, an unescaped filename, a preview that keeps photo metadata and so on); each was caught. That is a sample, not coverage. Not done: hosting, rate limiting in front of the page, sending the link to the client, a staff screen.

## What was built

| Area | What |
|---|---|
| Database | `db/migrations/0006_links_previews.{up,down}.sql`: `upload_links` (hashed token, expiry at most 30 days, cap at most the job's remaining capacity, salted hashed access code, failed attempts, lock, revocation; guard trigger: created fresh, revocation final, counters only go up; production refusal; audited; staff never read the hashes), `link_sessions` (hashed cookie values, at most 2 hours), `uploads.upload_link_id` and the preview outcome columns (`preview_status`, `preview_pages`, `preview_reason`, consistent with the state), `document_previews` (immutable, tenant-scoped, one row per page), `audit_preview` (owned by `mda_audit`); the link functions `link_view`, `link_unlock`, `link_add_upload`, `link_status` (plus internal helpers), owned by the new NOLOGIN role `mda_linkdef`; the new NOLOGIN client role `mda_link` (no table privilege, EXECUTE on the four functions); the `Client via upload link` service user. |
| Staff API | `POST /v1/tenants/{t}/jobs/{j}/links` (201: `url_path`, `url` when `MDA_PUBLIC_BASE_URL` is set, the access code, all shown once), `GET .../links` (status: active, expired, revoked, locked, full), `POST /v1/tenants/{t}/links/{id}/revoke`; `GET /v1/tenants/{t}/uploads/{u}/previews` and `.../previews/{page}` (inline PNG or JSON rows, `nosniff`, sandbox CSP, hash re-checked, audited). Upload responses carry the preview outcome. |
| Client page | `src/api/client_pages.py`: `GET /u/{token}`, `POST /u/{token}/code`, `POST /u/{token}/files`, `GET /u/static/upload.css`; streaming multipart with limits enforced while the body arrives; Jinja2 templates `src/api/templates/` (`base`, `upload`, `code`, `message`) and `src/api/static/upload.css`; no JavaScript; strict CSP; `noindex`; `no-referrer`. |
| Previews | `src/intake/preview.py` (PDFium via `pypdfium2`, Pillow, neutralised CSV rows), run only through `sandbox.preview()` with its own limits; `src/intake/worker.py` renders at release, writes under derived ids, records with the clean decision, and degrades to `unavailable` with a reason. |
| Config | `MDA_PUBLIC_BASE_URL` (https only, optional), `MDA_LINK_COOKIE_INSECURE=1` (local http only). |
| Dependencies | `pypdfium2` (runtime); `playwright==1.56.0` (dev only); axe-core 4.10.3 committed under `tests/vendor/axe-core-4.10.3/` with `SHA256SUMS`, `LICENSE` (MPL-2.0) and `SOURCE.txt`; `requirements-dev.lock` regenerated with hashes. |
| Interface | `make test-links`, `make test-preview`, `make test-link-faults`, `make test-upload-page`, `make evidence-m3b`, `make negative-check-m3b`, `make verify-m3b`, `make verify-m3` |
| Docs | ADR-009, STATUS sections 14 and 15, RISK_REGISTER R36 to R38, ARCHITECTURE, README (including `--no-access-log`) |

## Files touched

New: `db/migrations/0006_links_previews.*`, `src/api/client_pages.py`, `src/api/templates/*.html`, `src/api/static/upload.css`, `src/intake/preview.py`, `scripts/m3b_audit.py`, `tests/test_links_db.py`, `tests/test_links_api.py`, `tests/test_preview.py`, `tests/test_link_faults.py`, `tests/test_upload_page_browser.py`, `tests/vendor/axe-core-4.10.3/`, `docs/milestones/M3b.md`, `artifacts/milestones/M3b/`.
Modified: `src/api/app.py` (link and preview routes, upload columns, middleware sets defaults so pages can set their own CSP), `src/api/config.py`, `src/api/db.py` (`link()` transaction as `mda_link`), `src/api/schemas.py` (`LinkCreate`), `src/intake/_child.py` and `src/intake/sandbox.py` (a preview answer is pages only; `preview()`), `src/intake/worker.py` (previews at release; the derived-id write is shared by the release and the previews), `src/mdb/roles.py` and `src/mdb/session.py` (the two new roles), `tests/fault_driver.py` (link and preview crash points), `tests/intake_fixtures.py` (`mini_pdf(mediabox=...)`), the M2 inventories that list roles, tables and migrations (`tests/test_migrations.py`, `tests/test_persistence.py`, `tests/test_db_security.py`: stricter, same intent), `scripts/m0_audit.py` (the new database and browser suites join the documented exclusion list), `scripts/m2_audit.py` and `scripts/m3a_audit.py` (three planted-defect anchors retargeted to code that moved: the API login's role grant now lists `mda_link`; the sandbox output check and the worker's reuse-after-crash moved into shared helpers; each still plants the same defect).
Not modified: any M1 evidence run, the legacy pipeline, `n8n/`, `db_schema.sql`.

## Verified

| Command | Result |
|---|---|
| `make test-links` | 57 passed, exit 0 (`links_junit.xml`): the link rules as the real roles (client role holds no table, lockout exact under a burst of guesses, cap exact under concurrency, revocation final, production refusal) and over HTTP (token shown once, page reveals practice and period only, dead links identical, streaming limits, access-code cookie flow, filenames escaped, no token in logs) |
| `make test-preview` | 21 passed, exit 0 (`preview_junit.xml`) |
| `make test-link-faults` | 4 passed, exit 0 (`link_faults_junit.xml`) |
| `make test-upload-page` | 6 passed, exit 0 (`upload_page_junit.xml`); axe-core 4.10.3 on 8 pages at 390 px and 1280 px: 0 violations of any impact (`browser/axe_results.json`); 17 screenshots (`browser/screenshots/`) |
| `make evidence-m3b` | PASS, 57 real steps (`lifecycle_transcript.txt`): uvicorn with `--no-access-log`, staff and client over real HTTP, real ClamAV, `intake.worker --once`, previews, the access code and its lockout, revocation, `mdb.audit verify`, rollback and forward recovery of 0006, schema dump; no token or code in the server log or the transcript |
| `make negative-check-m3b` | exit 0; 48 of 48 sampled planted defects detected, control passes (`negative_check.json`) |
| `make verify-m3b` | PASS (`verify.json`); floors 57 / 21 / 4 / 6 tests, 48 mutations, 57 lifecycle steps, 16 axe page checks with screenshots |
| `make verify-m3a` (regression) | PASS: 292 / 17 / 7 passed, lifecycle 43 steps, 53 of 53 planted defects detected (two anchors retargeted to 0006, below); M3a evidence regenerated on this branch |
| `make verify-m2` (regression) | PASS: 25 / 114 / 89 passed, 66 of 66 planted defects detected, lifecycle PASS; M2 evidence regenerated on this branch |
| `make verify-m1` (regression) | PASS |
| `make verify-m0` (regression) | PASS: offline baseline 215 passed, 7 known-gap expected failures; the M3b database and browser suites join the baseline's documented exclusion list and run under `make verify-m3b` |
| Whole suite, one run on the final code (`pytest tests`) | 747 passed, 7 xfailed (the pre-existing known gaps), 0 failed |
| Fresh clone of the final commit in a 0700 directory: `make setup` + `make verify-m3` | see the PR description |

## Findings during the work

- An eleven-file send keeps the first ten (each file is stored as soon as it has arrived) and refuses the eleventh; the error said only "too many files", which read as if nothing had been received. It now says the files listed as received are safe. Found by the lifecycle transcript, not by a test written for it.
- The first status code for an over-limit send was derived from the wording of the error message; an eleven-file send returned 400 instead of 413. The limit now raises an explicit flag.
- The test checking that the token never reaches the logs first failed on the HTTP test client's own request log, not the server's; it now ignores the client library's records and still fails if the app logs a token (a planted defect proves it).
- Rendering previews meant the worker's write-once release and the preview writes both needed "if a crashed attempt already wrote this object, keep what is there"; that is now one helper. Rendering is not byte-stable across attempts, so for previews the stored bytes win and their hash is recorded (`tests/test_preview.py::test_a_preview_rendered_twice_after_a_crash_keeps_what_was_stored_first`).
- A CSV of 150 columns would have produced a preview row of 150 cells; previews now stop at 50 columns and say they are truncated.
- Three planted-defect anchors in the M2 and M3a negative checks pointed at code this milestone moved; running those checks unchanged would have reported them as stale, not as passing. They were retargeted to the same defect in the new place.
- The first full `verify-m3` run reported two M3a planted defects as undetected: they were planted in migration 0005's `upload_transition()`, which 0006 replaces, so they changed nothing. They now plant the same defects in 0006's live definition and are detected.
- The access-code alphabet test looked at one random code; an 8-character code avoids all five look-alike characters about 30% of the time, so the planted defect was caught in one run and missed in the next. The test now checks 25 codes.
- One `verify-m3b` run errored 20 preview tests before they started: the M2 test helper encoded the EC test key's coordinates without a fixed width and padded the text, which corrupts about 1 key in 80 (measured 7 of 600). Coordinates are now always 32 bytes (0 of 600). It affected every API suite since M2, rarely; this was the first run to hit it.
- `pypdfium2`'s version lives in `pypdfium2.version.PYPDFIUM_INFO`, not where its older documentation says.

## Mocked versus live evidence

| Evidence | Kind | What it shows | What it does not show |
|---|---|---|---|
| Link rules, grants, RLS, lockout | **Real** PostgreSQL 16 as the real runtime roles (`mda_link`, `mda_authenticated`, `mda_service`) | The rules hold with the API bypassed, including under concurrency | A hosted database |
| Client page and staff API | Real app; the HTTP tests use the in-process test client, the lifecycle and the browser tests a **real uvicorn server on a real socket** | Behaviour across real HTTP, cookies, redirects, streaming | A reverse proxy, TLS, a CDN |
| Accessibility | **Real** Chromium 141 with axe-core 4.10.3 (pinned, checksummed) at 390 px and 1280 px, keyboard and no-JavaScript runs | No serious or critical automated finding; keyboard and no-JS flows work | Testing with disabled users, screen readers, other browsers, zoom and text-spacing settings beyond what axe checks |
| Previews | Real worker, real sandbox, real PDFium and Pillow; scanner stand-in in the unit tests, **real clamd** in the lifecycle | Rendering, caps, stripping, failure handling, audit | Rendering of real-world client PDFs (synthetic only) |
| Crash tests | A separate process killed with `os._exit` at the chosen point | Link counts and previews converge; nothing is double-counted | Disk failure |

## Known gaps

1. Anyone holding an active link can send files to that job until it expires, fills or is revoked (R36); there is no per-IP rate limiting in front of the page and staff are not notified when a link is used.
2. The token is in the URL path: a reverse proxy added at hosting must not log `/u/` paths, and browser history keeps it (R38).
3. The accessibility evidence is automated (axe-core) plus keyboard, width and no-JavaScript checks in one browser; it is not a WCAG audit or testing with disabled users.
4. Previews are drawn by native code (PDFium, Pillow) inside the process sandbox of R33, not a VM (R37).
5. Sending the link to the client (M7) and a staff screen to create links and view previews (M6) are not built; staff use the API.
6. Production still refuses uploads and links in the database until hosting exists; storage is local directories without encryption at rest (R27).
7. The tests need PostgreSQL 16 server binaries, ClamAV with fresh signatures and Playwright's Chromium on the host; there is no CI (R30).

## Public-post fact sheet (nothing is posted automatically)

Concept: *Clients can send documents from their phone through a private link: no account, nothing to install, and every file is still checked before anyone opens it.*

Safe to say, as of this milestone:
- A practice can create a private upload link for one job that expires after 14 days by default (30 at most), takes a limited number of files, can be revoked at any time and can be protected by a separate code that locks after 5 wrong tries.
- The upload page works on a phone, with a keyboard and without JavaScript, and an automated accessibility check (axe-core) found no serious or critical issue on any of its pages.
- Every file sent through a link is quarantined, scanned for malware and checked in an isolated process before anyone can open it; staff see a preview drawn in that same isolated process, and every preview view is logged.
- Everything is synthetic; no real client documents were used.

Do not say:
- "48 of 48 defects caught" as coverage: it is a sample of planted defects.
- That the page is "fully accessible" or "WCAG compliant": the check is automated, in one browser (known gap 3).
- That links are "unhackable" or uploads "secure": R36 to R38 and R32 to R34 apply.
- That clients are receiving links yet: sending the link is M7, and nothing is hosted.
