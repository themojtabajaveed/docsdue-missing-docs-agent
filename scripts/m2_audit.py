"""M2 evidence and verification: lifecycle transcript (real CLIs on a real throwaway PostgreSQL), schema/role/policy dump, mutation-based negative check, verify.
Subcommands: lifecycle | negative-check | verify.   Everything runs offline against a private, ephemeral database cluster on a unix socket."""
import argparse, concurrent.futures as cf, datetime as dt, json, os, pathlib, re, shutil, subprocess, sys, tempfile
import xml.etree.ElementTree as ET

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
EVID = ROOT / "artifacts" / "milestones" / "M2"
OPS = ["read", "write", "list", "search", "download", "export"]
REQUIRED_CELLS = {                      # actor -> {layer: operations that MUST appear (and be denied)}
    "anonymous": {"api": OPS, "db": OPS}, "revoked_member": {"api": OPS, "db": OPS},
    "cross_tenant_reviewer": {"api": OPS, "db": OPS}, "cross_tenant_admin": {"api": OPS, "db": OPS},
    "service": {"db": OPS, "api": ["list"]}, "read_only": {"api": ["write", "list"], "db": ["write", "list"]},
}
# Floors, not inventories: each equals the count in the committed evidence when it was last raised (the actual counts live in the junit
# artifacts and negative_check.json). A floor below the current count would let tests or planted defects silently disappear; raise it with them.
JUNIT = {"migrate_test_junit.xml": 25, "isolation_junit.xml": 114, "api_persistence_junit.xml": 89}
MIN_MUTATIONS = 66
MIN_MATRIX_ATTEMPTS = 250
MIN_CONTROLS = 85


def write(name, text):
    EVID.mkdir(parents=True, exist_ok=True)
    (EVID / name).write_text(text if isinstance(text, str) else json.dumps(text, indent=1, sort_keys=True) + "\n")


