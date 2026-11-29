"""Hand-off links for an approved chase (M8): the accountant sends it from their own mailbox. Pure functions, no network.

  gmail_url(to, subject, body)   https://mail.google.com/mail/?view=cm&fs=1&to=..&su=..&body=..   (an undocumented but widely used Gmail compose URL)
  mailto_uri(to, subject, body)  mailto:<to>?subject=..&body=..                                  (RFC 6068; line breaks as %0D%0A)

Every field is percent-encoded, so nothing in a subject or body can add a parameter, a recipient or a header. The recipient must be ONE plain
address from a deliberately narrow character set; anything else gets no link (the accountant uses "Copy text" instead). The links are built from
the approved recipient, subject and body only, and the caller re-checks the approved message hash before calling these."""
import re
from urllib.parse import quote

GMAIL_BASE = "https://mail.google.com/mail/"
GMAIL_MAX = 8000          # decision D5: conservative; longer messages fall back to "Copy text"
MAILTO_MAX = 1800
_ADDRESS = re.compile(r"[A-Za-z0-9._+-]{1,64}@[A-Za-z0-9-]{1,63}(?:\.[A-Za-z0-9-]{1,63})+")


class NoLink(ValueError):
    """This message cannot be handed off as a link (the reason is the message); use the plain-text copy."""


def plain_address(to: str) -> str:
    if not isinstance(to, str) or len(to) > 254 or not _ADDRESS.fullmatch(to): raise NoLink("recipient_not_a_plain_address")
    return to


def _clean(subject: str, body: str):
    if "\r" in subject or "\n" in subject or "\x00" in subject: raise NoLink("subject_has_a_line_break")
    if "\r" in body or "\x00" in body: raise NoLink("body_has_a_carriage_return")
    return subject, body


def _q(v: str) -> str: return quote(v, safe="")


def gmail_url(to: str, subject: str, body: str) -> str:
    to = plain_address(to); subject, body = _clean(subject, body)
    url = f"{GMAIL_BASE}?view=cm&fs=1&to={_q(to)}&su={_q(subject)}&body={_q(body)}"
    if len(url) > GMAIL_MAX: raise NoLink("too_long_for_a_gmail_link")
    return url


def mailto_uri(to: str, subject: str, body: str) -> str:
    to = plain_address(to); subject, body = _clean(subject, body)
    uri = f"mailto:{to}?subject={_q(subject)}&body={_q(body.replace(chr(10), chr(13) + chr(10)))}"
    if len(uri) > MAILTO_MAX: raise NoLink("too_long_for_a_mail_app_link")
    return uri


def build(kind: str, to: str, subject: str, body: str) -> str:
    if kind == "gmail": return gmail_url(to, subject, body)
    if kind == "mailto": return mailto_uri(to, subject, body)
    raise NoLink("unknown_kind")


def options(to: str, subject: str, body: str) -> dict:
    """Which buttons this message can have, and why not (shown to the accountant)."""
    out = {"text": {"available": True}}
    for k in ("gmail", "mailto"):
        try: build(k, to, subject, body); out[k] = {"available": True}
        except NoLink as e: out[k] = {"available": False, "reason": str(e)}
    return out


NO_LINK_TEXT = {
    "recipient_not_a_plain_address": "The address has characters a mail link cannot carry safely. Use Copy text.",
    "subject_has_a_line_break": "The subject has a line break. Use Copy text.",
    "body_has_a_carriage_return": "The message has characters a mail link cannot carry safely. Use Copy text.",
    "too_long_for_a_gmail_link": "The message is too long for a Gmail link. Use Copy text.",
    "too_long_for_a_mail_app_link": "The message is too long for a mail-app link. Use Copy text.",
    "unknown_kind": "Unknown hand-off.",
}
