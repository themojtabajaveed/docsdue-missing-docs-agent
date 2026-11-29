"""Connection pool and the transaction helpers the API uses. The pool logs in as mda_authenticator only; every transaction then drops
to mda_authenticated (signed-in staff) or mda_anon. Row-level security does the authorization; the checks in app.py give clear errors."""
import contextlib, datetime as dt, threading
import psycopg2, psycopg2.pool
from mdb.session import Identity, transaction
from .auth import Principal
from .config import Settings


class SessionRejected(Exception):
    """The token verified, but the database no longer honours the session (unknown or disabled user, or revoked after issue)."""
    def __init__(self, reason): super().__init__(reason); self.reason = reason


class Database:
    def __init__(self, settings: Settings):
        kw = dict(host=settings.db_host, port=settings.db_port, dbname=settings.db_name, user=settings.db_user, password=settings.db_password,
                  connect_timeout=5, application_name="mda-api")
        if not settings.db_host.startswith("/"): kw["sslmode"] = settings.db_sslmode
        self._pool = psycopg2.pool.ThreadedConnectionPool(1, settings.pool_max, **kw)
        self._lock = threading.Lock()

    @contextlib.contextmanager
    def connection(self):
        """Checkout with a liveness probe: a connection that died while idle (database restart) is replaced once, transparently."""
        conn, broken = None, False
        try:
            for attempt in (0, 1):
                conn = self._pool.getconn()
                try:
                    conn.autocommit = True
                    with conn.cursor() as cur: cur.execute("SELECT 1")
                    break
                except psycopg2.Error:                  # any failure of a bare SELECT 1 means the connection is unusable (libpq reports a server restart as DatabaseError)
                    self._pool.putconn(conn, close=True); conn = None
                    if attempt: raise
            yield conn
        except psycopg2.Error:
            if conn is not None and conn.closed: broken = True
            raise
        finally:
            if conn is not None:
                try:
                    if not conn.closed: conn.rollback()
                except Exception: broken = True
                self._pool.putconn(conn, close=broken or conn.closed != 0)

    @contextlib.contextmanager
    def anon(self):
        with self.connection() as conn, transaction(conn, "mda_anon", readonly=True) as cur: yield cur

    @contextlib.contextmanager
    def webhook(self):
        """Transaction for a provider webhook whose signature the API has already checked (M7). It runs as mda_link, the role for external requests
        verified by other means: no table privileges, only EXECUTE on named functions (here mda.record_send_event, which also requires the
        transaction to be marked verified)."""
        with self.connection() as conn, transaction(conn, "mda_link") as cur:
            cur.execute("SELECT set_config('app.webhook_verified', 'yes', true)")
            yield cur

    @contextlib.contextmanager
    def link(self):
        """Transaction for a CLIENT request through an upload link: mda_link has no table privileges, only the link functions (migration 0006)."""
        with self.connection() as conn, transaction(conn, "mda_link") as cur: yield cur

    @contextlib.contextmanager
    def staff(self, principal: Principal, tenant_id=None, readonly=False):
        """Transaction as signed-in staff. First statement re-checks the session against the database (existence, disabled, revocation watermark)."""
        ident = Identity(principal.user_id, tenant_id, principal.mfa, principal.issued_at)
        with self.connection() as conn, transaction(conn, "mda_authenticated", ident, readonly=readonly) as cur:
            cur.execute("SELECT disabled_at, tokens_valid_after FROM mda.users WHERE id = %s AND kind = 'staff'", (str(principal.user_id),))
            row = cur.fetchone()
            if row is None: raise SessionRejected("unknown_user")
            if row[0] is not None: raise SessionRejected("user_disabled")
            if principal.issued_at < row[1]: raise SessionRejected("session_revoked")
            yield cur

    def close(self): self._pool.closeall()