# ============================================================================================ lifecycle: the real CLIs, the real database
def cmd_lifecycle(a):
    from mdb.pgharness import Cluster
    out, failures = [], []
    c = Cluster().init().start(); pw = c.new_passwords()
    try:
        c.create_database("lifecycle")
        base = {**os.environ, "PYTHONPATH": str(ROOT / "src"), "MDA_DB_HOST": str(c.sock), "MDA_DB_PORT": str(c.port), "MDA_DB_NAME": "lifecycle", "MDA_ADMIN_USER": "postgres",
                "MDA_AUTHENTICATOR_PASSWORD": pw["mda_authenticator"], "MDA_SERVICE_PASSWORD": pw["mda_service"]}
        for k in ("MDA_OWNER_PASSWORD", "MDA_ADMIN_PASSWORD"): base.pop(k, None)
        store = tempfile.mkdtemp(prefix="mdastore-")
        def step(title, args, expect_exit, env=None):
            r = subprocess.run([sys.executable, "-m", *args], capture_output=True, text=True, env=env or base, cwd=ROOT)
            out.append(f"\n$ python -m {' '.join(args)}   # {title}\n{(r.stdout + r.stderr).rstrip()}\nexit status: {r.returncode}")
            if r.returncode != expect_exit: failures.append(f"{title}: expected exit {expect_exit}, got {r.returncode}")
            return r
        step("provisioning refuses when a password is missing", ["mdb.roles", "provision"], 1, {**base, "MDA_SERVICE_PASSWORD": ""})
        step("provision the runtime roles", ["mdb.roles", "provision"], 0)
        step("provision again (idempotent)", ["mdb.roles", "provision"], 0)
        step("status before migrating", ["mdb.migrate", "status"], 0)
        step("upgrade to latest", ["mdb.migrate", "up"], 0)
        step("upgrade again: applies nothing", ["mdb.migrate", "up"], 0)
        step("seeding is refused before the environment is declared", ["mdb.seed", "--environment", "demo", "--store-dir", store], 1)
        step("declare this database a DEMO deployment", ["mdb.migrate", "declare-environment", "demo"], 0)
        step("declaring again is refused (immutable)", ["mdb.migrate", "declare-environment", "production"], 1)
        step("seed two fictional practices", ["mdb.seed", "--environment", "demo", "--store-dir", store], 0)
        step("seed again: adds nothing", ["mdb.seed", "--environment", "demo", "--store-dir", store], 0)
        step("verify the audit hash chain of every tenant", ["mdb.audit", "verify"], 0)
        step("verify a chain that does not exist is a failure", ["mdb.audit", "verify", "--chain", "no-such-chain"], 1)
        step("seeding with an environment that does not match the database is refused", ["mdb.seed", "--environment", "staging", "--store-dir", store], 1)
        step("rollback without confirmation is refused", ["mdb.migrate", "down", "--to", "2"], 1)
        step("rollback to version 2 (drops storage, clients, jobs)", ["mdb.migrate", "down", "--to", "2", "--confirm-destroy"], 0)
        step("status after rollback", ["mdb.migrate", "status"], 0)
        step("forward recovery", ["mdb.migrate", "up"], 0)
        step("re-seed after recovery (idempotent, repopulates dropped tables)", ["mdb.seed", "--environment", "demo", "--store-dir", store], 0)
        step("full rollback to version 0", ["mdb.migrate", "down", "--to", "0", "--confirm-destroy"], 0)
        step("full upgrade again", ["mdb.migrate", "up"], 0)
        # a production database refuses rollback
        c.create_database("lifecycle_prod")
        penv = {**base, "MDA_DB_NAME": "lifecycle_prod"}
        step("[production database] provision", ["mdb.roles", "provision"], 0, penv)
        step("[production database] upgrade", ["mdb.migrate", "up"], 0, penv)
        step("[production database] declare production", ["mdb.migrate", "declare-environment", "production"], 0, penv)
        step("[production database] rollback is refused", ["mdb.migrate", "down", "--to", "0", "--confirm-destroy"], 1, penv)
        step("[production database] status unchanged", ["mdb.migrate", "status"], 0, penv)
        # schema, roles, policies as they actually exist
        conn = c.connect("lifecycle"); conn.autocommit = True; cur = conn.cursor(); dump = []
        def table(title, q):
            cur.execute(q); cols = [d.name for d in cur.description]
            dump.append(f"\n== {title} ==\n" + " | ".join(cols) + "\n" + "\n".join(" | ".join("" if v is None else str(v) for v in r) for r in cur.fetchall()))
        table("runtime roles (attributes)", "SELECT rolname, rolsuper, rolcreaterole, rolcreatedb, rolreplication, rolbypassrls, rolcanlogin, rolinherit, rolconfig FROM pg_roles WHERE rolname LIKE 'mda\\_%' ORDER BY 1")
        table("role memberships", "SELECT r.rolname AS role, m.rolname AS member, a.inherit_option, a.set_option FROM pg_auth_members a JOIN pg_roles r ON r.oid = a.roleid JOIN pg_roles m ON m.oid = a.member WHERE r.rolname LIKE 'mda\\_%' ORDER BY 1, 2")
        table("tables: owner, RLS enabled, RLS forced, policy count", "SELECT c.relname, c.relowner::regrole AS owner, c.relrowsecurity AS rls, c.relforcerowsecurity AS forced, (SELECT count(*) FROM pg_policy p WHERE p.polrelid = c.oid) AS policies FROM pg_class c WHERE c.relnamespace = 'mda'::regnamespace AND c.relkind = 'r' ORDER BY 1")
        table("policies", "SELECT tablename, policyname, cmd, roles, qual, with_check FROM pg_policies WHERE schemaname = 'mda' ORDER BY tablename, policyname")
        table("table privileges per runtime role", "SELECT table_name, grantee, string_agg(privilege_type, ',' ORDER BY privilege_type) AS privileges FROM information_schema.role_table_grants WHERE table_schema = 'mda' AND grantee LIKE 'mda\\_%' AND grantee <> 'mda_owner' GROUP BY 1, 2 ORDER BY 1, 2")
        table("column-level UPDATE grants", "SELECT table_name, grantee, string_agg(column_name, ',' ORDER BY column_name) AS columns FROM information_schema.column_privileges WHERE table_schema = 'mda' AND privilege_type = 'UPDATE' AND grantee LIKE 'mda\\_%' AND grantee <> 'mda_owner' GROUP BY 1, 2 ORDER BY 1, 2")
        table("functions: owner, security definer, who may execute", "SELECT proname, proowner::regrole AS owner, prosecdef AS definer, proacl FROM pg_proc WHERE pronamespace = 'mda'::regnamespace ORDER BY 1")
        table("deployment", "SELECT environment FROM mda.deployment")
        table("migrations applied", "SELECT version, name, left(up_sha256, 12) AS up_sha, applied_by FROM mda_migrations.applied ORDER BY 1")
        conn.close()
        out.append("\n\n########## SCHEMA, ROLES AND POLICIES AS THEY EXIST AFTER THE LIFECYCLE ##########" + "\n".join(dump))
        text = "# M2 lifecycle transcript: real CLIs against a real throwaway PostgreSQL 16 (unix socket only), " + dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%d %H:%M UTC") + "\n" + "".join(out) + "\n"
        for k, v in pw.items():
            if v in text: failures.append(f"the transcript contains the {k} secret")
        text = text.replace(str(c.sock), "<socket-dir>").replace(store, "<store-dir>")
        write("lifecycle_transcript.txt", text)
        shutil.rmtree(store, ignore_errors=True)
    finally: c.destroy()
    print("lifecycle:", "PASS" if not failures else "FAIL"); [print("  -", f) for f in failures]
    write("lifecycle.json", dict(ok=not failures, problems=failures))
    return 1 if failures else 0


# ============================================================================================ negative check: break the controls on purpose, require the tests to notice
def M(name, file, old, new, tests, expect, count=None): return dict(name=name, file=file, old=old, new=new, tests=tests, expect=expect, count=count)


