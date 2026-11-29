"""Database-level guarantees checked against the real runtime roles. Part of: make test-isolation
(structure of the roles and policies, deployment separation, actor recording, audit content, revocation and MFA enforced by the database itself)."""
import datetime as dt, uuid
import psycopg2, pytest
import mda_support as M
from mdb import seed, session as S
from mdb.store import LocalObjectStore
from intake.worker import INTAKE_WORKER
from test_isolation import db, snapshot, TA, TB, A, B, A_CLIENT, B_CLIENT, A_JOB, NOW

ALL_ROLES = ("mda_owner", "mda_authenticator", "mda_authenticated", "mda_anon", "mda_service", "mda_policy", "mda_audit", "mda_queue", "mda_link", "mda_linkdef")
RUNTIME = ("mda_authenticator", "mda_authenticated", "mda_anon", "mda_service")


def q(env, sql, *p):
    c = env.admin()
    try:
        with c.cursor() as cur: cur.execute(sql, p or None); return cur.fetchall()
    finally: c.close()


# ================================================================================================ roles and policy structure
def test_no_role_is_privileged(env):
    rows = q(env, "SELECT rolname, rolsuper, rolcreaterole, rolcreatedb, rolreplication, rolbypassrls, rolcanlogin, rolinherit FROM pg_roles WHERE rolname = ANY(%s) ORDER BY 1", list(ALL_ROLES))
    assert [r[0] for r in rows] == sorted(ALL_ROLES)
    for name, sup, crole, cdb, repl, bypass, login, inherit in rows:
        assert not (sup or crole or cdb or repl or bypass), f"{name} has a privileged attribute"
    login = {r[0] for r in rows if r[6]}
    assert login == {"mda_authenticator", "mda_service"}, f"only the API login and the service login may log in, got {login}"
    assert dict((r[0], r[7]) for r in rows)["mda_authenticator"] is False, "the API login must be NOINHERIT"


def test_the_api_login_has_no_privileges_of_its_own(env):
    """mda_authenticator can only SET ROLE to the two runtime roles; on its own it can touch nothing."""
    for t in ("tenants", "users", "memberships", "clients", "jobs", "storage_objects", "audit_events", "deployment", "uploads", "intake_jobs", "upload_links", "link_sessions", "document_previews", "model_configs", "model_config_blocks", "tenant_extraction_policy", "extraction_results", "extraction_fields", "field_reviews", "extraction_attempts", "extraction_raw_replies", "extraction_usage", "extraction_jobs"):
        assert q(env, "SELECT has_table_privilege('mda_authenticator', %s, 'SELECT') OR has_table_privilege('mda_authenticator', %s, 'INSERT') OR has_table_privilege('mda_authenticator', %s, 'UPDATE') OR has_table_privilege('mda_authenticator', %s, 'DELETE')", *([f"mda.{t}"] * 4)) == [(False,)], t
    assert q(env, "SELECT has_schema_privilege('mda_authenticator', 'mda', 'USAGE')") == [(False,)]
    c = env.conn("mda_authenticator")
    try:
        c.autocommit = True
        with c.cursor() as cur:
            for r in ("mda_owner", "mda_service", "mda_policy", "mda_audit", "mda_queue", "mda_linkdef", "mda_review"):
                with pytest.raises(psycopg2.Error) as ei: cur.execute(f"SET ROLE {r}")
                assert ei.value.pgcode == "42501", f"mda_authenticator must not be able to become {r}"
            cur.execute("SET ROLE mda_authenticated"); cur.execute("RESET ROLE")
            with pytest.raises(psycopg2.Error): cur.execute("SELECT count(*) FROM mda.clients")
    finally: c.close()


def test_runtime_roles_own_nothing_and_public_has_nothing(env):
    owners = q(env, "SELECT DISTINCT relowner::regrole::text FROM pg_class WHERE relnamespace = 'mda'::regnamespace")
    assert {r[0] for r in owners} == {"mda_owner"}
    fn_owners = {r[0]: r[1] for r in q(env, "SELECT proname, proowner::regrole::text FROM pg_proc WHERE pronamespace = 'mda'::regnamespace")}
    assert fn_owners["actor_role"] == fn_owners["actor_is_service"] == fn_owners["member_role"] == fn_owners["member_name"] == "mda_policy"
    assert {fn_owners[f] for f in ("audit_row", "record_event", "audit_export", "audit_download", "verify_audit_chain", "audit_hash", "audit_chain")} == {"mda_audit"}
    assert {fn_owners[f] for f in ("enqueue_upload", "claim_intake_job", "intake_queue_health")} == {"mda_queue"}
    assert {fn_owners[f] for f in ("link_resolve", "link_session_ok", "link_files_remaining", "link_view", "link_unlock", "link_add_upload", "link_status")} == {"mda_linkdef"}
    assert fn_owners["audit_preview"] == "mda_audit"
    assert {fn_owners[f] for f in ("enqueue_extraction", "claim_extraction_job", "reserve_extraction_call", "request_extraction_retry", "extraction_queue_health",
                                   "extraction_policy_guard")} == {"mda_queue"}
    assert {fn_owners[f] for f in ("claim_send_intent", "record_send_event")} == {"mda_queue"}
    assert fn_owners["review_extraction"] == "mda_review"
    assert not [n for n, o in fn_owners.items() if o in RUNTIME]
    public_tbl = q(env, "SELECT c.relname FROM pg_class c, aclexplode(c.relacl) a WHERE c.relnamespace = 'mda'::regnamespace AND a.grantee = 0")
    assert public_tbl == [], "PUBLIC must hold no privileges on any table"
    public_fn = q(env, "SELECT p.proname FROM pg_proc p, aclexplode(coalesce(p.proacl, acldefault('f', p.proowner))) a WHERE p.pronamespace = 'mda'::regnamespace AND a.grantee = 0")
    assert public_fn == [], "PUBLIC must not be able to execute any function"
    assert q(env, "SELECT has_schema_privilege('mda_anon', 'mda', 'USAGE')") == [(False,)]
    assert q(env, "SELECT has_database_privilege('public', current_database(), 'CONNECT')") == [(False,)]


