"""The checklist over HTTP, on real uploads that went through intake and extraction (loopback fake provider): assigning a template, answering
questions, the practice's acceptance policy, people's links and decisions with a version check, template upgrades that keep only decisions on
identical items, and the usual boundaries (roles, other practices, malformed requests). Part of: make test-checklist."""
import copy
import pytest
import intake_fixtures as X
import mda_support as M
from fake_provider import FakeProvider
from mdb import seed
from requirements import template as T
from test_checklist_db import publish
from test_extraction_worker import approve, policy
from test_isolation import TA, TB, A, B

H = lambda who="reviewer", practice="alder", **kw: M.bearer(seed.user_id(practice, who), **kw)
CID = seed.client_id(A, seed.CLIENTS[0][1])
CLIENT_NAME = f"{seed.CLIENTS[0][0]} [alder]"


@pytest.fixture
def fake():
    with FakeProvider() as f: yield f


@pytest.fixture
def world(env, fake):
    publish(env)
    policy(env, [approve(env)])
    api = env.client()
    r = api.post(f"/v1/tenants/{TA}/jobs", headers=H(), json={"client_id": str(CID), "title": "VAT Q1 2026", "period_start": "2026-01-01", "period_end": "2026-03-31", "status": "open"})
    assert r.status_code == 201, r.text
    assert api.post(f"/v1/tenants/{TA}/clients/{CID}/aliases", headers=H("admin"), json={"alias": "Fenwick Bakery Ltd"}).status_code == 201
    return api, r.json()["id"]


def J(jid, tail=""): return f"/v1/tenants/{TA}/jobs/{jid}" + tail


def vat_id(api):
    return next(t["id"] for t in api.get(f"/v1/tenants/{TA}/requirement-templates", headers=H()).json()["items"] if t["builtin"] and t["key"] == "vat_quarterly")


def upload(env, api, jid, lines, name):
    r = api.post(f"/v1/tenants/{TA}/jobs/{jid}/uploads", params={"filename": name}, headers=H(), content=X.text_pdf([lines]))
    assert r.status_code == 202, r.text
    return r.json()["id"]


def process(env, fake):
    env.drain(); env.drain_extraction(fake.url)


def item(c, key): return next(i for i in c["items"] if i["key"] == key)


STATEMENT = ["NORTHGATE BANK PLC", "Statement date: 31 March 2026", "Billed to: Fenwick Bakery Ltd", "Statement period: 1 January 2026 to 31 March 2026", "Balance: £1,000.00"]
INVOICE = ["ACME SUPPLIES LTD", "Invoice date: 14 February 2026", "Billed to: Fenwick Bakery Ltd", "Total due: £120.00", "VAT number: GB123456789"]
OLD_INVOICE = ["ACME SUPPLIES LTD", "Invoice date: 14 December 2025", "Billed to: Fenwick Bakery Ltd", "Total due: £80.00"]


def ready(env, api, fake, jid, answers=True, assign=True):
    if assign:
        r = api.put(J(jid, "/checklist"), headers=H(), json={"template_id": vat_id(api)})
        assert r.status_code == 200, r.text
        c = r.json()
    else: c = api.get(J(jid, "/requirements"), headers=H()).json()
    if answers:
        for k, v in (("bank_accounts", ["Main current account"]), ("issued_credit_notes", False), ("vat_scheme", "standard")):
            r = api.post(J(jid, "/requirements/facts"), headers=H(), json={"key": k, "value": v, "checklist_version": c["checklist_version"]})
            assert r.status_code == 200, r.text
            c = r.json()
    return c


