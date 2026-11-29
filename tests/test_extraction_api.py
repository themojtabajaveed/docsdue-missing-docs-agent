"""Extraction over HTTP for staff: reading a result with its evidence, the attempts and (admins only) raw replies, reviewing with a version check,
retrying, the tenant policy; and the operator's approve-config, which accepts only eval evidence that matches the config exactly.
Part of: make test-extraction."""
import hashlib, json, uuid
import pytest
import intake_fixtures as X
import mda_support as M
from extraction import ops, prompt
from fake_provider import FakeProvider
from mdb import seed, session as S
from test_extraction_worker import INVOICE, OP, approve, policy, send
from test_isolation import db, TA, TB, A

H = lambda who="reviewer", practice="alder": M.bearer(seed.user_id(practice, who))
D = lambda uid, tail="extraction", t=TA: f"/v1/tenants/{t}/documents/{uid}/{tail}"


@pytest.fixture
def api(env): return env.client()


@pytest.fixture
def fake():
    with FakeProvider() as f: yield f


@pytest.fixture
def ready(env):
    cid = approve(env); policy(env, [cid]); return cid


def extracted(env, api, fake, doc=None):
    uid = send(env, api, doc or X.text_pdf(INVOICE))
    env.drain_extraction(fake.url)
    return uid


# ============================================================================================ reading
def test_a_result_shows_each_value_with_its_evidence_and_what_it_means(env, api, fake, ready):
    uid = extracted(env, api, fake)
    r = api.get(D(uid), headers=H("readonly"))
    assert r.status_code == 200
    b = r.json()
    assert b["state"] == "extracted" and b["version"] == 2 and b["doc_type"] == "purchase_invoice" and b["model"] == {"provider": "gemini", "model_id": "gemini-3.5-flash-lite",
                                                                                                                     "prompt_version": "v3", "schema_version": 3}
    f = {x["name"]: x for x in b["fields"]}
    assert f["total"]["value_amount"] == "1234.50" and f["total"]["currency"] == "GBP" and f["total"]["original_text"] == "£1,234.50" and f["total"]["evidence_verified"]
    assert f["document_date"]["value_date"] == "2026-02-13" and f["document_date"]["quote"] == "Invoice date: 13/02/2026"
    assert b["attempts"] == {"ok": 1} and "confidence is not used" in b["note"] and "checked against the document's own text" in b["message"]


def test_a_pending_document_says_so(env, api, ready):
    uid = send(env, api, X.text_pdf(INVOICE))
    b = api.get(D(uid), headers=H()).json()
    assert b["state"] == "pending" and b["fields"] == [] and b["model"] is None


def test_attempts_are_visible_and_raw_replies_only_to_admins(env, api, fake, ready):
    uid = extracted(env, api, fake)
    items = api.get(D(uid, "extraction/attempts"), headers=H("readonly")).json()["items"]
    assert [(i["outcome"], i["model_id"]) for i in items] == [("ok", "gemini-3.5-flash-lite")] and "raw_reply" not in items[0]
    assert api.get(D(uid, "extraction/attempts"), params={"include_raw": "true"}, headers=H("reviewer")).status_code == 403
    raw = api.get(D(uid, "extraction/attempts"), params={"include_raw": "true"}, headers=H("admin")).json()["items"][0]["raw_reply"]
    assert json.loads(raw)["doc_type"] == "purchase_invoice"


def test_another_practice_gets_not_found_everywhere(env, api, fake, ready):
    uid = extracted(env, api, fake)
    other = H("admin", "brindle")
    for method, path, body in (("get", D(uid), None), ("get", D(uid, "extraction/attempts"), None), ("get", D(uid, "reviews"), None),
                               ("post", D(uid, "reviews"), {"version": 2, "changes": [{"field": "total", "action": "confirm"}], "reason": "looks fine"}),
                               ("post", D(uid, "extraction/retry"), None), ("get", D(uid, t=TB), None), ("post", D(uid, "reviews", t=TB),
                               {"version": 2, "changes": [{"field": "total", "action": "confirm"}], "reason": "looks fine"})):
        r = getattr(api, method)(path, headers=other, **({"json": body} if body else {}))
        assert r.status_code == 404, (method, path, r.status_code)


# ============================================================================================ review
def needs_review(env, api, fake):
    return extracted(env, api, fake, X.text_pdf([["ACME SUPPLIES LTD", "Invoice date: 03/02/2026", "Total due: £10.00"]]))


def test_a_reviewer_resolves_an_ambiguous_date_with_a_reason(env, api, fake, ready):
    uid = needs_review(env, api, fake)
    b = api.get(D(uid), headers=H()).json()
    assert b["state"] == "needs_review"
    r = api.post(D(uid, "reviews"), headers=H(), json={"version": b["version"], "reason": "the supplier writes dates day first",
                                                       "changes": [{"field": "document_date", "action": "correct", "date": "2026-02-03"}]})
    assert r.status_code == 200 and r.json() == {"version": 3, "state": "reviewed"}
    f = {x["name"]: x for x in api.get(D(uid), headers=H()).json()["fields"]}["document_date"]
    assert (f["status"], f["source"], f["value_date"], f["original_text"]) == ("corrected", "reviewer", "2026-02-03", "03/02/2026")
    h = api.get(D(uid, "reviews"), headers=H("readonly")).json()["items"]
    assert [(x["field"], x["action"], x["reason"], x["result_version"]) for x in h] == [("document_date", "correct", "the supplier writes dates day first", 2)]


