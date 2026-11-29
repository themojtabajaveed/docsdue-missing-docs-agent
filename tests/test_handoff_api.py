"""Hand-off of an approved chase to the accountant's own mailbox (M8) over HTTP, four-eyes approval (R44) and "not delivered" (R47).
Only a still-valid approval gets a Gmail or mailto: link, built from exactly the approved fields; the system sends nothing; staff say what happened;
a bounce fails the chase and flags the job, and nothing is retried. Part of: make test-handoff."""
import pytest
import intake_fixtures as X
from mdb import seed
from test_drafts_api import world, fake, draft, approve, H, J, D, EMAIL, CID           # noqa: F401 (fixtures)
from test_dispatch import mail, on, allow, approved, intend, drain, SECRET              # noqa: F401 (fixtures)
from test_handoff_links import decode_gmail, decode_mailto
from fake_mail_provider import emit
from test_isolation import TA, TB, A, db

POL = f"/v1/tenants/{TA}/approval-policy"


def hand(api, d, kind="gmail", who="reviewer", **kw): return api.post(D(d["id"], "/handoffs"), headers=H(who, **kw), json={"kind": kind})
def report(api, d, kind, note=None, who="reviewer"): return api.post(D(d["id"], "/send-report"), headers=H(who), json={"kind": kind, **({"note": note} if note else {})})
def get(api, d, who="reviewer"): return api.get(D(d["id"]), headers=H(who)).json()
def job(api, jid): return api.get(J(jid), headers=H()).json()


def four_eyes(api, on_, version=None, who="admin", **kw):
    if version is None: version = api.get(POL, headers=H(who, **kw)).json()["version"]
    return api.put(POL, headers=H(who, **kw), json={"four_eyes": on_, "reason": "practice policy for chase approval", "version": version})


# ============================================================================================ the hand-off
def test_an_approved_chase_is_handed_off_as_exactly_the_approved_message(world):
    api, jid, c = world
    d = approved(api, jid)
    st = get(api, d)
    assert st["handoff"]["options"] == {k: {"available": True, "text": None} for k in ("text", "gmail", "mailto")} and st["handoff"]["outcome"] is None
    g = hand(api, d, "gmail")
    assert g.status_code == 201 and g.json()["sent_by_system"] is False and "Send it once" in g.json()["note"]
    assert decode_gmail(g.json()["url"]) == (EMAIL, d["subject"], d["body"])
    m = hand(api, d, "mailto").json()
    assert decode_mailto(m["url"]) == (EMAIL, d["subject"], d["body"]) and m["opened_count"] == 2 and m["warning"] == "You opened this 2 times. Send it only once."
    t = hand(api, d, "text").json()
    assert t["url"] is None and t["text"].startswith("To: " + EMAIL) and "NOT SENT" in t["text"]
    st = get(api, d)
    assert st["handoff"]["opened"] == {"gmail": 1, "mailto": 1, "text": 1} and st["handoff"]["outcome"] == "handed_off" and "cannot see whether it was sent" in st["handoff"]["outcome_text"]
    assert st["sent"] is False
    tl = [e["text"] for e in api.get(J(jid, "/timeline"), headers=H()).json()["items"]]
    assert any("opened in Gmail for sending from a person's own mailbox (not sent by the system)" in t for t in tl)
    assert any("opened in a mail app" in t for t in tl)


