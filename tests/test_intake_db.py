"""Intake guarantees enforced by the DATABASE, checked as the real runtime roles (src: db/migrations/0005_intake.up.sql). Part of: make test-intake.
The document state machine, the queue, the per-job file limit, who may touch what, and that staff can no longer create a downloadable file directly."""
import threading, uuid
import psycopg2, pytest
from mdb import seed, session as S
from intake.worker import INTAKE_WORKER
from test_isolation import db, TA, TB, A, A_JOB, B_JOB, NOW

REV, ADM, RO = seed.user_id(A, "reviewer"), seed.user_id(A, "admin"), seed.user_id(A, "readonly")
INS = ("INSERT INTO mda.uploads (id, tenant_id, job_id, filename, declared_content_type, size_bytes, sha256, quarantine_key) "
       "VALUES (%s, %s, %s, 'f.pdf', 'application/pdf', 10, %s, %s)")
SVC = dict(actor=INTAKE_WORKER, tenant=TA, as_service=True)


def new_upload(env, job=A_JOB, sha=None, actor=REV, tenant=TA):
    uid = uuid.uuid4()
    res = db(env, INS, (str(uid), str(tenant), str(job), sha or uuid.uuid4().hex * 2, f"{tenant}/{uid}"), actor=actor, tenant=tenant)
    assert res == ("rowcount", 1), res
    return uid


def svc(env, q, params=()): return db(env, q, params, **SVC)


def release_object(env, job=A_JOB):
    oid = uuid.uuid4()
    assert svc(env, "INSERT INTO mda.storage_objects (id, tenant_id, job_id, object_key, filename, content_type, size_bytes, sha256) VALUES (%s, %s, %s, %s, 'f.pdf', 'application/pdf', 10, %s)",
               (str(oid), str(TA), str(job), f"{TA}/{oid}", "0" * 64)) == ("rowcount", 1)
    return oid


# ---------------------------------------------------------------------------------------------- who may do what
def test_staff_record_uploads_but_can_no_longer_create_a_downloadable_file(env):
    new_upload(env)                                                                                 # control: the staff write path works
    oid = uuid.uuid4()
    res = db(env, "INSERT INTO mda.storage_objects (id, tenant_id, job_id, object_key, filename, content_type, size_bytes, sha256) VALUES (%s, %s, %s, %s, 'x', 'text/plain', 1, %s)",
             (str(oid), str(TA), str(A_JOB), f"{TA}/{oid}", "0" * 64), actor=ADM, tenant=TA)
    assert res == ("error", "42501"), "only the intake worker may release a file"
    assert release_object(env), "control: the service role can release"


def test_read_only_members_cannot_upload_and_other_tenants_cannot_see_uploads(env):
    uid = new_upload(env)
    assert db(env, INS, (str(uuid.uuid4()), str(TA), str(A_JOB), "a" * 64, f"{TA}/x"), actor=RO, tenant=TA)[0] == "error"
    assert db(env, "SELECT id FROM mda.uploads WHERE id = %s", (str(uid),), actor=REV, tenant=TA)[1] != [], "control: the uploader's tenant sees it"
    for actor, tenant in ((seed.user_id("brindle", "admin"), TB), (seed.user_id("brindle", "admin"), TA), (REV, TB)):
        assert db(env, "SELECT id FROM mda.uploads WHERE id = %s", (str(uid),), actor=actor, tenant=tenant) in (("rows", []), ("error", "42501"))


def test_staff_cannot_decide_an_upload_or_touch_the_queue(env):
    uid = new_upload(env)
    for q in ("UPDATE mda.uploads SET state = 'clean' WHERE id = %s", "UPDATE mda.uploads SET reason = 'x' WHERE id = %s"):
        assert db(env, q, (str(uid),), actor=ADM, tenant=TA) == ("error", "42501"), q
    for q in ("SELECT * FROM mda.intake_jobs", "UPDATE mda.intake_jobs SET state = 'done'", "SELECT * FROM mda.claim_intake_job('w', 60)", "SELECT * FROM mda.intake_queue_health()"):
        assert db(env, q, actor=ADM, tenant=TA) == ("error", "42501"), q
    assert svc(env, "SELECT count(*) FROM mda.intake_jobs WHERE upload_id = %s", (str(uid),))[1] == [(1,)], "control: the service sees the job"


def test_an_upload_is_created_quarantined_and_cannot_be_created_decided(env):
    uid = uuid.uuid4()
    for col, val in (("state", "'clean'"), ("reason", "'x'"), ("detected_type", "'pdf'"), ("released_object_id", f"'{uuid.uuid4()}'")):
        q = INS.replace(") VALUES (", f", {col}) VALUES (").replace("%s, %s)", f"%s, %s, {val})")
        assert db(env, q, (str(uid), str(TA), str(A_JOB), "b" * 64, f"{TA}/{uid}"), actor=REV, tenant=TA)[0] == "error", col