def test_every_table_in_the_schema_forces_row_level_security_and_has_policies(env):
    rows = q(env, "SELECT c.relname, c.relrowsecurity, c.relforcerowsecurity, (SELECT count(*) FROM pg_policy p WHERE p.polrelid = c.oid) FROM pg_class c WHERE c.relnamespace = 'mda'::regnamespace AND c.relkind IN ('r','p') ORDER BY 1")
    assert {r[0] for r in rows} == {"audit_events", "clients", "deployment", "jobs", "memberships", "storage_objects", "tenants", "users", "uploads", "intake_jobs", "upload_links", "link_sessions", "document_previews", "model_configs", "model_config_blocks", "tenant_extraction_policy", "extraction_results", "extraction_fields", "field_reviews", "extraction_attempts", "extraction_raw_replies", "extraction_usage", "extraction_jobs",
                                    "requirement_templates", "job_checklists", "job_facts", "evidence_links", "requirement_decisions", "job_manual_items", "client_aliases",
                                    "tenant_checklist_policy", "checklist_snapshots", "chase_drafts", "draft_decisions", "draft_exports", "send_allowlist", "send_intents", "send_events", "tenant_approval_policy", "draft_handoffs", "staff_send_reports"}
    for name, rls, force, n in rows:
        assert rls and force, f"{name}: row-level security must be enabled AND forced"
        assert n >= 2, f"{name}: expected explicit policies, found {n}"
    tenant_tables = [r[0] for r in q(env, "SELECT table_name FROM information_schema.columns WHERE table_schema = 'mda' AND column_name = 'tenant_id' ORDER BY 1")]
    assert tenant_tables == ["audit_events", "chase_drafts", "checklist_snapshots", "client_aliases", "clients", "document_previews", "draft_decisions", "draft_exports", "draft_handoffs", "evidence_links", "extraction_attempts", "extraction_fields",
                            "extraction_jobs", "extraction_raw_replies", "extraction_results", "extraction_usage", "field_reviews", "intake_jobs", "job_checklists",
                            "job_facts", "job_manual_items", "jobs", "link_sessions", "memberships", "requirement_decisions", "requirement_templates", "send_allowlist", "send_events", "send_intents", "staff_send_reports", "storage_objects",
                            "tenant_approval_policy", "tenant_checklist_policy", "tenant_extraction_policy", "upload_links", "uploads"]
    # model_configs and model_config_blocks are deployment-wide by design (ADR-010); requirement_templates.tenant_id is NULL for a built-in (ADR-011)


def test_security_definer_functions_pin_search_path_and_belong_to_the_narrow_definer_roles(env):
    """A SECURITY DEFINER function without a pinned search_path can be hijacked by a schema or operator the caller controls."""
    rows = q(env, """SELECT p.proname, pg_get_userbyid(p.proowner), p.proconfig FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace
                     WHERE n.nspname = 'mda' AND p.prosecdef ORDER BY 1""")
    names = {r[0]: r for r in rows}
    assert set(names) == {"actor_role", "actor_is_service", "audit_row", "record_event", "audit_export", "audit_download", "verify_audit_chain",
                          "enqueue_upload", "claim_intake_job", "intake_queue_health", "audit_preview",
                          "link_resolve", "link_session_ok", "link_files_remaining", "link_view", "link_unlock", "link_add_upload", "link_status",
                          "enqueue_extraction", "claim_extraction_job", "reserve_extraction_call", "request_extraction_retry", "extraction_queue_health",
                          "extraction_policy_guard", "review_extraction", "claim_send_intent", "record_send_event", "member_role", "member_name"}, sorted(names)
    for name, (_, owner, config) in names.items():
        assert config and any(c.startswith("search_path=pg_catalog, mda") or c.startswith("search_path=pg_catalog,mda") for c in config), f"{name} does not pin search_path: {config}"
        assert owner == ("mda_policy" if name in ("actor_role", "actor_is_service", "member_role", "member_name") else "mda_review" if name == "review_extraction"
                         else "mda_queue" if "intake" in name or "extraction" in name or name in ("enqueue_upload", "claim_send_intent", "record_send_event")
                         else "mda_linkdef" if name.startswith("link_") else "mda_audit"), (name, owner)
    invoker = q(env, "SELECT count(*) FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace WHERE n.nspname = 'mda' AND NOT p.prosecdef AND p.proname IN ('actor_role','actor_is_service','audit_row','record_event','audit_export','audit_download','verify_audit_chain')")
    assert invoker == [(0,)]


