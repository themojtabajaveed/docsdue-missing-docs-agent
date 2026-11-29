# M10 plan: the public DocsDue demo website

**Status:** plan for a build on a branch and one PR, 14 Oct 2026. Merging, deploying, publishing, releasing, buying a domain and signing up for any service are outside this plan.

DocsDue is the working name. The planned domain `docsdue.uk` is **not bought**.

Everything below is a **demo on synthetic data**:
- it is not deployed to any firm, and no firm uses it;
- it is not production-ready;
- the system never sends email.

## 1. The shape: a separate, small public app

The public site is a **separate FastAPI app**, `src/public/`, started by `python -m public.serve`. It refuses to start unless `MDA_PUBLIC_DEMO=1` is set.

It does **not** include the staff API, sign-in, uploads, client upload links, the workers or any model provider. The attack surface is only what is listed here:

| Route | What it does |
|---|---|
| `GET /` | Landing page: what DocsDue does, how it works, honest claims, links to the demo and to the pilot request |
| `GET /demo` | The M9 review screen (queue, clients, evidence review, chase draft, proof chain) in **demo mode**, over a fixed synthetic dataset |
| `GET /v1/me`, `GET /v1/tenants/<demo>/...` | The demo dataset, **read-only**. Only the exact GET paths the screen uses exist; anything else is 404. Every write method returns 403 "Demo only: nothing is saved or sent." |
| `GET /pilot`, `POST /pilot`, `GET /pilot/thanks` | Request a pilot (section 4) |
| `GET /privacy` | The privacy notice for the pilot form |
| `GET /healthz` | Liveness, with no database. `GET /readyz` also checks the database if one is configured. |
| `/review/static/*`, `/static/*` | Script, styles and self-hosted fonts |

**Why separate rather than a flag inside the staff API:** the staff API needs an identity provider, the parser sandbox (Linux namespaces), ClamAV and workers. A free web service has none of these, and a public visitor must never reach any of it. A separate app means a forgotten route or flag cannot expose the real API. A test asserts the public app has no route outside the list above.

## 2. Demo mode: a fixed, pre-computed dataset

- **Building it.** `scripts/build_demo_snapshot.py` (`make demo-snapshot`) runs the M9 dense demo locally: 20 fictional jobs through the real intake and extraction workers, the fake scanner and the fake model. It then records the API answers the review screen needs into `src/public/demo_snapshot/`: JSON plus page-preview PNGs.
  - Recorded per job: the queue, clients, job, checklist, drafts, proof chains, timelines, document extractions and previews.
  - The snapshot is committed. It is synthetic, so it holds no secrets. It is scanned for tokens and keys, and a test fails if one appears.
- **Serving it.** The public app serves those answers verbatim to GET requests: no database, no model, no cost.
  - Visitors cannot change anything, so no visitor can change what another sees, and "reset" is the file itself.
  - The dataset is dated ("Fixed demo dataset, as of <build date>"), because the ages in it are frozen at build time.
- **The screen in demo mode.** The shell carries `<meta name="mda-demo" content="1">`. `app.js` then:
  - needs no sign-in (the visitor is "Demo visitor", read-only);
  - shows every state-changing control **disabled**, with "Demo only: nothing is saved or sent." This covers decisions, answers, retry, make or edit a draft, approve, Open in Gmail, mail app, copy text and send reports;
  - leaves navigation, filters, search, J/K keys and the in-browser CSV export working;
  - hides links to `/staff`, which does not exist on the public site.
  - The server refuses writes anyway (403). **Open in Gmail is disabled in demo mode**, so a visitor's own Gmail is never opened with a draft, even to the non-routable `.example.test` addresses.
- **Banner on every page**, including the demo, the forms, privacy and error pages: **"Synthetic data. Not for real client documents."**

## 3. Landing page (plain English, UK spelling, honest)

- **What it does:** a review queue for an accountancy practice. It shows what each client still owes for a VAT return, checks each document against the client's own words, and drafts the chase email. A person approves the exact message; it opens in their own mailbox; they press Send.
- **How it works:** four steps (documents in → checked → missing items found → chase drafted, approved, sent by you).
- **Honest claims box:**
  - a demo on a fixed fictional dataset;
  - not deployed to any firm, and no firm is using it;
  - the system never sends email;
  - not production-ready;
  - no security certification or compliance claim.
