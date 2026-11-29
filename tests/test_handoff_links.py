"""Hand-off links (M8): the Gmail compose URL and the mailto: URI carry exactly the approved recipient, subject and body, and nothing else.
Pure functions; no network. Part of: make test-handoff."""
from urllib.parse import parse_qs, urlsplit
import pytest
from hypothesis import given, settings, strategies as st
from drafts import handoff as H

TO = "accounts@fenwick-bakery.example.test"
_text = st.characters(blacklist_categories=("Cs",), blacklist_characters="\r\x00")
SUBJECT = st.text(_text.filter(lambda c: c != "\n"), min_size=1, max_size=120)
BODY = st.text(_text, min_size=1, max_size=600)
TRICKS = ["a&to=thief@evil.example", "x?bcc=thief@evil.example", "%0D%0ABcc: thief@evil.example", "#frag", "+plus+", "a=b;c=d", "100% sure", "emoji 📎"]


def decode_gmail(url):
    u = urlsplit(url)
    assert (u.scheme, u.netloc, u.path, u.fragment) == ("https", "mail.google.com", "/mail/", "")
    q = parse_qs(u.query, keep_blank_values=True, strict_parsing=True)
    assert set(q) == {"view", "fs", "to", "su", "body"} and all(len(v) == 1 for v in q.values()), q
    assert (q["view"], q["fs"]) == (["cm"], ["1"])
    return q["to"][0], q["su"][0], q["body"][0]


def decode_mailto(uri):
    assert uri.startswith("mailto:") and "#" not in uri
    addr, _, query = uri[len("mailto:"):].partition("?")
    q = parse_qs(query, keep_blank_values=True, strict_parsing=True)
    assert set(q) == {"subject", "body"} and all(len(v) == 1 for v in q.values()), q
    assert "\n" not in q["body"][0].replace("\r\n", ""), "every line break is CRLF (RFC 6068)"
    return addr, q["subject"][0], q["body"][0].replace("\r\n", "\n")


@settings(max_examples=300, deadline=None)
@given(SUBJECT, BODY)
def test_both_links_decode_to_exactly_the_approved_message(subject, body):
    assert decode_gmail(H.gmail_url(TO, subject, body)) == (TO, subject, body)
    try: assert decode_mailto(H.mailto_uri(TO, subject, body)) == (TO, subject, body)
    except H.NoLink as e: assert str(e) == "too_long_for_a_mail_app_link"


@pytest.mark.parametrize("trick", TRICKS)
def test_nothing_in_a_subject_or_body_adds_a_parameter_recipient_or_header(trick):
    for s, b in ((trick, "Body text here"), ("Subject", trick), (trick, trick + "\n" + trick)):
        assert decode_gmail(H.gmail_url(TO, s, b)) == (TO, s, b)
        assert decode_mailto(H.mailto_uri(TO, s, b)) == (TO, s, b)


@pytest.mark.parametrize("bad", ["a@b.example,c@d.example", "a@b.example;c@d.example", "a@b.example?bcc=x@y.example", "a@b.example&cc=x@y.example",
                                 "a%40b@c.example", "a@b.example\r\nBcc: x@y.example", "a@b.example\n", "a b@c.example", "<a@b.example>", "Name <a@b.example>",
                                 "a@localhost", "@b.example", "a@", "", "a@b..example", "a\x00@b.example", "ä@b.example", "a@b.example#x", "a@" + "b" * 64 + ".example"])
def test_only_one_plain_address_gets_a_link(bad):
    for k in ("gmail", "mailto"):
        with pytest.raises(H.NoLink, match="recipient_not_a_plain_address"): H.build(k, bad, "Subject", "Body text")


def test_a_line_break_in_the_subject_or_a_carriage_return_gives_no_link():
    for s, b, why in (("Sub\nject", "Body", "subject_has_a_line_break"), ("Sub\rject", "Body", "subject_has_a_line_break"), ("Subject", "Bo\rdy", "body_has_a_carriage_return"),
                      ("Subject", "Bo\x00dy", "body_has_a_carriage_return")):
        for k in ("gmail", "mailto"):
            with pytest.raises(H.NoLink, match=why): H.build(k, TO, s, b)


def test_long_messages_fall_back_to_copy_text():
    short = H.options(TO, "Subject", "x" * 100)
    assert all(v["available"] for v in short.values())
    mid = H.options(TO, "Subject", "x" * 2500)
    assert mid["gmail"]["available"] and mid["mailto"] == {"available": False, "reason": "too_long_for_a_mail_app_link"}
    big = H.options(TO, "Subject", "é" * 2000)                     # 2000 characters, 12,000 once percent-encoded
    assert big["gmail"] == {"available": False, "reason": "too_long_for_a_gmail_link"} and big["text"]["available"]
    assert len(H.gmail_url(TO, "Subject", "x" * (H.GMAIL_MAX - 120))) <= H.GMAIL_MAX
    for reason in ("too_long_for_a_gmail_link", "too_long_for_a_mail_app_link", "recipient_not_a_plain_address"): assert reason in H.NO_LINK_TEXT


def test_the_links_have_no_cc_bcc_or_from_and_point_only_where_they_say():
    url, uri = H.gmail_url(TO, "Subject", "Body text"), H.mailto_uri(TO, "Subject", "Body text")
    for x in (url, uri):
        low = x.lower()
        assert "cc=" not in low and "bcc=" not in low and "from=" not in low and "authuser=" not in low
    assert url.startswith("https://mail.google.com/mail/?view=cm&fs=1&to=") and uri.startswith("mailto:" + TO + "?subject=")
    with pytest.raises(H.NoLink): H.build("sms", TO, "S", "B")


def test_the_demo_reads_the_founders_address_from_the_environment_and_refuses_anything_but_a_single_address():
    import pathlib, sys
    sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "scripts"))
    import demo
    assert demo.demo_contact({}) is None, "without it the demo keeps .example.test addresses"
    assert demo.demo_contact({"MDA_DEMO_CONTACT_EMAIL": " founder@example.test "}) == "founder@example.test"
    for bad in ("a@b.example,c@d.example", "founder@example.test?bcc=x@y.example", "Name <a@b.example>"):
        with pytest.raises(SystemExit): demo.demo_contact({"MDA_DEMO_CONTACT_EMAIL": bad})