def test_a_stale_review_is_a_conflict_not_a_silent_overwrite(env, api, fake, ready):
    uid = needs_review(env, api, fake)
    body = {"version": 2, "reason": "checked", "changes": [{"field": "total", "action": "confirm"}]}
    assert api.post(D(uid, "reviews"), headers=H(), json=body).status_code == 200
    r = api.post(D(uid, "reviews"), headers=H("admin"), json={**body, "changes": [{"field": "total", "action": "correct", "amount": "1.00", "currency": "GBP"}]})
    assert r.status_code == 409 and r.json()["error"] == "version_conflict"


@pytest.mark.parametrize("body", [
    {"version": 2, "reason": "checked", "changes": [{"field": "total", "action": "correct", "amount": 10.5, "currency": "GBP"}]},
    {"version": 2, "reason": "checked", "changes": [{"field": "total", "action": "correct", "amount": "10.50"}]},
    {"version": 2, "reason": "checked", "changes": [{"field": "total", "action": "confirm", "amount": "10.50"}]},
    {"version": 2, "reason": "checked", "changes": [{"field": "document_date", "action": "correct", "text": "x"}]},
    {"version": 2, "reason": "checked", "changes": [{"field": "recipient_email", "action": "correct", "text": "x@evil.test"}]},
    {"version": 2, "reason": "checked", "changes": [{"field": "total", "action": "approve"}]},
    {"version": 2, "reason": "checked", "changes": []},
    {"version": 2, "reason": "", "changes": [{"field": "total", "action": "confirm"}]},
    {"version": 2, "changes": [{"field": "total", "action": "confirm"}]},
    {"version": 2, "reason": "checked", "changes": [{"field": "total", "action": "confirm"}], "approve_document": True},
])
def test_malformed_reviews_are_refused_before_any_change(env, api, fake, ready, body):
    uid = needs_review(env, api, fake)
    assert api.post(D(uid, "reviews"), headers=H(), json=body).status_code == 422
    assert api.get(D(uid), headers=H()).json()["version"] == 2


def test_read_only_members_cannot_review_or_retry(env, api, fake, ready):
    uid = needs_review(env, api, fake)
    assert api.post(D(uid, "reviews"), headers=H("readonly"), json={"version": 2, "reason": "x y z", "changes": [{"field": "total", "action": "confirm"}]}).status_code == 403
    assert api.post(D(uid, "extraction/retry"), headers=H("readonly")).status_code == 403


def test_reviewing_a_pending_document_is_refused(env, api, ready):
    uid = send(env, api, X.text_pdf(INVOICE))
    r = api.post(D(uid, "reviews"), headers=H(), json={"version": 1, "reason": "too early", "changes": [{"field": "total", "action": "confirm"}]})
    assert r.status_code == 409 and r.json()["error"] == "invalid_state"


# ============================================================================================ retry
def test_retry_only_after_a_failure(env, api, fake, ready):
    uid = extracted(env, api, fake)
    assert api.post(D(uid, "extraction/retry"), headers=H()).status_code == 409
    fake.script = [("status", 403, {}, {})]
    uid2 = extracted(env, api, fake, X.text_pdf([["OTHER LTD", "Total due: £5.00"]]))
    assert api.get(D(uid2), headers=H()).json()["state"] == "failed_recoverable"
    r = api.post(D(uid2, "extraction/retry"), headers=H())
    assert r.status_code == 202 and r.json()["state"] == "pending"


# ============================================================================================ the tenant policy
def test_admins_set_the_policy_from_approved_configs_with_a_version_check(env, api):
    cid = approve(env)
    g = api.get(f"/v1/tenants/{TA}/extraction-policy", headers=H("readonly")).json()
    assert g["policy"] is None and g["data_purpose"] == "synthetic" and [c["id"] for c in g["available_configs"]] == [str(cid)]
    url = f"/v1/tenants/{TA}/extraction-policy"
    assert api.put(url, headers=H("reviewer"), json={"config_ids": [str(cid)]}).status_code == 403
    r = api.put(url, headers=H("admin"), json={"config_ids": [str(cid)], "max_calls_per_tenant_day": 50})
    assert r.status_code == 200 and r.json()["version"] == 1 and r.json()["max_calls_per_tenant_day"] == 50
    assert api.put(url, headers=H("admin"), json={"config_ids": [str(cid)]}).status_code == 409, "changing an existing policy needs its version"
    assert api.put(url, headers=H("admin"), json={"config_ids": [str(cid)], "version": 1, "deadline_seconds": 30}).json()["version"] == 2