MUT = [
    M("RLS: drop the tenant-context clause from the clients read policy", "db/migrations/0003_clients_jobs.up.sql", "USING (tenant_id = mda.current_tenant_id() AND mda.actor_role(tenant_id) IS NOT NULL)', t || '_staff_read'",
      "USING (mda.actor_role(tenant_id) IS NOT NULL)', t || '_staff_read'", ["tests/test_isolation.py"], ["multi_tenant_user_is_scoped"]),
    M("RLS: drop the membership check from the clients read policy", "db/migrations/0003_clients_jobs.up.sql", "USING (tenant_id = mda.current_tenant_id() AND mda.actor_role(tenant_id) IS NOT NULL)', t || '_staff_read'",
      "USING (tenant_id = mda.current_tenant_id())', t || '_staff_read'", ["tests/test_isolation.py"], ["test_db_cross_tenant_substitution", "revoked_member"]),
    M("RLS: let read-only members insert and update", "db/migrations/0003_clients_jobs.up.sql", "IN (''admin'',''reviewer'')", "IN (''admin'',''reviewer'',''read_only'')", ["tests/test_isolation.py"], ["test_read_only"]),
    M("RLS: stop FORCING row-level security on clients and jobs", "db/migrations/0003_clients_jobs.up.sql", "    EXECUTE format('ALTER TABLE mda.%I FORCE ROW LEVEL SECURITY', t);\n", "", ["tests/test_db_security.py"], ["forces_row_level_security", "owner_cannot_read"]),
    M("Authorization: ignore membership revocation", "db/migrations/0001_identity.up.sql", "AND m.revoked_at IS NULL\n    AND u.kind", "\n    AND u.kind", ["tests/test_isolation.py", "tests/test_db_security.py"], ["revoked"]),
    M("Authorization: do not require MFA for admins", "db/migrations/0001_identity.up.sql", "    AND (m.role <> 'admin' OR mda.current_mfa())\n", "", ["tests/test_db_security.py"], ["mfa"]),
    M("Authorization: ignore the session revocation watermark", "db/migrations/0001_identity.up.sql", " AND mda.current_token_iat() >= u.tokens_valid_after", "", ["tests/test_db_security.py"], ["old_sessions", "no_issue_time"]),
    M("Audit: make the log mutable (remove the append-only trigger)", "db/migrations/0002_audit.up.sql", "CREATE TRIGGER audit_events_append_only BEFORE UPDATE OR DELETE OR TRUNCATE ON mda.audit_events FOR EACH STATEMENT EXECUTE FUNCTION mda.forbid_change();\n", "", ["tests/test_isolation.py"], ["audit_log_is_append_only"]),
    M("Privilege: leave EXECUTE on new functions open to PUBLIC", "db/migrations/0001_identity.up.sql", "ALTER DEFAULT PRIVILEGES FOR ROLE mda_owner REVOKE EXECUTE ON FUNCTIONS FROM PUBLIC;\n", "", ["tests/test_db_security.py"], ["public_has_nothing"]),
    M("Privilege: provision every runtime role with BYPASSRLS", "src/mdb/roles.py", 'ATTRIBUTES = " NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS"', 'ATTRIBUTES = " NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION BYPASSRLS"', ["tests/test_db_security.py"], ["no_role_is_privileged"]),
    M("Actor: allow writes with no actor in the request context", "db/migrations/0001_identity.up.sql", "  IF a IS NULL THEN\n    RAISE EXCEPTION 'write to %.% rejected: no actor in the request context', TG_TABLE_SCHEMA, TG_TABLE_NAME USING ERRCODE = '42501';\n  END IF;\n", "", ["tests/test_db_security.py"], ["write_without_actor"]),
    M("Deployment: let a demo database accept real tenants", "db/migrations/0001_identity.up.sql", "IF env IN ('demo','staging') AND NOT NEW.is_synthetic THEN", "IF false THEN", ["tests/test_db_security.py"], ["demo_deployment_accepts_only_synthetic"]),
    M("API: remove the tenant membership gate", "src/api/app.py", '            if m is None: raise err(404, "not_found")\n', "", ["tests/test_isolation.py"], ["test_api_cross_tenant_substitution", "revoked_member"]),
    M("API: stop neutralising spreadsheet formulas", "src/intake/csvsafe.py", "    if probe[i:i + 1] in _TRIGGERS or s[:1] in _TRIGGERS: return \"'\" + s\n", "", ["tests/test_api_functional.py"], ["csv_export_neutralises", "safe_cell"]),
    M("API: keep path components in uploaded filenames", "src/api/export.py", 'name = re.split(r"[\\\\/]", name)[-1]', "name = name", ["tests/test_api_functional.py"], ["filenames_are_reduced"]),
    M("Auth: accept any signing algorithm", "src/api/auth.py", 'if header.get("alg") not in ALGORITHMS: raise AuthError("alg_not_allowed")', "pass", ["tests/test_api_auth.py"], ["algorithm_confusion"]),
    M("Auth: treat every session as MFA-verified", "src/api/auth.py", 'mfa = isinstance(amr, list) and "mfa" in amr', "mfa = True", ["tests/test_api_auth.py"], ["mfa"]),
    M("Auth: do not check the session against the database", "src/api/db.py", '            if principal.issued_at < row[1]: raise SessionRejected("session_revoked")\n', "", ["tests/test_api_auth.py"], ["watermark"]),
    M("Session: tell the database every request used MFA", "src/mdb/session.py", '"true" if ident.mfa else "false"', '"true"', ["tests/test_db_security.py"], ["requires_mfa_for_admin"]),
    M("Code: build SQL by string interpolation in the API", "src/api/app.py", 'cur.execute("SELECT mda.actor_role(%s)", (str(tid),))', "cur.execute(f\"SELECT mda.actor_role('{tid}')\")", ["tests/test_static_guards.py"], ["no_sql_is_built"]),
    M("Storage: serve stored files with their own content type", "src/api/app.py", 'media_type="application/octet-stream", headers={"Content-Disposition": attachment_header(row["filename"])}', 'media_type="text/html", headers={"Content-Disposition": attachment_header(row["filename"])}', ["tests/test_api_functional.py"], ["roundtrip_serves_safely", "content_type_is_only_metadata"]),

    # ---- added after review: object store, hashes, foreign keys, immutable columns, role grants, definer functions, JWT claims, FORCE RLS, audit events ----
    M("Store: follow symlinks when opening directories", "src/mdb/store.py", "_DIR_FLAGS = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC", "_DIR_FLAGS = os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC", ["tests/test_isolation.py"], ["symlink_anywhere_on_the_path"]),
    M("Store: follow a symlink when opening the object file", "src/mdb/store.py", "os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC, dir_fd=t_fd)", "os.O_RDONLY | os.O_NONBLOCK | os.O_CLOEXEC, dir_fd=t_fd)", ["tests/test_isolation.py"], ["symlink_in_store_is_refused"]),
    M("Store: accept files with extra hard links", "src/mdb/store.py", "if not stat.S_ISREG(st.st_mode) or st.st_nlink != 1: raise ObjectNotFound(key)", "if not stat.S_ISREG(st.st_mode): raise ObjectNotFound(key)", ["tests/test_isolation.py"], ["regular_single_link_files"]),
    M("Store: do not notice a root that was swapped after startup", "src/mdb/store.py", 'if getattr(self, "_root_id", None) not in (None, (st.st_dev, st.st_ino)):', "if False:", ["tests/test_isolation.py"], ["symlink_anywhere_on_the_path"]),
    M("Download: skip the SHA-256 check of the stored bytes", "src/api/app.py", 'if hashlib.sha256(data).hexdigest() != row["sha256"]:', "if False:", ["tests/test_api_functional.py"], ["roundtrip", "tamper", "corrupt"]),
    M("Schema: jobs -> clients foreign key without the tenant column", "db/migrations/0003_clients_jobs.up.sql", "FOREIGN KEY (tenant_id, client_id) REFERENCES mda.clients (tenant_id, id)", "FOREIGN KEY (client_id) REFERENCES mda.clients (id)", ["tests/test_db_security.py", "tests/test_isolation.py"], ["composite_foreign_keys", "test_db_cross_tenant_substitution"]),
    M("Schema: storage_objects -> jobs foreign key without the tenant column", "db/migrations/0004_storage_objects.up.sql", "FOREIGN KEY (tenant_id, job_id) REFERENCES mda.jobs (tenant_id, id)", "FOREIGN KEY (job_id) REFERENCES mda.jobs (id)", ["tests/test_db_security.py"], ["composite_foreign_keys"]),
    M("Actor: let id, created_* and tenant_id be rewritten on update", "db/migrations/0001_identity.up.sql", "FOREACH c IN ARRAY ARRAY['id','created_at','created_by'] || TG_ARGV LOOP", "FOREACH c IN ARRAY ARRAY[]::text[] LOOP", ["tests/test_db_security.py"], ["triggers_refuse_identity_column_changes"]),
    M("Privilege: let the API login inherit the runtime roles' privileges", "src/mdb/roles.py", "GRANT mda_authenticated, mda_anon, mda_link TO mda_authenticator WITH INHERIT FALSE, SET TRUE", "GRANT mda_authenticated, mda_anon, mda_link TO mda_authenticator WITH INHERIT TRUE, SET TRUE", ["tests/test_db_security.py"], ["api_login_has_no_privileges"]),
    M("Privilege: drop NOINHERIT from the API login", "src/mdb/roles.py", '(" NOINHERIT" if r == "mda_authenticator" else " INHERIT")', '" INHERIT"', ["tests/test_db_security.py"], ["api_login_has_no_privileges", "no_role_is_privileged"]),
    M("Definer: policy function without a pinned search_path", "db/migrations/0001_identity.up.sql", "CREATE FUNCTION mda.actor_role(p_tenant uuid) RETURNS text LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, mda AS $$", "CREATE FUNCTION mda.actor_role(p_tenant uuid) RETURNS text LANGUAGE sql STABLE SECURITY DEFINER AS $$", ["tests/test_db_security.py"], ["definer_functions_pin_search_path"]),
    M("Definer: audit function without a pinned search_path", "db/migrations/0002_audit.up.sql", "CREATE FUNCTION mda.audit_row() RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, mda AS $$", "CREATE FUNCTION mda.audit_row() RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER AS $$", ["tests/test_db_security.py"], ["definer_functions_pin_search_path"]),
    M("JWT: do not check the issuer", "src/api/auth.py", "audience=self.audience, issuer=self.issuer, leeway", "audience=self.audience, leeway", ["tests/test_api_auth.py"], ["bad_tokens_are_rejected"]),
    M("JWT: do not check the audience", "src/api/auth.py", '"verify_aud": True', '"verify_aud": False', ["tests/test_api_auth.py"], ["bad_tokens_are_rejected"]),
    M("JWT: do not check expiry", "src/api/auth.py", '"verify_exp": True', '"verify_exp": False', ["tests/test_api_auth.py"], ["bad_tokens_are_rejected"]),
    M("JWT: allow any token lifetime", "src/api/auth.py", 'if exp - iat > MAX_LIFETIME_SECONDS or exp <= iat: raise AuthError("lifetime_not_allowed")', "pass", ["tests/test_api_auth.py"], ["bad_tokens_are_rejected"]),
    M("JWT: do not require a kid", "src/api/auth.py", 'if not isinstance(kid, str) or not kid: raise AuthError("kid_missing")', "pass", ["tests/test_api_auth.py"], ["without_a_usable_kid"]),
    M("JWT: do not match the key type to the algorithm", "src/api/auth.py", 'if KEY_TYPE[header["alg"]] != jwk.key_type: raise AuthError("key_type_mismatch")', "pass", ["tests/test_api_auth.py"], ["algorithm_confusion"]),
    M("JWT: accept a non-canonical subject", "src/api/auth.py", 'if str(user_id) != claims["sub"]:', "if False:", ["tests/test_api_auth.py"], ["sub_must_be_a_canonical_uuid"]),
    M("JWKS: accept RSA keys of any size", "src/api/auth.py", 'if k["kty"] == "RSA" and jwk.key.key_size < MIN_RSA_BITS:', "if False:", ["tests/test_api_auth.py"], ["weak_rsa"]),
    M("JWKS: serve stale keys forever when the provider is down", "src/api/auth.py", "if age > self.ttl + self.stale_grace: raise AuthError(\"jwks_fetch_failed\")", "pass", ["tests/test_api_auth.py"], ["http_jwks_caches_rotates"]),
    M("FORCE RLS removed: deployment", "db/migrations/0001_identity.up.sql", "ALTER TABLE mda.deployment ENABLE ROW LEVEL SECURITY; ALTER TABLE mda.deployment FORCE ROW LEVEL SECURITY;", "ALTER TABLE mda.deployment ENABLE ROW LEVEL SECURITY;", ["tests/test_db_security.py"], ["forces_row_level_security"]),
    M("FORCE RLS removed: users", "db/migrations/0001_identity.up.sql", "ALTER TABLE mda.users ENABLE ROW LEVEL SECURITY; ALTER TABLE mda.users FORCE ROW LEVEL SECURITY;", "ALTER TABLE mda.users ENABLE ROW LEVEL SECURITY;", ["tests/test_db_security.py"], ["forces_row_level_security"]),
    M("FORCE RLS removed: tenants", "db/migrations/0001_identity.up.sql", "ALTER TABLE mda.tenants ENABLE ROW LEVEL SECURITY; ALTER TABLE mda.tenants FORCE ROW LEVEL SECURITY;", "ALTER TABLE mda.tenants ENABLE ROW LEVEL SECURITY;", ["tests/test_db_security.py"], ["forces_row_level_security"]),
    M("FORCE RLS removed: memberships", "db/migrations/0001_identity.up.sql", "ALTER TABLE mda.memberships ENABLE ROW LEVEL SECURITY; ALTER TABLE mda.memberships FORCE ROW LEVEL SECURITY;", "ALTER TABLE mda.memberships ENABLE ROW LEVEL SECURITY;", ["tests/test_db_security.py"], ["forces_row_level_security"]),
    M("FORCE RLS removed: audit_events", "db/migrations/0002_audit.up.sql", "ALTER TABLE mda.audit_events ENABLE ROW LEVEL SECURITY; ALTER TABLE mda.audit_events FORCE ROW LEVEL SECURITY;", "ALTER TABLE mda.audit_events ENABLE ROW LEVEL SECURITY;", ["tests/test_db_security.py"], ["forces_row_level_security"]),
    M("FORCE RLS removed: storage_objects", "db/migrations/0004_storage_objects.up.sql", "ALTER TABLE mda.storage_objects ENABLE ROW LEVEL SECURITY; ALTER TABLE mda.storage_objects FORCE ROW LEVEL SECURITY;", "ALTER TABLE mda.storage_objects ENABLE ROW LEVEL SECURITY;", ["tests/test_db_security.py"], ["forces_row_level_security"]),
    M("record_event: accept a missing actor", "db/migrations/0002_audit.up.sql", "IF mda.current_actor_id() IS NULL THEN RAISE EXCEPTION 'audit event rejected: no actor' USING ERRCODE = '42501'; END IF;", "", ["tests/test_db_security.py"], ["record_event_names_the_missing_actor"]),
    M("Uploads: remove the database rule that refuses uploads in production", "db/migrations/0004_storage_objects.up.sql", "CREATE TRIGGER storage_objects_0_no_upload_in_production BEFORE INSERT ON mda.storage_objects FOR EACH ROW EXECUTE FUNCTION mda.refuse_upload_in_production();\n", "", ["tests/test_api_functional.py"], ["uploads_are_disabled_on_a_production"]),
    M("Operator tool: disabling a user leaves old tokens alive for after re-enabling", "src/mdb/users.py", "coalesce(disabled_at, clock_timestamp()), tokens_valid_after = clock_timestamp() WHERE", "coalesce(disabled_at, clock_timestamp()) WHERE", ["tests/test_api_auth.py"], ["operator_cli"]),
    M("CSV: look only past ASCII spaces and not through NBSP, BOM or full-width forms", "src/intake/csvsafe.py", 'probe = unicodedata.normalize("NFKC", s)', 'probe = s.lstrip(" ")', ["tests/test_api_functional.py"], ["invisible_prefix", "round_trip"]),
    M("CSV: no row cap on exports", "src/api/app.py", 'if len(data) > export.MAX_EXPORT_ROWS: raise err(413, "export_too_large")', "pass", ["tests/test_api_functional.py"], ["row_cap"]),

    # ---- fix-before-merge 1-3: server-originated audit events, authorise-before-buffer uploads, hash-chained audit log ----
    M("Audit: let signed-in staff call record_event with an action of their choosing", "db/migrations/0002_audit.up.sql", "GRANT EXECUTE ON FUNCTION mda.record_event(text, text, uuid, jsonb) TO mda_service;", "GRANT EXECUTE ON FUNCTION mda.record_event(text, text, uuid, jsonb) TO mda_service, mda_authenticated;", ["tests/test_db_security.py", "tests/test_isolation.py"], ["server_originated", "test_read_only_api_and_db"]),
    M("Audit: record_event stops requiring the service role", "db/migrations/0002_audit.up.sql", "IF NOT mda.actor_is_service() THEN RAISE EXCEPTION 'audit event rejected: only the internal service may record free-form events' USING ERRCODE = '42501'; END IF;", "", ["tests/test_db_security.py"], ["server_originated"]),
    M("Audit: the export wrapper accepts a caller with no standing in the tenant", "db/migrations/0002_audit.up.sql", "IF tid IS NULL OR mda.actor_role(tid) IS NULL THEN RAISE EXCEPTION 'audit event rejected: actor has no standing in this tenant' USING ERRCODE = '42501'; END IF;\n  IF p_rows IS NULL", "IF p_rows IS NULL", ["tests/test_db_security.py"], ["server_originated"]),
    M("Audit: the download wrapper does not check the object belongs to the tenant", "db/migrations/0004_storage_objects.up.sql", "IF NOT EXISTS (SELECT 1 FROM mda.storage_objects o WHERE o.tenant_id = tid AND o.id = p_object) THEN", "IF false THEN", ["tests/test_db_security.py"], ["server_originated"]),
    M("Audit: events no longer say where they came from (everything tagged 'database')", "db/migrations/0002_audit.up.sql", "VALUES (tid, mda.current_actor_id(), 'export.csv', 'jobs', NULL, jsonb_build_object('rows', p_rows), 'api')", "VALUES (tid, mda.current_actor_id(), 'export.csv', 'jobs', NULL, jsonb_build_object('rows', p_rows), 'database')", ["tests/test_db_security.py"], ["every_event_says_where"]),
    M("Upload: read the body before authorising the caller", "src/api/app.py", "        await run_in_threadpool(_authorize_upload, tid, jid, p)      # authorise first; only then touch the body\n", "", ["tests/test_api_functional.py"], ["authorised_before_a_single_byte"]),
    M("Audit chain: leave the event content out of the hash", "db/migrations/0002_audit.up.sql", "coalesce(e.entity_id::text, ''), e.source, e.detail::text), 'UTF8'))", "coalesce(e.entity_id::text, ''), e.source), 'UTF8'))", ["tests/test_db_security.py"], ["tampering_with_the_audit_log"]),
    M("Audit chain: do not link events to their predecessor", "db/migrations/0002_audit.up.sql", "NEW.chain := k; NEW.chain_seq := coalesce(last_seq, 0) + 1; NEW.prev_hash := last_hash;", "NEW.chain := k; NEW.chain_seq := coalesce(last_seq, 0) + 1; NEW.prev_hash := NULL;", ["tests/test_db_security.py"], ["chain"]),
    M("Audit chain: verification stops checking the hashes", "db/migrations/0002_audit.up.sql", "WHEN e.row_hash IS DISTINCT FROM mda.audit_hash(e) THEN 'event content does not match its hash' END AS why", "END AS why", ["tests/test_db_security.py"], ["tampering_with_the_audit_log"]),
    M("Audit chain: no lock between concurrent writers", "db/migrations/0002_audit.up.sql", "  PERFORM pg_advisory_xact_lock(hashtextextended('mda.audit:' || k, 0));\n", "", ["tests/test_db_security.py"], ["concurrent_writers"]),
    M("Audit chain: any tenant admin may verify any chain", "db/migrations/0002_audit.up.sql", "IF p_chain IS NOT NULL AND p_chain <> tid::text THEN RAISE EXCEPTION 'audit verification rejected: another chain' USING ERRCODE = '42501'; END IF;\n    target := tid::text;", "target := p_chain;", ["tests/test_db_security.py"], ["only_tenant_admins_and_the_service_can_verify"]),
    M("Roles: let the table owner log in", "src/mdb/roles.py", '(" LOGIN" if login else " NOLOGIN")', '(" LOGIN" if login or r == OWNER else " NOLOGIN")', ["tests/test_db_security.py"], ["owner_and_the_definer_roles_cannot_log_in", "no_role_is_privileged"]),
    M("Roles: restore the MDA_OWNER_PASSWORD owner-login escape hatch", "src/mdb/roles.py", "login = r in LOGIN_ROLES ", "login = r in LOGIN_ROLES or (r == OWNER and bool(passwords.get(OWNER))) ", ["tests/test_migrations.py"], ["owner_nologin_even_when_an_owner_password"]),
]


