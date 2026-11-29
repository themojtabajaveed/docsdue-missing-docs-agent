"""Migration runner and schema lifecycle against a real PostgreSQL. Run: make migrate-test
Covers: upgrade, idempotence, failed-migration atomicity, drift, database-ahead-of-code, concurrent runners, rollback + forward recovery on
disposable data, destructive-down guard, production guard, provisioning refusals."""
import itertools, pathlib, shutil, threading
import psycopg2, pytest
import mda_support as M
from mdb import migrate, roles, seed, session as S
from mdb.migrate import MigrationError, Migrator, load_migrations
from mdb.store import LocalObjectStore

_n = itertools.count(1)
ALL = [1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11] # every committed migration, in order (0005 intake in M3a, 0006 links and previews in M3b, 0007 extraction in M4, 0008 checklist in M5, 0009 drafts in M6, 0010 dispatch in M7, 0011 hand-offs in M8)


@pytest.fixture
def bare(cluster):
    """An empty database with roles provisioned and NO migrations applied."""
    name = f"mig{next(_n)}"
    cluster.create_database(name)
    c = cluster.connect(name)
    roles.provision(c, name, cluster.passwords)
    c.close()
    return name


def admin(cluster, name): return cluster.connect(name)


def scalar(c, q, *p):
    with c.cursor() as cur: cur.execute(q, p or None); v = cur.fetchone()[0]
    c.commit(); return v


def declare(c, env="demo"):
    with c.cursor() as cur:
        cur.execute("SET ROLE mda_owner"); cur.execute("SELECT mda.declare_environment(%s)", (env,)); cur.execute("RESET ROLE")
    c.commit()


# ------------------------------------------------------------------------------------------------ loader
def test_committed_migrations_are_paired_contiguous_and_nonempty():
    ms = load_migrations()
    assert [m.version for m in ms] == ALL
    assert all(m.up.strip() and m.down.strip() for m in ms)


@pytest.mark.parametrize("files,msg", [
    ({"0001_a.up.sql": "select 1;"}, "no .down.sql"),
    ({"0001_a.up.sql": "select 1;", "0001_a.down.sql": "select 1;", "0003_c.up.sql": "select 1;", "0003_c.down.sql": "select 1;"}, "contiguous"),
    ({"0001_a.up.sql": "select 1;", "0001_b.down.sql": "select 1;"}, "two different names"),
    ({"0001_a.up.sql": "  \n", "0001_a.down.sql": "select 1;"}, "empty"),
    ({"0001_a.up.sql": "select 1;", "0001_a.down.sql": "select 1;", "notes.txt": "x"}, "unexpected file"),
    ({"0002_a.up.sql": "select 1;", "0002_a.down.sql": "select 1;"}, "contiguous"),
])
def test_loader_rejects_bad_directories(tmp_path, files, msg):
    for n, t in files.items(): (tmp_path / n).write_text(t)
    with pytest.raises(MigrationError, match=msg): load_migrations(tmp_path)


def test_missing_directory_is_an_error(tmp_path):
    with pytest.raises(MigrationError, match="does not exist"): load_migrations(tmp_path / "nope")


# ------------------------------------------------------------------------------------------------ upgrade
def test_upgrade_from_empty_creates_the_schema_and_is_idempotent(cluster, bare):
    c = admin(cluster, bare); m = Migrator(c)
    assert m.status()["pending"] == ALL
    assert m.up() == ALL
    assert m.up() == [], "second run must apply nothing"
    assert m.status() == {"applied": ALL, "pending": [], "latest": ALL[-1]}
    tables = {r[0] for r in _rows(c, "SELECT tablename FROM pg_tables WHERE schemaname = 'mda'")}
    assert tables == {"deployment", "users", "tenants", "memberships", "audit_events", "clients", "jobs", "storage_objects", "uploads", "intake_jobs", "upload_links", "link_sessions", "document_previews", "model_configs", "model_config_blocks", "tenant_extraction_policy", "extraction_results", "extraction_fields", "field_reviews", "extraction_attempts", "extraction_raw_replies", "extraction_usage", "extraction_jobs", "requirement_templates", "job_checklists", "job_facts", "evidence_links", "requirement_decisions", "job_manual_items", "client_aliases", "tenant_checklist_policy", "checklist_snapshots", "chase_drafts", "draft_decisions", "draft_exports", "send_allowlist", "send_intents", "send_events", "tenant_approval_policy", "draft_handoffs", "staff_send_reports"}
    owners = {r[0] for r in _rows(c, "SELECT DISTINCT tableowner FROM pg_tables WHERE schemaname = 'mda'")}
    assert owners == {"mda_owner"}, "objects must be owned by the migration owner, not by whoever connected"
    assert scalar(c, "SELECT count(*) FROM mda_migrations.applied") == len(ALL)


def test_up_to_a_target_version(cluster, bare):
    c = admin(cluster, bare); m = Migrator(c)
    assert m.up(2) == [1, 2]
    assert m.status()["pending"] == ALL[2:]
    with pytest.raises(MigrationError, match="no such migration"): m.up(99)


