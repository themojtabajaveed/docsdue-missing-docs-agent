"""Extraction guarantees enforced by the DATABASE (db/migrations/0007_extraction.up.sql), checked as the real runtime roles. Part of: make test-extraction.
The model registry and its eval gate, the tenant policy, the queue, the budget (exact under concurrency), the result state machine, who may write
fields, the review function (version check, reasons, history), retry, attempts and raw replies, and tenant isolation."""
import json, threading, uuid
import psycopg2, pytest
from mdb import seed, session as S
from intake.worker import INTAKE_WORKER
from test_isolation import db, TA, TB, A, A_JOB, NOW
from test_intake_db import new_upload, release_object

REV, ADM, RO = seed.user_id(A, "reviewer"), seed.user_id(A, "admin"), seed.user_id(A, "readonly")
B_ADM = seed.user_id("brindle", "admin")
XW = uuid.UUID("00000000-0000-4000-8000-000000000004")                     # the Extraction worker service user
OP = dict(actor=S.SYSTEM_PRINCIPAL, as_service=True)                        # the operator (python -m extraction.ops)
W = dict(actor=XW, tenant=TA, as_service=True)
CFG_INS = ("INSERT INTO mda.model_configs (provider, model_id, key_env, supports_pdf, supports_images, prompt_version, prompt_sha256, schema_version, purpose, "
           "eval_run_id, eval_report_sha256, approved_by) VALUES (%s, %s, 'GEMINI_API_KEY', true, true, 'v3', %s, 3, %s, 'dev_v1__run', %s, 'founder (test)') RETURNING id")


def config(env, model="gemini-3.5-flash-lite", purpose="synthetic", sha=None):
    res = db(env, CFG_INS, ("gemini", model, sha or uuid.uuid4().hex * 2, purpose, "e" * 64), **OP)
    assert res[0] == "rows", res
    return res[1][0][0]


def policy(env, cfgs, actor=ADM, tenant=TA, **caps):
    cols = ", ".join(["tenant_id", "config_ids", *caps])
    vals = ", ".join(["%s", "%s::uuid[]", *["%s"] * len(caps)])
    return db(env, f"INSERT INTO mda.tenant_extraction_policy ({cols}) VALUES ({vals})", (str(tenant), [str(c) for c in cfgs], *caps.values()), actor=actor, tenant=tenant)


def clean_upload(env, job=A_JOB):
    """An upload made clean by the intake worker: this is what creates the pending result and the extraction job."""
    uid, oid = new_upload(env, job=job), release_object(env, job=job)
    assert db(env, "UPDATE mda.uploads SET state = 'clean', released_object_id = %s, detected_type = 'pdf', scan_engine = 'FakeAV' WHERE id = %s",
              (str(oid), str(uid)), actor=INTAKE_WORKER, tenant=TA, as_service=True) == ("rowcount", 1)
    return uid


def worker_decide(env, uid, cfg, state="needs_review", fields=(("total", "needs_review"),), version=1):
    """What the extraction worker writes in its decision transaction: fields first (the result is still pending), then the result."""
    c = env.conn("mda_service")
    try:
        with S.transaction(c, "mda_service", S.Identity(XW, TA), switch_role=False) as cur:
            for name, status in fields:
                vals = dict(value_amount="12.50", currency="GBP") if name == "total" and status != "absent" else dict(value_text="Acme Ltd") if status != "absent" and name == "counterparty" else {}
                cur.execute(f"INSERT INTO mda.extraction_fields (tenant_id, upload_id, name, status, original_text, page, quote, evidence_verified, flags{''.join(', ' + k for k in vals)}) "
                            f"VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s{', %s' * len(vals)})",
                            (str(TA), str(uid), name, status, None if status == "absent" else "£12.50", None if status == "absent" else 1, None if status == "absent" else "Total £12.50",
                             status == "verified", [] if status in ("verified", "absent") else ["ambiguous_amount"], *vals.values()))
            cur.execute("UPDATE mda.extraction_results SET state = %s, doc_type = 'purchase_invoice', config_id = %s, prompt_version = 'v3', prompt_sha256 = %s, schema_version = 3, "
                        "flags = %s, version = %s WHERE upload_id = %s", (state, str(cfg), "a" * 64, [] if state == "extracted" else ["ambiguous_amount"], version + 1, str(uid)))
    finally: c.close()