def test_triggers_refuse_identity_column_changes_even_when_column_grants_would_allow_them(env):
    """The column grants already block these updates for the runtime roles; the trigger is the second barrier and must hold on its own (checked as the superuser,
    who ignores grants, with a session actor set)."""
    a = seed.user_id(A, "admin")
    for col, val in (("tenant_id", str(TB)), ("created_by", str(a)), ("created_at", "2000-01-01"), ("id", str(uuid.uuid4()))):
        c = env.admin()
        try:
            c.autocommit = False; cur = c.cursor()
            cur.execute("SELECT set_config('app.actor_id', %s, true)", (str(a),))
            cur.execute("SAVEPOINT s")
            with pytest.raises(psycopg2.Error) as ei: cur.execute(f"UPDATE mda.clients SET {col} = %s::{'uuid' if col != 'created_at' else 'timestamptz'} WHERE id = %s", (val, str(A_CLIENT)))
            assert ei.value.pgcode == "42501" and "immutable" in str(ei.value), (col, ei.value)
        finally: c.rollback(); c.close()


def test_record_event_names_the_missing_actor(env):
    c = env.conn("mda_service")
    try:
        with pytest.raises(psycopg2.Error) as ei:
            with S.transaction(c, "mda_service", S.Identity(None, TA), switch_role=False) as cur:
                cur.execute("SELECT mda.record_event('x.y', 'clients', NULL, '{}'::jsonb)")
        assert ei.value.pgcode == "42501" and "no actor" in str(ei.value), ei.value
    finally: c.close()


def test_composite_foreign_keys_reject_cross_tenant_references_on_every_child_table(env):
    """The row-level policy checks the new row's own tenant; only the composite (tenant_id, id) foreign keys stop a row of tenant A from pointing at tenant B."""
    admin = seed.user_id(A, "admin"); oid, oid2 = uuid.uuid4(), uuid.uuid4()
    job = "INSERT INTO mda.jobs (tenant_id, client_id, title, period_start, period_end) VALUES (%s, %s, 'x', '2025-01-01', '2025-12-31')"
    obj = ("INSERT INTO mda.storage_objects (id, tenant_id, job_id, object_key, filename, content_type, size_bytes, sha256) VALUES (%s, %s, %s, %s, 'e.txt', 'text/plain', 1, %s)")
    upl = ("INSERT INTO mda.uploads (id, tenant_id, job_id, filename, declared_content_type, size_bytes, sha256, quarantine_key) VALUES (%s, %s, %s, 'e.txt', 'text/plain', 1, %s, %s)")
    uid, uid2, b_job = uuid.uuid4(), uuid.uuid4(), str(seed.job_id(B, "FB01", 1))
    svc = dict(as_service=True)                                       # since M3a only the intake worker (service) creates storage_objects
    for label, statement, own, cross, who, kw in (("jobs -> clients", job, (str(TA), str(A_CLIENT)), (str(TA), str(B_CLIENT)), admin, {}),
                                                  ("storage_objects -> jobs", obj, (str(oid), str(TA), str(A_JOB), f"{TA}/{oid}", "0" * 64), (str(oid2), str(TA), b_job, f"{TA}/{oid2}", "0" * 64), S.SYSTEM_PRINCIPAL, svc),
                                                  ("uploads -> jobs", upl, (str(uid), str(TA), str(A_JOB), "0" * 64, f"{TA}/{uid}"), (str(uid2), str(TA), b_job, "0" * 64, f"{TA}/{uid2}"), admin, {})):
        ok = db(env, statement, own, actor=who, tenant=TA, iat=NOW(), mfa=True, **kw)
        assert ok[0] == "rows" or ok == ("rowcount", 1), (label, "the legitimate reference must work, or this test proves nothing", ok)
        res = db(env, statement, cross, actor=who, tenant=TA, **kw)
        assert res == ("error", "23503"), (label, res)


def test_the_table_owner_cannot_read_data_even_though_it_owns_the_tables(env):
    c = env.admin()
    try:
        c.autocommit = True
        with c.cursor() as cur:
            cur.execute("SET ROLE mda_owner")
            for t in ("clients", "jobs", "storage_objects", "memberships", "audit_events", "tenants"):
                cur.execute(f"SELECT count(*) FROM mda.{t}"); assert cur.fetchone()[0] == 0, f"FORCE RLS: the owner must see no rows of {t}"
            with pytest.raises(psycopg2.Error) as ei: cur.execute("INSERT INTO mda.clients (tenant_id, name) VALUES (gen_random_uuid(), 'x')")
            assert ei.value.pgcode in ("42501", "23503") or "row-level" in str(ei.value)
            cur.execute("SELECT set_config('app.actor_id', %s, false)", (str(S.SYSTEM_PRINCIPAL),))
            with pytest.raises(psycopg2.Error) as ei: cur.execute("INSERT INTO mda.users (id, kind, display_name) VALUES (gen_random_uuid(), 'service', 'rogue')")
            assert "row-level security" in str(ei.value), "the owner's only write path is the single bootstrap row"
    finally: c.close()


# ================================================================================================ deployment separation (demo vs real data)
def _tenant_insert(env, synthetic, actor=S.SYSTEM_PRINCIPAL):
    tid = uuid.uuid4()
    return db(env, "INSERT INTO mda.tenants (id, name, slug, is_synthetic) VALUES (%s, 'T', %s, %s)", (str(tid), f"t-{tid.hex[:10]}", synthetic), actor=actor, tenant=tid, as_service=True)


def test_demo_deployment_accepts_only_synthetic_tenants(env):
    assert _tenant_insert(env, True) == ("rowcount", 1)
    res = _tenant_insert(env, False)
    assert res == ("error", "42501"), res


def test_production_deployment_accepts_only_real_tenants_and_the_seed_refuses_it(cluster, workdir):
    p = M.build_database(cluster, "proddb", workdir / "prod_store", environment="production", do_seed=False)
    assert _tenant_insert(p, True) == ("error", "42501")
    assert _tenant_insert(p, False) == ("rowcount", 1)
    svc = p.conn("mda_service")
    try:
        with pytest.raises(RuntimeError, match="refusing to seed"): seed.seed(svc, LocalObjectStore(workdir / "prod_store"), "production")
    finally: svc.close()
    assert q(p, "SELECT count(*) FROM mda.tenants WHERE is_synthetic") == [(0,)]