def _junit_failures(path):
    root = ET.parse(path).getroot()
    bad, n = [], 0
    for tc in root.iter("testcase"):
        n += 1
        if tc.find("failure") is not None or tc.find("error") is not None: bad.append(tc.get("classname", "") + "::" + tc.get("name", ""))
    return n, bad


def _copy_tree():
    d = pathlib.Path(tempfile.mkdtemp(prefix="m2neg-"))
    os.chmod(d, 0o755)                     # since M3a the sandboxed parser runs as 'nobody' and must be able to read the copied code (mkdtemp makes 0700)
    for p in ("src", "db", "tests", ".gitignore", "data", "evals/m1/approved_providers.json", "evals/m1/thresholds.json",     # data and evals: the M4 eval-kit tests
              "scripts/sample_cases.py", "docs/sample_demo/docsdue-fixture-test-manifest.csv",                              # the sample demo's case list and its manifest
              "render.yaml",                                                                                                  # the launch settings the public tests read
              "scripts/build_favicons.py", "docs/brand/LOGO.md"):                                                             # the logo's favicon builder and its numbers
        (d / p).parent.mkdir(parents=True, exist_ok=True)
        s = ROOT / p
        (shutil.copytree(s, d / p, ignore=shutil.ignore_patterns("__pycache__")) if s.is_dir() else shutil.copy(s, d / p))
    subprocess.run(["git", "init", "-q"], cwd=d, check=True); subprocess.run(["git", "add", "-A"], cwd=d, check=True)
    return d