- **Links:** Try the demo (`/demo`) and Request a pilot (`/pilot`).

## 4. Request a pilot

**Fields and validation:**
- Fields: name, firm, email, optional message, and a required tick to confirm the privacy notice was read.
- Validation is server-side only:
  - Unicode is normalised (NFC) and control characters are removed;
  - length caps: name 100, firm 150, email 254, message 2,000;
  - one plain email address, with no CR or LF;
  - unknown fields are refused.

**Spam protection** (no third-party service, no tracking, no cookies):
- a honeypot field;
- a signed time token: a submission is refused under 3 seconds or over 2 hours after the form was shown;
- a per-IP limit (5 an hour);
- a site-wide cap (50 a day, 2,000 stored in total).

**Storage:**
- Submissions go to one table in the site's own Postgres, in schema `docsdue`. It is not in Supabase's API-exposed `public` schema, it has row-level security on, and access is revoked from `anon` and `authenticated`.
- The SQL is in `db/public/0001_pilot_requests.sql`.
- **No IP address is stored.** Rate limits are kept in memory only.
- **No email is sent to anyone.** The founder reads submissions with `python -m public.pilot_requests list` or `export --csv`. The CSV export writes formula characters as text.
- `purge --older-than-days 365` enforces the retention the notice states.

**Pages and states:**
- POST, then redirect to a fixed thanks page.
- Clear success and failure states: "We could not save your request" (and nothing saved), "Too many requests", and "Pilot requests are closed".

**Closed by default:**
- If no database is configured, or the operator's name and contact address (`DOCSDUE_OPERATOR_NAME`, `DOCSDUE_CONTACT_EMAIL`) are not set, the form says requests are closed and collects nothing. A privacy notice cannot name a controller that is not set.
- `DOCSDUE_PILOT_FORM=off` is the form's kill switch.

**Privacy notice** (`/privacy`):
- what is collected, why, the lawful basis (legitimate interests in replying to a request), and retention (12 months, then deleted);
- who sees it (the operator only);
- no sale, no sharing, no tracking or analytics, no cookies;
- the right to access or delete, and the contact address (from the environment);
- the hosting providers as processors. These are named in the deploy checklist and must be confirmed before going live.

## 5. Keys, cost and kill switches

- **The public app makes no model or API call at all.** It reads no provider key, imports no provider module and opens no outbound connection. Tests assert all three, so a visitor cannot spend money.
- **Cost ceiling:** £0 for model usage, because none happens. Hosting is the free plans of Render and Supabase, which the founder chooses and signs up for. Their terms are to be checked before deploying.
- **Kill switches:**
  - `MDA_MAINTENANCE=1`: every page is the maintenance page, except `/healthz`;
  - `DOCSDUE_PILOT_FORM=off`: the pilot form is closed;
  - removing the service on Render.

## 6. Rate limits and size limits

- **Per-IP token buckets**, in memory, for one instance:
  - pages and demo data: 120 a minute, burst 60;
  - pilot POST: 5 an hour;
  - over the limit: 429, with a 429 page or JSON and `Retry-After`.
- **Client IP:** taken from the socket, or with `MDA_TRUST_PROXY=1` (on Render) from the **last** `X-Forwarded-For` entry. That is the one the proxy adds, so a visitor cannot spoof it. Tested.
- **Request body limit:** 16 KiB on every route, checked on `Content-Length` and while streaming. Methods other than GET, HEAD and POST are refused. **There are no upload endpoints on the public app.**

## 7. Headers (on every response)

| Header | Value |
|---|---|
| CSP | `default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self' blob:; font-src 'self'; connect-src 'self'; form-action 'self'; frame-ancestors 'none'; base-uri 'none'` |
| HSTS | `max-age=31536000; includeSubDomains` |
| Other | `X-Content-Type-Options: nosniff`, `Referrer-Policy: no-referrer`, a Permissions-Policy denying camera, microphone, geolocation, payment, USB and more, `Cross-Origin-Opener-Policy` and `Cross-Origin-Resource-Policy: same-origin`, `X-Robots-Tag: noindex` for the demo data |