def test_undeclared_environment_refuses_to_create_tenants(cluster, workdir):
    u = M.build_database(cluster, "undeclared", workdir / "undeclared", environment="demo", do_seed=False)
    c = u.admin(); c.autocommit = True
    # a database whose environment row was never declared: build one from scratch without declaring
    cluster.create_database("nodecl")
    from mdb import migrate, roles
    a = cluster.connect("nodecl"); roles.provision(a, "nodecl", cluster.passwords); migrate.Migrator(a).up(); a.close()
    e = M.Env(cluster, "nodecl", workdir / "nodecl")
    assert _tenant_insert(e, True) == ("error", "42501")


def test_deployment_environment_is_immutable_even_for_the_owner_and_a_superuser(env):
    c = env.admin(); c.autocommit = True
    with c.cursor() as cur:
        for who in ("postgres", "mda_owner"):
            cur.execute("RESET ROLE") if who == "postgres" else cur.execute("SET ROLE mda_owner")
            for stmt in ("UPDATE mda.deployment SET environment = 'production'", "DELETE FROM mda.deployment", "TRUNCATE mda.deployment"):
                try: cur.execute(stmt); rc = cur.rowcount
                except psycopg2.Error as e: rc = f"error {e.pgcode}"
                assert rc in (0, "error 42501"), (who, stmt, rc)
            try:
                cur.execute("INSERT INTO mda.deployment (environment) VALUES ('production')"); inserted = True
            except psycopg2.Error: inserted = False
            assert not inserted, "a second environment row must be impossible (singleton)"
    assert q(env, "SELECT environment FROM mda.deployment") == [("demo",)]


def test_synthetic_flag_and_slug_cannot_change_after_creation(env):
    for col, val in (("is_synthetic", "false"), ("slug", "'renamed'")):
        res = db(env, f"UPDATE mda.tenants SET {col} = {val} WHERE id = %s", (str(TA),), actor=S.SYSTEM_PRINCIPAL, tenant=TA, as_service=True)
        assert res == ("error", "42501"), (col, res)


# ================================================================================================ actor recorded for every write
def test_forged_actor_columns_are_overridden_by_the_session_actor(env):
    a, other = seed.user_id(A, "reviewer"), seed.user_id(A, "admin")
    res = db(env, "INSERT INTO mda.clients (tenant_id, name, created_by, updated_by, created_at) VALUES (%s, 'Forgery', %s, %s, '1999-01-01') RETURNING created_by, updated_by, created_at", (str(TA), str(other), str(other)), actor=a, tenant=TA)
    assert res[0] == "rows"
    cb, ub, ca = res[1][0]
    assert str(cb) == str(a) == str(ub), "created_by/updated_by must come from the session actor, not the payload"
    assert ca.year >= 2025, "created_at must be the server clock"


def test_write_without_actor_fails_for_every_role_and_table(env):
    tables = [("clients", "INSERT INTO mda.clients (tenant_id, name) VALUES (%s, 'x')", (str(TA),)),
              ("jobs", "INSERT INTO mda.jobs (tenant_id, client_id, title, period_start, period_end) VALUES (%s, %s, 'x', '2025-01-01', '2025-02-01')", (str(TA), str(A_CLIENT))),
              ("memberships", "INSERT INTO mda.memberships (tenant_id, user_id, role) VALUES (%s, %s, 'reviewer')", (str(TA), str(uuid.uuid4()))),
              ("users", "INSERT INTO mda.users (id, kind, email, display_name) VALUES (gen_random_uuid(), 'staff', 'n@example.test', 'n')", ())]
    for name, qy, p in tables:
        res = db(env, qy, p, actor=None, tenant=TA, as_service=True)
        assert res[0] == "error" and res[1] == "42501", (name, "service without actor", res)
    # the stamp trigger itself (reached only by roles with policy access): run as the owner with policies bypassed by a superuser
    c = env.admin(); c.autocommit = True
    with c.cursor() as cur:
        with pytest.raises(psycopg2.Error) as ei: cur.execute("INSERT INTO mda.clients (tenant_id, name) VALUES (%s, 'x')", (str(TA),))
    assert ei.value.pgcode == "42501" and "no actor" in str(ei.value), "even a superuser write is rejected when no actor is named"
    c.close()


