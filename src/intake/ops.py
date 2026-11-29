"""Operator tool for the intake queue. Runs as the internal service role, signed as the system principal (R29: the human operator is not recorded).

  health              queue counts per state, the oldest due job and expired leases (no file names, no content)
  retry               an upload in needs_attention goes back to quarantined and its job is re-queued from attempt 0 (e.g. after the scanner is back)
  sweep               quarantine files with no upload row: what an API process that died between writing the bytes and committing the row leaves behind.
                      Lists them; --confirm deletes those older than --min-age-seconds (a younger one may belong to an upload still being committed)."""
import argparse, json, os, pathlib, sys, time, uuid
import psycopg2
from mdb.session import SYSTEM_PRINCIPAL, Identity, transaction
from mdb.store import LocalObjectStore


class OpsError(Exception): pass


def health(svc_conn) -> list[dict]:
    with transaction(svc_conn, "mda_service", Identity(SYSTEM_PRINCIPAL), switch_role=False) as cur:
        cur.execute("SELECT state, jobs, oldest_run_after, expired_leases FROM mda.intake_queue_health()")
        return [{"state": r[0], "jobs": r[1], "oldest_run_after": r[2].isoformat() if r[2] else None, "expired_leases": r[3]} for r in cur.fetchall()]


def retry(svc_conn, tenant_id: uuid.UUID, upload_id: uuid.UUID) -> dict:
    with transaction(svc_conn, "mda_service", Identity(SYSTEM_PRINCIPAL, tenant_id), switch_role=False) as cur:
        cur.execute("UPDATE mda.uploads SET state = 'quarantined', reason = NULL WHERE tenant_id = %s AND id = %s AND state = 'needs_attention' RETURNING id",
                    (str(tenant_id), str(upload_id)))
        if cur.fetchone() is None: raise OpsError("no upload in needs_attention with that id in that tenant")
        cur.execute("""UPDATE mda.intake_jobs SET state = 'queued', attempts = 0, run_after = clock_timestamp(), last_error = NULL, lease_owner = NULL, lease_until = NULL
                       WHERE tenant_id = %s AND upload_id = %s RETURNING id""", (str(tenant_id), str(upload_id)))
        job = cur.fetchone()
        if job is None: raise OpsError("the upload has no queue job (integrity problem: investigate before retrying)")
    return {"upload": str(upload_id), "job": str(job[0]), "state": "quarantined", "queued": True}


def sweep(svc_conn, quarantine_dir, *, confirm=False, min_age_seconds=3600, now=time.time) -> dict:
    root = pathlib.Path(quarantine_dir)
    orphans, kept = [], 0
    for tdir in sorted(p for p in root.iterdir() if p.is_dir() and not p.is_symlink()) if root.is_dir() else []:
        try: tid = uuid.UUID(tdir.name)
        except ValueError: continue
        names = []
        for f in tdir.iterdir():
            try: names.append(uuid.UUID(f.name))
            except ValueError: continue                                 # temporary files of an in-flight write
        if not names: continue
        with transaction(svc_conn, "mda_service", Identity(SYSTEM_PRINCIPAL, tid), switch_role=False) as cur:
            cur.execute("SELECT id FROM mda.uploads WHERE tenant_id = %s AND id = ANY(%s::uuid[])", (str(tid), [str(n) for n in names]))
            known = {uuid.UUID(str(r[0])) for r in cur.fetchall()}
        for n in names:
            if n in known: kept += 1; continue
            age = now() - (tdir / str(n)).lstat().st_mtime
            orphans.append({"tenant": str(tid), "file": str(n), "age_seconds": int(age), "deleted": False})
    if confirm:
        for o in orphans:
            if o["age_seconds"] >= min_age_seconds:
                LocalObjectStore(root).delete(uuid.UUID(o["tenant"]), uuid.UUID(o["file"])); o["deleted"] = True
    return {"orphans": orphans, "with_upload_row": kept}


def main(argv=None) -> int:
    from mdb.conn import ConfigError, service_connection_from_env
    ap = argparse.ArgumentParser(prog="intake.ops", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("health")
    r = sub.add_parser("retry"); r.add_argument("--tenant", required=True); r.add_argument("--upload", required=True)
    s = sub.add_parser("sweep"); s.add_argument("--quarantine-dir", default=os.environ.get("MDA_QUARANTINE_DIR")); s.add_argument("--confirm", action="store_true")
    s.add_argument("--min-age-seconds", type=int, default=3600)
    a = ap.parse_args(argv)
    try:
        conn = service_connection_from_env()
    except (ConfigError, psycopg2.Error) as e:
        print(f"REFUSED: {e if isinstance(e, ConfigError) else type(e).__name__}", file=sys.stderr); return 2
    try:
        if a.cmd == "health": out = health(conn)
        elif a.cmd == "retry":
            try: tid, uid = uuid.UUID(a.tenant), uuid.UUID(a.upload)
            except ValueError: raise OpsError("--tenant and --upload must be UUIDs")
            out = retry(conn, tid, uid)
        else:
            if not a.quarantine_dir: raise OpsError("--quarantine-dir (or MDA_QUARANTINE_DIR) is required")
            out = sweep(conn, a.quarantine_dir, confirm=a.confirm, min_age_seconds=a.min_age_seconds)
    except OpsError as e:
        print(f"REFUSED: {e}", file=sys.stderr); return 1
    finally: conn.close()
    print(json.dumps(out, indent=1, default=str))
    return 0


if __name__ == "__main__":
    sys.exit(main())
