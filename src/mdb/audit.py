"""Operator tool: verify the audit log's hash chain.

  python -m mdb.audit verify [--chain <tenant-uuid>|system]

Runs as the internal service role. Exit 0 only if every chain checked is consistent (no gap, no broken link, every event matches its hash); exit 1 and the first bad
sequence number otherwise. The output ends with each chain's head (newest sequence number and hash): copy those lines somewhere the database administrator cannot
write (a ticket, a log service, another system). Deleting the NEWEST events leaves a shorter chain that still verifies; only a stored head reveals it."""
import argparse, sys
import psycopg2
from .conn import ConfigError, service_connection_from_env
from .session import SYSTEM_PRINCIPAL, Identity, transaction


def verify(svc_conn, chain=None) -> list[dict]:
    with transaction(svc_conn, "mda_service", Identity(SYSTEM_PRINCIPAL), switch_role=False, readonly=True) as cur:
        cur.execute("SELECT chain, n_rows, ok, first_bad_seq, problem, head_seq, head_hash FROM mda.verify_audit_chain(%s)", (chain,))
        return [dict(chain=r[0], rows=r[1], ok=r[2], first_bad_seq=r[3], problem=r[4], head_seq=r[5], head_hash=r[6]) for r in cur.fetchall()]


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="mdb.audit", description=__doc__.split("\n\n")[0])
    ap.add_argument("action", choices=["verify"]); ap.add_argument("--chain", default=None, help="a tenant UUID or 'system'; default: every chain")
    a = ap.parse_args(argv)
    try: conn = service_connection_from_env()
    except ConfigError as e:
        print(f"REFUSED: {e}", file=sys.stderr); return 2
    try: results = verify(conn, a.chain)
    except psycopg2.Error as e:
        print(f"FAILED: {type(e).__name__}: {str(e).strip()[:300]}", file=sys.stderr); return 1
    finally: conn.close()
    if not results:
        print("FAILED: no audit events found for the requested chain", file=sys.stderr); return 1
    bad = [r for r in results if not r["ok"]]
    for r in results:
        print(f"{'OK  ' if r['ok'] else 'BAD '} chain={r['chain']} events={r['rows']} head_seq={r['head_seq']} head_hash={r['head_hash']}" + ("" if r["ok"] else f"  first_bad_seq={r['first_bad_seq']}: {r['problem']}"))
    print(f"{len(results) - len(bad)} of {len(results)} chains verified")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
