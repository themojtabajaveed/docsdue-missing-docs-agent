"""Provider fault injection for extraction, over real HTTP to a loopback fake provider (tests/fake_provider.py), with the real worker, sandbox and
database. Part of: make test-provider-faults. The invariant: no invented value is accepted, only approved configs are called, caps hold, and a
provider that cannot help leaves a recoverable, visible state, never a lost upload or a silent guess."""
import json, os, subprocess, sys, threading, time
import pytest
import intake_fixtures as X
from fake_provider import FakeProvider
from mdb import session as S
from test_extraction_worker import INVOICE, OP, REV, approve, attempts, fields, policy, res, send
from test_isolation import db, TA
from test_upload_faults import DRIVER, q, wait_for_lease_expiry

KEY = "test-gemini-key-not-real"


@pytest.fixture
def api(env): return env.client()


@pytest.fixture
def fake():
    with FakeProvider(key=KEY) as f: yield f


def setup(env, api, *, doc=None, **caps):
    cid = approve(env); policy(env, [cid], **caps)
    return cid, send(env, api, doc or X.text_pdf(INVOICE))


def job(env, uid): return q(env, "SELECT state, attempts, last_error, run_after > now() FROM mda.extraction_jobs WHERE upload_id = %s", uid)[0]


def blocks(env): return [r[0] for r in q(env, "SELECT reason FROM mda.model_config_blocks WHERE until > now() ORDER BY created_at")]


def drain(env, fake, **kw):
    sleeps = []
    out = env.drain_extraction(fake.url, sleep=lambda s: sleeps.append(s), **kw)
    return out, sleeps


# ============================================================================================ rate limits and quotas
def test_a_per_minute_429_waits_for_retry_after_then_succeeds(env, api, fake):
    _, uid = setup(env, api)
    fake.script = [("status", 429, {"retry-after": "3"}, {"error": {"message": "Resource has been exhausted (e.g. check quota). requests per minute"}})]
    out, sleeps = drain(env, fake)
    assert out == ["extracted"] and sleeps == [3.0] and attempts(env, uid) == ["rate_limited", "ok"]


def test_gemini_retry_info_in_the_body_is_honoured(env, api, fake):
    _, uid = setup(env, api)
    fake.script = [("status", 429, {}, {"error": {"code": 429, "status": "RESOURCE_EXHAUSTED", "details": [{"@type": "type.googleapis.com/google.rpc.RetryInfo", "retryDelay": "5s"}]}})]
    out, sleeps = drain(env, fake)
    assert out == ["extracted"] and sleeps == [5.0]


def test_a_rate_limit_too_long_to_wait_requeues_the_job_with_backoff_not_a_guess(env, api, fake):
    _, uid = setup(env, api)
    fake.script = [("status", 429, {"retry-after": "120"}, {"error": {"message": "per minute"}})]
    out, sleeps = drain(env, fake)
    assert out == ["retry:all_providers_failed:rate_limited"] and sleeps == []
    assert res(env, uid)[0] == "pending" and job(env, uid)[:2] == ("queued", 1) and job(env, uid)[3] is True, "back off, try later"


def test_a_daily_quota_rests_the_config_until_midnight_and_later_documents_do_not_call_it(env, api, fake):
    _, uid = setup(env, api)
    fake.script = [("status", 429, {}, {"error": {"message": "Quota exceeded for quota metric 'Generate requests per day' generate_requests_per_model_per_day"}})]
    assert drain(env, fake)[0] == ["retry:all_providers_failed:quota_exhausted"]
    assert blocks(env) == ["quota_exhausted"]
    until = q(env, "SELECT until = date_trunc('day', now() AT TIME ZONE 'UTC') AT TIME ZONE 'UTC' + interval '1 day' FROM mda.model_config_blocks")[0][0]
    assert until, "rests until the next UTC midnight"
    uid2 = send(env, api, X.text_pdf([["OTHER LTD", "Total due: £5.00"]]))
    n = len(fake.requests)
    assert drain(env, fake)[0] == ["retry:all_configs_resting"] and len(fake.requests) == n, "no call while resting"
    assert attempts(env, uid2) == ["skipped_blocked"]


def test_after_the_last_attempt_a_resting_provider_leaves_a_recoverable_state(env, api, fake):
    _, uid = setup(env, api)
    fake.script = [("status", 429, {}, {"error": {"message": "per_day"}})]
    assert drain(env, fake)[0] == ["retry:all_providers_failed:quota_exhausted"]
    for _ in range(3):
        q(env, "UPDATE mda.extraction_jobs SET run_after = now() WHERE upload_id = %s", uid)
        last = drain(env, fake)[0]
    assert last == ["failed:all_configs_resting"] and res(env, uid)[:2] == ("failed_recoverable", "all_configs_resting")
    assert job(env, uid)[0] == "dead" and q(env, "SELECT state FROM mda.uploads WHERE id = %s", uid) == [("clean",)]