def test_no_link_unless_the_approval_is_still_valid(env, world):
    api, jid, c = world
    d = draft(api, jid)
    assert hand(api, d).json()["error"] == "not_handoffable", "not approved"
    assert approve(api, d).status_code == 201
    api.patch(f"/v1/tenants/{TA}/clients/{CID}", headers=H(), json={"contact_email": "new@fenwick-bakery.example.test"})
    r = hand(api, d)
    assert r.status_code == 409 and "the_client_contact_address_changed" in r.json()["reasons"], "the contact address changed"
    assert get(api, d)["handoff"]["options"] is None, "a stale approval offers no buttons"
    api.patch(f"/v1/tenants/{TA}/clients/{CID}", headers=H(), json={"contact_email": EMAIL})
    d2 = draft(api, jid); assert approve(api, d2).status_code == 201
    d3 = api.post(D(d2["id"], "/versions"), headers=H(), json={"version": d2["version"], "subject": d2["subject"], "body": d2["body"] + "\nThanks."}).json()
    assert "a_newer_draft_version_exists" in hand(api, d2).json()["reasons"], "an edit after approval"
    assert approve(api, d3, "admin").status_code == 201 and hand(api, d3).status_code == 201
    mid = next(m["membership_id"] for m in api.get(f"/v1/tenants/{TA}/members", headers=H("admin")).json()["items"] if m["email"].startswith("admin@") and m["revoked_at"] is None)
    assert api.post(f"/v1/tenants/{TA}/members/{mid}/revoke", headers=H("admin")).status_code == 200
    assert "the_approver_is_no_longer_a_reviewer_or_admin" in hand(api, d3).json()["reasons"], "the approver lost their role"
    d4 = draft(api, jid); assert approve(api, d4).status_code == 201
    api.post(J(jid, "/uploads"), params={"filename": "late.pdf"}, headers=H(), content=X.text_pdf([["late"]]))
    assert "the_checklist_changed_since_approval" in hand(api, d4).json()["reasons"], "a document arrived"


def test_roles_and_other_practices(world):
    api, jid, c = world
    d = approved(api, jid)
    assert hand(api, d, who="readonly").status_code == 403
    assert hand(api, d, who="admin", mfa=False).status_code == 403
    assert hand(api, d, who="admin", practice="brindle").status_code == 404
    assert api.post(f"/v1/tenants/{TB}/drafts/{d['id']}/handoffs", headers=H("admin", "brindle"), json={"kind": "gmail"}).status_code == 404
    assert api.post(D(d["id"], "/handoffs"), headers=H(), json={"kind": "sms"}).status_code == 422
    assert hand(api, d).status_code == 201
    assert report(api, d, "sent_unchanged", who="readonly").status_code == 403
    assert api.post(f"/v1/tenants/{TB}/drafts/{d['id']}/send-report", headers=H("admin", "brindle"), json={"kind": "sent_unchanged"}).status_code == 404


def test_a_hostile_subject_or_body_cannot_add_a_recipient_or_header(world):
    api, jid, c = world
    d = draft(api, jid)
    subject, body = "Docs & more?bcc=thief@evil.example#x", d["body"] + "\n%0D%0ABcc: thief@evil.example\n&cc=thief@evil.example"
    d2 = api.post(D(d["id"], "/versions"), headers=H(), json={"version": 1, "subject": subject, "body": body}).json()
    assert approve(api, d2).status_code == 201
    assert decode_gmail(hand(api, d2, "gmail").json()["url"]) == (EMAIL, subject, body)
    assert decode_mailto(hand(api, d2, "mailto").json()["url"]) == (EMAIL, subject, body)


def test_a_long_message_falls_back_to_copy_text(world):
    api, jid, c = world
    d = draft(api, jid)
    d2 = api.post(D(d["id"], "/versions"), headers=H(), json={"version": 1, "subject": d["subject"], "body": d["body"] + "\n" + "é" * 2000}).json()
    assert approve(api, d2).status_code == 201
    opts = get(api, d2)["handoff"]["options"]
    assert not opts["gmail"]["available"] and not opts["mailto"]["available"] and opts["text"]["available"] and "Copy text" in opts["gmail"]["text"]
    r = hand(api, d2, "gmail")
    assert r.status_code == 409 and r.json()["error"] == "no_link" and r.json()["reason"] == "too_long_for_a_gmail_link"
    assert hand(api, d2, "text").status_code == 201