# ============================================================================================ the flow
def test_from_uploads_to_a_precise_checklist(env, fake, world):
    api, jid = world
    assert api.get(J(jid, "/requirements"), headers=H()).json()["error"] == "no_template_assigned"
    c = ready(env, api, fake, jid, answers=False)
    assert {q["fact"] for q in c["questions"]} == {"bank_accounts", "issued_credit_notes", "vat_scheme"}
    assert item(c, "credit_notes")["state"] == "unclear" and c["template"]["supported_for_pilot"] is True and c["snapshot"]["id"]
    c = ready(env, api, fake, jid, assign=False)
    assert c["questions"] == [] and item(c, "credit_notes")["state"] == "not_applicable"
    upload(env, api, jid, STATEMENT, "statement.pdf"); upload(env, api, jid, INVOICE, "invoice.pdf"); upload(env, api, jid, OLD_INVOICE, "old.pdf")
    pend = api.get(J(jid, "/requirements"), headers=H()).json()
    assert item(pend, "sales_invoices")["state"] == "unclear" and "documents_still_being_read" in item(pend, "sales_invoices")["reasons"], "receipt is not a chase"
    process(env, fake)
    c = api.get(J(jid, "/requirements"), headers=H()).json()
    bank = item(c, "bank_statements@main_current_account")
    assert bank["state"] == "unclear" and bank["candidates"][0]["problems"] == ["awaiting_review"], "the default policy: a person accepts"
    # an admin turns on automatic acceptance (MFA required for admins), with a reason
    r = api.put(f"/v1/tenants/{TA}/checklist-policy", headers=H("admin"), json={"auto_accept": True, "reason": "synthetic demo practice"})
    assert r.status_code == 200, r.text
    c = api.get(J(jid, "/requirements"), headers=H()).json()
    assert item(c, "bank_statements@main_current_account")["state"] == "complete"
    pi = item(c, "purchase_invoices")
    assert pi["state"] == "unclear" and [e["filename"] for e in pi["evidence"]] == ["invoice.pdf"] and "awaiting_set_confirmation" in pi["reasons"]
    assert {x["filename"]: x["problems"] for x in pi["candidates"]} == {"old.pdf": ["outside_period"]}
    assert item(c, "sales_invoices")["state"] == "missing" and "1 January 2026 and 31 March 2026" in item(c, "sales_invoices")["request"]
    # the practitioner confirms the set
    r = api.post(J(jid, "/requirements/decisions"), headers=H(), json={"item_key": "purchase_invoices", "action": "confirm_set_complete", "reason": "client confirmed these are all", "checklist_version": c["checklist_version"]})
    assert r.status_code == 200, r.text
    c2 = r.json()
    assert item(c2, "purchase_invoices")["state"] == "complete" and c2["checklist_version"] != c["checklist_version"]
    h = api.get(J(jid, "/requirements/history"), headers=H()).json()
    assert [d["action"] for d in h["decisions"]] == ["confirm_set_complete"] and len(h["facts"]) == 3 and len(h["snapshots"]) >= 3
    snap = api.get(f"/v1/tenants/{TA}/checklist-snapshots/{c2['snapshot']['id']}", headers=H("readonly")).json()
    assert snap["inputs_sha256"] == c2["checklist_version"] and snap["result"]["summary"] == c2["summary"]


def test_a_stale_checklist_version_is_a_conflict(env, fake, world):
    api, jid = world
    c = ready(env, api, fake, jid)
    old = c["checklist_version"]
    r = api.post(J(jid, "/requirements/facts"), headers=H(), json={"key": "vat_scheme", "value": "cash_accounting", "checklist_version": old})
    assert r.status_code == 200 and r.json()["checklist_version"] != old, "an answer is an input: it moves the version"
    assert api.post(J(jid, "/requirements/facts"), headers=H(), json={"key": "vat_scheme", "value": "standard", "checklist_version": old}).status_code == 409
    old = r.json()["checklist_version"]
    r = api.post(J(jid, "/requirements/decisions"), headers=H(), json={"item_key": "sales_invoices", "action": "waive", "reason": "no sales", "checklist_version": old})
    assert r.status_code == 200
    r = api.post(J(jid, "/requirements/decisions"), headers=H(), json={"item_key": "purchase_invoices", "action": "waive", "reason": "no purchases", "checklist_version": old})
    assert r.status_code == 409 and r.json()["error"] == "version_conflict"


def test_people_accept_and_reject_documents_and_the_latest_word_wins(env, fake, world):
    api, jid = world
    c = ready(env, api, fake, jid)
    sid = upload(env, api, jid, STATEMENT, "statement.pdf")
    process(env, fake)
    c = api.get(J(jid, "/requirements"), headers=H()).json()
    key = "bank_statements@main_current_account"
    r = api.post(J(jid, "/requirements/links"), headers=H(), json={"item_key": key, "upload_id": sid, "action": "accept", "reason": "checked the dates", "checklist_version": c["checklist_version"]})
    assert r.status_code == 200 and item(r.json(), key)["state"] == "complete" and item(r.json(), key)["evidence"][0]["by"] == "person"
    r = api.post(J(jid, "/requirements/links"), headers=H(), json={"item_key": key, "upload_id": sid, "action": "reject", "reason": "wrong account after all", "checklist_version": r.json()["checklist_version"]})
    assert r.status_code == 200 and item(r.json(), key)["state"] == "missing" and item(r.json(), key)["rejected"] == [sid]


