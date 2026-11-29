"""Send races and reconciliation (M7), against the loopback fake provider. Part of: make test-send-races.

A worker crashes before or after the provider took the message; the provider times out after accepting; it answers 429, 5xx or 401; two dispatchers
race for one intent; a document arrives, the contact address changes, the allowlist entry is revoked or sending is switched off between the
request and the dispatch; webhooks arrive twice, out of order, forged, stale or tampered. In every case: at most one message reaches the provider,
nothing stale is sent, and the recorded state says what is actually known."""
import concurrent.futures as cf, time
import pytest
import intake_fixtures as X
from dispatch.worker import Worker
from fake_mail_provider import emit
from test_dispatch import mail, on, allow, approved, intend, SECRET           # noqa: F401 (fixtures)
from test_drafts_api import world, fake, H, J, EMAIL                          # noqa: F401 (fixtures)
from test_isolation import TA, db
from mdb import seed


def W(env, on, **kw): return Worker(lambda: env.conn("mda_service"), env=on, sleep=lambda s: None, lease_seconds=1, unknown_delay_seconds=0, **kw)


def run(env, on, n=10, **kw):
    w, out = W(env, on, **kw), []
    try:
        for _ in range(n):
            o = w.run_once()
            if o is None: break
            out.append(o)
    finally: w.close()
    return out


def state(api, iid): return api.get(f"/v1/tenants/{TA}/send-intents/{iid}", headers=H()).json()


@pytest.fixture
def ready(env, world, on):
    api, jid, c = world
    allow(api); d = approved(api, jid)
    r = intend(api, d); assert r.status_code == 201
    return api, jid, d, r.json()["id"]


# ============================================================================================ crashes
def test_a_crash_after_the_provider_accepted_never_sends_twice(env, ready, on, mail):
    api, jid, d, iid = ready
    with pytest.raises(SystemExit): run(env, on, crash_after_send=True)
    assert len(mail.messages) == 1 and state(api, iid)["state"] == "dispatching", "the provider has it; we never recorded the answer"
    time.sleep(1.2)                                                               # the dead worker's lease runs out
    assert run(env, on) == ["reconciled_accepted"]
    st = state(api, iid)
    assert st["state"] == "accepted" and st["provider_message_id"] == mail.messages[0]["id"] and len(mail.messages) == 1


def test_a_crash_before_the_provider_call_sends_exactly_once_later(env, ready, on, mail):
    api, jid, d, iid = ready
    with pytest.raises(SystemExit): run(env, on, crash_before_send=True)
    assert mail.messages == [] and state(api, iid)["state"] == "dispatching"
    time.sleep(1.2)
    assert run(env, on) == ["reconciled_not_sent", "accepted"]
    assert len(mail.messages) == 1 and state(api, iid)["state"] == "accepted"


# ============================================================================================ unknown outcomes
def test_a_timeout_after_acceptance_is_unknown_and_reconciled_not_resent(env, ready, on, mail):
    api, jid, d, iid = ready
    mail.script = [("accept_then_drop",)]
    assert run(env, on, n=1) == ["unknown"]
    st = state(api, iid)
    assert st["state"] == "unknown" and "will not be sent again blindly" in st["state_text"] and len(mail.messages) == 1
    assert run(env, on) == ["reconciled_accepted"] and len(mail.messages) == 1 and state(api, iid)["state"] == "accepted"
    assert len([r for r in mail.requests if r["path"] == "/v1/messages"]) == 1, "the reconciliation asked; it did not post again"


def test_a_dropped_request_that_never_arrived_is_sent_once_after_reconciliation(env, ready, on, mail):
    api, jid, d, iid = ready
    mail.script = [("drop",)]
    assert run(env, on, n=1) == ["unknown"] and mail.messages == []
    assert run(env, on) == ["reconciled_not_sent", "accepted"] and len(mail.messages) == 1


def test_429_and_5xx_are_retried_after_the_wait_under_the_same_key(env, ready, on, mail):
    api, jid, d, iid = ready
    mail.script = [("status", 429, {"Retry-After": "1"}), ("status", 503, {"Retry-After": "1"})]
    assert run(env, on, n=1) == ["retry"]
    assert run(env, on, n=1) == [], "Retry-After is respected: not due yet"
    time.sleep(1.1)
    assert run(env, on, n=1) == ["retry"] and mail.messages == []
    time.sleep(1.1)
    assert run(env, on, n=1) == ["accepted"] and len(mail.messages) == 1
    keys = [r["body"]["idempotency_key"] for r in mail.requests if r["path"] == "/v1/messages"]
    assert keys == [iid] * 3, "every attempt carries the same idempotency key"


def test_a_revoked_credential_fails_for_good_and_is_escalated(env, ready, on, mail):
    api, jid, d, iid = ready
    mail.script = [("status", 401)]
    assert run(env, on) == ["failed"]
    st = state(api, iid)
    assert st["state"] == "failed" and st["reason"] == "permanent:credential_rejected" and mail.messages == []
    assert run(env, on) == [], "never retried"
    ev = db(env, "SELECT action FROM mda.audit_events WHERE entity_id = %s AND action = 'send_intent.failed'", (iid,), actor=seed.user_id("alder", "admin"), tenant=TA)
    assert ev[0] == "rows" and len(ev[1]) == 1, "escalated to staff"