# ============================================================================================ what staff say happened
def test_a_send_is_reported_once_and_corrected_at_most_once_with_a_note(world):
    api, jid, c = world
    d = approved(api, jid)
    assert report(api, d, "sent_unchanged").json()["error"] == "not_handed_off"
    assert hand(api, d).status_code == 201
    assert report(api, d, "sent_changed").status_code == 422, "sent with changes needs a note"
    r = report(api, d, "sent_unchanged")
    assert r.status_code == 201 and r.json()["handoff"]["outcome"] == "sent_unchanged" and "reported by staff" in r.json()["handoff"]["outcome_text"]
    assert report(api, d, "not_sent").json()["error"] == "correction_needs_a_note"
    r = report(api, d, "sent_changed", "I fixed a typo before sending")
    assert r.status_code == 201 and r.json()["handoff"]["outcome"] == "sent_changed" and [x["seq"] for x in r.json()["handoff"]["reports"]] == [1, 2]
    assert report(api, d, "not_sent", "changed my mind").json()["error"] == "already_reported"
    tl = [e["text"] for e in api.get(J(jid, "/timeline"), headers=H()).json()["items"]]
    assert any("reported sent unchanged" in t for t in tl) and any("reported sent with changes (correction): I fixed a typo" in t for t in tl)
    st = get(api, d)
    assert st["status"] == "approved" and st["sent"] is False, "a report is what staff say; the system never claims to have sent it"


def test_a_report_is_still_allowed_after_the_approval_goes_stale(world):
    api, jid, c = world
    d = approved(api, jid)
    assert hand(api, d).status_code == 201
    api.post(J(jid, "/uploads"), params={"filename": "late.pdf"}, headers=H(), content=X.text_pdf([["late"]]))
    assert get(api, d)["status"] == "approval_stale"
    assert report(api, d, "sent_unchanged").status_code == 201, "they may already have sent it"


# ============================================================================================ R47: not delivered
def test_a_reported_bounce_fails_the_chase_and_flags_the_job_until_a_new_chase(world):
    api, jid, c = world
    d = approved(api, jid)
    assert hand(api, d).status_code == 201 and report(api, d, "sent_unchanged").status_code == 201
    assert report(api, d, "not_delivered").status_code == 422, "a bounce needs a note"
    r = report(api, d, "not_delivered", "mailer-daemon: address not found")
    assert r.status_code == 201 and r.json()["handoff"]["outcome"] == "not_delivered" and r.json()["handoff"]["outcome_text"].startswith("Failed: not delivered")
    assert report(api, d, "not_delivered", "again").json()["error"] == "already_reported"
    j = job(api, jid)
    assert j["delivery"]["not_delivered"] is True and "Not retried" in j["delivery"]["text"] and "address not found" in j["delivery"]["text"]
    b = api.get(f"/v1/tenants/{TA}/board", params={"view": "not_delivered"}, headers=H()).json()["items"]
    assert [x["id"] for x in b] == [jid] and b[0]["latest_draft"]["handoff"] == "not_delivered"
    assert api.get(J(jid, "/send-intents"), headers=H()).json()["items"] == [], "nothing is retried or queued"
    d2 = draft(api, jid); assert approve(api, d2).status_code == 201
    assert job(api, jid)["delivery"]["not_delivered"] is True, "a new draft alone does not clear it: a new chase must go out"
    assert hand(api, d2).status_code == 201
    assert job(api, jid)["delivery"]["not_delivered"] is False and api.get(f"/v1/tenants/{TA}/board", params={"view": "not_delivered"}, headers=H()).json()["items"] == []


def test_a_bounce_on_the_test_transport_fails_the_chase_and_is_not_retried(env, world, on, mail):
    api, jid, c = world
    allow(api); d = approved(api, jid)
    iid = intend(api, d).json()["id"]
    assert drain(env, on) == ["accepted"]
    mid = api.get(f"/v1/tenants/{TA}/send-intents/{iid}", headers=H()).json()["provider_message_id"]
    assert emit(api, SECRET, "bounced", mid).json()["outcome"] == "applied"
    st = api.get(f"/v1/tenants/{TA}/send-intents/{iid}", headers=H()).json()
    assert st["state"] == "bounced" and st["chase_failed"] is True and "will not be retried" in st["state_text"]
    assert job(api, jid)["delivery"]["not_delivered"] is True
    assert drain(env, on) == [] and len(mail.messages) == 1, "no automatic retry"