# ============================================================================================ permanent failures
@pytest.mark.parametrize("status,outcome", [(401, "auth"), (403, "auth"), (404, "model_not_found")])
def test_auth_and_unknown_model_are_never_retried_and_rest_the_config(env, api, fake, status, outcome):
    _, uid = setup(env, api)
    fake.script = [("status", status, {}, {"error": {"message": "nope"}})] * 3
    out, sleeps = drain(env, fake)
    assert out == [f"failed:all_providers_failed:{outcome}"] and sleeps == [] and attempts(env, uid) == [outcome]
    assert blocks(env) == [outcome] and len(fake.requests) == 1


def test_a_404_never_makes_the_worker_try_another_model(env, api, fake):
    _, uid = setup(env, api)
    fake.script = [("status", 404, {}, {"error": {"message": "models/gemini-3.5-flash-lite is not found"}})]
    drain(env, fake)
    assert {r["path"] for r in fake.requests} == {"/models/gemini-3.5-flash-lite:generateContent"}


def test_a_reply_from_another_model_is_not_used(env, api, fake):
    _, uid = setup(env, api)
    fake.script = [("model", "gemini-4.0-pro-preview")]
    assert drain(env, fake)[0] == ["failed:all_providers_failed:model_mismatch"]
    assert db(env, "SELECT model_seen FROM mda.extraction_attempts WHERE upload_id = %s", (uid,), actor=REV, tenant=TA) == ("rows", [("gemini-4.0-pro-preview",)])
    assert fields(env, uid) == {}


def test_a_missing_key_is_an_auth_failure_without_a_call(env, api, fake):
    _, uid = setup(env, api)
    out = env.drain_extraction(fake.url, keys={})
    assert out == ["failed:all_providers_failed:auth"] and fake.requests == []


# ============================================================================================ transport failures
def test_a_dropped_connection_backs_off_with_jitter_and_retries(env, api, fake):
    _, uid = setup(env, api)
    fake.script = [("reset",), ("reset",)]
    out, sleeps = drain(env, fake)
    assert out == ["extracted"] and attempts(env, uid) == ["network", "network", "ok"] and len(sleeps) == 2 and all(0 <= s <= 20 for s in sleeps)


def test_three_failures_are_the_cap_per_document(env, api, fake):
    _, uid = setup(env, api)
    fake.script = [("status", 503, {}, {})] * 5
    out, _ = drain(env, fake)
    assert out == ["retry:all_providers_failed:server_error"] and len(fake.requests) == 3 and attempts(env, uid) == ["server_error"] * 3


def test_a_lower_per_document_cap_from_the_policy_is_honoured(env, api, fake):
    _, uid = setup(env, api, max_calls_per_document=1)
    fake.script = [("status", 503, {}, {})] * 5
    drain(env, fake)
    assert len(fake.requests) == 1


def test_a_slow_provider_times_out_within_the_document_deadline(env, api, fake):
    _, uid = setup(env, api, deadline_seconds=10)
    fake.script = [("sleep", 12), ("status", 200, {}, {})]
    t0 = time.monotonic()
    out, _ = drain(env, fake)
    assert time.monotonic() - t0 < 25 and attempts(env, uid)[0] == "timeout" and out[0].startswith("retry:")


def test_a_truncated_body_is_malformed_not_half_used(env, api, fake):
    _, uid = setup(env, api)
    fake.script = [("truncate",), ("truncate",), ("truncate",)]
    out, _ = drain(env, fake)
    assert set(attempts(env, uid)) <= {"malformed_response", "network"} and fields(env, uid) == {} and out[0].startswith(("retry:", "failed:"))


@pytest.mark.parametrize("text", ["not json at all", '{"doc_type": "purchase_invoice"', "[]", json.dumps({"doc_type": "purchase_invoice", "fields": {}})])
def test_malformed_model_output_gets_one_more_try_then_a_recoverable_failure(env, api, fake, text):
    _, uid = setup(env, api)
    fake.script = [("reply", text), ("reply", text)]
    out, _ = drain(env, fake)
    assert out[0].startswith("failed:all_providers_failed:") and len(fake.requests) == 2 and res(env, uid)[0] == "failed_recoverable"


def test_a_malformed_reply_then_a_good_one_is_used(env, api, fake):
    _, uid = setup(env, api)
    fake.script = [("reply", "{oops")]
    assert drain(env, fake)[0] == ["extracted"] and attempts(env, uid) == ["malformed_json", "ok"]