def test_requests_that_make_no_sense_are_refused_with_a_reason(env, fake, world):
    api, jid = world
    c = ready(env, api, fake, jid)
    v = c["checklist_version"]
    assert api.post(J(jid, "/requirements/decisions"), headers=H(), json={"item_key": "sales_invoices", "action": "confirm_set_complete", "reason": "x" * 5, "checklist_version": v}).json()["error"] == "nothing_accepted"
    assert api.post(J(jid, "/requirements/decisions"), headers=H(), json={"item_key": "bank_statements@main_current_account", "action": "confirm_set_complete", "reason": "x" * 5, "checklist_version": v}).json()["error"] == "not_a_set"
    assert api.post(J(jid, "/requirements/decisions"), headers=H(), json={"item_key": "made_up", "action": "waive", "reason": "x" * 5, "checklist_version": v}).json()["error"] == "unknown_item"
    assert api.post(J(jid, "/requirements/decisions"), headers=H(), json={"item_key": "bank_statements@savings", "action": "waive", "reason": "x" * 5, "checklist_version": v}).json()["error"] == "unknown_item"
    assert api.post(J(jid, "/requirements/facts"), headers=H(), json={"key": "vat_scheme", "value": "invented", "checklist_version": v}).json()["error"] == "invalid_answer"
    assert api.post(J(jid, "/requirements/facts"), headers=H(), json={"key": "favourite_colour", "value": "red", "checklist_version": v}).json()["error"] == "unknown_question"
    assert api.post(J(jid, "/requirements/facts"), headers=H(), json={"key": "issued_credit_notes", "value": 1, "checklist_version": v}).status_code == 422
    assert api.post(J(jid, "/requirements/decisions"), headers=H(), json={"item_key": "sales_invoices", "action": "waive", "reason": " ", "checklist_version": v}).status_code == 422
    assert api.post(J(jid, "/requirements/decisions"), headers=H(), json={"item_key": "sales_invoices", "action": "waive", "reason": "ok reason", "checklist_version": v, "extra": 1}).status_code == 422


def test_roles_and_other_practices(env, fake, world):
    api, jid = world
    c = ready(env, api, fake, jid)
    ro = api.get(J(jid, "/requirements"), headers=H("readonly"))
    assert ro.status_code == 200 and ro.json()["checklist_version"] == c["checklist_version"]
    body = {"item_key": "sales_invoices", "action": "waive", "reason": "no sales", "checklist_version": c["checklist_version"]}
    assert api.post(J(jid, "/requirements/decisions"), headers=H("readonly"), json=body).status_code == 403
    assert api.put(f"/v1/tenants/{TA}/checklist-policy", headers=H("reviewer"), json={"auto_accept": True, "reason": "try"}).status_code == 403
    assert api.put(f"/v1/tenants/{TA}/checklist-policy", headers=H("admin", mfa=False), json={"auto_accept": True, "reason": "try"}).status_code == 403
    for path in ("/requirements", "/requirements/history"):
        assert api.get(J(jid, path), headers=H("admin", "brindle")).status_code == 404
        assert api.get(f"/v1/tenants/{TB}/jobs/{jid}{path}", headers=H("admin", "brindle")).status_code == 404
    assert api.post(f"/v1/tenants/{TB}/jobs/{jid}/requirements/decisions", headers=H("admin", "brindle"), json=body).status_code == 404
    assert api.post(J(jid, "/requirements/decisions"), headers=H("revoked"), json=body).status_code in (401, 403, 404)
    assert api.get(J(jid, "/requirements")).status_code == 401