def _pytest(d, files, ks):
    cmd = [sys.executable, "-m", "pytest", *files, "-q", "-p", "no:cacheprovider", "--junitxml", str(d / "j.xml")]
    if ks: cmd += ["-k", " or ".join(ks)]
    r = subprocess.run(cmd, cwd=d, capture_output=True, text=True, env={k: v for k, v in os.environ.items() if k != "PYTHONPATH"})
    try: n, bad = _junit_failures(d / "j.xml")
    except Exception: n, bad = 0, ["<no junit produced>"]
    return r.returncode, n, bad


def _run_mutation(m):
    d = _copy_tree()
    try:
        f = d / m["file"]; text = f.read_text()
        if m["old"] not in text: return dict(name=m["name"], applied=False, detected=False, note="mutation pattern not found: the negative check itself is stale", failing=[])
        f.write_text(text.replace(m["old"], m["new"]))
        rc, n, bad = _pytest(d, m["tests"], m["expect"])
        hit = [b for b in bad if (not m["expect"]) or any(e in b for e in m["expect"])]
        return dict(name=m["name"], file=m["file"], applied=True, detected=bool(hit) and rc != 0, tests_run=n, failing=sorted(bad)[:8], failing_total=len(bad))
    finally: shutil.rmtree(d, ignore_errors=True)