# ============================================================================================ budgets
def test_the_tenant_daily_budget_stops_calls_and_says_why(env, api, fake):
    _, uid = setup(env, api, max_calls_per_tenant_day=2)
    fake.script = [("status", 503, {}, {})] * 5
    out, _ = drain(env, fake)
    assert out == ["failed:budget_exhausted"] and len(fake.requests) == 2 and attempts(env, uid) == ["server_error", "server_error", "refused_budget"]
    assert res(env, uid)[:2] == ("failed_recoverable", "budget_exhausted")


def test_the_job_daily_budget_spans_documents(env, api, fake):
    cid = approve(env); policy(env, [cid], max_calls_per_job_day=1)
    a = send(env, api, X.text_pdf(INVOICE)); b = send(env, api, X.text_pdf([["OTHER LTD", "Total due: £5.00"]]))
    out, _ = drain(env, fake)
    assert sorted(out) == ["extracted", "failed:budget_exhausted"] and len(fake.requests) == 1


def test_concurrent_workers_never_exceed_the_budget_or_decide_twice(env, api, fake):
    cid = approve(env); policy(env, [cid], max_calls_per_tenant_day=3)
    uids = [send(env, api, X.text_pdf([[f"SUPPLIER {i} LTD", f"Total due: £{i}.00"]])) for i in range(1, 6)]
    outs, lock = [], threading.Lock()
    def go():
        o = env.drain_extraction(fake.url)
        with lock: outs.extend(o)
    ts = [threading.Thread(target=go) for _ in range(4)]
    [t.start() for t in ts]; [t.join() for t in ts]
    assert len(fake.requests) == 3 and outs.count("extracted") == 3 and outs.count("failed:budget_exhausted") == 2
    assert q(env, "SELECT calls FROM mda.extraction_usage WHERE scope = 'tenant'") == [(3,)]
    assert q(env, "SELECT count(*) FROM mda.extraction_results WHERE upload_id = ANY(%s::uuid[]) AND version = 2", uids) == [(5,)], "each decided exactly once"


# ============================================================================================ crashes and recovery
def test_a_worker_killed_after_the_provider_call_converges_to_one_decision(env, api, fake):
    _, uid = setup(env, api)
    e = {**os.environ, "T_HOST": str(env.cluster.sock), "T_PORT": str(env.cluster.port), "T_DB": env.dbname, "T_SVC_PW": env.cluster.passwords["mda_service"],
         "T_STORE": str(env.store_dir), "T_KEY": KEY, "T_PROVIDER_URL": fake.url}
    p = subprocess.run([sys.executable, str(DRIVER), "extraction_crash_after_provider_call"], env=e, capture_output=True, text=True, timeout=120)
    assert p.returncode == 137, p.stderr[-800:]
    assert attempts(env, uid) == ["ok"] and res(env, uid)[0] == "pending" and fields(env, uid) == {}, "the call happened and was recorded; nothing was decided"
    assert q(env, "SELECT calls FROM mda.extraction_usage WHERE scope = 'tenant'") == [(1,)], "the spent call is counted"
    wait_for_lease_expiry()
    assert drain(env, fake)[0] == ["extracted"]
    assert attempts(env, uid) == ["ok", "ok"] and res(env, uid)[3] == 2 and len(fields(env, uid)) == 6
    assert q(env, "SELECT calls FROM mda.extraction_usage WHERE scope = 'tenant'") == [(2,)]
    assert q(env, "SELECT count(DISTINCT seq) FROM mda.extraction_attempts WHERE upload_id = %s", uid) == [(2,)]


def test_a_failed_extraction_can_be_retried_by_staff_and_then_succeeds(env, api, fake):
    _, uid = setup(env, api)
    fake.script = [("status", 401, {}, {})]
    assert drain(env, fake)[0] == ["failed:all_providers_failed:auth"]
    assert db(env, "SELECT mda.request_extraction_retry(%s)", (uid,), actor=REV, tenant=TA) == ("rows", [(3,)])
    c = env.admin()
    try:
        c.autocommit = True
        with c.cursor() as cur:                     # simulate the hour's rest being over (blocks are immutable; only time ends one): superuser, test only
            cur.execute("ALTER TABLE mda.model_config_blocks DISABLE TRIGGER model_config_blocks_immutable")
            cur.execute("DELETE FROM mda.model_config_blocks"); cur.execute("ALTER TABLE mda.model_config_blocks ENABLE TRIGGER model_config_blocks_immutable")
    finally: c.close()
    assert drain(env, fake)[0] == ["extracted"]
    assert db(env, "SELECT run, outcome FROM mda.extraction_attempts WHERE upload_id = %s ORDER BY run, seq", (uid,), actor=REV, tenant=TA)[1] == [(1, "auth"), (2, "ok")]
