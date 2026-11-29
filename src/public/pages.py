"""Server-rendered pages of the public demo site (M10): landing, pilot request, privacy notice and error pages. Plain HTML, no script,
UK spelling. Every dynamic value is escaped. Every page carries the banner "Synthetic data. Not for real client documents." The claims are
deliberately modest: the product is a demo on a fixed fictional dataset; it is not deployed to any firm, no firm uses it, and it never sends email.

The product pictures on the landing page are real screenshots of the demo screens (scripts/capture_product_shots.py), not mock-ups; their
sizes and descriptions come from static/shots/manifest.json. The product's name comes from product.NAME, read at render time."""
import json, pathlib
from html import escape as e
import brand, product
from . import business

BANNER = "Synthetic data. Not for real client documents."
NOTICE_VERSION = business.LEGAL_VERSION                    # the privacy notice's version, stored with each pilot request
# the hands-on sample demo (/demo): these two sentences are shown exactly as written, and tests compare them character for character
DEMO_BANNER = "Interactive demo using sample data. Changes reset. No real documents or emails."
UPLOAD_REFUSAL = "To try it with your own files, contact us."
CLOSED = {"switched_off": "Pilot requests are closed at the moment.",
          "operator_not_set": "Pilot requests open once the operator's name and contact address are published in the privacy notice.",
          "no_database": "Pilot requests are closed at the moment: there is nowhere safe to store them yet."}
def description() -> str:
    return (f"{product.NAME} is a demo of a review queue for UK accountancy practices: it shows which client documents are still missing for a VAT "
            "return and drafts the chase for a person to approve. Fictional data only.")


FONTS = ("/review/static/fonts/ibm-plex-sans-latin-400-normal.woff2", "/review/static/fonts/source-serif-4-latin-400-normal.woff2")
NAV = (("home", "/", "About"), ("demo", "/demo", "Try the demo"), ("pilot", "/pilot", "Request a pilot"), ("privacy", "/privacy", "Privacy"))
SHOTS_DIR = pathlib.Path(__file__).resolve().parent / "static" / "shots"
MONTHS = ("January", "February", "March", "April", "May", "June", "July", "August", "September", "October", "November", "December")


def favicon() -> str:
    """The symbol ("Completion D", src/brand.py) on its paper-coloured rounded tile, 64 x 64. Small sizes have their own PNGs (ICON_LINKS)."""
    return brand.favicon_svg()


# every page's icons: the SVG for any size, and 32 and 16 px PNGs (scripts/build_favicons.py) that keep the symbol apart at tab sizes
ICON_LINKS = ('<link rel="icon" href="/favicon.svg" type="image/svg+xml">\n'
              '<link rel="icon" href="/static/brand/favicon-32.png" sizes="32x32" type="image/png">\n'
              '<link rel="icon" href="/static/brand/favicon-16.png" sizes="16x16" type="image/png">')


def uk_date(iso: str | None) -> str | None:
    """'2026-10-14' -> '14 October 2026' (None stays None)."""
    if not iso: return None
    y, m, d = (int(x) for x in iso[:10].split("-"))
    return f"{d} {MONTHS[m - 1]} {y}"


def shots() -> dict:
    try: return json.loads((SHOTS_DIR / "manifest.json").read_text())
    except (OSError, ValueError): return {}


def layout(title: str, body: str, current: str | None = None) -> str:
    nav = "".join(f'<a href="{href}"{" aria-current=\"page\"" if key == current else ""}>{label}</a>' for key, href, label in NAV)
    preload = "".join(f'<link rel="preload" href="{f}" as="font" type="font/woff2" crossorigin>' for f in FONTS)
    n = e(product.NAME)
    return f"""<!doctype html>
<html lang="en-GB">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="referrer" content="no-referrer">
<meta name="description" content="{e(description())}">
<meta name="theme-color" content="#f6f4ef">
{ICON_LINKS}
<meta property="og:type" content="website">
<meta property="og:title" content="{e(title)} · {n}">
<meta property="og:description" content="{e(description())}">
<title>{e(title)} · {n}</title>
{preload}
<link rel="stylesheet" href="/static/public.css">
</head>
<body>
<a class="skip" href="#main">Skip to content</a>
<p class="demo-banner" role="region" aria-label="About this demo"><strong>{BANNER}</strong> {n} is a demo on a fixed fictional dataset.</p>
<header class="site-head"><div class="wrap head-row"><a class="brand" href="/">{brand.symbol_svg("brand-mark")}<span class="brand-name">{n}</span> <span class="brand-tag">Demo</span></a><nav class="site-nav" aria-label="Main">{nav}</nav></div></header>
<main id="main" tabindex="-1">
{body}
</main>
<footer class="site-foot"><div class="wrap foot-row"><p class="foot-truth">{n} is a demo on synthetic data. It is not deployed to any firm, no firm is using it, and it never sends email. Not for real client documents.</p>
<p class="foot-links"><a href="/demo">Try the demo</a><a href="/pilot">Request a pilot</a><a href="/trust">What it does and does not do</a><a href="/privacy">Privacy notice</a></p>{business.footer_html()}</div></footer>
</body>
</html>
"""