def superuser(env, q, params=(), match=""):
    """Run `q` as the superuser with an actor set and require it to be refused (by a trigger: grants do not bind the superuser)."""
    c = env.admin()
    try:
        c.autocommit = True
        with c.cursor() as cur:
            cur.execute("SELECT set_config('app.actor_id', %s, false)", (str(S.SYSTEM_PRINCIPAL),))
            with pytest.raises(psycopg2.Error, match=match): cur.execute(q, params or None)
    finally: c.close()


def result(env, uid):
    return db(env, "SELECT state, version, reason FROM mda.extraction_results WHERE upload_id = %s", (str(uid),), actor=REV, tenant=TA)[1][0]


def review(env, uid, version, changes, reason="checked against the scan", actor=REV, tenant=TA):
    return db(env, "SELECT mda.review_extraction(%s, %s, %s::jsonb, %s)", (str(uid), version, json.dumps(changes), reason), actor=actor, tenant=tenant)


# ============================================================================================ the model registry and its eval gate
def test_only_the_operator_registers_model_configs(env):
    sha = uuid.uuid4().hex * 2
    args = ("gemini", "gemini-3.5-flash-lite", sha, "synthetic", "e" * 64)
    assert db(env, CFG_INS, args, actor=ADM, tenant=TA)[0] == "error", "staff cannot"
    assert db(env, CFG_INS, args, actor=XW, as_service=True)[0] == "error", "the worker cannot"
    assert db(env, CFG_INS, args, **OP)[0] == "rows", "control: the operator can"


@pytest.mark.parametrize("model", ["auto", "latest", "", "Gemini Flash!"])
def test_a_model_must_be_pinned(env, model):
    assert db(env, CFG_INS, ("gemini", model, uuid.uuid4().hex * 2, "synthetic", "e" * 64), **OP) == ("error", "23514")


def test_no_config_for_real_documents_before_the_security_gate(env):
    res = db(env, CFG_INS, ("gemini", "gemini-3.5-flash-lite", uuid.uuid4().hex * 2, "real", "e" * 64), **OP)
    assert res == ("error", "42501")


def test_a_model_config_cannot_be_created_without_eval_evidence(env):
    q = ("INSERT INTO mda.model_configs (provider, model_id, key_env, supports_pdf, supports_images, prompt_version, prompt_sha256, schema_version, purpose, approved_by) "
         "VALUES ('gemini', 'gemini-3.5-flash-lite', 'GEMINI_API_KEY', true, true, 'v3', %s, 3, 'synthetic', 'x')")
    assert db(env, q, (uuid.uuid4().hex * 2,), **OP) == ("error", "23502")


def test_what_a_config_was_approved_for_cannot_change_and_retirement_is_final(env):
    cid = config(env)
    for col, val in (("model_id", "gemini-9"), ("prompt_sha256", "f" * 64), ("eval_run_id", "other_run"), ("purpose", "real")):
        assert db(env, f"UPDATE mda.model_configs SET {col} = %s WHERE id = %s", (val, str(cid)), **OP)[0] == "error", col
    assert db(env, "UPDATE mda.model_configs SET status = 'retired' WHERE id = %s", (str(cid),), **OP) == ("rowcount", 1)
    assert db(env, "UPDATE mda.model_configs SET status = 'approved' WHERE id = %s", (str(cid),), **OP) == ("error", "42501")
    assert db(env, "DELETE FROM mda.model_configs WHERE id = %s", (str(cid),), **OP)[0] == "error"


def test_a_changed_prompt_is_a_new_config_needing_its_own_approval(env):
    sha = uuid.uuid4().hex * 2
    config(env, sha=sha)
    assert db(env, CFG_INS, ("gemini", "gemini-3.5-flash-lite", sha, "synthetic", "e" * 64), **OP) == ("error", "23505"), "same identity twice"
    assert config(env, sha=uuid.uuid4().hex * 2), "a different prompt hash is a separate row with its own evidence"


# ============================================================================================ the tenant policy
def test_admins_choose_approved_configs_reviewers_and_other_tenants_cannot(env):
    cid = config(env)
    assert policy(env, [cid], actor=REV)[0] == "error"
    assert policy(env, [cid], actor=B_ADM, tenant=TA)[0] == "error"
    assert policy(env, [cid]) == ("rowcount", 1)
    assert db(env, "SELECT config_ids FROM mda.tenant_extraction_policy", actor=B_ADM, tenant=TB) == ("rows", []), "another practice sees no policy of ours"


