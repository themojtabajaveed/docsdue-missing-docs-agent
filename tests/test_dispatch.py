"""Send intents through the loopback test transport (M7): off by default, only an approved, still-valid message, only to an allowlisted address,
one intent per approval, re-checked before dispatch, and recorded exactly as the provider answered. Part of: make test-dispatch.
No real message can be sent: the only transport refuses anything but a loopback address."""
import pytest
import intake_fixtures as X
import mda_support as M
from dispatch import transport as T
from dispatch.worker import Worker
from fake_mail_provider import FakeMailProvider, emit
from mdb import seed
from test_drafts_api import world, fake, draft, approve, EMAIL, H, J, D          # noqa: F401 (fixtures)
from test_isolation import TA, TB, A

SECRET = "test-webhook-secret-not-real"


@pytest.fixture
def mail():
    with FakeMailProvider() as m: yield m


@pytest.fixture
def on(monkeypatch, mail):
    e = {"MDA_SEND_MODE": "fake", "MDA_MAIL_URL": mail.url, "MDA_MAIL_KEY": mail.key, "MDA_MAIL_WEBHOOK_SECRET": SECRET}
    for k, v in e.items(): monkeypatch.setenv(k, v)
    return e


def allow(api, address=EMAIL):
    r = api.post(f"/v1/tenants/{TA}/send-allowlist", headers=H("admin"), json={"address": address, "reason": "founder's sandbox address for the test transport"})
    assert r.status_code == 201, r.text
    return r.json()["id"]


def approved(api, jid):
    d = draft(api, jid); assert approve(api, d).status_code == 201; return d


def intend(api, d, who="reviewer"):
    return api.post(D(d["id"], "/send-intents"), headers=H(who), json={"message_sha256": d["message_sha256"], "checklist_version": d["checklist_version"]})


def worker(env, on, **kw): return Worker(lambda: env.conn("mda_service"), env=on, sleep=lambda s: None, **kw)


def drain(env, on, **kw):
    w, out = worker(env, on, **kw), []
    try:
        while (o := w.run_once()) is not None: out.append(o)
    finally: w.close()
    return out


# ============================================================================================ off by default
def test_sending_is_off_by_default_and_there_is_no_live_mode(world, monkeypatch):
    api, jid, c = world
    monkeypatch.delenv("MDA_SEND_MODE", raising=False)
    d = approved(api, jid)
    r = intend(api, d)
    assert r.status_code == 409 and r.json()["error"] == "sending_disabled"
    monkeypatch.setenv("MDA_SEND_MODE", "live")
    assert intend(api, d).json()["error"] == "sending_disabled"
    with pytest.raises(T.TransportError): T.mode({"MDA_SEND_MODE": "live"})
    with pytest.raises(T.TransportError, match="loopback"): T.FakeTransport({"MDA_MAIL_URL": "https://api.example-mail.com", "MDA_MAIL_KEY": "k"})


# ============================================================================================ the happy path
def test_an_approved_allowlisted_message_is_handed_over_once_and_its_receipt_recorded(env, world, on, mail):
    api, jid, c = world
    allow(api)
    d = approved(api, jid)
    r = intend(api, d)
    assert r.status_code == 201 and r.json()["state"] == "queued" and r.json()["real_email_sent"] is False
    iid = r.json()["id"]
    assert drain(env, on) == ["accepted"]
    assert len(mail.messages) == 1 and mail.messages[0]["to"] == EMAIL and mail.messages[0]["text"] == d["body"] and mail.messages[0]["idempotency_key"] == iid
    st = api.get(f"/v1/tenants/{TA}/send-intents/{iid}", headers=H()).json()
    assert st["state"] == "accepted" and "not proof of delivery" in st["state_text"]
    w = emit(api, SECRET, "delivered", st["provider_message_id"])
    assert w.status_code == 200 and w.json()["outcome"] == "applied", w.text
    st = api.get(f"/v1/tenants/{TA}/send-intents/{iid}", headers=H()).json()
    assert st["state"] == "delivered" and "not proof it was read" in st["state_text"] and len(st["events"]) == 1


def test_a_double_click_is_the_same_intent(env, world, on, mail):
    api, jid, c = world
    allow(api); d = approved(api, jid)
    a, b = intend(api, d), intend(api, d, "admin")
    assert (a.status_code, b.status_code) == (201, 200) and a.json()["id"] == b.json()["id"]
    assert drain(env, on) == ["accepted"] and len(mail.messages) == 1


# ============================================================================================ what may be sent
def test_only_an_approved_still_valid_message_to_an_allowlisted_address(env, world, on, mail):
    api, jid, c = world
    d = draft(api, jid)
    assert intend(api, d).json()["error"] == "not_sendable", "not approved"
    assert approve(api, d).status_code == 201
    assert intend(api, d).json()["error"] == "not_allowlisted"
    aid = allow(api)
    assert api.post(f"/v1/tenants/{TA}/send-allowlist/{aid}/revoke", headers=H("admin")).status_code == 200
    assert intend(api, d).json()["error"] == "not_allowlisted", "a revoked entry no longer counts"
    allow(api)
    api.post(J(jid, "/uploads"), params={"filename": "late.pdf"}, headers=H(), content=X.text_pdf([["late"]]))
    r = intend(api, d)
    assert r.json()["error"] == "not_sendable" and "the_checklist_changed_since_approval" in r.json()["reasons"]
    assert mail.messages == []


def test_a_message_other_than_the_approved_one_is_refused(world, on):
    api, jid, c = world
    allow(api); d = approved(api, jid)
    r = api.post(D(d["id"], "/send-intents"), headers=H(), json={"message_sha256": "e" * 64, "checklist_version": d["checklist_version"]})
    assert r.json()["error"] == "message_changed"


def test_roles_and_other_practices(world, on):
    api, jid, c = world
    allow(api); d = approved(api, jid)
    assert intend(api, d, "readonly").status_code == 403
    assert api.post(f"/v1/tenants/{TA}/send-allowlist", headers=H("reviewer"), json={"address": "x@example.test", "reason": "try"}).status_code == 403
    assert api.post(f"/v1/tenants/{TA}/send-allowlist", headers=H("admin", mfa=False), json={"address": "x@example.test", "reason": "try"}).status_code == 403
    iid = intend(api, d).json()["id"]
    assert api.get(f"/v1/tenants/{TA}/send-intents/{iid}", headers=H("admin", "brindle")).status_code == 404
    assert api.get(f"/v1/tenants/{TB}/send-intents/{iid}", headers=H("admin", "brindle")).status_code == 404
    assert api.get(f"/v1/tenants/{TB}/jobs/{jid}/send-intents", headers=H("admin", "brindle")).status_code == 404


def test_the_transport_refuses_to_leave_this_machine():
    for url in ("https://mail.example.com", "http://10.0.0.5:80", "http://169.254.169.254", "ftp://127.0.0.1"):
        with pytest.raises(T.TransportError): T.FakeTransport({"MDA_MAIL_URL": url, "MDA_MAIL_KEY": "k"})
    with pytest.raises(T.TransportError, match="off"): T.transport_for("off")