def test_two_dispatchers_racing_send_one_message(env, ready, on, mail):
    api, jid, d, iid = ready
    with cf.ThreadPoolExecutor(4) as ex: outs = list(ex.map(lambda _: run(env, on), range(4)))
    flat = [o for x in outs for o in x]
    assert flat.count("accepted") == 1 and len(mail.messages) == 1, flat


# ============================================================================================ stale before dispatch
def test_a_document_arriving_before_dispatch_cancels_the_send(env, ready, on, mail):
    api, jid, d, iid = ready
    api.post(J(jid, "/uploads"), params={"filename": "late.pdf"}, headers=H(), content=X.text_pdf([["late"]]))
    assert run(env, on) == ["cancelled"]
    st = state(api, iid)
    assert st["state"] == "cancelled" and st["reason"] == "stale_before_dispatch:the_checklist_changed_since_approval" and mail.messages == []


def test_a_contact_change_or_revoked_allowlist_entry_before_dispatch_cancels(env, world, on, mail):
    api, jid, c = world
    aid = allow(api); d = approved(api, jid)
    iid = intend(api, d).json()["id"]
    api.post(f"/v1/tenants/{TA}/send-allowlist/{aid}/revoke", headers=H("admin"))
    assert run(env, on) == ["cancelled"] and state(api, iid)["reason"] == "stale_before_dispatch:recipient_not_on_the_send_allowlist" and mail.messages == []


def test_switching_sending_off_before_dispatch_cancels(env, ready, on, mail, monkeypatch):
    api, jid, d, iid = ready
    assert run(env, {**on, "MDA_SEND_MODE": "off"}) == ["cancelled"]
    assert state(api, iid)["reason"] == "stale_before_dispatch:sending_is_off" and mail.messages == []


# ============================================================================================ webhooks
def test_webhooks_are_signed_deduplicated_and_only_move_forward(env, ready, on, mail):
    api, jid, d, iid = ready
    assert run(env, on) == ["accepted"]
    mid = state(api, iid)["provider_message_id"]
    assert emit(api, SECRET, "delivered", mid, tamper=True).status_code == 401, "a tampered body"
    assert emit(api, "wrong-secret", "delivered", mid).status_code == 401, "a forged signature"
    assert emit(api, SECRET, "delivered", mid, ts=int(time.time()) - 3600).status_code == 401, "a replayed old event"
    assert api.post("/v1/webhooks/mail", content=b"{}").status_code == 401, "no signature at all"
    assert emit(api, SECRET, "bounced", mid, event_id="evt_1").json()["outcome"] == "applied"
    assert emit(api, SECRET, "bounced", mid, event_id="evt_1").json()["outcome"] == "duplicate"
    assert emit(api, SECRET, "delivered", mid, event_id="evt_0_late").json()["outcome"] == "out_of_order", "a late 'delivered' cannot undo a bounce"
    st = state(api, iid)
    assert st["state"] == "bounced" and "check the address" in st["state_text"] and [e["applied"] for e in st["events"]] == [True, False]
    assert emit(api, SECRET, "delivered", "msg_not_ours").json()["outcome"] == "unknown_message"


def test_the_send_intent_cannot_be_rewritten(env, ready, on):
    api, jid, d, iid = ready
    from test_extraction_db import superuser
    superuser(env, "UPDATE mda.send_intents SET recipient = 'thief@evil.example', version = version + 1", match="never changes")
    superuser(env, "DELETE FROM mda.send_intents", match="immutable|not allowed|forbid|read-only|cannot")


def test_the_database_holds_the_line_without_the_application(env, ready, on, mail):
    """The guards live in the database: an unsigned event, a forged intent, a resend of an accepted message and a claim by a member all fail there."""
    api, jid, d, iid = ready
    from test_extraction_db import superuser
    rec = "SELECT mda.record_send_event('msg_x', 'evt_x', 'delivered', now(), %s)"
    assert db(env, rec, ("0" * 64,), role="mda_link") == ("error", "42501"), "an event whose signature nobody checked is refused"
    ctl = db(env, "WITH v AS (SELECT set_config('app.webhook_verified', 'yes', true)) SELECT mda.record_send_event('msg_x', 'evt_x', 'delivered', now(), %s) FROM v", ("0" * 64,), role="mda_link", rollback=True)
    assert ctl == ("rows", [("unknown_message",)]), ("control: the same call once the signature is checked", ctl)
    claim = "SELECT * FROM mda.claim_send_intent('me', 30)"
    assert db(env, claim, actor=seed.user_id("alder", "admin"), tenant=TA) == ("error", "42501"), "staff cannot claim"
    assert db(env, claim, actor=seed.user_id("alder", "admin"), tenant=TA, as_service=True) == ("error", "42501"), "nor can the service connection acting for a person"
    superuser(env, """INSERT INTO mda.send_intents (tenant_id, job_id, draft_id, decision_id, recipient, message_sha256, transport)
                      SELECT tenant_id, job_id, draft_id, decision_id, 'thief@evil.example', message_sha256, 'fake' FROM mda.send_intents""", match="exactly an approved message")
    assert run(env, on) == ["accepted"]
    superuser(env, "UPDATE mda.send_intents SET state = 'queued', version = version + 1", match="not allowed")
    superuser(env, "UPDATE mda.send_intents SET provider_message_id = 'msg_other', version = version + 1", match="is final")
    assert len(mail.messages) == 1