def test_a_template_upgrade_keeps_decisions_only_on_identical_items(env, fake, world):
    api, jid = world
    c = ready(env, api, fake, jid)
    for k in ("sales_invoices", "purchase_invoices"):
        c = api.post(J(jid, "/requirements/decisions"), headers=H(), json={"item_key": k, "action": "waive", "reason": "nothing this quarter", "checklist_version": c["checklist_version"]}).json()
    d = copy.deepcopy(T.builtins()["vat_quarterly"].content)
    d["items"][0]["label"] = "Every sales invoice the business issued in the quarter"
    r = api.post(f"/v1/tenants/{TA}/requirement-templates", headers=H("admin"), json={"content": d, "based_on": vat_id(api)})
    assert r.status_code == 201 and r.json()["version"] == 1 and r.json()["builtin"] is False
    new_id = r.json()["id"]
    assert api.put(J(jid, "/checklist"), headers=H(), json={"template_id": new_id}).json()["error"] == "version_conflict", "an assignment needs the version you saw"
    r = api.put(J(jid, "/checklist"), headers=H(), json={"template_id": new_id, "version": c["checklist"]["version"]})
    assert r.status_code == 200, r.text
    u = r.json()
    assert item(u, "sales_invoices")["state"] == "missing" and item(u, "purchase_invoices")["state"] == "waived"
    assert any(n["code"] == "decision_from_other_item_version_not_applied" and n["item"] == "sales_invoices" for n in u["notices"])
    assert u["checklist"]["template_id"] == new_id and u["checklist"]["version"] == 2
    assert api.get(f"/v1/tenants/{TB}/requirement-templates/{new_id}", headers=H("admin", "brindle")).status_code == 404


def test_a_bad_template_is_refused_with_every_problem_listed(env, world):
    api, _ = world
    d = copy.deepcopy(T.builtins()["vat_quarterly"].content)
    d["items"][1]["label"] = "Purchase invoices (VAT cannot be reclaimed without them)"; d["items"][0]["doc_types"] = ["vat_return"]
    r = api.post(f"/v1/tenants/{TA}/requirement-templates", headers=H("admin"), json={"content": d})
    assert r.status_code == 422 and len(r.json()["problems"]) >= 2
    d2 = copy.deepcopy(T.builtins()["vat_quarterly"].content); d2["practitioner_reviewed"] = True
    assert api.post(f"/v1/tenants/{TA}/requirement-templates", headers=H("admin"), json={"content": d2}).status_code == 422
    assert api.post(f"/v1/tenants/{TA}/requirement-templates", headers=H("reviewer"), json={"content": T.builtins()["vat_quarterly"].content}).status_code == 403


def test_aliases_let_a_trading_name_match_and_revoking_one_takes_effect(env, fake, world):
    api, jid = world
    c = ready(env, api, fake, jid)
    api.put(f"/v1/tenants/{TA}/checklist-policy", headers=H("admin"), json={"auto_accept": True, "reason": "synthetic demo practice"})
    upload(env, api, jid, ["ACME SUPPLIES LTD", "Invoice date: 14 February 2026", "Billed to: Fenwick Bakes", "Total due: £12.00"], "inv.pdf")
    process(env, fake)
    c = api.get(J(jid, "/requirements"), headers=H()).json()
    assert item(c, "purchase_invoices")["candidates"][0]["problems"] == ["possible_wrong_client"]
    assert api.post(f"/v1/tenants/{TA}/clients/{CID}/aliases", headers=H("reviewer"), json={"alias": "Fenwick Bakes"}).status_code == 403
    a = api.post(f"/v1/tenants/{TA}/clients/{CID}/aliases", headers=H("admin"), json={"alias": "Fenwick Bakes"})
    assert a.status_code == 201
    c = api.get(J(jid, "/requirements"), headers=H()).json()
    assert [e["filename"] for e in item(c, "purchase_invoices")["evidence"]] == ["inv.pdf"]
    assert api.post(f"/v1/tenants/{TA}/clients/{CID}/aliases/{a.json()['id']}/revoke", headers=H("admin")).status_code == 200
    c = api.get(J(jid, "/requirements"), headers=H()).json()
    assert item(c, "purchase_invoices")["evidence"] == []


def test_manual_items_are_added_with_a_reason(env, fake, world):
    api, jid = world
    c = ready(env, api, fake, jid)
    r = api.post(J(jid, "/requirements/manual-items"), headers=H(), json={"key": "van", "label": "Van finance agreement", "request": "the finance agreement for the van",
                                                                          "reason": "partner asked", "checklist_version": c["checklist_version"]})
    assert r.status_code == 200 and item(r.json(), "manual_van")["state"] == "missing"
    assert api.post(J(jid, "/requirements/manual-items"), headers=H(), json={"key": "x", "label": "Bad {request}", "request": "send {secret}", "reason": "r" * 3,
                                                                             "checklist_version": r.json()["checklist_version"]}).status_code == 422