def cmd_negative_check(a):
    # controls first: the unmutated copy must pass the very same selection, otherwise a 'detected' mutation proves nothing
    files = sorted({f for m in MUT for f in m["tests"]}); ks = sorted({e for m in MUT for e in m["expect"]})
    d = _copy_tree()
    try:
        rc, n, bad = _pytest(d, files, ks)
    finally: shutil.rmtree(d, ignore_errors=True)
    control = dict(name="control: unmutated copy passes the same test selection", ok=rc == 0 and n > 0 and not bad, tests_run=n, failing=bad)
    only = os.environ.get("M2_NEG_ONLY")           # development aid: run only mutations whose name contains this text; never writes the committed evidence
    todo = [m for m in MUT if not only or only.lower() in m["name"].lower()]
    with cf.ThreadPoolExecutor(max_workers=int(os.environ.get("M2_NEG_WORKERS", "4"))) as ex: results = list(ex.map(_run_mutation, todo))
    problems = [] if control["ok"] else [f"control failed: {bad[:5]}"]
    problems += [f"NOT DETECTED: {r['name']} ({r.get('note', '')})" for r in results if not r["detected"]]
    if not only: write("negative_check.json", dict(ok=not problems, problems=problems, control=control, mutations=results, n_mutations=len(results)))
    print(f"negative-check-m2: {sum(r['detected'] for r in results)}/{len(results)} planted defects detected; control {'passes' if control['ok'] else 'FAILS'}")
    for r in results: print(f"  [{'x' if r['detected'] else ' '}] {r['name']}  ({r.get('failing_total', 0)} failing tests)")
    [print("  -", p) for p in problems]
    return 1 if problems else 0


