"""The hand-off, send-report and four-eyes tables against the real runtime roles (migration 0011), without the application: a hand-off binds an
approved message exactly, one approval is never both handed off and sent by the system, a send report needs a hand-off and is corrected at most
once, four-eyes is enforced by the database, nothing is rewritten, and a colleague's role and name are readable only inside the caller's own
practice. Part of: make test-handoff."""
import pytest
from mdb import seed
from test_drafts_api import world, fake, draft, approve, H, D, EMAIL                  # noqa: F401 (fixtures)
from test_extraction_db import superuser
from test_isolation import db, is_denied, TA, TB, A, B

REV, ADM, RO, B_ADM = seed.user_id(A, "reviewer"), seed.user_id(A, "admin"), seed.user_id(A, "readonly"), seed.user_id(B, "admin")
HO = "INSERT INTO mda.draft_handoffs (tenant_id, job_id, draft_id, decision_id, kind, message_sha256) VALUES (%s, %s, %s, %s, %s, %s)"
RP = "INSERT INTO mda.staff_send_reports (tenant_id, job_id, draft_id, decision_id, kind, note) VALUES (%s, %s, %s, %s, %s, %s)"
SI = "INSERT INTO mda.send_intents (tenant_id, job_id, draft_id, decision_id, recipient, message_sha256, transport) VALUES (%s, %s, %s, %s, %s, %s, 'fake')"


def ids(api, jid):
    d = draft(api, jid); a = approve(api, d).json()
    return d, (str(TA), jid, d["id"], a["decision"]["id"])


def test_a_hand_off_binds_exactly_an_approved_message(env, world):
    api, jid, c = world
    d, k = ids(api, jid)
    assert db(env, HO, k + ("gmail", "f" * 64), actor=REV, tenant=TA) == ("error", "42501"), "another message"
    assert db(env, HO, k + ("fax", d["message_sha256"]), actor=REV, tenant=TA) == ("error", "23514"), "an unknown kind"
    assert is_denied(db(env, HO, k + ("gmail", d["message_sha256"]), actor=RO, tenant=TA)), "read-only"
    assert is_denied(db(env, HO, k + ("gmail", d["message_sha256"]), actor=B_ADM, tenant=TB)), "another practice"
    assert db(env, HO, k + ("gmail", d["message_sha256"]), actor=REV, tenant=TA) == ("rowcount", 1)
    rejected = draft(api, jid)
    r = api.post(D(rejected["id"], "/rejections"), headers=H(), json={"message_sha256": rejected["message_sha256"], "reason": "not this one"}).json()
    assert db(env, HO, (str(TA), jid, rejected["id"], r["decision"]["id"], "gmail", rejected["message_sha256"]), actor=REV, tenant=TA) == ("error", "42501"), "a rejected draft"
    assert db(env, "SELECT count(*) FROM mda.draft_handoffs", actor=B_ADM, tenant=TB) == ("rows", [(0,)]), "invisible to another practice"
    superuser(env, "UPDATE mda.draft_handoffs SET kind = 'text'", match="immutable|not allowed|forbid|read-only|cannot")
    superuser(env, "DELETE FROM mda.draft_handoffs", match="immutable|not allowed|forbid|read-only|cannot")


def test_a_hand_off_and_a_system_send_exclude_each_other_in_the_database(env, world):
    api, jid, c = world
    d, k = ids(api, jid)
    assert db(env, HO, k + ("mailto", d["message_sha256"]), actor=REV, tenant=TA) == ("rowcount", 1)
    assert db(env, SI, k + (EMAIL, d["message_sha256"]), actor=REV, tenant=TA) == ("error", "42501"), "handed off, so no system send"
    d2, k2 = ids(api, jid)
    assert db(env, SI, k2 + (EMAIL, d2["message_sha256"]), actor=REV, tenant=TA) == ("rowcount", 1)
    assert db(env, HO, k2 + ("gmail", d2["message_sha256"]), actor=REV, tenant=TA) == ("error", "42501"), "sent by the system, so no hand-off"


def test_a_send_report_needs_a_hand_off_and_is_corrected_at_most_once(env, world):
    api, jid, c = world
    d, k = ids(api, jid)
    assert db(env, RP, k + ("sent_unchanged", None), actor=REV, tenant=TA) == ("error", "42501"), "nothing was handed off"
    assert db(env, HO, k + ("gmail", d["message_sha256"]), actor=REV, tenant=TA) == ("rowcount", 1)
    assert db(env, RP, k + ("sent_changed", None), actor=REV, tenant=TA) == ("error", "23514"), "a changed send needs a note"
    assert db(env, RP, k + ("not_delivered", None), actor=REV, tenant=TA) == ("error", "23514"), "a bounce needs a note"
    assert is_denied(db(env, RP, k + ("sent_unchanged", None), actor=RO, tenant=TA))
    assert db(env, RP, k + ("sent_unchanged", None), actor=REV, tenant=TA) == ("rowcount", 1)
    assert db(env, RP, k + ("not_sent", None), actor=REV, tenant=TA) == ("error", "23514"), "a correction needs a note"
    assert db(env, RP, k + ("not_sent", "I had not pressed send"), actor=REV, tenant=TA) == ("rowcount", 1)
    assert db(env, RP, k + ("sent_unchanged", "sent it now"), actor=REV, tenant=TA) == ("error", "42501"), "corrected once only"
    assert db(env, RP, k + ("not_delivered", "bounced: no such user"), actor=REV, tenant=TA) == ("rowcount", 1)
    assert db(env, RP, k + ("not_delivered", "bounced again"), actor=ADM, tenant=TA) == ("error", "23505"), "one 'not delivered' per approval"
    assert db(env, "SELECT kind, seq FROM mda.staff_send_reports ORDER BY created_at", actor=REV, tenant=TA)[1] == [("sent_unchanged", 1), ("not_sent", 2), ("not_delivered", 1)]
    superuser(env, "UPDATE mda.staff_send_reports SET kind = 'sent_unchanged'", match="immutable|not allowed|forbid|read-only|cannot")