def test_a_policy_lists_only_approved_configs_once_within_the_caps(env):
    cid, other = config(env), config(env, model="gemini-3.5-flash")
    assert db(env, "UPDATE mda.model_configs SET status = 'retired' WHERE id = %s", (str(other),), **OP) == ("rowcount", 1)
    assert policy(env, [other]) == ("error", "42501"), "a retired config"
    assert policy(env, [uuid.uuid4()]) == ("error", "42501"), "an unknown config"
    assert policy(env, [cid, cid]) == ("error", "23514"), "the same config twice"
    for cap, val in (("max_calls_per_document", 4), ("max_calls_per_job_day", 61), ("max_calls_per_tenant_day", 301), ("deadline_seconds", 91)):
        assert policy(env, [cid], **{cap: val}) == ("error", "23514"), cap
    assert policy(env, [cid], max_calls_per_document=2, max_calls_per_job_day=10) == ("rowcount", 1), "lower caps are fine"


def test_policy_changes_move_the_version_by_exactly_one(env):
    cid = config(env); policy(env, [cid])
    upd = "UPDATE mda.tenant_extraction_policy SET deadline_seconds = 60, version = %s WHERE tenant_id = %s"
    assert db(env, upd, (3, str(TA)), actor=ADM, tenant=TA) == ("error", "40001")
    assert db(env, upd, (2, str(TA)), actor=ADM, tenant=TA) == ("rowcount", 1)


# ============================================================================================ the queue and the result state machine
def test_a_clean_upload_gets_one_pending_result_and_one_job_in_the_same_transaction(env):
    uid = clean_upload(env)
    assert result(env, uid) == ("pending", 1, None)
    assert db(env, "SELECT count(*), min(state) FROM mda.extraction_jobs WHERE upload_id = %s", (str(uid),), **W) == ("rows", [(1, "queued")])
    assert db(env, "SELECT count(*) FROM mda.extraction_jobs", actor=ADM, tenant=TA) == ("error", "42501"), "staff never touch the queue"


def test_a_quarantined_or_rejected_upload_gets_no_extraction(env):
    uid = new_upload(env)
    assert db(env, "UPDATE mda.uploads SET state = 'rejected', reason = 'archive_refused' WHERE id = %s", (str(uid),), actor=INTAKE_WORKER, tenant=TA, as_service=True) == ("rowcount", 1)
    assert db(env, "SELECT count(*) FROM mda.extraction_results WHERE upload_id = %s", (str(uid),), actor=REV, tenant=TA) == ("rows", [(0,)])


def test_only_the_service_claims_extraction_jobs(env):
    clean_upload(env)
    assert db(env, "SELECT * FROM mda.claim_extraction_job('w', 60)", actor=ADM, tenant=TA) == ("error", "42501")
    got = db(env, "SELECT upload_id, attempts, run FROM mda.claim_extraction_job('w', 60)", **W)
    assert got[0] == "rows" and got[1][0][1:] == (1, 1)


def test_staff_cannot_write_results_or_fields(env):
    uid, cid = clean_upload(env), config(env)
    for q in ("UPDATE mda.extraction_results SET state = 'extracted', version = 2 WHERE upload_id = %s",
              "UPDATE mda.extraction_results SET doc_type = 'sales_invoice', version = 2 WHERE upload_id = %s"):
        assert db(env, q, (str(uid),), actor=ADM, tenant=TA) == ("error", "42501"), q
    worker_decide(env, uid, cid)
    assert db(env, "UPDATE mda.extraction_fields SET value_amount = 1 WHERE upload_id = %s", (str(uid),), actor=ADM, tenant=TA) == ("error", "42501")
    assert db(env, "UPDATE mda.extraction_fields SET value_amount = 1, status = 'corrected', source = 'reviewer' WHERE upload_id = %s", (str(uid),), **W)[0] == "error", \
        "not even the worker rewrites a recorded field"
    superuser(env, "UPDATE mda.extraction_fields SET value_amount = 1, status = 'corrected', source = 'reviewer' WHERE upload_id = %s", (str(uid),),
              match="changes only through review")         # the trigger holds where grants do not (the superuser ignores grants)