def test_every_api_write_records_the_authenticated_actor_in_the_row_and_the_audit_log(env):
    api = env.client(); rev, adm = seed.user_id(A, "reviewer"), seed.user_id(A, "admin")
    h = M.bearer(rev)
    cid = api.post(f"/v1/tenants/{TA}/clients", headers=h, json={"name": "Audited Client"}).json()["id"]
    assert api.patch(f"/v1/tenants/{TA}/clients/{cid}", headers=h, json={"name": "Audited Client 2"}).status_code == 200
    jid = api.post(f"/v1/tenants/{TA}/jobs", headers=h, json={"client_id": cid, "title": "Audited job", "period_start": "2025-04-06", "period_end": "2026-04-05"}).json()["id"]
    assert api.patch(f"/v1/tenants/{TA}/jobs/{jid}", headers=h, json={"status": "open"}).status_code == 200
    uid = api.post(f"/v1/tenants/{TA}/jobs/{jid}/uploads?filename=r.csv", headers=h, content=b"a,b\n1,2\n").json()["id"]
    assert env.drain() == ["clean"]
    oid = api.get(f"/v1/tenants/{TA}/uploads/{uid}", headers=h).json()["released_object_id"]
    assert api.get(f"/v1/tenants/{TA}/objects/{oid}", headers=h).status_code == 200
    mid = [m for m in api.get(f"/v1/tenants/{TA}/members", headers=M.bearer(adm)).json()["items"] if m["display_name"].startswith("Readonly")][0]["membership_id"]
    assert api.post(f"/v1/tenants/{TA}/members/{mid}/revoke", headers=M.bearer(adm)).status_code == 200
    for table, rid in (("clients", cid), ("jobs", jid), ("uploads", uid)):
        cb, ub = q(env, f"SELECT created_by, updated_by FROM mda.{table} WHERE id = %s", rid)[0]
        assert str(cb) == str(rev), (table, cb)
        if table != "uploads": assert str(ub) == str(rev)
    assert [str(x) for x in q(env, "SELECT created_by FROM mda.storage_objects WHERE id = %s", oid)[0]] == [str(INTAKE_WORKER)], "the released copy is the intake worker's write"
    assert str(q(env, "SELECT updated_by FROM mda.uploads WHERE id = %s", uid)[0][0]) == str(INTAKE_WORKER), "and so is the decision"
    assert str(q(env, "SELECT revoked_by FROM mda.memberships WHERE id = %s", mid)[0][0]) == str(adm)
    events = q(env, "SELECT action, entity_type, actor_id, tenant_id, detail FROM mda.audit_events WHERE actor_id IN (%s, %s, %s) AND occurred_at > now() - interval '5 minutes' ORDER BY id", str(rev), str(adm), str(INTAKE_WORKER))
    actions = [(e[0], str(e[2])) for e in events]
    assert ("storage_objects.insert", str(INTAKE_WORKER)) in [(e[0], str(e[2])) for e in events] and ("uploads.update", str(INTAKE_WORKER)) in [(e[0], str(e[2])) for e in events]
    for needed in (("clients.insert", str(rev)), ("clients.update", str(rev)), ("jobs.insert", str(rev)), ("jobs.update", str(rev)), ("uploads.insert", str(rev)), ("object.download", str(rev)), ("memberships.update", str(adm))):
        assert needed in actions, f"missing audit event {needed}"
    assert all(str(e[3]) == str(TA) for e in events), "every event carries the tenant"
    upd = [e for e in events if e[0] == "clients.update"][0][4]
    assert upd == {"changed_columns": ["name"]}, "updates record which columns changed, never their values"
    assert "Audited" not in str([e[4] for e in events]), "audit detail must not copy client data"


def test_audit_events_are_server_originated_and_no_staff_role_can_write_one_of_its_own_choosing(env):
    """Staff sessions can only cause the fixed events the wrappers write; they cannot choose action, entity or detail, and cannot touch the table or record_event."""
    for who in ("readonly", "reviewer", "admin"):
        u = seed.user_id(A, who)
        for forged in ("SELECT mda.record_event('note.created', 'clients', NULL, '{}'::jsonb)",
                       "INSERT INTO mda.audit_events (actor_id, action, entity_type, source, chain, chain_seq, row_hash) VALUES (gen_random_uuid(), 'x.y', 'clients', 'api', 'x', 1, '\\x00')"):
            assert db(env, forged, actor=u, tenant=TA) == ("error", "42501"), (who, forged[:40])
    assert db(env, "SELECT mda.record_event('note.created', 'clients', NULL, '{}'::jsonb)", role="mda_anon") == ("error", "42501")
    # two independent barriers: the grant itself (no staff role may even execute it) and the function's own service-only check
    rec = "mda.record_event(text, text, uuid, jsonb)"
    assert [q(env, "SELECT has_function_privilege(%s, %s, 'EXECUTE')", r, rec)[0][0] for r in ("mda_authenticated", "mda_anon", "mda_authenticator", "mda_service")] == [False, False, False, True]
    # the fixed wrappers: any member may record the fixed event about their own action, attributed to themselves in their own tenant, with the fixed shape
    ro = seed.user_id(A, "readonly")
    res = db(env, "SELECT mda.audit_export(7)", actor=ro, tenant=TA)
    assert res[0] == "rows"
    ev = q(env, "SELECT actor_id, tenant_id, action, entity_type, detail, source FROM mda.audit_events WHERE id = %s", res[1][0][0])[0]
    assert (str(ev[0]), str(ev[1]), ev[2], ev[3], ev[4], ev[5]) == (str(ro), str(TA), "export.csv", "jobs", {"rows": 7}, "api")
    res = db(env, "SELECT mda.audit_download(%s)", (str(seed.object_id(A)),), actor=ro, tenant=TA)
    assert res[0] == "rows" and q(env, "SELECT action, source FROM mda.audit_events WHERE id = %s", res[1][0][0]) == [("object.download", "api")]
    # ... and the wrappers refuse what does not hold: no actor, no standing, another tenant's object, a silly count
    sysp_object_b = seed.object_id(B)
    for stmt, params, kw in (("SELECT mda.audit_export(1)", (), dict(actor=None, tenant=TA)), ("SELECT mda.audit_export(1)", (), dict(actor=ro, tenant=TB)),
                             ("SELECT mda.audit_export(1)", (), dict(actor=ro, tenant=None)),
                             ("SELECT mda.audit_download(%s)", (str(sysp_object_b),), dict(actor=ro, tenant=TA)), ("SELECT mda.audit_download(%s)", (str(uuid.uuid4()),), dict(actor=ro, tenant=TA)),
                             ("SELECT mda.audit_download(%s)", (str(seed.object_id(A)),), dict(actor=seed.user_id(A, "revoked"), tenant=TA))):
        assert db(env, stmt, params, **kw) == ("error", "42501"), (stmt, kw)
    for bad in (-1, 10_000_001):
        assert db(env, "SELECT mda.audit_export(%s)", (bad,), actor=ro, tenant=TA) == ("error", "22023")
    # the internal service may record free-form events, tagged as such; the same rules (shape, size, actor) apply
    sysp = S.SYSTEM_PRINCIPAL
    res = db(env, "SELECT mda.record_event('note.created', 'clients', NULL, '{}'::jsonb)", actor=sysp, tenant=TA, as_service=True)
    assert res[0] == "rows" and q(env, "SELECT source, actor_id::text, tenant_id::text FROM mda.audit_events WHERE id = %s", res[1][0][0]) == [("service", str(sysp), str(TA))]
    assert db(env, "SELECT mda.record_event('Bad Action', 'clients', NULL, '{}'::jsonb)", actor=sysp, tenant=TA, as_service=True)[0] == "error"
    assert db(env, "SELECT mda.record_event('x.y', 'clients', NULL, %s::jsonb)", ('{"k":"' + "z" * 5000 + '"}',), actor=sysp, tenant=TA, as_service=True)[0] == "error"
    assert db(env, "SELECT mda.record_event('x.y', 'clients', NULL, '{}'::jsonb)", actor=None, tenant=TA, as_service=True) == ("error", "42501")
    # a staff identity presented to the service role is not a service actor
    assert db(env, "SELECT mda.record_event('x.y', 'clients', NULL, '{}'::jsonb)", actor=seed.user_id(A, "admin"), tenant=TA, as_service=True) == ("error", "42501")


