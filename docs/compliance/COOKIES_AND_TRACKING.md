# Cookies, tracking and third parties: audit and the cookie-banner decision

**Date:** 14 Oct 2026. **Scope:** the public DocsDue site (`src/public/`) and the review screen it serves in demo mode (`src/api/static/review/`).

**Status:** an engineering audit of what the code does, for the operator and a solicitor. It is not legal advice. The legal reasoning and sources are in `docs/milestones/LEGAL_RISK_NOTES.md` (internal, not in this public copy), which the last PR of this compliance stack adds.

## The decision: no cookie banner

The site needs **no cookie banner**, because nothing non-essential is stored on, or read from, a visitor's device. In fact nothing is stored at all:
- no cookie;
- no local storage, session storage, IndexedDB or Cache Storage;
- no service worker.

PECR regulation 6 asks for consent before storing or reading information on a visitor's device, unless an exception applies (for example, strictly necessary for the service the visitor asked for). With no storage there is nothing to ask consent for. The cookies page (`/cookies`) says this in plain words, and why there is no banner.

**One thing cannot be checked before deployment:** the web host's own network.
- Render has said in its community forum that it runs Cloudflare in front of the services it hosts. Users there have reported Cloudflare's `__cf_bm` bot-management cookie on `onrender.com` addresses.
- If it appears on this site, it is set by the host's network, not by our code. It would be a security cookie, which falls under the strictly necessary exception. **It would still not need a banner, but it must be listed on `/cookies`.**
- The cookies page already says this may happen and that it will be listed. A post-deploy check is below.

## What was checked, and how

| What | Finding | Evidence |
|---|---|---|
| Cookies set by our app | None. The guard removes any `Set-Cookie` header from every response, errors included (`OWNED` in `src/public/app.py`). | `tests/test_public_site.py::test_every_response_has_the_safe_headers_and_none_sets_a_cookie`; `tests/test_public_legal.py::test_the_cookie_page_says_what_the_site_does_and_why_there_is_no_banner` |
| Other storage on the device | None on any public page or demo screen. `app.js` touches `sessionStorage` only for the staff sign-in token, and never in demo mode (`DEMO` flag, `start()` and `takeToken()`). | `tests/test_public_legal_browser.py::test_the_device_keeps_nothing_but_the_shortcut_switch_the_cookies_page_names`: a real Chromium visits every page and the queue, clients, evidence and draft screens, then checks cookies, local and session storage, IndexedDB and Cache Storage are all empty |
| Analytics, tracking, pixels, beacons | None. No analytics or tag script, no beacon, no fingerprinting. The CSP (`connect-src 'self'`, `script-src 'self'`) would block a third-party one anyway. | Code search for analytics, tag-manager, pixel and beacon names in `src/public` and `src/api/static/review` found only the cookies and privacy pages' own wording |
| Third-party embeds | None: no iframe, video, map, social button or CAPTCHA. `default-src 'none'` blocks frames; spam protection is a honeypot, a signed time token and rate limits, with no third party. | CSP in `src/public/app.py`; `tests/test_public_site.py::test_every_page_carries_the_banner_and_no_inline_script_or_style` (nothing loaded from another origin) |
| Fonts | Self-hosted WOFF2 under SIL OFL 1.1, served from `/review/static/fonts/` with their licence files. No Google Fonts or other font service, so no visitor IP address goes to a font host. | `font-src 'self'`; the font files and their licences in `src/api/static/review/fonts/` |
| CDNs | None. Every script, stylesheet, font and image comes from the site's own origin. | `script-src 'self'; style-src 'self'; img-src 'self' blob:` |
| Outbound connections from the server | None while serving any page or the demo. | `tests/test_public_site.py::test_no_outbound_connection_is_opened_while_every_page_is_served` |
| Referrer | `Referrer-Policy: no-referrer` and `<meta name="referrer" content="no-referrer">`. The only outside link is the `mailto:` contact address. | Headers test above |
| Browser cache | Static files are cached for up to a day (stylesheet 1 hour, fonts 1 day); pages are `no-store`. This holds nothing about the visitor. The cookies page explains it. | `Cache-Control` values in `src/public/app.py` and `src/api/review_pages.py` |
| Server-side processing | The rate limiter counts requests per IP address **in memory only**; it is not written to disk or the database. The pilot form stores name, firm, work email, message, time and notice version, with no IP address. | `src/public/limits.py`, `db/public/0001_pilot_requests.sql`. This is UK GDPR processing (legitimate interests for the counter, consent for the form), not device storage, so it is in the privacy notice, not the cookies page. |

## Post-deploy check (founder, after the first deploy only)

1. `curl -sI https://<service>.onrender.com/ | grep -i set-cookie`, then the same for `/demo` and `/pilot`. Expect no output.
2. In a fresh private browser window, open the site and look at the browser's storage panel: cookies, local and session storage.
3. **If a cookie appears** (for example `__cf_bm`): add its name, who sets it, its purpose and its lifetime to `/cookies` (`src/public/legal.py`). Change nothing else. **A banner is still not needed for a strictly necessary security cookie.**
4. **If anything non-essential appears** (analytics or advertising), stop and remove it. Do not add a banner as a workaround.

## Changes that would reopen this decision

- **A stored keyboard-shortcut switch** (planned as UX P1.4 in `docs/milestones/UX_PLAN.md`, kept in `localStorage`). That is storage on the device. It is probably within an exception: a setting the visitor chose themselves, which is functionality the visitor asked for. Even so, it must be listed on `/cookies`, and `tests/test_public_legal_browser.py` will fail until the test and the page are updated. Owner: whoever builds P1.4.
- **Any analytics**, even "privacy-friendly" analytics. The Data (Use and Access) Act 2025 added a statistical-purposes exception to PECR, but it comes with conditions (clear information and a simple way to opt out). Re-assess first.
- **A custom domain fronted by the operator's own Cloudflare account,** or any other edge or CDN. Re-run the post-deploy check.