# ============================================================================================ one message per approval
def test_a_hand_off_and_a_system_send_exclude_each_other(env, world, on, mail):
    api, jid, c = world
    allow(api); d = approved(api, jid)
    assert hand(api, d).status_code == 201
    r = intend(api, d)
    assert r.status_code == 409 and r.json()["error"] == "handed_off"
    d2 = draft(api, jid); assert approve(api, d2).status_code == 201
    assert intend(api, d2).status_code == 201
    assert hand(api, d2).json()["error"] == "already_sent_by_system" and get(api, d2)["handoff"]["options"] is None
    assert api.get(D(d2["id"], "/export"), headers=H()).json()["error"] == "already_sent_by_system"
    d3 = draft(api, jid); assert approve(api, d3).status_code == 201
    assert api.get(D(d3["id"], "/export"), headers=H()).status_code == 200
    assert intend(api, d3).json()["error"] == "handed_off", "an exported approval is a hand-off too (decision D3)"


# ============================================================================================ R44: four-eyes
def test_four_eyes_is_off_by_default_and_a_single_approver_suffices(world):
    api, jid, c = world
    p = api.get(POL, headers=H()).json()
    assert p["four_eyes"] is False and p["version"] == 0
    d = draft(api, jid)
    assert approve(api, d, "reviewer").status_code == 201, "the author approves their own draft by default"
    assert get(api, d)["four_eyes"] is False


def test_with_four_eyes_on_the_author_cannot_approve_and_a_colleague_can(world):
    api, jid, c = world
    assert four_eyes(api, True).status_code == 200
    d = draft(api, jid)                                                             # written by the reviewer
    r = approve(api, d, "reviewer")
    assert r.status_code == 403 and r.json()["error"] == "four_eyes_required"
    a = approve(api, d, "admin")
    assert a.status_code == 201 and a.json()["status"] == "approved" and a.json()["four_eyes"] is True
    assert hand(api, d).status_code == 201, "the author may still send what a colleague approved"
    d2 = api.post(D(d["id"], "/versions"), headers=H("admin"), json={"version": d["version"], "subject": d["subject"], "body": d["body"] + "\nThanks."}).json()
    assert approve(api, d2, "admin").json()["error"] == "four_eyes_required", "the author of a version is whoever wrote that version"
    assert approve(api, d2, "reviewer").status_code == 201


def test_switching_four_eyes_on_makes_an_authors_earlier_approval_stale_for_good(world):
    api, jid, c = world
    d = draft(api, jid); assert approve(api, d, "reviewer").status_code == 201
    assert four_eyes(api, True).status_code == 200
    st = get(api, d)
    assert st["status"] == "approval_stale" and st["stale_reasons"] == ["four_eyes_now_required"] and "second person" in st["stale_text"][0]
    assert hand(api, d).status_code == 409 and api.get(D(d["id"], "/export"), headers=H()).status_code == 409
    assert four_eyes(api, False).status_code == 200
    assert get(api, d)["status"] == "approval_stale", "switching it off again does not revive the old approval"
    d2 = draft(api, jid)
    assert approve(api, d2, "reviewer").status_code == 201 and get(api, d2)["status"] == "approved", "with it off, a single approver is fine again"


def test_only_an_admin_with_mfa_changes_four_eyes_and_it_is_audited(env, world):
    api, jid, c = world
    body = {"four_eyes": True, "reason": "practice policy for chase approval", "version": 0}
    assert api.put(POL, headers=H("reviewer"), json=body).status_code == 403
    assert api.put(POL, headers=H("admin", mfa=False), json=body).status_code == 403
    assert api.put(POL, headers=H("admin", "brindle"), json=body).status_code == 404
    assert api.put(POL, headers=H("admin"), json={**body, "four_eyes": "yes"}).status_code == 422
    r = api.put(POL, headers=H("admin"), json=body)
    assert r.status_code == 200 and r.json()["four_eyes"] is True and r.json()["version"] == 1 and r.json()["last_enabled_at"]
    assert api.put(POL, headers=H("admin"), json=body).status_code == 409, "the version you loaded"
    ev = db(env, "SELECT action FROM mda.audit_events WHERE entity_type = 'tenant_approval_policy'", actor=seed.user_id(A, "admin"), tenant=TA)
    assert ev[0] == "rows" and len(ev[1]) == 1, ev
    assert api.get(f"/v1/tenants/{TB}/approval-policy", headers=H("admin", "brindle")).json()["four_eyes"] is False, "per practice"