# ============================================================================================ verify
def cmd_verify(a):
    problems = []
    need = lambda p: (ROOT / p).exists() or problems.append(f"missing deliverable: {p}")
    for p in ("db/migrations/0001_identity.up.sql", "db/migrations/0004_storage_objects.down.sql", "src/mdb/migrate.py", "src/mdb/roles.py", "src/mdb/session.py", "src/mdb/seed.py", "src/mdb/store.py", "src/mdb/pgharness.py",
              "src/api/app.py", "src/api/auth.py", "src/api/db.py", "tests/test_isolation.py", "tests/test_migrations.py", "tests/test_db_security.py", "docs/milestones/M2.md",
              *[f"artifacts/milestones/M2/{n}" for n in (*JUNIT, "isolation_matrix.json", "negative_check.json", "lifecycle.json", "lifecycle_transcript.txt")]): need(p)
    if problems: return finish(problems)
    for n in ("negative_check.json", "lifecycle.json"):
        j = json.loads((EVID / n).read_text())
        if not j["ok"]: problems.append(f"{n} records a failure: {j['problems']}")
    nc = json.loads((EVID / "negative_check.json").read_text())
    if nc["n_mutations"] < MIN_MUTATIONS or not nc["control"]["ok"] or any(not m["detected"] for m in nc["mutations"]): problems.append(f"negative check is incomplete ({nc['n_mutations']} mutations, expected at least {MIN_MUTATIONS}) or has an undetected defect")
    names = set()
    for fn, minimum in JUNIT.items():
        root = ET.parse(EVID / fn).getroot(); cases = list(root.iter("testcase"))
        bad = [c for c in cases if c.find("failure") is not None or c.find("error") is not None]
        skipped = [c for c in cases if c.find("skipped") is not None]
        if len(cases) < minimum: problems.append(f"{fn}: only {len(cases)} tests (expected at least {minimum})")
        if bad: problems.append(f"{fn}: {len(bad)} failed/errored tests")
        if skipped: problems.append(f"{fn}: {len(skipped)} skipped tests (a skipped isolation test is not evidence)")
        names |= {c.get("name", "").split("[")[0] for c in cases}
    matrix = json.loads((EVID / "isolation_matrix.json").read_text()); mx = matrix["attempts"]; controls = {c["id"]: c for c in matrix.get("controls", [])}
    if len(controls) < MIN_CONTROLS: problems.append(f"isolation matrix has {len(controls)} positive controls (expected at least {MIN_CONTROLS})")
    failed_controls = [c["id"] for c in controls.values() if not c["passed"]]
    if failed_controls: problems.append(f"{len(failed_controls)} positive controls did not return a row, e.g. {failed_controls[0]}")
    uncontrolled = [x["target"] for x in mx if not ((x.get("control") in controls and controls[x["control"]]["passed"]) or str(x.get("control", "")).startswith("n/a: "))]
    if uncontrolled: problems.append(f"{len(uncontrolled)} attempts have no passed positive control, e.g. {uncontrolled[0]}")
    na = [x for x in mx if str(x.get("control", "")).startswith("n/a: ")]
    if any(not (x["layer"] == "db" and x["operation"] == "write" and x["actor"] == "service") for x in na): problems.append("n/a positive control used outside the service-role privilege-error cases")
    if len(mx) < MIN_MATRIX_ATTEMPTS: problems.append(f"isolation matrix has {len(mx)} attempts (expected at least {MIN_MATRIX_ATTEMPTS})")
    undenied = [x for x in mx if not x["denied"]]
    if undenied: problems.append(f"{len(undenied)} attack attempts were NOT denied, e.g. {undenied[0]}")
    for actor, layers in REQUIRED_CELLS.items():
        for layer, ops in layers.items():
            for op in ops:
                if not any(x["actor"] == actor and x["layer"] == layer and x["operation"] == op for x in mx): problems.append(f"isolation matrix lacks a {actor} / {op} / {layer} attempt")
    tr = (EVID / "lifecycle_transcript.txt").read_text()
    if "exit status:" not in tr or tr.count("exit status:") < 26: problems.append("lifecycle transcript is incomplete")
    status = (ROOT / "docs/STATUS.md").read_text()
    cited = set(re.findall(r"tests/test_(?:migrations|isolation|db_security|api_auth|api_functional|persistence|static_guards)\.py::(\w+)", status))
    if len(cited) < 10: problems.append("docs/STATUS.md cites fewer than 10 M2 test ids")
    for t in cited - names: problems.append(f"docs/STATUS.md cites a test that is not in the junit evidence: {t}")
    m2 = (ROOT / "docs/milestones/M2.md").read_text()
    for h in ("## Five-line founder summary", "## Public-post fact sheet", "## Mocked versus live evidence", "## Known gaps"):
        if h not in m2: problems.append(f"docs/milestones/M2.md lacks '{h}'")
    five = re.search(r"## Five-line founder summary\n+((?:.+\n?){1,8})", m2)
    if not five or len([l for l in five.group(1).splitlines() if l.strip().startswith(("1.", "2.", "3.", "4.", "5."))]) != 5: problems.append("founder summary is not exactly five numbered lines")
    if "ADR-007" not in (ROOT / "docs/DECISIONS.md").read_text(): problems.append("ADR-007 is missing from docs/DECISIONS.md")
    risks = (ROOT / "docs/RISK_REGISTER.md").read_text()
    for r in ("R26", "R27", "R28", "R29"):
        if r not in risks: problems.append(f"docs/RISK_REGISTER.md lacks {r}")
    if "make verify-m2" not in (ROOT / "README.md").read_text(): problems.append("README.md does not document make verify-m2")
    for p in EVID.rglob("*"):
        if p.is_file() and re.search(r"-----BEGIN [A-Z ]*PRIVATE KEY-----|AIza[0-9A-Za-z_\-]{20,}|sk-[A-Za-z0-9_\-]{20,}|PASSWORD '[^']{8,}'", p.read_text(errors="ignore")): problems.append(f"credential-like string in {p.relative_to(ROOT)}")
    return finish(problems)


def finish(problems):
    write("verify.json", dict(ok=not problems, problems=problems))
    print("verify-m2:", "PASS" if not problems else "FAIL"); [print("  -", p) for p in problems]; return 1 if problems else 0


if __name__ == "__main__":
    ap = argparse.ArgumentParser(); ap.add_argument("cmd", choices=["lifecycle", "negative-check", "verify"]); a = ap.parse_args()
    sys.exit({"lifecycle": cmd_lifecycle, "negative-check": cmd_negative_check, "verify": cmd_verify}[a.cmd](a))