def test_fields_are_recorded_only_while_the_result_is_pending(env):
    uid, cid = clean_upload(env), config(env)
    worker_decide(env, uid, cid)
    late = db(env, "INSERT INTO mda.extraction_fields (tenant_id, upload_id, name, status) VALUES (%s, %s, 'period_end', 'absent')", (str(TA), str(uid)), **W)
    assert late == ("error", "42501")


@pytest.mark.parametrize("bad", [("extracted", 3), ("pending", 2), ("reviewed", 2)], ids=["version_skips", "back_to_pending", "pending_to_reviewed"])
def test_the_result_state_machine_refuses_bad_moves(env, bad):
    uid, cid = clean_upload(env), config(env)
    state, version = bad
    res = db(env, "UPDATE mda.extraction_results SET state = %s, doc_type = 'other', config_id = %s, prompt_sha256 = %s, schema_version = 3, version = %s WHERE upload_id = %s",
             (state, str(cid), "a" * 64, version, str(uid)), **W)
    assert res[0] == "error", res


def test_a_failed_result_needs_a_reason_and_carries_no_values(env):
    uid = clean_upload(env)
    assert db(env, "UPDATE mda.extraction_results SET state = 'failed_recoverable', version = 2 WHERE upload_id = %s", (str(uid),), **W) == ("error", "23514")
    assert db(env, "UPDATE mda.extraction_results SET state = 'failed_recoverable', reason = 'all_providers_failed:timeout', version = 2 WHERE upload_id = %s", (str(uid),), **W) == ("rowcount", 1)


def test_a_verified_field_must_have_verified_evidence_and_no_flags(env):
    uid = clean_upload(env)
    q = "INSERT INTO mda.extraction_fields (tenant_id, upload_id, name, status, evidence_verified, flags) VALUES (%s, %s, 'counterparty', 'verified', %s, %s)"
    assert db(env, q, (str(TA), str(uid), False, []), **W) == ("error", "23514")
    assert db(env, q, (str(TA), str(uid), True, ["ambiguous_date"]), **W) == ("error", "23514")


# ============================================================================================ the budget
def test_the_budget_is_reserved_atomically_and_never_exceeded_under_concurrency(env):
    cid = config(env); assert policy(env, [cid], max_calls_per_tenant_day=7) == ("rowcount", 1)
    uid = clean_upload(env)
    got, lock = [], threading.Lock()
    def one():
        r = db(env, "SELECT mda.reserve_extraction_call(%s)", (str(uid),), **W)
        with lock: got.append(r[1][0][0])
    ts = [threading.Thread(target=one) for _ in range(16)]
    [t.start() for t in ts]; [t.join() for t in ts]
    assert got.count(True) == 7 and got.count(False) == 9
    assert db(env, "SELECT scope, calls FROM mda.extraction_usage ORDER BY scope", actor=REV, tenant=TA) == ("rows", [("job", 7), ("tenant", 7)])


def test_the_job_cap_applies_across_documents_of_the_same_job(env):
    cid = config(env); policy(env, [cid], max_calls_per_job_day=3)
    a, b = clean_upload(env), clean_upload(env)
    seq = [db(env, "SELECT mda.reserve_extraction_call(%s)", (str(u),), **W)[1][0][0] for u in (a, b, a, b)]
    assert seq == [True, True, True, False]


def test_no_policy_means_no_calls_and_only_the_service_reserves(env):
    uid = clean_upload(env)
    assert db(env, "SELECT mda.reserve_extraction_call(%s)", (str(uid),), **W) == ("rows", [(False,)])
    assert db(env, "SELECT mda.reserve_extraction_call(%s)", (str(uid),), actor=ADM, tenant=TA) == ("error", "42501")


def test_usage_counters_never_go_back(env):
    cid = config(env); policy(env, [cid]); uid = clean_upload(env)
    db(env, "SELECT mda.reserve_extraction_call(%s)", (str(uid),), **W)
    c = env.admin()
    try:
        c.autocommit = True
        with c.cursor() as cur:
            cur.execute("SELECT set_config('app.actor_id', %s, false)", (str(S.SYSTEM_PRINCIPAL),))
            with pytest.raises(psycopg2.Error, match="never go back"): cur.execute("UPDATE mda.extraction_usage SET calls = 0")
    finally: c.close()


# ============================================================================================ review
def decided(env, state="needs_review", fields=(("total", "needs_review"), ("counterparty", "verified"))):
    uid, cid = clean_upload(env), config(env)
    worker_decide(env, uid, cid, state=state, fields=fields)
    return uid