- No inline script or style, and nothing from another origin.
- **No cookies are set at all.** The pilot form needs none, because the time token is a signed hidden field.
- If a cookie is ever added, the shared header code requires `Secure; HttpOnly; SameSite=Strict`.

## 8. Cold start (Render free sleeps when idle)

- `/healthz` is instant and needs no database.
- The demo screen shows "Waking up the demo server, this can take about a minute" when a request takes more than 3 seconds.
- `scripts/warmup.py <url>` pings `/healthz` until it answers and prints how long it took.
- `docs/DEPLOY_DEMO.md` gives the pre-recording warm-up routine.

## 9. Error, empty and loading states; layout; accessibility

- **Error pages:** 404, 405, 413, 429, 500 and 503 (maintenance) as HTML with the banner, and as JSON for `/v1/...`.
- **States:** empty, failed and loading states on every screen.
- **Layout:** 390 px and 1280 px.
- **Accessibility:** axe-core with no serious or critical issue; keyboard and visible focus; skip link.

## 10. Abuse cases, each with a test

| Abuse case | What the test proves |
|---|---|
| Oversized input | 413 |
| Malformed JSON or a wrong content type | 415/422, nothing stored |
| SQL, HTML and script injection in every field | stored and shown as text, parameterised |
| CSV formula injection | neutralised on export |
| Header and CRLF injection in the email field | refused |
| Path traversal on static and snapshot routes | 404 |
| Enumeration of other tenants and ids | uniform 404 |
| Scraping | rate limited |
| Repeated form posts | limited, and the site-wide cap holds |
| Open redirect | none exists; any `next=` parameter is ignored |
| SSRF | there are no URL fields; a test asserts the app opens no outbound socket |
| Log injection | logs carry ids and outcome codes only, never submitted text |
| Honeypot and time-token tampering | refused |
| Writes to the demo API | 403, dataset unchanged |

## 11. Deployment config: files only

- `render.yaml`: one free web service, region Frankfurt, `autoDeploy: false`, health check `/healthz`. Secrets are marked `sync: false` and entered by hand; the form secret uses `generateValue`.
- `requirements-public.txt`: the public app's runtime packages, pinned with hashes.
- `.env.example`: placeholders only.
- `docs/DEPLOY_DEMO.md`: the founder's manual steps, and what must be approved first. These include creating the Supabase project, running the SQL, creating the least-privilege role, setting the env values, the first deploy, the warm-up and the checks after deploying.
- **No real values anywhere.**

## 12. Honest limits

`docs/milestones/M10.md` sets out what is proven (tests, audits, scans) and what is not. Not proven:
- no penetration test;
- no real hosting run;
- no manual keyboard or screen-reader pass;
- no legal review of the privacy notice;
- the free plans' sleep and pause behaviour, which is observed by the founder, not by me.

Each gap gets a risk register entry.

## 13. Verification

- `make verify-m10`: unit, abuse and database tests, Chromium tests at 390 and 1280 px with axe, a lifecycle transcript, the planted-defect negative check, and a secrets scan of the snapshot and the evidence.
- Then verify-m0 to verify-m9 and the full suite in a clean worktree.

## 14. Order of work

1. This plan, pushed.
2. The snapshot builder and the snapshot.
3. The public app: routes, headers, limits, error pages, demo API.
4. Demo mode in `app.js`.
5. Landing, pilot form, privacy and storage.
6. Deployment files and docs.
7. Tests (unit, abuse, database, browser).
8. The audit and Makefile targets.
9. The verify chain.
10. One PR, then stop.

## 15. Not in M10

- deploying, signing up, buying a domain, DNS;
- any real account or login for visitors;
- uploads on the public site;
- analytics or tracking;
- sending email, including notifying the founder of a request;
- changing the staff API, approval, fingerprint, staleness or hand-off rules, or the "system never sends" rule.