def figure(name: str, caption: str, cls: str = "", lazy: bool = True, phone: str | None = None) -> str:
    """A framed, real screenshot of the demo (width and height set, so nothing jumps while it loads). Empty if the shot is missing."""
    s = shots()
    if name not in s: return ""
    m = s[name]
    source = ""
    if phone and phone in s:
        p = s[phone]
        source = f'<source media="(max-width: 40rem)" srcset="/static/shots/{p["file"]}" width="{p["width"]}" height="{p["height"]}">'
    img = (f'<img src="/static/shots/{m["file"]}" width="{m["width"]}" height="{m["height"]}" alt="{e(m["alt"])}" decoding="async"'
           + (' loading="lazy"' if lazy else ' fetchpriority="high"') + ">")
    return f'<figure class="shot {cls}"><div class="shot-frame"><picture>{source}{img}</picture></div><figcaption>{caption}</figcaption></figure>'


def landing(built_at: str | None, cases: int = 0) -> str:
    fixed = uk_date(built_at)
    as_of = f" The sample dataset was built on {e(fixed)}." if fixed else ""
    hero = figure("queue", "The review queue in the demo. Lanes count the sample cases by what they need; each row is one made-up client's case, with its "
                           "state in a word or two; the selected case sits beside the list. Every client, document and date here is made up.",
                  "shot-hero", lazy=False, phone="queue-phone")
    return layout("A review queue for missing client documents", f"""
<section class="hero wrap" aria-labelledby="top">
<p class="eyebrow">For UK accountancy practices · VAT returns</p>
<h1 id="top" class="display">Know which client documents are still missing, and chase them without the busywork.</h1>
<p class="lede">{e(product.NAME)} reads the documents a client sends for their VAT return, checks each one against what the period needs, and drafts the chase email for anything still missing. A person approves the exact message. It opens in their own mailbox, and they press Send.</p>
<p class="actions"><a class="btn primary" href="/demo">Try the demo</a> <a class="btn" href="/pilot">Request a pilot</a></p>
<p class="fineprint">Sample data throughout. What you do in the demo stays in your browser tab and resets. Nothing is saved or sent.</p>
</section>
<div class="wrap">{hero}</div>
<section class="how wrap" aria-labelledby="how">
<h2 id="how">How it works</h2>
<ol class="steps" role="list">
<li class="step"><div class="step-head"><h3>Documents in</h3></div><div class="step-body"><p>The client uploads statements and invoices through a private link.</p></div></li>
<li class="step"><div class="step-head"><h3>Checked</h3></div><div class="step-body"><p>Each document is read, and its dates, names and totals are checked against the document's own words.</p>
{figure("evidence", "Evidence review in a sample case: a statement from the wrong year, set against the quarter it was asked for, with the reason it is excluded.")}</div></li>
<li class="step"><div class="step-head"><h3>Missing items found</h3></div><div class="step-body"><p>A checklist for the period shows what is complete, what is missing and what needs a person, with the reason.</p>
{figure("checklist", "A chase draft's checklist source: each outstanding item, the period and the checklist version it was built from.", "shot-narrow")}</div></li>
<li class="step"><div class="step-head"><h3>Chase drafted, approved and sent by you</h3></div><div class="step-body"><p>The chase is built only from the checklist, never from document text. You approve the exact message; it opens pre-filled in your own Gmail or mail app; you press Send.</p>
{figure("chain", "The proof chain of one message, approved in the demo: drafted, then approved with the full message fingerprint. Opening it is not proof it was sent.", "shot-narrow")}</div></li>
</ol>
</section>
<section class="honest wrap" aria-labelledby="honest">
<h2 id="honest">What this is, honestly</h2>
<div class="honest-grid">
<div class="honest-col"><h3>What it is</h3><ul>
<li>This is a <strong>hands-on demo on sample data</strong>: {cases} made-up cases covering common document-checking scenarios for a VAT quarter, each built from one of the product's own test fixtures.{as_of}</li>
<li>In the demo you can accept or reject a document, waive an item, answer a question, and draft and approve a chase. What you do stays in your browser tab and resets when you reload or press Reset demo: <strong>nothing is saved or sent</strong>, and you cannot change what other visitors see.</li>
<li>The {cases} scenarios are common ones, not every situation a practice meets. One is labelled as a known limit of the product.</li>
<li><strong>The system never sends email.</strong> In the real product a person sends every chase from their own mailbox; in this demo nothing can be sent at all.</li>
</ul></div>
<div class="honest-col"><h3>What it is not</h3><ul>
<li>It is <strong>not deployed to any firm</strong>, and <strong>no firm is using it</strong>.</li>
<li>It is an early project, not production-ready, and it holds no security certification or compliance accreditation.</li>
</ul></div>
</div>
<p class="honest-more"><a href="/trust">What {e(product.NAME)} does and does not do, what this site stores and what it logs</a></p>
</section>
<section class="closing wrap" aria-labelledby="try">
<h2 id="try">See it for yourself</h2>
<p>Open the <a href="/demo">demo</a>: {cases} sample cases in a review queue sorted by what needs a decision first, the reason behind each finding, and a chase draft you can approve, with its approval trail. Then, if it would help your practice, <a href="/pilot">request a pilot</a>.</p>
<p class="actions"><a class="btn primary" href="/demo">Try the demo</a> <a class="btn" href="/pilot">Request a pilot</a></p>
</section>
""", "home")