def test_a_reviewer_corrects_a_field_with_a_reason_and_the_history_keeps_both_values(env):
    uid = decided(env)
    assert review(env, uid, 2, [{"field": "total", "action": "correct", "amount": "12.05", "currency": "GBP"}]) == ("rows", [(3,)])
    assert result(env, uid)[:2] == ("reviewed", 3), "nothing left to review"
    f = db(env, "SELECT status, source, value_amount::text, currency, original_text, quote, evidence_verified, flags FROM mda.extraction_fields WHERE upload_id = %s AND name = 'total'",
           (str(uid),), actor=REV, tenant=TA)[1][0]
    assert f == ("corrected", "reviewer", "12.0500", "GBP", "£12.50", "Total £12.50", False, ["ambiguous_amount"]), "what the model reported and its flags stay as recorded"
    h = db(env, "SELECT field, action, old_value ->> 'amount', new_value ->> 'amount', reason, result_version, created_by FROM mda.field_reviews WHERE upload_id = %s", (str(uid),), actor=REV, tenant=TA)[1]
    assert h == [("total", "correct", "12.5000", "12.05", "checked against the scan", 2, str(REV))]
    assert db(env, "UPDATE mda.field_reviews SET reason = 'x'", actor=ADM, tenant=TA)[0] == "error" and db(env, "DELETE FROM mda.field_reviews", actor=ADM, tenant=TA)[0] == "error"
    superuser(env, "UPDATE mda.field_reviews SET reason = 'rewritten'", match="")       # immutable even where grants do not apply
    superuser(env, "DELETE FROM mda.field_reviews", match="")


def test_a_stale_version_is_refused(env):
    uid = decided(env)
    assert review(env, uid, 1, [{"field": "total", "action": "correct", "amount": "1", "currency": "GBP"}]) == ("error", "40001")
    assert review(env, uid, 2, [{"field": "counterparty", "action": "confirm"}]) == ("rows", [(3,)])
    assert review(env, uid, 2, [{"field": "total", "action": "correct", "amount": "1", "currency": "GBP"}]) == ("error", "40001"), "someone else reviewed in between"


@pytest.mark.parametrize("changes,reason", [
    ([{"field": "total", "action": "correct", "amount": "12.50"}], "ok reason"), ([{"field": "total", "action": "correct", "amount": "1e5", "currency": "GBP"}], "ok reason"),
    ([{"field": "total", "action": "correct", "amount": "12.50", "currency": "gbp"}], "ok reason"), ([{"field": "document_date", "action": "correct", "date": "03/02/2026"}], "ok reason"),
    ([{"field": "total", "action": "approve"}], "ok reason"), ([{"field": "send_to", "action": "correct", "text": "x"}], "ok reason"),
    ([{"field": "total", "action": "confirm"}, {"field": "total", "action": "confirm"}], "ok reason"), ([], "ok reason"),
    ([{"field": "total", "action": "confirm"}], ""), ([{"field": "total", "action": "confirm"}], "ok"),
    ([{"field": "counterparty", "action": "correct", "text": "x\u0007y"}], "ok reason"),
    ([{"field": "total", "action": "correct", "amount": "1", "currency": "GBP", "send": "x", "y": 1}], "ok reason"),
])
def test_malformed_reviews_are_refused_whole(env, changes, reason):
    uid = decided(env)
    assert review(env, uid, 2, changes, reason=reason)[0] == "error"
    assert result(env, uid)[:2] == ("needs_review", 2), "nothing was applied"


def test_confirming_needs_a_complete_value(env):
    uid = decided(env, fields=(("document_date", "needs_review"), ("counterparty", "verified")))
    assert review(env, uid, 2, [{"field": "document_date", "action": "confirm"}]) == ("error", "22023"), "an ambiguous date with no reading cannot just be confirmed"
    assert review(env, uid, 2, [{"field": "document_date", "action": "correct", "date": "2026-02-03"}]) == ("rows", [(3,)])


def test_read_only_members_and_other_practices_cannot_review(env):
    uid = decided(env)
    ch = [{"field": "counterparty", "action": "confirm"}]
    assert review(env, uid, 2, ch, actor=RO) == ("error", "42501")
    assert review(env, uid, 2, ch, actor=B_ADM, tenant=TB) == ("error", "P0002"), "not found in their tenant"
    assert review(env, uid, 2, ch, actor=B_ADM, tenant=TA) == ("error", "42501")