def test_four_eyes_is_enforced_by_the_database(env, world):
    api, jid, c = world
    d = draft(api, jid)                                                          # written by the reviewer
    sel = db(env, "SELECT job_id, message_sha256, recipient, checklist_version FROM mda.chase_drafts WHERE id = %s", (d["id"],), actor=REV, tenant=TA)[1][0]
    dec = ("INSERT INTO mda.draft_decisions (tenant_id, job_id, draft_id, action, message_sha256, recipient, checklist_version) VALUES (%s, %s, %s, 'approve', %s, %s, %s)",
           (str(TA), str(sel[0]), d["id"], sel[1], sel[2], sel[3]))
    assert db(env, *dec, actor=REV, tenant=TA, rollback=True) == ("rowcount", 1), "control: off by default, the author may approve"
    pol = "INSERT INTO mda.tenant_approval_policy (tenant_id, four_eyes, reason) VALUES (%s, true, 'second approver required')"
    assert is_denied(db(env, pol, (str(TA),), actor=REV, tenant=TA)), "only an admin sets the policy"
    assert db(env, pol, (str(TA),), actor=ADM, tenant=TA) == ("rowcount", 1)
    assert db(env, "UPDATE mda.tenant_approval_policy SET last_enabled_at = NULL, version = version + 1", actor=ADM, tenant=TA) == ("error", "42501"), "the database keeps that timestamp"
    assert db(env, *dec, actor=REV, tenant=TA) == ("error", "42501"), "the author cannot approve"
    assert db(env, *dec, actor=ADM, tenant=TA, rollback=True) == ("rowcount", 1), "a colleague can"
    rej = ("INSERT INTO mda.draft_decisions (tenant_id, job_id, draft_id, action, message_sha256, recipient, checklist_version, reason) VALUES (%s, %s, %s, 'reject', %s, %s, %s, 'no')",
           dec[1])
    assert db(env, rej[0].replace("'no'", "'not this'"), rej[1], actor=REV, tenant=TA, rollback=True) == ("rowcount", 1), "the author may still reject"
    assert db(env, "SELECT four_eyes FROM mda.tenant_approval_policy", actor=B_ADM, tenant=TB) == ("rows", []), "per practice"
    superuser(env, "DELETE FROM mda.tenant_approval_policy", match="immutable|not allowed|forbid|read-only|cannot")


def test_a_colleagues_role_and_name_are_visible_only_inside_the_callers_practice(env, world):
    assert db(env, "SELECT mda.member_role(%s, %s), mda.member_name(%s, %s)", (str(TA), str(ADM), str(TA), str(ADM)), actor=REV, tenant=TA) == ("rows", [("admin", "Admin Alder (SYNTHETIC)")])
    assert db(env, "SELECT mda.member_role(%s, %s), mda.member_name(%s, %s)", (str(TB), str(B_ADM), str(TB), str(B_ADM)), actor=REV, tenant=TA) == ("rows", [(None, None)]), "another practice"
    assert db(env, "SELECT mda.member_role(%s, %s)", (str(TA), str(B_ADM)), actor=REV, tenant=TA) == ("rows", [(None,)]), "not a member here"
    assert db(env, "SELECT mda.member_role(%s, %s)", (str(TA), str(ADM)), role="mda_anon") == ("error", "42501")
    assert db(env, "SELECT role FROM mda.memberships WHERE user_id = %s", (str(ADM),), actor=REV, tenant=TA) == ("rows", []), "the table itself stays admin-only"


def test_a_reviewer_sees_a_colleagues_approval_as_valid(env, world):
    """Regression for an M6 defect found in M8: a reviewer saw an admin's approval as stale ('no longer a reviewer or admin') because the
    memberships table is admin-only, and could not export it."""
    api, jid, c = world
    d = draft(api, jid)
    assert approve(api, d, "admin").status_code == 201
    st = api.get(D(d["id"]), headers=H("reviewer")).json()
    assert st["status"] == "approved" and st["stale_reasons"] == []
    r = api.get(D(d["id"], "/export"), headers=H("reviewer"))
    assert r.status_code == 200 and "Approved for manual sending by " in r.text and "a reviewer" not in r.text.split("by ", 1)[1][:12]