def _rows(c, q, *p):
    with c.cursor() as cur: cur.execute(q, p or None); v = cur.fetchall()
    c.commit(); return v


# ------------------------------------------------------------------------------------------------ failure modes
def _copy_dir(tmp_path, upto=4):
    d = tmp_path / "m"; d.mkdir()
    for f in sorted(M.ROOT.joinpath("db/migrations").iterdir()):
        if int(f.name[:4]) <= upto: shutil.copy(f, d / f.name)
    return d


def test_failing_migration_rolls_back_completely(cluster, bare, tmp_path):
    d = _copy_dir(tmp_path, 2)
    (d / "0003_bad.up.sql").write_text("CREATE TABLE mda.half_done (id int);\nINSERT INTO mda.half_done VALUES (1);\nSELECT 1/0;\n")
    (d / "0003_bad.down.sql").write_text("DROP TABLE mda.half_done;\n")
    c = admin(cluster, bare); m = Migrator(c, d)
    with pytest.raises(psycopg2.errors.DivisionByZero): m.up()
    assert m.status()["applied"] == [1, 2], "the failed migration must not be recorded"
    assert scalar(c, "SELECT to_regclass('mda.half_done')") is None, "its earlier statements must be rolled back too"


def test_edited_migration_is_refused_as_drift(cluster, bare, tmp_path):
    d = _copy_dir(tmp_path, 4)
    c = admin(cluster, bare); Migrator(c, d).up()
    (d / "0003_clients_jobs.up.sql").write_text((d / "0003_clients_jobs.up.sql").read_text() + "\n-- sneaky edit\n")
    with pytest.raises(MigrationError, match="DRIFT.*0003"): Migrator(c, d).status()
    with pytest.raises(MigrationError, match="DRIFT"): Migrator(c, d).up()


def test_edited_down_script_is_refused_as_drift(cluster, bare, tmp_path):
    d = _copy_dir(tmp_path, 4)
    c = admin(cluster, bare); Migrator(c, d).up()
    (d / "0004_storage_objects.down.sql").write_text("DROP TABLE mda.storage_objects CASCADE;\n")
    with pytest.raises(MigrationError, match="DRIFT.*down"): Migrator(c, d).down(3, confirm=True)


def test_database_ahead_of_code_is_refused(cluster, bare, tmp_path):
    c = admin(cluster, bare); Migrator(c).up()
    with pytest.raises(MigrationError, match="ahead of the code"): Migrator(c, _copy_dir(tmp_path, 2)).status()


def test_renamed_migration_is_refused(cluster, bare, tmp_path):
    d = _copy_dir(tmp_path, 4)
    c = admin(cluster, bare); Migrator(c, d).up(2)
    for k in ("up", "down"): (d / f"0002_audit.{k}.sql").rename(d / f"0002_auditing.{k}.sql")
    with pytest.raises(MigrationError, match="applied as 'audit'"): Migrator(c, d).status()


def test_concurrent_runners_apply_each_migration_exactly_once(cluster, bare):
    errors, results = [], []
    def go():
        c = admin(cluster, bare)
        try: results.append(Migrator(c).up())
        except Exception as e: errors.append(e)
        finally: c.close()
    ts = [threading.Thread(target=go) for _ in range(4)]
    [t.start() for t in ts]; [t.join(60) for t in ts]
    assert not errors, errors
    assert sorted(v for r in results for v in r) == ALL, f"each version applied once across all runners: {results}"
    c = admin(cluster, bare)
    assert scalar(c, "SELECT count(*) FROM mda_migrations.applied") == len(ALL)


# ------------------------------------------------------------------------------------------------ rollback and forward recovery
def test_rollback_and_forward_recovery_on_disposable_data(cluster, bare, tmp_path):
    c = admin(cluster, bare); m = Migrator(c); m.up(); declare(c)
    svc = cluster.connect(bare, "mda_service", cluster.passwords["mda_service"])
    seed.seed(svc, LocalObjectStore(tmp_path / "s"), "demo")
    n_users = scalar(c, "SELECT count(*) FROM mda.users"); n_tenants = scalar(c, "SELECT count(*) FROM mda.tenants")
    assert n_tenants == 2 and scalar(c, "SELECT count(*) FROM mda.clients") == 6 and scalar(c, "SELECT count(*) FROM mda.storage_objects") == 2
    with pytest.raises(MigrationError, match="confirm"): m.down(2)                       # destructive: needs explicit confirmation
    assert m.down(2, confirm=True) == [11, 10, 9, 8, 7, 6, 5, 4, 3]                       # drop hand-offs, dispatch, drafts, checklist, extraction, links/previews, intake, storage, clients/jobs
    assert scalar(c, "SELECT to_regclass('mda.clients')") is None and scalar(c, "SELECT to_regclass('mda.storage_objects')") is None
    assert scalar(c, "SELECT count(*) FROM mda.users") == n_users, "identity data must survive a partial rollback"
    assert scalar(c, "SELECT count(*) FROM mda.audit_events") > 0, "audit history must survive a partial rollback"
    assert m.up() == [3, 4, 5, 6, 7, 8, 9, 10, 11], "forward recovery re-applies what was rolled back"
    assert scalar(c, "SELECT count(*) FROM mda.clients") == 0, "rolled-back tables come back empty (the data of dropped tables is gone: documented)"
    seed.seed(svc, LocalObjectStore(tmp_path / "s2"), "demo")                             # idempotent seed repopulates what is missing
    assert scalar(c, "SELECT count(*) FROM mda.clients") == 6
    assert m.down(0, confirm=True) == ALL[::-1]
    assert scalar(c, "SELECT count(*) FROM pg_namespace WHERE nspname = 'mda'") == 0
    assert m.status()["applied"] == []
    assert m.up() == ALL, "a full rollback followed by a full upgrade works"