@pytest.mark.parametrize("body,status", [({"config_ids": []}, 422), ({"config_ids": ["CFG", "CFG"]}, 422), ({"config_ids": ["CFG"], "max_calls_per_document": 4}, 422),
                                         ({"config_ids": ["CFG"], "max_calls_per_tenant_day": 301}, 422), ({"config_ids": ["CFG"], "deadline_seconds": 5}, 422),
                                         ({"config_ids": ["UNKNOWN"]}, 422), ({"config_ids": ["CFG"], "providers": ["groq"]}, 422)])
def test_policies_are_bounded(env, api, body, status):
    cid = approve(env)
    body = json.loads(json.dumps(body).replace("CFG", str(cid)).replace("UNKNOWN", str(uuid.uuid4())))
    assert api.put(f"/v1/tenants/{TA}/extraction-policy", headers=H("admin"), json=body).status_code == status


def test_another_practices_policy_is_out_of_reach(env, api):
    cid = approve(env)
    assert api.put(f"/v1/tenants/{TA}/extraction-policy", headers=H("admin", "brindle"), json={"config_ids": [str(cid)]}).status_code == 404


# ============================================================================================ the operator's eval gate
def report(tmp_path, **over):
    meta = {"evidence_kind": "live", "dataset": {"name": "dev_v1", "split": "dev", "synthetic": True}, "final": False, "prompt": {"system_sha256": prompt.PROMPT_SHA256, "version": "v3"},
            "schema_version": 3, "provider_name": "gemini", "model_ids": "gemini-3.5-flash-lite", "run_id": "dev_v1__gemini-gemini-3.5-flash-lite__v3", "endpoint": "official"}
    for k, v in over.items():
        if v is None: meta.pop(k, None)
        else: meta[k] = v
    p = tmp_path / "report.json"; p.write_text(json.dumps({"meta": meta, "metrics": {}})); return p


def svc(env): return env.conn("mda_service")


def test_approve_config_records_the_exact_report_it_rests_on(env, tmp_path):
    p = report(tmp_path)
    c = svc(env)
    try: out = ops.approve_config(c, provider="gemini", model="gemini-3.5-flash-lite", key_env="GEMINI_API_KEY", supports_pdf=True, supports_images=True,
                                  report_path=p, approved_by="founder, approving run dev_v1__gemini-gemini-3.5-flash-lite__v3")
    finally: c.close()
    assert out["eval_report_sha256"] == hashlib.sha256(p.read_bytes()).hexdigest() and out["test_endpoint"] is False
    row = db(env, "SELECT eval_run_id, prompt_sha256, schema_version, created_by FROM mda.model_configs", **OP)[1]
    assert row == [("dev_v1__gemini-gemini-3.5-flash-lite__v3", prompt.PROMPT_SHA256, 3, str(S.SYSTEM_PRINCIPAL))]


@pytest.mark.parametrize("over,why", [
    ({"evidence_kind": "offline_baseline_not_ai"}, "not a live run"), ({"dataset": {"name": "heldout_v1", "split": "heldout", "synthetic": True}}, "development set"),
    ({"final": True}, "final"), ({"prompt": {"system_sha256": "0" * 64}}, "different prompt"), ({"schema_version": 2}, "schema version"),
    ({"model_ids": "gemini-3.5-flash"}, "model ids"), ({"provider_name": "groq"}, "provider"), ({"dataset": {"name": "dev_v1", "split": "dev", "synthetic": False}}, "synthetic"),
])
def test_approve_config_refuses_evidence_that_does_not_match(env, tmp_path, over, why):
    c = svc(env)
    try:
        with pytest.raises(ops.OpsError, match=why):
            ops.approve_config(c, provider="gemini", model="gemini-3.5-flash-lite", key_env="GEMINI_API_KEY", supports_pdf=True, supports_images=True,
                               report_path=report(tmp_path, **over), approved_by="founder")
    finally: c.close()
    assert db(env, "SELECT count(*) FROM mda.model_configs", **OP) == ("rows", [(0,)])


def test_a_test_endpoint_report_needs_an_explicit_flag_and_is_marked(env, tmp_path):
    p = report(tmp_path, endpoint="loopback_test")
    c = svc(env)
    try:
        with pytest.raises(ops.OpsError, match="test endpoint"):
            ops.approve_config(c, provider="gemini", model="gemini-3.5-flash-lite", key_env="GEMINI_API_KEY", supports_pdf=True, supports_images=True, report_path=p, approved_by="x")
        out = ops.approve_config(c, provider="gemini", model="gemini-3.5-flash-lite", key_env="GEMINI_API_KEY", supports_pdf=True, supports_images=True, report_path=p,
                                 approved_by="lifecycle demo", allow_test_endpoint=True)
    finally: c.close()
    assert out["test_endpoint"] is True


def test_retire_is_final_and_takes_effect_at_once(env, api, fake, tmp_path):
    cid = approve(env); policy(env, [cid])
    c = svc(env)
    try:
        ops.retire_config(c, cid)
        with pytest.raises(ops.OpsError): ops.retire_config(c, cid)
    finally: c.close()
    send(env, api, X.text_pdf(INVOICE))
    assert env.drain_extraction(fake.url) == ["failed:no_approved_config_for_this_prompt"] and fake.requests == []
