"""The draft and approval tables against the real runtime roles (migration 0009): immutable versions with a database-computed message hash, one
decision per version bound to exactly that message, exports only of an approved message, and nothing across practices. Part of: make test-approval."""
import hashlib, json
import pytest
import mda_support as M
from mdb import seed
from test_drafts_api import world, fake, approve, draft, EMAIL                                 # noqa: F401 (fixtures)
from test_extraction_db import superuser
from test_isolation import db, is_denied, TA, TB, A, B

REV, ADM, RO, B_ADM = seed.user_id(A, "reviewer"), seed.user_id(A, "admin"), seed.user_id(A, "readonly"), seed.user_id(B, "admin")


def row(env, did):
    return db(env, "SELECT job_id, version, snapshot_id, checklist_version, recipient, subject, body, message_sha256, items FROM mda.chase_drafts WHERE id = %s", (did,), actor=REV, tenant=TA)[1][0]


INS = ("INSERT INTO mda.chase_drafts (tenant_id, job_id, version, based_on, snapshot_id, checklist_version, recipient, subject, body, items, origin) "
       "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s::jsonb, %s)")


def test_the_database_computes_the_message_hash(env, world):
    api, jid, c = world
    d = draft(api, jid)
    job, v, snap, cv, to, subj, body, sha, items = row(env, d["id"])
    assert sha == hashlib.sha256(f"{to}\n{subj}\n{body}".encode()).hexdigest() == d["message_sha256"]


def test_versions_move_by_one_edits_keep_the_recipient_and_nothing_is_rewritten(env, world):
    api, jid, c = world
    d = draft(api, jid)
    job, v, snap, cv, to, subj, body, sha, items = row(env, d["id"])
    args = lambda **o: tuple({"t": str(TA), "j": str(job), "v": 3, "b": d["id"], "s": str(snap), "cv": cv, "to": to, "subj": subj, "body": body + " edit", "items": json.dumps(items), "o": "edited", **o}.values())
    assert db(env, INS, args(), actor=REV, tenant=TA) == ("error", "40001"), "skipping a version"
    assert db(env, INS, args(v=2, to="other@example.test"), actor=REV, tenant=TA) == ("error", "42501"), "an edit cannot change the recipient"
    assert db(env, INS, args(v=2, s=str(snap), cv="0" * 64), actor=REV, tenant=TA) == ("error", "22023"), "the checklist version is the snapshot's"
    assert is_denied(db(env, INS, args(v=2), actor=RO, tenant=TA)), "read-only cannot draft"
    assert db(env, INS, args(v=2), actor=REV, tenant=TA) == ("rowcount", 1)
    assert is_denied(db(env, "UPDATE mda.chase_drafts SET body = 'changed after the fact'", actor=ADM, tenant=TA))
    superuser(env, "UPDATE mda.chase_drafts SET body = 'changed after the fact'", match="immutable|not allowed|forbid|read-only|cannot")
    superuser(env, "DELETE FROM mda.chase_drafts", match="immutable|not allowed|forbid|read-only|cannot")


DEC = "INSERT INTO mda.draft_decisions (tenant_id, job_id, draft_id, action, message_sha256, recipient, checklist_version, reason) VALUES (%s, %s, %s, %s, %s, %s, %s, %s)"


def test_a_decision_binds_exactly_the_draft_and_there_is_one_per_version(env, world):
    api, jid, c = world
    d = draft(api, jid)
    job, v, snap, cv, to, subj, body, sha, items = row(env, d["id"])
    base = [str(TA), str(job), d["id"], "approve", sha, to, cv, None]
    for i, bad in ((4, "f" * 64), (5, "other@example.test"), (6, "0" * 64)):
        x = list(base); x[i] = bad
        assert db(env, DEC, tuple(x), actor=REV, tenant=TA) == ("error", "40001"), f"field {i}"
    assert db(env, DEC, tuple(base[:3] + ["reject"] + base[4:]), actor=REV, tenant=TA)[0] == "error", "a rejection needs a reason"
    assert is_denied(db(env, DEC, tuple(base), actor=RO, tenant=TA))
    assert db(env, DEC, tuple(base), actor=REV, tenant=TA) == ("rowcount", 1)
    assert db(env, DEC, tuple(base), actor=ADM, tenant=TA) == ("error", "23505"), "one decision per version"
    superuser(env, "UPDATE mda.draft_decisions SET action = 'reject'", match="immutable|not allowed|forbid|read-only|cannot")


def test_an_older_version_cannot_be_decided(env, world):
    api, jid, c = world
    d = draft(api, jid)
    v2 = api.post(f"/v1/tenants/{TA}/drafts/{d['id']}/versions", headers=M.bearer(REV), json={"version": 1, "subject": d["subject"], "body": d["body"] + "\nThanks."}).json()
    job, v, snap, cv, to, subj, body, sha, items = row(env, d["id"])
    assert db(env, DEC, (str(TA), str(job), d["id"], "approve", sha, to, cv, None), actor=REV, tenant=TA) == ("error", "40001")


def test_only_an_approved_message_is_exported_exactly_as_approved(env, world):
    api, jid, c = world
    d = draft(api, jid)
    job, v, snap, cv, to, subj, body, sha, items = row(env, d["id"])
    db(env, DEC, (str(TA), str(job), d["id"], "reject", sha, to, cv, "not right"), actor=REV, tenant=TA)
    dec = db(env, "SELECT id FROM mda.draft_decisions WHERE draft_id = %s", (d["id"],), actor=REV, tenant=TA)[1][0][0]
    q = "INSERT INTO mda.draft_exports (tenant_id, job_id, draft_id, decision_id, message_sha256) VALUES (%s, %s, %s, %s, %s)"
    assert db(env, q, (str(TA), str(job), d["id"], str(dec), sha), actor=REV, tenant=TA) == ("error", "42501"), "a rejected draft is not exported"
    superuser(env, q, (str(TA), str(job), d["id"], str(dec), sha), match="only an approved message")


def test_nothing_crosses_practices(env, world):
    api, jid, c = world
    d = draft(api, jid)
    assert approve(api, d).status_code == 201
    for t in ("chase_drafts", "draft_decisions"):
        assert db(env, f"SELECT count(*) FROM mda.{t}", actor=B_ADM, tenant=TB)[1][0][0] == 0
        assert db(env, f"SELECT count(*) FROM mda.{t}", actor=RO, tenant=TA)[1][0][0] == 1
    job, v, snap, cv, to, subj, body, sha, items = row(env, d["id"])
    r = db(env, INS, (str(TB), str(job), 2, d["id"], str(snap), cv, to, subj, body + "x", json.dumps(items), "edited"), actor=B_ADM, tenant=TB)
    assert is_denied(r) or r == ("error", "22023"), "another practice cannot add a version to our draft (its guard cannot even see our snapshot)"