def test_down_refused_on_production_deployment(cluster, tmp_path):
    name = "migprod"; cluster.create_database(name)
    c = cluster.connect(name); roles.provision(c, name, cluster.passwords)
    m = Migrator(c); m.up(); declare(c, "production")
    with pytest.raises(MigrationError, match="production"): m.down(3, confirm=True)
    assert m.status()["applied"] == ALL


def test_down_to_current_version_is_a_noop(cluster, bare):
    c = admin(cluster, bare); m = Migrator(c); m.up()
    assert m.down(ALL[-1], confirm=True) == []


# ------------------------------------------------------------------------------------------------ provisioning
def _with_role_tampered(cluster, name, alter, restore, match):
    """Roles are cluster-wide; tamper with one for the duration of the check and always restore it (tests run sequentially)."""
    sup = cluster.connect(); sup.autocommit = True
    cur = sup.cursor()
    cur.execute(alter)
    try:
        c = cluster.connect(name)
        with pytest.raises(psycopg2.Error, match=match): Migrator(c).up()
        c.rollback()
        assert scalar(c, "SELECT to_regclass('mda.users')") is None, "a refused migration must leave nothing behind"
        c.close()
    finally:
        cur.execute(restore); sup.close()


def test_migrating_with_a_missing_role_fails_loudly(cluster, bare):
    _with_role_tampered(cluster, bare, "ALTER ROLE mda_audit RENAME TO mda_audit_away", "ALTER ROLE mda_audit_away RENAME TO mda_audit", "role mda_audit does not exist")


def test_migrating_with_a_dangerous_role_attribute_is_refused(cluster, bare):
    _with_role_tampered(cluster, bare, "ALTER ROLE mda_service BYPASSRLS", "ALTER ROLE mda_service NOBYPASSRLS", "refusing to migrate")


def test_provisioning_refuses_weak_or_missing_passwords(cluster):
    name = "migweak"; cluster.create_database(name)
    c = cluster.connect(name)
    good = dict(cluster.passwords)
    for bad in ({**good, "mda_authenticator": "short"}, {**good, "mda_service": ""}, {**good, "mda_authenticator": "a" * 30}):
        with pytest.raises(roles.ProvisionError): roles.provision(c, name, bad)


def test_provisioning_is_idempotent_and_rotates_passwords(cluster, bare):
    c = admin(cluster, bare)
    new = {**cluster.passwords, "mda_service": "rotated-" + "x1y2z3" * 5}
    roles.provision(c, bare, new)
    roles.provision(c, bare, new)
    conn = cluster.connect(bare, "mda_service", new["mda_service"]); conn.close()
    with pytest.raises(psycopg2.OperationalError): cluster.connect(bare, "mda_service", cluster.passwords["mda_service"])
    roles.provision(c, bare, cluster.passwords)             # restore for the shared cluster


def test_provisioning_keeps_the_owner_nologin_even_when_an_owner_password_is_supplied(cluster, bare):
    """There is no owner login, by design: a password offered for mda_owner, directly or through MDA_OWNER_PASSWORD, is ignored."""
    strong = "owner-" + "q7w8e9r0" * 4
    env = {"MDA_AUTHENTICATOR_PASSWORD": cluster.passwords["mda_authenticator"], "MDA_SERVICE_PASSWORD": cluster.passwords["mda_service"], "MDA_OWNER_PASSWORD": strong}
    c = admin(cluster, bare)
    for offered in ({**cluster.passwords, "mda_owner": strong}, roles.passwords_from_env(env)):
        roles.provision(c, bare, offered)
        sup = cluster.connect()
        with sup.cursor() as cur:
            cur.execute("SELECT rolcanlogin, rolpassword IS NULL FROM pg_authid WHERE rolname = 'mda_owner'"); assert cur.fetchone() == (False, True)
        sup.close()
        with pytest.raises(psycopg2.OperationalError): cluster.connect(bare, "mda_owner", strong)
    c.close()


def test_runner_refuses_a_connection_with_an_open_transaction(cluster, bare):
    c = admin(cluster, bare)
    with c.cursor() as cur: cur.execute("SELECT 1")
    with pytest.raises(MigrationError, match="open transaction"): Migrator(c).up()
