"""Who runs the public site, in one place: the business details in every page's footer, in the legal pages (privacy, terms, cookies,
refunds and accessibility) and behind the pilot form's gate. Every value is a fact the operator gave on 14 Oct 2026 (the contact address on
15 Oct 2026); nothing here is invented. A detail that is not known yet is None: it is never shown, and it stays a blank for the operator to fill in.

To change the public contact address, change CONTACT_EMAIL here and nowhere else: the footer, the legal pages and the pilot form's gate all
read it from this module, at render time. The display name is product.NAME."""
from html import escape as e
import product

OPERATOR_NAME = "Mojtaba Javeed Siddiqui"   # the operator's public name: an individual (sole trader), not a registered company
CONTACT_EMAIL = "hello@docsdue.uk"          # THE public contact address, written only here (the operator's choice, 15 Oct 2026)
LOCATION = "Hyderabad, India"               # city and country only, as the operator chose: not a postal address

# Hosting, as the operator stated it on 14 Oct 2026. Not provable from this repository: render.yaml asks for Frankfurt, but the database's
# region is picked in Supabase's dashboard, and no file here records it. Check both in the dashboards before the pages go live.
WEB_HOST = ("Render", "Frankfurt, Germany (EU)")
DATABASE_HOST = ("Supabase", "London, UK")
EMAIL_PROVIDER = None                      # BLANK: who hosts the CONTACT_EMAIL mailbox is not recorded yet; the privacy notice says it is not named

# Blanks: deliberately empty until the operator decides. None is never shown. Never fill one with a made-up value.
POSTAL_ADDRESS = None       # BLANK: pending the operator's answer (the site shows LOCATION only)
VAT_NUMBER = None           # BLANK: none given; nothing is sold
UK_REPRESENTATIVE = None    # BLANK: whether UK GDPR Article 27 needs one is an open question for a solicitor
COMPANY_NUMBER = None       # not applicable: not a registered company, so there is no company number or registered office

LEGAL_REVIEWED = False      # True only once a solicitor has reviewed the legal pages; until then each page shows the work-in-progress banner
LEGAL_VERSION = "2026-10-15.1"   # shown on every legal page and stored with each pilot request (the notice its sender saw); at most 20 characters
LEGAL_PAGES = (("/privacy", "Privacy"), ("/terms", "Terms"), ("/cookies", "Cookies"), ("/refunds", "Refunds"), ("/accessibility", "Accessibility"))


def operated_by() -> str:
    """'<name>, operated by <operator>': how the legal pages and the footer name who runs the site."""
    return f"{product.NAME}, operated by {OPERATOR_NAME}"


def mailto(address: str | None = None) -> str:
    a = CONTACT_EMAIL if address is None else address
    return f'<a href="mailto:{e(a)}">{e(a)}</a>'


def legal_links() -> str:
    """The legal pages as one line of links. The separators are hidden from screen readers."""
    return '<span aria-hidden="true"> · </span>'.join(f'<a href="{href}">{label}</a>' for href, label in LEGAL_PAGES)


def consent_label() -> str:
    """The pilot form's tick box, which is the privacy notice's lawful basis (consent): who, which details, why, and that it can be withdrawn."""
    return (f"I agree to {e(product.NAME)} using my name, firm, work email and message only to reply to this pilot request. "
            'I can withdraw this at any time (see the <a href="/privacy">privacy notice</a>).')


def footer_html() -> str:
    """Who runs the site, where, how to reach them, and the legal pages: the same on every public page."""
    return (f'<p class="foot-business">{e(operated_by())} · {e(LOCATION)} · {mailto()}</p>'
            f'<nav class="foot-legal" aria-label="Legal">{legal_links()}</nav>')
