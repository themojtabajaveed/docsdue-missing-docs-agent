"""Database role provisioning. Run by a database administrator BEFORE migrations; never by the application.
Roles are cluster-wide, so provisioning is idempotent: re-running re-asserts attributes and rotates passwords.
Passwords come from the environment (MDA_AUTHENTICATOR_PASSWORD, MDA_SERVICE_PASSWORD) and are never printed.

  mda_owner          NOLOGIN, unconditionally; owns schema/tables; migrations assume it (SET ROLE) from an administrator connection;
                     never used by the running application. MDA_OWNER_PASSWORD is ignored (there is no owner login, by design)
  mda_authenticator  the API's only login; NOINHERIT with no privileges of its own; per transaction it SETs ROLE to
                     mda_authenticated (signed-in staff) or mda_anon (no access)
  mda_authenticated  signed-in staff; row-level security decides everything
  mda_anon           no privileges
  mda_service        trusted internal worker login; still subject to RLS (not BYPASSRLS) and must name a service actor + tenant
  mda_policy         NOLOGIN; owns the SECURITY DEFINER lookups used by policies (reads memberships/users only)
  mda_audit          NOLOGIN; owns the SECURITY DEFINER functions that append to the audit log (the only role that can INSERT into it)
  mda_queue          NOLOGIN; owns the intake queue's SECURITY DEFINER functions (enqueue with an upload, claim across tenants); reads/writes intake_jobs only
  mda_link           NOLOGIN; what a CLIENT request through an upload link runs as (SET ROLE from mda_authenticator): no table privileges at all,
                     only EXECUTE on the link functions
  mda_linkdef        NOLOGIN; owns the link functions (resolve, unlock, add upload, status) with narrow column grants
  mda_review         NOLOGIN; owns the extraction review function (corrections and confirmations, checked against the version the reviewer saw)
None is a superuser, none has BYPASSRLS, none can create roles or databases."""
import os, sys
import psycopg2
from psycopg2 import sql

LOGIN_ROLES = ("mda_authenticator", "mda_service")
NOLOGIN_ROLES = ("mda_authenticated", "mda_anon", "mda_policy", "mda_audit", "mda_queue", "mda_link", "mda_linkdef", "mda_review")
OWNER = "mda_owner"
ALL_ROLES = (OWNER,) + LOGIN_ROLES + NOLOGIN_ROLES
MIN_PASSWORD = 24
ENV_VARS = {"mda_authenticator": "MDA_AUTHENTICATOR_PASSWORD", "mda_service": "MDA_SERVICE_PASSWORD"}
IGNORED_ENV = ("MDA_OWNER_PASSWORD",)          # an owner login was once optional; it no longer exists, so the variable is reported and ignored
CREATE_ROLE, ALTER_ROLE = sql.SQL("CREATE ROLE {}"), sql.SQL("ALTER ROLE {}")
ATTRIBUTES = " NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS"
ROLE_SETTINGS = {"statement_timeout": "15s", "idle_in_transaction_session_timeout": "30s", "lock_timeout": "5s"}


class ProvisionError(RuntimeError): pass


def password_problems(pw: str | None, role: str) -> list[str]:
    name = ENV_VARS[role]
    if not pw: return [f"{name} is not set"]
    out = []
    if len(pw) < MIN_PASSWORD: out.append(f"{name} must be at least {MIN_PASSWORD} characters")
    if len(set(pw)) < 8: out.append(f"{name} has too little variety")
    return out


def provision(conn, dbname: str, passwords: dict[str, str]) -> None:
    """`conn` must be a superuser (or CREATEROLE + database owner) connection to `dbname`. Commits on success."""
    probs = []
    for r in LOGIN_ROLES: probs += password_problems(passwords.get(r), r)
    if probs: raise ProvisionError("; ".join(probs))
    conn.autocommit = False
    with conn.cursor() as cur:
        cur.execute("show server_version_num")
        if int(cur.fetchone()[0]) < 160000: raise ProvisionError("PostgreSQL 16+ is required")
        for r in ALL_ROLES:
            login = r in LOGIN_ROLES                                    # the owner never logs in, whatever `passwords` holds
            cur.execute("SELECT 1 FROM pg_roles WHERE rolname = %s", (r,))
            head = ALTER_ROLE if cur.fetchone() else CREATE_ROLE
            q = head.format(sql.Identifier(r)) + sql.SQL(ATTRIBUTES + (" LOGIN" if login else " NOLOGIN") + (" NOINHERIT" if r == "mda_authenticator" else " INHERIT"))
            if login: q = q + sql.SQL(" PASSWORD {}").format(sql.Literal(passwords[r]))
            elif head is ALTER_ROLE: q = q + sql.SQL(" PASSWORD NULL")
            cur.execute(q)
            for k, v in ROLE_SETTINGS.items():
                cur.execute(sql.SQL("ALTER ROLE {} SET {} = {}").format(sql.Identifier(r), sql.Identifier(k), sql.Literal(v)))
        # memberships: SET-only (no privilege inheritance) so a login never silently gains another role's rights
        cur.execute("GRANT mda_authenticated, mda_anon, mda_link TO mda_authenticator WITH INHERIT FALSE, SET TRUE")
        cur.execute("GRANT mda_policy, mda_audit, mda_queue, mda_linkdef, mda_review TO mda_owner WITH INHERIT FALSE, SET TRUE")   # needed so the owner can hand definer functions to them
        db = sql.Identifier(dbname)
        cur.execute(sql.SQL("REVOKE ALL ON DATABASE {} FROM PUBLIC").format(db))
        cur.execute(sql.SQL("GRANT CONNECT ON DATABASE {} TO mda_owner, mda_authenticator, mda_service").format(db))
        cur.execute(sql.SQL("GRANT CREATE ON DATABASE {} TO mda_owner").format(db))
        cur.execute("REVOKE ALL ON SCHEMA public FROM PUBLIC")
    conn.commit()


def passwords_from_env(env=os.environ) -> dict[str, str]:
    return {r: env.get(v, "") for r, v in ENV_VARS.items()}


def main(argv=None):
    """python -m mdb.roles provision   (reads MDA_ADMIN_* connection settings and the password variables listed above)"""
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv != ["provision"]: print(main.__doc__, file=sys.stderr); return 2
    from .conn import admin_connection_from_env
    for v in IGNORED_ENV:
        if os.environ.get(v): print(f"WARNING: {v} is set and ignored; mda_owner is always NOLOGIN", file=sys.stderr)
    conn, dbname = admin_connection_from_env()
    try: provision(conn, dbname, passwords_from_env())
    except ProvisionError as e: print(f"REFUSED: {e}", file=sys.stderr); return 1
    finally: conn.close()
    print(f"roles provisioned on database {dbname}")
    return 0


if __name__ == "__main__": sys.exit(main())
