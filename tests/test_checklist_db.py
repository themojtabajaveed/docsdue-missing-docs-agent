"""The checklist's tables against the real runtime roles (migration 0008): who can read and write what, across practices; immutability of
templates, history and snapshots; the guards that tie a link to its job and a job to a template it may use. Part of: make test-checklist."""
import json, uuid
import psycopg2
import pytest
import intake_fixtures as X
import mda_support as M
from mdb import seed, session as S
from requirements import store, template as T
from test_isolation import db, is_denied, NOW, TA, TB, A, B
from test_extraction_db import superuser
from test_extraction_worker import send, A_JOB

REV, ADM, RO = seed.user_id(A, "reviewer"), seed.user_id(A, "admin"), seed.user_id(A, "readonly")
B_ADM, B_REV = seed.user_id(B, "admin"), seed.user_id(B, "reviewer")
B_JOB = seed.job_id(B, seed.CLIENTS[0][1], 1)
OP = dict(actor=S.SYSTEM_PRINCIPAL, as_service=True)
SHA = "a" * 64


def publish(env):
    c = env.conn("mda_service")
    try:
        with S.transaction(c, "mda_service", S.Identity(S.SYSTEM_PRINCIPAL), switch_role=False) as cur: return store.publish_builtins(cur)
    finally: c.close()


def builtin_id(env, key="vat_quarterly"):
    return db(env, "SELECT id FROM mda.requirement_templates WHERE tenant_id IS NULL AND key = %s ORDER BY version DESC LIMIT 1", (key,), actor=REV, tenant=TA)[1][0][0]


@pytest.fixture
def pub(env): publish(env); return env


def assign(env, job=A_JOB, tenant=TA, actor=REV, key="vat_quarterly"):
    return db(env, "INSERT INTO mda.job_checklists (tenant_id, job_id, template_id) VALUES (%s, %s, %s)", (str(tenant), str(job), str(builtin_id(env, key))), actor=actor, tenant=tenant)


# ============================================================================================ templates
def test_builtins_are_published_once_per_content_and_only_by_the_operator(env):
    first = publish(env)
    assert {x["key"]: x["published"] for x in first} == {"ltd_year_end": True, "sole_trader_sa": True, "vat_quarterly": True}
    assert all(not x["published"] for x in publish(env)), "publishing again is a no-op"
    t = T.builtins()["vat_quarterly"]
    ins = ("INSERT INTO mda.requirement_templates (tenant_id, key, version, title, period_kind, supported_for_pilot, practitioner_reviewed, content, content_sha256) "
           "VALUES (NULL, 'vat_quarterly', 99, %s, 'vat_quarter', true, false, %s::jsonb, %s)")
    args = (t.content["title"], json.dumps(t.content), "b" * 64)
    assert is_denied(db(env, ins, args, actor=ADM, tenant=TA)), "an admin cannot publish a built-in"
    assert is_denied(db(env, ins, args, actor=seed.user_id(A, "admin"), as_service=True)), "the service as anyone but the operator cannot either"


def test_built_ins_are_visible_to_every_practice_and_a_practice_copy_only_to_its_own(pub):
    t = T.builtins()["vat_quarterly"]
    ins = ("INSERT INTO mda.requirement_templates (tenant_id, key, version, title, period_kind, supported_for_pilot, practitioner_reviewed, content, content_sha256) "
           "VALUES (%s, 'vat_quarterly', 1, %s, 'vat_quarter', true, %s, %s::jsonb, %s) RETURNING id")
    assert is_denied(db(pub, ins, (str(TA), t.content["title"], False, json.dumps(t.content), SHA), actor=REV, tenant=TA)), "reviewers cannot add templates"
    assert is_denied(db(pub, ins, (str(TA), t.content["title"], True, json.dumps(t.content), SHA), actor=ADM, tenant=TA)), "no practice copy marks itself practitioner-reviewed"
    assert is_denied(db(pub, ins, (str(TB), t.content["title"], False, json.dumps(t.content), SHA), actor=ADM, tenant=TA)), "not into another practice"
    kind, r = db(pub, ins, (str(TA), t.content["title"], False, json.dumps(t.content), SHA), actor=ADM, tenant=TA)
    assert kind == "rows"
    mine = r[0][0]
    assert db(pub, "SELECT count(*) FROM mda.requirement_templates", actor=B_REV, tenant=TB)[1][0][0] == 3
    assert db(pub, "SELECT count(*) FROM mda.requirement_templates", actor=RO, tenant=TA)[1][0][0] == 4
    assert is_denied(db(pub, "INSERT INTO mda.job_checklists (tenant_id, job_id, template_id) VALUES (%s, %s, %s)", (str(TB), str(B_JOB), str(mine)), actor=B_ADM, tenant=TB)), \
        "another practice cannot use our copy"