def pilot_form(token: str, closed: str | None = None, errors: dict | None = None, values: dict | None = None, failure: str | None = None) -> str:
    v, errs = values or {}, errors or {}
    if closed:
        return layout("Request a pilot", f"""<div class="wrap narrow page-pad">
<h1>Request a pilot</h1>
<div class="notice" role="status"><h2 class="notice-title">Requests are closed for now</h2>
<p>{e(CLOSED.get(closed, CLOSED["switched_off"]))}</p>
{f"<p>To ask about a pilot, email {business.mailto()}.</p>" if closed != "operator_not_set" else ""}
<p>Nothing has been collected.</p></div>
<p class="actions"><a class="btn primary" href="/demo">Try the demo</a> <a class="btn" href="/">About {e(product.NAME)}</a></p>
</div>""", "pilot")
    def field(name, label, kind="text", maxlength=100, required=True, autocomplete=None, hint=None):
        err = errs.get(name)
        ids = " ".join(x for x in (f"{name}-hint" if hint else "", f"{name}-error" if err else "") if x)
        attrs = (f' maxlength="{maxlength}"' + (" required" if required else "") + (f' autocomplete="{autocomplete}"' if autocomplete else "")
                 + (f' aria-describedby="{ids}"' if ids else "") + (' aria-invalid="true"' if err else ""))
        ctrl = (f'<textarea id="{name}" name="{name}" rows="6"{attrs}>{e(v.get(name, ""))}</textarea>' if kind == "textarea"
                else f'<input id="{name}" name="{name}" type="{kind}" value="{e(v.get(name, ""))}"{attrs}>')
        return (f'<div class="field{" has-error" if err else ""}"><label for="{name}">{label}{"" if required else " <span class=\"optional\">(optional)</span>"}</label>'
                + (f'<p class="hint" id="{name}-hint">{hint}</p>' if hint else "")
                + (f'<p class="error" id="{name}-error"><span class="visually-hidden">Error: </span>{e(err)}</p>' if err else "") + ctrl + "</div>")
    summary = (f'<div class="flag summary" role="alert" tabindex="-1" autofocus><h2 class="summary-title">Please check the form.</h2><ul>'
               + "".join(f'<li><a href="#{k}">{e(m)}</a></li>' for k, m in errs.items() if k != "_form") + "</ul></div>") if errs else ""
    fail = f'<div class="flag" role="alert"><p>{e(failure)}</p></div>' if failure else ""
    consent_err = errs.get("consent")
    return layout("Request a pilot", f"""<div class="wrap page-pad pilot-grid">
<div class="pilot-main">
<h1>Request a pilot</h1>
<p class="lede">Tell us who you are and we will reply by email. Nothing is sent to you automatically, and nothing is shared or sold. Read the <a href="/privacy">privacy notice</a> first.</p>
{fail}{summary}
<form method="post" action="/pilot" class="form" novalidate>
<input type="hidden" name="t" value="{e(token)}">
<div class="hp" aria-hidden="true"><label for="website">Leave this empty</label><input id="website" name="website" type="text" tabindex="-1" autocomplete="off" value=""></div>
{field("name", "Your name", autocomplete="name")}
{field("firm", "Firm", maxlength=150, autocomplete="organization")}
{field("email", "Work email", kind="email", maxlength=254, autocomplete="email", hint="We use it only to reply to this request.")}
{field("message", "Anything we should know", kind="textarea", maxlength=2000, required=False, hint="Up to 2,000 characters. Please do not include client details.")}
<div class="field check{" has-error" if consent_err else ""}">{f'<p class="error" id="consent-error"><span class="visually-hidden">Error: </span>{e(consent_err)}</p>' if consent_err else ""}<div class="check-row"><input id="consent" name="consent" type="checkbox" value="yes" required{' aria-invalid="true" aria-describedby="consent-error"' if consent_err else ""}><label for="consent">{business.consent_label()}</label></div></div>
<p class="form-actions"><button type="submit" class="primary">Send request</button></p>
</form>
</div>
<aside class="pilot-aside" aria-labelledby="next"><h2 id="next">What happens next</h2>
<ol class="next">
<li>We reply by email. Nothing is sent to you automatically.</li>
<li>Your details are used only to reply about a possible pilot. Nothing deletes them automatically; you can ask us to delete them at any time.</li>
<li>There are no cookies, no analytics and no tracking on this site.</li>
</ol>
<p><a href="/privacy">Read the privacy notice</a></p></aside>
</div>""", "pilot")