def test_quarantine_key_must_be_the_uploads_own_tenant_and_id(env):
    uid = uuid.uuid4()
    assert db(env, INS, (str(uid), str(TA), str(A_JOB), "c" * 64, f"{TB}/{uid}"), actor=REV, tenant=TA) == ("error", "23514")


# ---------------------------------------------------------------------------------------------- the document state machine
@pytest.mark.parametrize("path", [["needs_attention", "quarantined", "rejected"], ["rejected"], ["duplicate"], ["needs_attention", "rejected"], ["clean"]])
def test_allowed_transitions(env, path):
    uid, other = new_upload(env), new_upload(env)
    for st in path:
        extra = {"rejected": ", reason = 'corrupt_file'", "needs_attention": ", reason = 'scan_unavailable'", "quarantined": ", reason = NULL",
                 "duplicate": f", duplicate_of = '{other}'", "clean": f", released_object_id = '{release_object(env)}', detected_type = 'pdf', scan_engine = 'X'"}[st]
        assert svc(env, f"UPDATE mda.uploads SET state = '{st}'{extra} WHERE id = %s", (str(uid),)) == ("rowcount", 1), st


@pytest.mark.parametrize("final", ["clean", "rejected", "duplicate"])
def test_a_final_decision_never_changes(env, final):
    uid, other = new_upload(env), new_upload(env)
    extra = {"rejected": ", reason = 'corrupt_file'", "duplicate": f", duplicate_of = '{other}'",
             "clean": f", released_object_id = '{release_object(env)}', detected_type = 'pdf', scan_engine = 'X'"}[final]
    assert svc(env, f"UPDATE mda.uploads SET state = '{final}'{extra} WHERE id = %s", (str(uid),)) == ("rowcount", 1)
    for q in ("UPDATE mda.uploads SET state = 'quarantined', reason = NULL, released_object_id = NULL, duplicate_of = NULL WHERE id = %s",
              "UPDATE mda.uploads SET scan_signature = 'changed' WHERE id = %s", "UPDATE mda.uploads SET state = 'needs_attention', reason = 'x', released_object_id = NULL, duplicate_of = NULL WHERE id = %s"):
        assert svc(env, q, (str(uid),)) == ("error", "42501"), (final, q)


@pytest.mark.parametrize("bad", [
    "state = 'clean'",                                                                      # clean without a released object, type or scan
    "state = 'rejected'",                                                                   # rejected without a reason
    "state = 'clean', released_object_id = '{obj}', detected_type = 'pdf'",                 # clean without a scan
    "state = 'quarantined'",                                                                # not a change
    "scan_signature = 'x'",                                                                 # no state change at all
])
def test_inconsistent_or_skipped_transitions_are_refused(env, bad):
    uid = new_upload(env)
    res = svc(env, f"UPDATE mda.uploads SET {bad.format(obj=release_object(env))} WHERE id = %s", (str(uid),))
    assert res[0] == "error" and res[1] in ("42501", "23514"), (bad, res)


def test_needs_attention_cannot_jump_to_clean_without_a_fresh_check(env):
    """A file the pipeline could not decide goes back to quarantined (and through every check again) or is rejected; it never becomes clean directly."""
    uid = new_upload(env)
    assert svc(env, "UPDATE mda.uploads SET state = 'needs_attention', reason = 'scan_unavailable' WHERE id = %s", (str(uid),)) == ("rowcount", 1)
    res = svc(env, f"UPDATE mda.uploads SET state = 'clean', reason = NULL, released_object_id = '{release_object(env)}', detected_type = 'pdf', scan_engine = 'X' WHERE id = %s", (str(uid),))
    assert res == ("error", "42501"), res


def test_a_clean_upload_must_be_released_into_its_own_job(env):
    uid = new_upload(env)
    elsewhere = release_object(env, job=seed.job_id(A, "MP02", 1))
    res = svc(env, f"UPDATE mda.uploads SET state = 'clean', released_object_id = '{elsewhere}', detected_type = 'pdf', scan_engine = 'X' WHERE id = %s", (str(uid),))
    assert res == ("error", "42501")


def test_uploads_cannot_be_deleted_by_anyone(env):
    uid = new_upload(env)
    for kw in (dict(actor=ADM, tenant=TA), SVC):
        assert db(env, "DELETE FROM mda.uploads WHERE id = %s", (str(uid),), **kw)[0] == "error"
        assert db(env, "DELETE FROM mda.intake_jobs WHERE upload_id = %s", (str(uid),), **kw)[0] == "error"