def test_templates_and_snapshots_are_immutable_even_to_the_superuser(pub):
    tid = builtin_id(pub)
    superuser(pub, "UPDATE mda.requirement_templates SET title = 'x' WHERE id = %s", (str(tid),), match="immutable|not allowed|forbid|read-only|cannot")
    superuser(pub, "DELETE FROM mda.requirement_templates WHERE id = %s", (str(tid),), match="immutable|not allowed|forbid|read-only|cannot")


# ============================================================================================ the job's checklist and its history
def test_a_job_checklist_moves_its_version_by_one_and_only_reviewers_assign(pub):
    assert is_denied(assign(pub, actor=RO)), "read-only cannot assign"
    assert assign(pub) == ("rowcount", 1)
    sa = builtin_id(pub, "sole_trader_sa")
    assert db(pub, "UPDATE mda.job_checklists SET template_id = %s, version = 3 WHERE job_id = %s", (str(sa), str(A_JOB)), actor=REV, tenant=TA) == ("error", "40001")
    assert db(pub, "UPDATE mda.job_checklists SET template_id = %s, version = 2 WHERE job_id = %s", (str(sa), str(A_JOB)), actor=REV, tenant=TA) == ("rowcount", 1)
    assert is_denied(db(pub, "UPDATE mda.job_checklists SET template_id = %s, version = 3 WHERE job_id = %s", (str(sa), str(A_JOB)), actor=B_REV, tenant=TB))
    assert is_denied(db(pub, "DELETE FROM mda.job_checklists WHERE job_id = %s", (str(A_JOB),), actor=ADM, tenant=TA))


HIST = [("job_facts", "INSERT INTO mda.job_facts (tenant_id, job_id, key, value) VALUES (%s, %s, 'vat_scheme', '\"standard\"')"),
        ("requirement_decisions", "INSERT INTO mda.requirement_decisions (tenant_id, job_id, item_key, action, item_sha256, reason) VALUES (%s, %s, 'sales_invoices', 'waive', '" + SHA + "', 'no sales this quarter')"),
        ("job_manual_items", "INSERT INTO mda.job_manual_items (tenant_id, job_id, item_key, label, request, reason) VALUES (%s, %s, 'manual_van', 'Van finance agreement', 'the van finance agreement', 'asked by the partner')")]


@pytest.mark.parametrize("table,ins", HIST)
def test_practitioner_history_is_append_only_tenant_scoped_and_reviewer_written(pub, table, ins):
    assert is_denied(db(pub, ins, (str(TA), str(A_JOB)), actor=RO, tenant=TA)), "read-only cannot write"
    assert is_denied(db(pub, ins, (str(TA), str(A_JOB)), actor=B_ADM, tenant=TB)), "another practice cannot write ours"
    assert is_denied(db(pub, ins, (str(TB), str(A_JOB)), actor=B_ADM, tenant=TB)), "nor attach its rows to our job"
    assert db(pub, ins, (str(TA), str(A_JOB)), actor=REV, tenant=TA) == ("rowcount", 1)
    assert db(pub, f"SELECT count(*) FROM mda.{table}", actor=B_ADM, tenant=TB)[1][0][0] == 0
    assert is_denied(db(pub, f"UPDATE mda.{table} SET created_at = now()", actor=ADM, tenant=TA))
    assert is_denied(db(pub, f"DELETE FROM mda.{table}", actor=ADM, tenant=TA))
    superuser(pub, f"DELETE FROM mda.{table}", match="immutable|not allowed|forbid|read-only|cannot")


def test_a_decision_needs_a_reason_and_a_known_action(pub):
    q = "INSERT INTO mda.requirement_decisions (tenant_id, job_id, item_key, action, item_sha256, reason) VALUES (%s, %s, 'sales_invoices', %s, %s, %s)"
    assert db(pub, q, (str(TA), str(A_JOB), "waive", SHA, "  "), actor=REV, tenant=TA)[0] == "error"
    assert db(pub, q, (str(TA), str(A_JOB), "complete", SHA, "because"), actor=REV, tenant=TA)[0] == "error"
    assert db(pub, q, (str(TA), str(A_JOB), "waive", "x", "because"), actor=REV, tenant=TA)[0] == "error"


def test_an_evidence_link_must_name_a_document_of_the_same_job(pub):
    api = pub.client()
    uid = send(pub, api, X.text_pdf([["ACME LTD", "Invoice date: 13/02/2026", "Total due: £10.00"]]))
    other_job = seed.job_id(A, seed.CLIENTS[1][1], 1)
    q = "INSERT INTO mda.evidence_links (tenant_id, job_id, item_key, upload_id, action, item_sha256, reason) VALUES (%s, %s, 'purchase_invoices', %s, 'accept', %s, 'checked')"
    assert db(pub, q, (str(TA), str(other_job), str(uid), SHA), actor=REV, tenant=TA) == ("error", "22023")
    assert db(pub, q, (str(TA), str(A_JOB), str(uid), SHA), actor=REV, tenant=TA) == ("rowcount", 1)
    r = db(pub, q, (str(TB), str(B_JOB), str(uid), SHA), actor=B_REV, tenant=TB)
    assert is_denied(r) or r == ("error", "22023"), "another practice cannot link our document (the guard cannot even see it)"