def pilot_thanks() -> str:
    return layout("Request received", f"""<div class="wrap narrow page-pad">
<p class="eyebrow">Request a pilot</p>
<h1>Request received</h1>
<div class="ok" role="status"><p><strong>Your request has been saved.</strong> We will reply by email. Nothing has been sent to you automatically.</p></div>
<p>Thank you. While you wait, the demo shows the review queue, the evidence behind each finding and the chase draft with its approval trail.</p>
<p class="actions"><a class="btn primary" href="/demo">Back to the demo</a> <a class="btn" href="/">About {e(product.NAME)}</a></p>
</div>""", "pilot")


def trust(built_at: str | None, cases: list | None = None, not_built: dict | None = None) -> str:
    """UX P2.1: one page that says exactly what the demo does, stores and logs. Every sentence is a fact about this code (UX_10_OF_10 R10).
    With the sample cases it also lists every case the demo holds and how many rows of the same list are left out."""
    n, fixed = e(product.NAME), uk_date(built_at)
    cases, not_built = cases or [], not_built or {}
    listing = "".join(f'<li><strong>{e(c["id"])}</strong> {e(c["scenario"])} <span class="muted">({e(c["client"])})</span>'
                      + (' <strong>Labelled known limit.</strong>' if c.get("known_limit") else "") + "</li>" for c in cases)
    return layout("What it does and does not do", f"""<div class="wrap doc page-pad">
<p class="eyebrow">Plainly</p>
<h1>What {n} does and does not do</h1>
<p class="lede">{n} is a hands-on demo on sample data. This page says exactly what this site does with what you see and send, and nothing more.</p>
<div class="trust-grid">
<section aria-labelledby="t-does"><h2 id="t-does">What the demo does</h2><ul>
<li>It holds {len(cases)} made-up sample cases covering common document-checking scenarios for a VAT quarter. Each is built from one of the product's own test fixtures, then put through the real checklist and API once{" on " + e(fixed) if fixed else ""} and recorded. Every visitor starts from the same recording.</li>
<li>You can act on each case: accept or reject a document, waive an item, answer a question, draft a chase and approve it. Each of those steps was recorded from the real API in advance, and your choice only picks which recording your tab shows. Reloading the page, or Reset demo, starts again.</li>
<li>Every finding says why a person is needed, in the checklist's own words. Nothing is accepted without a person.</li>
<li>Every chase message shows its proof chain: drafted, approved (who, when, and the fingerprint of the exact words), opened in Gmail, reported sent.</li>
</ul></section>
<section aria-labelledby="t-not"><h2 id="t-not">What it does not do</h2><ul>
<li><strong>It never sends email.</strong> The demo has no mail connection at all: what you do never leaves your browser tab, and the buttons that would open a mailbox are switched off. In the product an approved message opens in your own Gmail or mail app, and you press Send; its only mail connection is a test stand-in that cannot reach a real address.</li>
<li>It does not touch real client data. Do not upload or type real client details anywhere on this site.</li>
<li>It is not deployed to any firm, no firm uses it, and it holds no certification or compliance accreditation.</li>
</ul></section>
<section aria-labelledby="t-stores"><h2 id="t-stores">What this site stores</h2><ul>
<li>Nothing from the demo. What you decide in it stays in your browser tab's memory and is gone when you reload or press Reset demo. The one thing the demo can keep is on your own device: its keyboard-shortcut setting, if you use that switch (see the <a href="/cookies">cookies page</a>).</li>
<li>If you send the pilot form, and only when the operator has switched it on and set up storage: your name, firm, work email, message, the time you sent it and the version of the privacy notice you read. Nothing deletes it automatically: the operator deletes requests by hand. See the <a href="/privacy">privacy notice</a>.</li>
</ul></section>
<section aria-labelledby="t-logs"><h2 id="t-logs">What it logs, and what it does not</h2><ul>
<li>For each request: the method, the address on this site, the response code and how long it took. Not your IP address, and not what you typed into the form.</li>
<li>To slow abuse it counts requests per address in memory. That count is never written down and is gone when the site restarts.</li>
<li>No cookies, no analytics, no tracking, and nothing is loaded from any other website. The site's hosting provider may keep its own short-lived access logs, as web hosts do.</li>
</ul></section>
</div>
{f"""<section class="cases" aria-labelledby="t-cases"><h2 id="t-cases">What the sample covers</h2>
<p>These {len(cases)} cases, and nothing more. {len(not_built)} more scenarios from the same list are not in the sample yet: each needs details its test fixture does not give, so it is left out until they are agreed.</p>
<ol class="caselist" role="list">{listing}</ol></section>""" if cases else ""}
<p class="fineprint">This page describes the demo as it stands{" with the dataset of " + e(fixed) if fixed else ""}. If any of it changes, this page changes with it.</p>
<p class="actions"><a class="btn primary" href="/demo">Try the demo</a> <a class="btn" href="/privacy">Privacy notice</a></p>
</div>""", "trust")


ERRORS = {404: ("Page not found", "There is nothing at this address."),
          405: ("Not allowed", "This address does not accept that kind of request."),
          413: ("Too large", "That request was too large. Nothing was saved."),
          415: ("Not accepted", "That kind of content is not accepted here. Nothing was saved."),
          429: ("Too many requests", "You are going a little fast. Please wait a moment and try again."),
          500: ("Something went wrong", "That did not work, and nothing was saved. Please try again in a moment."),
          503: ("Down for maintenance", "The demo is closed for a short while. Please try again later.")}
KICKER = {503: "Maintenance", 429: "Slow down"}


def error_page(status: int, detail: str | None = None) -> str:
    title, text = ERRORS.get(status, ERRORS[500])
    kicker = KICKER.get(status, f"Error {status if status in ERRORS else 500}")
    return layout(title, f"""<div class="wrap narrow page-pad error-page">
<p class="eyebrow">{e(kicker)}</p>
<h1>{e(title)}</h1>
<p class="lede">{e(detail or text)}</p>
<p class="actions"><a class="btn primary" href="/">Go to the start</a> <a class="btn" href="/demo">Try the demo</a></p>
</div>""")
