"""Operator tool: disable or re-enable a staff user, or end all of their sessions. Runs as the internal service role, signed as the system principal.

Why a CLI and not a tenant-admin API: a user can belong to several practices, so these actions affect every practice the person works for. A
practice admin can already revoke a MEMBERSHIP (API, one tenant); this is the account-wide kill switch for the operator of the deployment.

  disable          sets disabled_at AND raises the session watermark, so re-enabling later does not bring old tokens back to life
  enable           clears disabled_at only; the person must sign in again (old tokens stay dead because disable raised the watermark)
  revoke-sessions  raises the watermark to now: every token issued before this instant is refused by the database on its next request

The audit trail records the actor as the system principal, not the human operator (residual risk R29)."""
import argparse, sys, uuid
import psycopg2
from .conn import ConfigError, service_connection_from_env
from .session import SYSTEM_PRINCIPAL, Identity, transaction

_RETURNING = " RETURNING id, disabled_at, tokens_valid_after"
DISABLE = "UPDATE mda.users SET disabled_at = coalesce(disabled_at, clock_timestamp()), tokens_valid_after = clock_timestamp() WHERE id = %s AND kind = 'staff'" + _RETURNING
ENABLE = "UPDATE mda.users SET disabled_at = NULL WHERE id = %s AND kind = 'staff'" + _RETURNING
REVOKE_SESSIONS = "UPDATE mda.users SET tokens_valid_after = clock_timestamp() WHERE id = %s AND kind = 'staff'" + _RETURNING
ACTIONS = ("disable", "enable", "revoke-sessions")


class UserActionError(Exception): pass


def parse_user_id(raw: str) -> uuid.UUID:
    try: u = uuid.UUID(raw)
    except (ValueError, AttributeError, TypeError): raise UserActionError("--user must be a UUID")
    if str(u) != raw: raise UserActionError("--user must be the lower-case hyphenated UUID form")
    if u == SYSTEM_PRINCIPAL: raise UserActionError("the system principal cannot be changed with this tool")
    return u


def apply(svc_conn, action: str, user_id: uuid.UUID) -> dict:
    """Run one action as the system principal. Raises UserActionError if the user is not a staff user (unknown ids and service accounts are refused)."""
    if action not in ACTIONS: raise UserActionError(f"unknown action {action!r}; one of {list(ACTIONS)}")
    with transaction(svc_conn, "mda_service", Identity(SYSTEM_PRINCIPAL), switch_role=False) as cur:
        if action == "disable": cur.execute(DISABLE, (str(user_id),))
        elif action == "enable": cur.execute(ENABLE, (str(user_id),))
        else: cur.execute(REVOKE_SESSIONS, (str(user_id),))
        row = cur.fetchone()
    if row is None: raise UserActionError("no staff user with that id")
    return {"user_id": str(row[0]), "disabled_at": row[1].isoformat() if row[1] else None, "tokens_valid_after": row[2].isoformat()}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="mdb.users", description=__doc__.split("\n\n")[0])
    ap.add_argument("action", choices=list(ACTIONS)); ap.add_argument("--user", required=True, help="the staff user's UUID (the token 'sub')")
    a = ap.parse_args(argv)
    try:
        uid = parse_user_id(a.user)
        conn = service_connection_from_env()
    except ConfigError as e:
        print(f"REFUSED: {e}", file=sys.stderr); return 2
    except UserActionError as e:
        print(f"REFUSED: {e}", file=sys.stderr); return 2
    try: print(apply(conn, a.action, uid))
    except UserActionError as e:
        print(f"FAILED: {e}", file=sys.stderr); return 1
    except psycopg2.Error as e:
        print(f"FAILED: {type(e).__name__}: {str(e).strip()[:300]}", file=sys.stderr); return 1
    finally: conn.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