def test_every_event_says_where_it_came_from(env):
    api = env.client(); h = M.bearer(seed.user_id(A, "reviewer"))
    api.post(f"/v1/tenants/{TA}/clients", headers=h, json={"name": "Source check"})
    api.get(f"/v1/tenants/{TA}/export/jobs.csv", headers=h)
    by_action = dict(q(env, "SELECT action, source FROM mda.audit_events WHERE action IN ('clients.insert','export.csv') ORDER BY id DESC"))
    assert by_action == {"clients.insert": "database", "export.csv": "api"}
    assert q(env, "SELECT count(*) FROM mda.audit_events WHERE source = 'api' AND action NOT IN ('export.csv','object.download')") == [(0,)]


# ================================================================================================ the audit hash chain
def _verify(env, **kw): return db(env, "SELECT chain, n_rows, ok, first_bad_seq, problem, head_seq, head_hash FROM mda.verify_audit_chain()", actor=S.SYSTEM_PRINCIPAL, tenant=None, as_service=True, **kw)


def _tamper(env, *statements):
    """What a database administrator can do behind the triggers' back: switch them off, change history, switch them back on."""
    c = env.admin(); c.autocommit = True
    try:
        with c.cursor() as cur:
            cur.execute("ALTER TABLE mda.audit_events DISABLE TRIGGER audit_events_append_only")
            for st in statements: cur.execute(st)
            cur.execute("ALTER TABLE mda.audit_events ENABLE TRIGGER audit_events_append_only")
    finally: c.close()


def test_a_fresh_database_has_a_valid_chain_for_every_tenant_and_the_system(env):
    res = _verify(env)
    assert res[0] == "rows", res
    chains = {r[0]: r for r in res[1]}
    assert str(TA) in chains and str(TB) in chains and "system" in chains
    assert all(r[2] is True and r[3] is None and r[4] is None and r[1] == r[5] for r in res[1]), res[1]    # ok, no bad seq, rows == head_seq (contiguous from 1)
    first = q(env, "SELECT prev_hash IS NULL, chain_seq FROM mda.audit_events WHERE chain = %s ORDER BY chain_seq LIMIT 1", str(TA))
    assert first == [(True, 1)]


@pytest.mark.parametrize("what,statements,expect", [
    ("content changed", ["UPDATE mda.audit_events SET detail = '{\"edited\": true}'::jsonb WHERE chain_seq = 2 AND chain = '{A}'"], "does not match its hash"),
    ("action changed", ["UPDATE mda.audit_events SET action = 'clients.delete' WHERE chain_seq = 2 AND chain = '{A}'"], "does not match its hash"),
    ("actor changed", ["UPDATE mda.audit_events SET actor_id = '{ADMIN}' WHERE chain_seq = 2 AND chain = '{A}'"], "does not match its hash"),
    ("event removed from the middle", ["DELETE FROM mda.audit_events WHERE chain_seq = 2 AND chain = '{A}'"], "sequence gap"),
    ("link rewritten", ["UPDATE mda.audit_events SET prev_hash = '\\x00' WHERE chain_seq = 3 AND chain = '{A}'"], "prev_hash does not match"),
    ("event inserted with a made-up hash", ["ALTER TABLE mda.audit_events DISABLE TRIGGER audit_events_chain",
        "INSERT INTO mda.audit_events (tenant_id, actor_id, action, entity_type, source, chain, chain_seq, prev_hash, row_hash) VALUES ('{A}', '00000000-0000-4000-8000-000000000001', 'x.y', 'clients', 'api', '{A}', 999, NULL, '\\x01')",
        "ALTER TABLE mda.audit_events ENABLE TRIGGER audit_events_chain"], "sequence gap"),
])
def test_tampering_with_the_audit_log_is_detected_by_the_chain(env, what, statements, expect):
    assert all(r[2] for r in _verify(env)[1]), "the chain must be valid before the tamper, or this proves nothing"
    _tamper(env, *[s.replace("{A}", str(TA)).replace("{ADMIN}", str(seed.user_id(A, "admin"))) for s in statements])
    res = _verify(env)
    bad = {r[0]: r for r in res[1] if not r[2]}
    assert list(bad) == [str(TA)], (what, res[1])                       # only the tampered chain is flagged: the other tenant's chain is untouched
    assert expect in bad[str(TA)][4], bad[str(TA)]
    assert bad[str(TA)][3] is not None


