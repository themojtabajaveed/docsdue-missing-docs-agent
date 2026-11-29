# Deploying the public DocsDue demo (M10): the founder's manual checklist

**Nothing here has been done.** M10 added the deployment configuration as files only.

No account has been created, no service deployed, no domain bought and no DNS changed. Each step below is yours, and needs your approval first.

The site is a **demo on synthetic data**:
- it is not deployed to any firm, and no firm uses it;
- it is not production-ready;
- it never sends email.

## 0. Approve before you start

- [ ] Approve the M10 PR, and merge it yourself or ask for it to be merged.
- [ ] Check the business details in `src/public/business.py`: the operator, the contact address, the location shown (city and country only) and the hosting providers and regions. They were decided on 14 Oct 2026 and appear in every page's footer and in the legal pages. The postal address is deliberately blank.
- [ ] Have the legal pages (`/privacy`, `/terms`, `/cookies`, `/refunds`; text in `src/public/legal.py`) reviewed by a solicitor, then set `LEGAL_REVIEWED = True` in `src/public/business.py`. Until then every legal page says it is a draft (risk R56).
- [ ] Read the current free-plan terms of Render and Supabase. They change. As of writing:
  - Render free web services sleep when idle and wake in about a minute;
  - Supabase free projects pause after a period of inactivity.
  - Neither should need a payment card for the free plan, but **check before signing up, and do not add a card**.
- [ ] Confirm you are happy for the pilot form to collect name, firm, work email and a short message, with a tick box agreeing to their use only to reply. Nothing else is collected.

## 1. Database (Supabase free, or any PostgreSQL 13 or later): NOT needed at launch

**Skip this section for the launch.** The pilot form is off (`DOCSDUE_PILOT_FORM=off`) and the site uses no database, so `render.yaml` has no `DATABASE_URL` and the Blueprint asks for no value. Do this section only when you decide to open the form; then add `DATABASE_URL` to the service in the Render dashboard (it is not in `render.yaml`) and set `DOCSDUE_PILOT_FORM=on`.

1. Create a project in the **London (UK)** region. The privacy and cookie pages say pilot requests are stored in London; if you choose another region, change `DATABASE_HOST` in `src/public/business.py` first.
2. Open the SQL editor (or use `psql` with the owner connection string) and run `db/public/0001_pilot_requests.sql`. It is idempotent. It creates:
   - schema `docsdue`, which is **not** the API-exposed `public` schema;
   - table `pilot_requests`, with row-level security on and no grants to `anon`, `authenticated` or `PUBLIC`;
   - two narrow functions.
3. Recommended: a least-privilege login for the web host.
   1. Run `CREATE ROLE docsdue_app LOGIN;`.
   2. Set its password yourself with `\password docsdue_app`. It goes in no file.
   3. Run `db/public/0002_app_role.sql`.

   `docsdue_app` can add a request and count requests, but cannot read, change or delete one.
4. Build the connection string for `docsdue_app`, using the **pooled** connection, with `sslmode=require`. This is the `DATABASE_URL` you add in the Render dashboard when you open the form. Keep it out of chat, files and screenshots.

## 2. Web service (Render free)

1. Connect the GitHub repository and create a **Blueprint** from `render.yaml`. It creates one free web service, `docsdue-demo`, in Frankfurt (the region the privacy and cookie pages name: `WEB_HOST` in `src/public/business.py`).
   - `autoDeploy` is off. Health check: `/healthz`.
   - Build: `pip install --require-hashes -r requirements-public.txt`.
2. There is nothing to type in: `render.yaml` has no `sync: false` value, and Render generates `DOCSDUE_FORM_SECRET`. At launch there is **no `DATABASE_URL`**; `/readyz` then reports `"database": "not_configured", "pilot_form": "switched_off"`. Who runs the site and the contact address are not settings; they are constants in `src/public/business.py`.
3. Deploy by hand (Manual Deploy).
4. Leave the free `onrender.com` address in place until you decide on the domain. `docsdue.uk` is not bought.

## 3. After the first deploy: check it

- [ ] `python scripts/warmup.py https://<service>.onrender.com`. It wakes the site and checks `/healthz`, `/readyz`, `/`, `/demo` and `/v1/me`.
- [ ] In a browser, open `/`, `/demo`, `/pilot` and `/privacy`.
  - The banner "Synthetic data. Not for real client documents." is on every public page; `/demo` shows exactly "Interactive demo using sample data. Changes reset. No real documents or emails."
  - In the demo, decisions change only your tab and **Reset demo** puts them back; **Upload documents** accepts no file and says "To try it with your own files, contact us."
  - Each legal page (privacy, terms, cookies, refunds, accessibility) shows the "Work in progress" banner and `hello@docsdue.uk`.
- [ ] `/pilot` says requests are closed and shows the contact address: the form is **off** at launch (`DOCSDUE_PILOT_FORM=off`).
- [ ] Only if you switch the form on later: send one pilot request with your own details. Then read it with `DATABASE_URL=<owner connection string> python -m public.pilot list` (from `src/`). Then delete it with `purge` or in SQL.
- [ ] Response headers (for example with `curl -sI https://<service>.onrender.com/`) include `content-security-policy`, `strict-transport-security`, `x-content-type-options: nosniff`, `x-frame-options: DENY`, `referrer-policy: no-referrer` and `permissions-policy`, and **no** `set-cookie`.
- [ ] `curl -s -X POST https://<service>.onrender.com/v1/tenants/x/drafts` answers 403 "Demo only: nothing is saved or sent".

## 4. Before recording or showing the demo (cold start)

The free service sleeps when idle. **Two to three minutes before** you record or present:
1. run `python scripts/warmup.py https://<service>.onrender.com`;
2. wait for "ready";
3. open `/demo` once yourself.

While it has traffic it stays awake. If a visitor arrives while it sleeps, the browser waits about a minute. Once a page is open, the demo screen says "Waking up the demo server, this can take about a minute" whenever a request is slow.

## 5. Running it

- **Read requests:** `DATABASE_URL=<owner connection string> python -m public.pilot list`. For CSV: `python -m public.pilot export --csv`; formula characters are written as text.
- **Retention:** nothing deletes pilot requests on a schedule, and the public pages say exactly that (decided 15 Oct 2026: wording that matches what happens, no period promised). Delete a request by hand with `python -m public.pilot purge --older-than-days N` or in SQL, and at once when its sender withdraws consent or asks for deletion. The pages make no promise about your emails; delete those by hand too when asked.
- **Switches** (Render environment, then redeploy or restart):
  - `MDA_MAINTENANCE=1` shows the maintenance page everywhere except `/healthz`;
  - `DOCSDUE_PILOT_FORM` is **off** at launch (unset means off): `/pilot` shows the contact address. `on` opens the form, once a `DATABASE_URL` has been added in the Render dashboard (section 1);
  - suspending the service takes the site down completely.
- **Cost ceiling:**
  - **£0 for model or API usage.** The public site makes no model or API call, reads no provider key and opens no outbound connection; tests assert this.
  - Hosting is £0 on the free plans you chose. Nothing in this repository upgrades a plan.
  - A paid plan would need you to add one in the provider's dashboard.
- **Updating the dataset:** run `make demo-snapshot` locally (synthetic data, real pipeline), review the diff, open a PR, merge, then deploy by hand.

## 6. Never

- Do not put real client documents, real client names or any real credential into the demo, the snapshot, the repository or a screenshot.
- Do not add analytics, tracking pixels, third-party fonts or scripts. They would break the CSP and the privacy notice.
- Do not point the public site at the staff database, or run the staff API on the public host.