# ---------------------------------------------------------------------------------------------- the queue
def test_every_upload_gets_exactly_one_job_in_the_same_transaction(env):
    uid = new_upload(env)
    assert svc(env, "SELECT state, attempts FROM mda.intake_jobs WHERE upload_id = %s", (str(uid),)) == ("rows", [("queued", 0)])
    c = env.conn("mda_authenticator")                                           # an upload whose transaction rolls back leaves no job
    try:
        uid2 = uuid.uuid4()
        with pytest.raises(RuntimeError):
            with S.transaction(c, "mda_authenticated", S.Identity(REV, TA, True, NOW())) as cur:
                cur.execute(INS, (str(uid2), str(TA), str(A_JOB), "d" * 64, f"{TA}/{uid2}")); raise RuntimeError("abort")
    finally: c.close()
    assert svc(env, "SELECT count(*) FROM mda.intake_jobs WHERE upload_id = %s", (str(uid2),)) == ("rows", [(0,)])


def test_two_workers_never_claim_the_same_job(env):
    ids = [new_upload(env) for _ in range(12)]
    claimed, errors = [], []
    def worker(n):
        c = env.conn("mda_service")
        try:
            while True:
                with S.transaction(c, "mda_service", S.Identity(INTAKE_WORKER), switch_role=False) as cur:
                    cur.execute("SELECT upload_id FROM mda.claim_intake_job(%s, 300)", (f"w{n}",)); r = cur.fetchone()
                if r is None: return
                claimed.append(r[0])
        except Exception as e: errors.append(e)
        finally: c.close()
    ts = [threading.Thread(target=worker, args=(i,)) for i in range(4)]
    [t.start() for t in ts]; [t.join(60) for t in ts]
    assert not errors and sorted(map(str, claimed)) == sorted(map(str, ids)), "each job claimed exactly once"


def test_an_expired_lease_makes_the_job_claimable_again_and_counts_the_attempt(env):
    uid = new_upload(env)
    first = svc(env, "SELECT upload_id, attempts FROM mda.claim_intake_job('crashing-worker', 1)")
    assert first[1] == [(str(uid), 1)] or first[1] == [(uid, 1)]
    assert svc(env, "SELECT upload_id FROM mda.claim_intake_job('other', 60)") == ("rows", []), "a live lease is not claimable"
    svc(env, "SELECT pg_sleep(1.2)")
    again = svc(env, "SELECT upload_id, attempts FROM mda.claim_intake_job('other', 60)")[1]
    assert [str(again[0][0]), again[0][1]] == [str(uid), 2]


def test_only_the_service_may_claim_and_a_staff_actor_on_the_service_login_is_refused(env):
    new_upload(env)
    assert db(env, "SELECT * FROM mda.claim_intake_job('w', 60)", actor=REV, tenant=TA, as_service=True) == ("error", "42501")


# ---------------------------------------------------------------------------------------------- limits and environment
def test_a_job_holds_at_most_twenty_live_files_even_under_concurrency(env):
    job = seed.job_id(A, "QC03", 2)
    for _ in range(18): new_upload(env, job=job)
    results = []
    def one():
        uid = uuid.uuid4()
        results.append(db(env, INS, (str(uid), str(TA), str(job), uuid.uuid4().hex * 2, f"{TA}/{uid}"), actor=REV, tenant=TA))
    ts = [threading.Thread(target=one) for _ in range(5)]
    [t.start() for t in ts]; [t.join(60) for t in ts]
    assert sorted(results) == sorted([("rowcount", 1)] * 2 + [("error", "54000")] * 3), results
    rejected = svc(env, "SELECT id FROM mda.uploads WHERE job_id = %s LIMIT 1", (str(job),))[1][0][0]
    svc(env, "UPDATE mda.uploads SET state = 'rejected', reason = 'corrupt_file' WHERE id = %s", (str(rejected),))
    new_upload(env, job=job)                                                                     # a rejected file frees its place


def test_the_same_bytes_to_the_same_job_are_one_upload(env):
    new_upload(env, sha="e" * 64)
    uid = uuid.uuid4()
    assert db(env, INS, (str(uid), str(TA), str(A_JOB), "e" * 64, f"{TA}/{uid}"), actor=REV, tenant=TA) == ("error", "23505")
    new_upload(env, job=seed.job_id(A, "MP02", 1), sha="e" * 64)                               # another job may receive the same bytes (the worker marks it duplicate)