def test_truncating_the_newest_events_is_a_known_limit_that_only_a_stored_head_reveals(env):
    before = {r[0]: r for r in _verify(env)[1]}[str(TA)]
    _tamper(env, f"DELETE FROM mda.audit_events WHERE chain = '{TA}' AND chain_seq = (SELECT max(chain_seq) FROM mda.audit_events WHERE chain = '{TA}')")
    after = {r[0]: r for r in _verify(env)[1]}[str(TA)]
    assert after[2] is True, "a shorter chain is still internally consistent: the chain alone cannot see this"
    assert (after[5], after[6]) != (before[5], before[6]), "but the head (sequence + hash) an operator stored beforehand no longer matches"


def test_verify_audit_cli_exit_codes_and_head_output(env, monkeypatch, capsys):
    from mdb import audit as AU
    monkeypatch.setenv("MDA_DB_HOST", str(env.cluster.sock)); monkeypatch.setenv("MDA_DB_PORT", str(env.cluster.port)); monkeypatch.setenv("MDA_DB_NAME", env.dbname)
    monkeypatch.setenv("MDA_SERVICE_PASSWORD", env.cluster.passwords["mda_service"])
    assert AU.main(["verify"]) == 0
    out = capsys.readouterr().out
    assert f"chain={TA}" in out and "head_hash=" in out and "chains verified" in out and "BAD" not in out
    assert AU.main(["verify", "--chain", str(TA)]) == 0 and capsys.readouterr().out.count("chain=") == 1
    assert AU.main(["verify", "--chain", "no-such-chain"]) == 1 and "no audit events" in capsys.readouterr().err
    _tamper(env, f"UPDATE mda.audit_events SET detail = '{{\"edited\": 1}}'::jsonb WHERE chain = '{TA}' AND chain_seq = 2")
    assert AU.main(["verify"]) == 1
    out = capsys.readouterr().out
    assert f"BAD  chain={TA}" in out.replace("BAD ", "BAD ") or f"BAD" in out
    assert "first_bad_seq=2" in out and "OK   chain=" in out, out                  # the other chains still report OK
    monkeypatch.delenv("MDA_SERVICE_PASSWORD")
    assert AU.main(["verify"]) == 2 and "MDA_SERVICE_PASSWORD" in capsys.readouterr().err


def test_the_chain_stays_valid_under_concurrent_writers(env):
    import threading
    errors = []
    def work(i):
        try:
            for _ in range(6):
                r = db(env, "SELECT mda.audit_export(%s)", (i,), actor=seed.user_id(A, "reviewer"), tenant=TA)
                if r[0] != "rows": errors.append(r)
        except Exception as e: errors.append(repr(e))
    ts = [threading.Thread(target=work, args=(i,)) for i in range(5)]
    [t.start() for t in ts]; [t.join(60) for t in ts]
    assert not errors, errors[:3]
    mine = {r[0]: r for r in _verify(env)[1]}[str(TA)]
    assert mine[2] is True and mine[1] == mine[5], mine
    assert q(env, "SELECT count(*) FROM mda.audit_events WHERE action = 'export.csv'") == [(30,)]


def test_only_tenant_admins_and_the_service_can_verify_and_only_their_own_chain(env):
    for who, ok in (("admin", True), ("reviewer", False), ("readonly", False), ("revoked", False)):
        res = db(env, "SELECT chain, ok FROM mda.verify_audit_chain()", actor=seed.user_id(A, who), tenant=TA)
        if ok: assert res[0] == "rows" and [r[0] for r in res[1]] == [str(TA)] and res[1][0][1] is True, (who, res)
        else: assert res == ("error", "42501"), (who, res)
    adm = seed.user_id(A, "admin")
    assert db(env, "SELECT * FROM mda.verify_audit_chain(%s)", (str(TB),), actor=adm, tenant=TA) == ("error", "42501"), "another tenant's chain"
    assert db(env, "SELECT * FROM mda.verify_audit_chain()", actor=adm, tenant=TB) == ("error", "42501"), "forged tenant context"
    assert db(env, "SELECT * FROM mda.verify_audit_chain()", role="mda_anon") == ("error", "42501")


def test_the_table_owner_and_the_definer_roles_cannot_log_in(env):
    """mda_owner owns every object and could rewrite anything; it exists only to be assumed (SET ROLE) by a database administrator running migrations."""
    rows = dict(q(env, "SELECT rolname, rolcanlogin FROM pg_roles WHERE rolname IN ('mda_owner','mda_policy','mda_audit','mda_queue','mda_link','mda_linkdef')"))
    assert rows == {"mda_owner": False, "mda_policy": False, "mda_audit": False, "mda_queue": False, "mda_link": False, "mda_linkdef": False}
    for r in ("mda_owner", "mda_policy", "mda_audit", "mda_queue", "mda_link", "mda_linkdef"):
        with pytest.raises(psycopg2.OperationalError): env.cluster.connect(env.dbname, r, "x" * 30)


