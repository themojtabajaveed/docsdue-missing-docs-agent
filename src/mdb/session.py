"""Per-transaction identity. This is the ONLY place request identity is written into the database session.

The connection logs in as mda_authenticator (no privileges). Inside each transaction we SET LOCAL ROLE to a runtime role and set the
transaction-local settings (`app.actor_id`, `app.tenant_id`, `app.mfa`, `app.token_iat`) that the row-level-security policies read.
Everything is transaction-local: COMMIT/ROLLBACK discards it, so a pooled connection never carries identity to the next request.
Values go in as bind parameters; the role name is chosen from a fixed allowlist, never from request data."""
import contextlib, dataclasses, datetime as dt, uuid
from psycopg2 import sql

SYSTEM_PRINCIPAL = uuid.UUID("00000000-0000-4000-8000-000000000001")
ROLES = ("mda_authenticated", "mda_anon", "mda_service", "mda_link")


@dataclasses.dataclass(frozen=True)
class Identity:
    actor_id: uuid.UUID | None = None
    tenant_id: uuid.UUID | None = None
    mfa: bool = False
    token_iat: dt.datetime | None = None          # when the session token was issued (UTC)

    def with_tenant(self, tenant_id): return dataclasses.replace(self, tenant_id=tenant_id)


def _settings(ident: Identity) -> tuple:
    iat = ident.token_iat
    if iat is not None and iat.tzinfo is None: raise ValueError("token_iat must be timezone-aware (UTC)")
    return (str(ident.actor_id) if ident.actor_id else "", str(ident.tenant_id) if ident.tenant_id else "",
            "true" if ident.mfa else "false", repr(iat.timestamp()) if iat else "")


@contextlib.contextmanager
def transaction(conn, role: str, ident: Identity | None = None, *, switch_role: bool = True, readonly: bool = False):
    """Run one transaction as `role` with `ident` in the request context; yields a cursor. Commits on success, rolls back on any exception.
    switch_role=False is for connections that already log in as the runtime role (the service worker)."""
    if role not in ROLES: raise ValueError(f"unknown runtime role {role!r}")
    ident = ident or Identity()
    conn.autocommit = False
    cur = conn.cursor()
    try:
        if readonly: cur.execute("SET TRANSACTION READ ONLY")
        if switch_role: cur.execute(sql.SQL("SET LOCAL ROLE {}").format(sql.Identifier(role)))
        a, t, m, i = _settings(ident)
        cur.execute("SELECT set_config('app.actor_id', %s, true), set_config('app.tenant_id', %s, true), set_config('app.mfa', %s, true), set_config('app.token_iat', %s, true)", (a, t, m, i))
        yield cur
        conn.commit()
    except BaseException:
        conn.rollback()
        raise
    finally:
        cur.close()