def test_aliases_are_admin_only_and_can_only_be_revoked_once(pub):
    cid = seed.client_id(A, seed.CLIENTS[0][1])
    q = "INSERT INTO mda.client_aliases (tenant_id, client_id, alias) VALUES (%s, %s, 'Fenwick Bakes') RETURNING id"
    assert is_denied(db(pub, q, (str(TA), str(cid)), actor=REV, tenant=TA))
    aid = db(pub, q, (str(TA), str(cid)), actor=ADM, tenant=TA)[1][0][0]
    assert db(pub, "UPDATE mda.client_aliases SET revoked_at = now() WHERE id = %s", (str(aid),), actor=ADM, tenant=TA) == ("rowcount", 1)
    assert db(pub, "UPDATE mda.client_aliases SET revoked_at = now() WHERE id = %s", (str(aid),), actor=ADM, tenant=TA)[0] == "error"
    assert db(pub, "UPDATE mda.client_aliases SET alias = 'x' WHERE id = %s", (str(aid),), actor=ADM, tenant=TA)[0] == "error"
    assert db(pub, "SELECT count(*) FROM mda.client_aliases", actor=B_ADM, tenant=TB)[1][0][0] == 0


def test_the_acceptance_policy_is_admin_only_with_a_reason_and_a_version(pub):
    q = "INSERT INTO mda.tenant_checklist_policy (tenant_id, auto_accept, reason) VALUES (%s, true, 'synthetic demo practice')"
    assert is_denied(db(pub, q, (str(TA),), actor=REV, tenant=TA))
    assert db(pub, q, (str(TA),), actor=ADM, tenant=TA) == ("rowcount", 1)
    assert db(pub, "UPDATE mda.tenant_checklist_policy SET auto_accept = false, version = 1", actor=ADM, tenant=TA) == ("error", "40001")
    assert db(pub, "UPDATE mda.tenant_checklist_policy SET auto_accept = false, version = 2", actor=ADM, tenant=TA) == ("rowcount", 1)
    assert is_denied(db(pub, "UPDATE mda.tenant_checklist_policy SET auto_accept = true, version = 3", actor=B_ADM, tenant=TB))


def test_snapshots_are_content_addressed_immutable_and_never_cross_practices(pub):
    assign(pub)
    c = pub.conn("mda_authenticator")
    try:
        with S.transaction(c, "mda_authenticated", S.Identity(REV, TA, True, NOW())) as cur:
            a = store.compute(cur, TA, A_JOB, True)
        with S.transaction(c, "mda_authenticated", S.Identity(REV, TA, True, NOW())) as cur:
            b = store.compute(cur, TA, A_JOB, True)
    finally: c.close()
    assert a["checklist_version"] == b["checklist_version"] and a["snapshot"]["id"] == b["snapshot"]["id"], "same inputs, same snapshot"
    assert db(pub, "SELECT count(*) FROM mda.checklist_snapshots", actor=B_ADM, tenant=TB)[1][0][0] == 0
    assert is_denied(db(pub, "UPDATE mda.checklist_snapshots SET result = '{}'", actor=ADM, tenant=TA))
    superuser(pub, "UPDATE mda.checklist_snapshots SET result = '{}'", match="immutable|not allowed|forbid|read-only|cannot")
    q = ("INSERT INTO mda.checklist_snapshots (tenant_id, job_id, template_id, template_sha256, engine_version, inputs_sha256, result) "
         "VALUES (%s, %s, %s, %s, 'm5.1', %s, '{}'::jsonb)")
    assert is_denied(db(pub, q, (str(TA), str(A_JOB), str(builtin_id(pub)), SHA, "c" * 64), actor=RO, tenant=TA)), "read-only does not store snapshots"


def test_a_tampered_template_row_is_refused_by_the_engine(pub):
    assign(pub)
    c = pub.conn("mda_authenticator")
    try:
        with S.transaction(c, "mda_authenticated", S.Identity(REV, TA, True, NOW())) as cur:
            inp = store.gather(cur, TA, A_JOB)
    finally: c.close()
    inp["template"]["content"]["items"][0]["label"] = "Something else"
    with pytest.raises(store.Integrity): store.to_engine(inp)


def test_the_template_guard_holds_even_where_row_level_security_does_not_apply(pub):
    t = T.builtins()["vat_quarterly"]
    kind, r = db(pub, ("INSERT INTO mda.requirement_templates (tenant_id, key, version, title, period_kind, supported_for_pilot, practitioner_reviewed, content, content_sha256) "
                       "VALUES (%s, 'vat_quarterly', 1, %s, 'vat_quarter', true, false, %s::jsonb, %s) RETURNING id"), (str(TA), t.content["title"], json.dumps(t.content), SHA), actor=ADM, tenant=TA)
    ours = r[0][0]
    superuser(pub, "INSERT INTO mda.job_checklists (tenant_id, job_id, template_id) VALUES (%s, %s, %s)", (str(TB), str(B_JOB), str(ours)), match="not available to this practice")