# ================================================================================================ revocation, disablement and MFA enforced by the database itself
def test_database_denies_a_revoked_membership_immediately(env):
    a = seed.user_id(A, "reviewer")
    assert db(env, "SELECT count(*) FROM mda.clients", actor=a, tenant=TA)[1][0][0] == 3
    c = env.admin(); c.autocommit = True
    with c.cursor() as cur: cur.execute("SELECT set_config('app.actor_id', %s, false)", (str(seed.user_id(A, "admin")),)); cur.execute("UPDATE mda.memberships SET revoked_at = now() WHERE user_id = %s AND tenant_id = %s", (str(a), str(TA)))
    c.close()
    res = db(env, "SELECT count(*) FROM mda.clients", actor=a, tenant=TA)
    assert res[1][0][0] == 0, "the very next statement after revocation must see nothing"
    assert db(env, "INSERT INTO mda.clients (tenant_id, name) VALUES (%s, 'x')", (str(TA),), actor=a, tenant=TA) == ("error", "42501")


def test_database_denies_disabled_users_and_old_sessions(env):
    a = seed.user_id(A, "reviewer"); issued = NOW() - dt.timedelta(minutes=10)
    assert db(env, "SELECT count(*) FROM mda.clients", actor=a, tenant=TA, iat=issued)[1][0][0] == 3
    # raise the revocation watermark: sessions issued before it are dead, newer sessions are fine
    sysp = S.SYSTEM_PRINCIPAL
    assert db(env, "UPDATE mda.users SET tokens_valid_after = now() WHERE id = %s", (str(a),), actor=sysp, as_service=True) == ("rowcount", 1)
    assert db(env, "SELECT count(*) FROM mda.clients", actor=a, tenant=TA, iat=issued)[1][0][0] == 0
    assert db(env, "SELECT count(*) FROM mda.clients", actor=a, tenant=TA, iat=NOW() + dt.timedelta(seconds=1))[1][0][0] == 3
    assert db(env, "UPDATE mda.users SET disabled_at = now() WHERE id = %s", (str(a),), actor=sysp, as_service=True) == ("rowcount", 1)
    assert db(env, "SELECT count(*) FROM mda.clients", actor=a, tenant=TA, iat=NOW() + dt.timedelta(seconds=1))[1][0][0] == 0


def test_database_requires_mfa_for_admin_but_not_for_other_roles(env):
    adm, rev = seed.user_id(A, "admin"), seed.user_id(A, "reviewer")
    assert db(env, "SELECT count(*) FROM mda.audit_events", actor=adm, tenant=TA, mfa=True)[1][0][0] > 0
    assert db(env, "SELECT count(*) FROM mda.audit_events", actor=adm, tenant=TA, mfa=False)[1][0][0] == 0, "admin without MFA sees nothing privileged"
    assert db(env, "SELECT count(*) FROM mda.clients", actor=adm, tenant=TA, mfa=False)[1][0][0] == 0
    assert db(env, "INSERT INTO mda.clients (tenant_id, name) VALUES (%s, 'x')", (str(TA),), actor=adm, tenant=TA, mfa=False) == ("error", "42501")
    assert db(env, "SELECT count(*) FROM mda.clients", actor=rev, tenant=TA, mfa=False)[1][0][0] == 3


def test_a_session_with_no_issue_time_is_treated_as_revoked(env):
    a = seed.user_id(A, "reviewer")
    c = env.conn("mda_authenticator")
    try:
        with c.cursor() as cur:
            cur.execute("SET LOCAL ROLE mda_authenticated")
            cur.execute("SELECT set_config('app.actor_id', %s, true), set_config('app.tenant_id', %s, true)", (str(a), str(TA)))
            cur.execute("SELECT count(*) FROM mda.clients"); assert cur.fetchone()[0] == 0, "no app.token_iat => fail closed"
    finally: c.close()


def test_membership_history_is_final_and_cannot_be_deleted(env):
    sysp, a = S.SYSTEM_PRINCIPAL, seed.user_id(A, "revoked")
    res = db(env, "UPDATE mda.memberships SET revoked_at = NULL WHERE user_id = %s AND tenant_id = %s", (str(a), str(TA)), actor=sysp, tenant=TA, as_service=True)
    assert res == ("error", "42501"), "a revoked membership cannot be un-revoked"
    assert db(env, "DELETE FROM mda.memberships WHERE tenant_id = %s", (str(TA),), actor=sysp, tenant=TA, as_service=True)[0] == "error"
    res = db(env, "INSERT INTO mda.memberships (tenant_id, user_id, role) VALUES (%s, %s, 'reviewer')", (str(TA), str(a)), actor=sysp, tenant=TA, as_service=True)
    assert res == ("rowcount", 1), "re-admission is a new membership row"


# ================================================================================================ honest limits (documented, see RISK_REGISTER R26)
def test_known_limit_identity_is_taken_from_transaction_settings_set_by_the_api(env):
    """KNOWN LIMIT, asserted so it cannot be forgotten: the database trusts `app.actor_id` set by the API process.
    Anyone who can run arbitrary SQL as mda_authenticated (e.g. via SQL injection in the API) can claim another user's identity.
    Mitigations in place: the API uses bind parameters only (tests/test_static_guards.py), the login has no privileges of its own, and
    a forged identity still needs an ACTIVE membership, MFA for admin, and a session timestamp. Not mitigated: impersonation of a user who has those."""
    victim = seed.user_id(A, "reviewer")
    res = db(env, "SELECT count(*) FROM mda.clients", actor=victim, tenant=TA)
    assert res[1][0][0] == 3