def test_a_pending_or_failed_extraction_cannot_be_reviewed(env):
    uid = clean_upload(env)
    assert review(env, uid, 1, [{"field": "total", "action": "confirm"}]) == ("error", "55000")


def test_a_partial_review_keeps_the_result_in_review(env):
    uid = decided(env, fields=(("total", "needs_review"), ("document_date", "needs_review")))
    assert review(env, uid, 2, [{"field": "total", "action": "correct", "amount": "12.50", "currency": "GBP"}]) == ("rows", [(3,)])
    assert result(env, uid)[:2] == ("needs_review", 3)


# ============================================================================================ retry, attempts, raw replies, isolation
def test_only_a_failed_extraction_is_retried_by_a_reviewer_or_admin(env):
    uid = clean_upload(env)
    assert db(env, "SELECT mda.request_extraction_retry(%s)", (str(uid),), actor=REV, tenant=TA) == ("error", "55000"), "a pending one"
    db(env, "UPDATE mda.extraction_results SET state = 'failed_recoverable', reason = 'budget_exhausted', version = 2 WHERE upload_id = %s", (str(uid),), **W)
    assert db(env, "SELECT mda.request_extraction_retry(%s)", (str(uid),), actor=RO, tenant=TA) == ("error", "42501")
    assert db(env, "SELECT mda.request_extraction_retry(%s)", (str(uid),), actor=REV, tenant=TA) == ("rows", [(3,)])
    assert result(env, uid) == ("pending", 3, None)
    assert db(env, "SELECT state, attempts, run FROM mda.extraction_jobs WHERE upload_id = %s", (str(uid),), **W) == ("rows", [("queued", 0, 2)])


def test_attempts_are_immutable_and_raw_replies_are_for_admins_only(env):
    uid, cid = clean_upload(env), config(env)
    aid = db(env, "INSERT INTO mda.extraction_attempts (tenant_id, upload_id, run, seq, config_id, outcome, http_status) VALUES (%s, %s, 1, 1, %s, 'ok', 200) RETURNING id",
             (str(TA), str(uid), str(cid)), **W)[1][0][0]
    assert db(env, "INSERT INTO mda.extraction_raw_replies (tenant_id, attempt_id, raw_reply) VALUES (%s, %s, '{\"doc_type\": \"other\"}')", (str(TA), str(aid)), **W) == ("rowcount", 1)
    assert db(env, "UPDATE mda.extraction_attempts SET outcome = 'auth'", **W)[0] == "error"
    assert db(env, "SELECT count(*) FROM mda.extraction_attempts", actor=RO, tenant=TA) == ("rows", [(1,)]), "every member sees what happened"
    assert db(env, "SELECT count(*) FROM mda.extraction_raw_replies", actor=REV, tenant=TA) == ("rows", [(0,)]), "a reviewer does not see raw replies"
    assert db(env, "SELECT count(*) FROM mda.extraction_raw_replies", actor=ADM, tenant=TA) == ("rows", [(1,)])
    assert db(env, "SELECT count(*) FROM mda.extraction_raw_replies", actor=B_ADM, tenant=TB) == ("rows", [(0,)])


@pytest.mark.parametrize("table", ["extraction_results", "extraction_fields", "field_reviews", "extraction_attempts", "extraction_usage", "tenant_extraction_policy"])
def test_another_practice_sees_none_of_it(env, table):
    cid = config(env); policy(env, [cid]); uid = decided(env)
    review(env, uid, 2, [{"field": "total", "action": "correct", "amount": "1", "currency": "GBP"}])
    db(env, "SELECT mda.reserve_extraction_call(%s)", (str(uid),), **W)
    db(env, "INSERT INTO mda.extraction_attempts (tenant_id, upload_id, run, seq, outcome) VALUES (%s, %s, 1, 1, 'timeout')", (str(TA), str(uid)), **W)
    assert db(env, f"SELECT count(*) FROM mda.{table}", actor=REV, tenant=TA)[1][0][0] >= 1, "control"
    for actor, tenant in ((B_ADM, TB), (B_ADM, TA)):
        assert db(env, f"SELECT count(*) FROM mda.{table}", actor=actor, tenant=tenant) in (("rows", [(0,)]), ("error", "42501")), (table, tenant)
