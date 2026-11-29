"""The intake worker: turns a quarantined upload into a decision. One job per upload, from the durable queue in the database (mda.intake_jobs).

  claim     mda.claim_intake_job: the next due job from any tenant, with a lease (SKIP LOCKED: never two workers on one job). A crashed worker's
            lease expires and the job is claimed again; attempts are counted, so a file that keeps killing workers ends in needs_attention.
  decide    inside that tenant only, under row-level security, as the 'Intake worker' service user:
              already decided -> nothing to do (replayed or re-delivered jobs are harmless)
              same bytes already uploaded earlier in this tenant -> duplicate (never compared across tenants)
              read the quarantined bytes, check them against the recorded hash
              malware scan (fail closed: an unavailable scanner means retry later, never clean)
              format validation in the sandbox (never in this process)
  release   an accepted file is written to the object store under an id derived from the upload id (a crash and a retry write the same object), then
            ONE transaction fences on the lease, records the released object and marks the upload clean. Either all of it commits or none of it does.
  preview   before that transaction, previews are rendered in the sandbox from the RELEASED bytes (intake/preview.py) and written to the object store
            under ids derived from the upload id; their rows commit in the same transaction as the clean decision. A preview that cannot be made never
            holds a file back: the upload is still clean, with preview_status 'unavailable' and a reason.
  retry     environmental failures (scanner, sandbox, store, database) re-queue the job with exponential backoff; after max_attempts the job is dead
            and the upload is needs_attention, visible to staff with its reason, until an operator retries it (python -m intake.ops retry).
Logs carry ids and reason codes only: never file names or content."""
import argparse, dataclasses, hashlib, logging, os, socket, sys, threading, time, uuid
import psycopg2
from psycopg2 import sql
from mdb.session import Identity, transaction
from mdb.store import ObjectNotFound, ObjectStore, StoreError, object_key
from . import sandbox
from .formats import Verdict
from .scanner import Scanner, ScannerUnavailable
from .sandbox import SandboxError

log = logging.getLogger("mda.intake")
INTAKE_WORKER = uuid.UUID("00000000-0000-4000-8000-000000000002")
RELEASE_NS = uuid.UUID("2b1f8f5e-6a43-4f2e-9a63-6f3c1b8d0e57")
DECISION_COLUMNS = frozenset({"state", "reason", "detected_type", "pages", "formula_cells", "scan_engine", "scan_signature", "duplicate_of", "released_object_id",
                              "preview_status", "preview_pages", "preview_reason"})


def released_object_id(upload_id: uuid.UUID) -> uuid.UUID: return uuid.uuid5(RELEASE_NS, str(upload_id))


def preview_object_id(upload_id: uuid.UUID, page: int) -> uuid.UUID: return uuid.uuid5(RELEASE_NS, f"{upload_id}/preview/{page}")


class Retry(Exception):
    def __init__(self, code): super().__init__(code); self.code = code


class LostLease(Exception): pass


@dataclasses.dataclass(frozen=True)
class Claim:
    job_id: uuid.UUID
    tenant_id: uuid.UUID
    upload_id: uuid.UUID
    attempts: int
    max_attempts: int


class Worker:
    def __init__(self, connect, quarantine: ObjectStore, store: ObjectStore, scanner: Scanner, *, inspect=sandbox.inspect, preview=sandbox.preview, worker_id: str | None = None,
                 lease_seconds: int = 120, backoff_base: float = 5.0, backoff_cap: float = 900.0):
        self.connect, self.quarantine, self.store, self.scanner, self.inspect, self.preview = connect, quarantine, store, scanner, inspect, preview
        self.worker_id = worker_id or f"{socket.gethostname()[:40]}:{os.getpid()}:{uuid.uuid4().hex[:8]}"
        self.lease, self.backoff_base, self.backoff_cap = lease_seconds, backoff_base, backoff_cap
        self._conn = None

    # ------------------------------------------------------------------ database plumbing
    def conn(self):
        if self._conn is None or self._conn.closed: self._conn = self.connect()
        return self._conn

    def _tx(self, tenant=None):
        return transaction(self.conn(), "mda_service", Identity(INTAKE_WORKER, tenant), switch_role=False)

    def close(self):
        if self._conn is not None and not self._conn.closed: self._conn.close()

    # ------------------------------------------------------------------ the loop
    def claim(self) -> Claim | None:
        with self._tx() as cur:
            cur.execute("SELECT job_id, tenant_id, upload_id, attempts, max_attempts FROM mda.claim_intake_job(%s, %s)", (self.worker_id, self.lease))
            r = cur.fetchone()
        if not r: return None
        return Claim(uuid.UUID(str(r[0])), uuid.UUID(str(r[1])), uuid.UUID(str(r[2])), r[3], r[4])     # the store accepts real UUIDs only, never strings

    def run_once(self) -> str | None:
        """Process at most one job. Returns None if nothing was due, else a short outcome ('clean', 'rejected:<reason>', 'duplicate', 'noop', 'retry:<code>', 'dead:<code>')."""
        try: c = self.claim()
        except psycopg2.Error:
            self._drop_conn(); raise
        if c is None: return None
        try:
            out = self._process(c)
        except LostLease:
            log.warning("job=%s lease lost to another worker; its result stands", c.job_id); return "lost_lease"
        except Retry as r:
            out = self._retry(c, r.code)
        except psycopg2.Error as e:
            self._drop_conn()
            log.warning("job=%s database error %s; the lease will expire and the job will be claimed again", c.job_id, type(e).__name__)
            return "retry:database"
        log.info("job=%s upload=%s attempt=%d outcome=%s", c.job_id, c.upload_id, c.attempts, out)
        return out

    def run(self, stop: threading.Event, idle_sleep: float = 1.0):
        while not stop.is_set():
            try: out = self.run_once()
            except Exception as e:                                       # a bug or an outage must not stop the loop: the claimed job's lease expires and it is retried
                log.error("worker loop error %s", type(e).__name__); self._drop_conn(); out = None
            if out is None: stop.wait(idle_sleep)

    def _drop_conn(self):
        try:
            if self._conn is not None: self._conn.close()
        except Exception: pass
        self._conn = None

    # ------------------------------------------------------------------ one job
    def _process(self, c: Claim) -> str:
        with self._tx(c.tenant_id) as cur:
            cur.execute("SELECT state, sha256, job_id, filename, size_bytes, created_at FROM mda.uploads WHERE tenant_id = %s AND id = %s", (str(c.tenant_id), str(c.upload_id)))
            row = cur.fetchone()
            if row is None: raise Retry("upload_not_visible")
            state, sha, job, filename, size, created = row
            if state != "quarantined":                                   # decided already (a replay, or an operator decision): nothing to redo
                self._finish(cur, c); return "noop"
            if c.attempts > c.max_attempts:                              # the lease kept expiring: something in this file kills the worker
                self._finish(cur, c, state="dead", error="worker_crashed")
                self._decide(cur, c, "needs_attention", reason="worker_crashed"); return "dead:worker_crashed"
            cur.execute("""SELECT id FROM mda.uploads WHERE tenant_id = %s AND sha256 = %s AND id <> %s AND state NOT IN ('rejected','duplicate')
                           AND (created_at, id) < (%s, %s) ORDER BY created_at, id LIMIT 1""", (str(c.tenant_id), sha, str(c.upload_id), created, str(c.upload_id)))
            dup = cur.fetchone()
            if dup:
                self._finish(cur, c); self._decide(cur, c, "duplicate", duplicate_of=dup[0]); return "duplicate"
        try: data = self.quarantine.get(c.tenant_id, c.upload_id)
        except ObjectNotFound: return self._give_up(c, "quarantine_missing")
        except StoreError: raise Retry("quarantine_unreadable")
        if hashlib.sha256(data).hexdigest() != sha or len(data) != size: return self._give_up(c, "quarantine_corrupt")
        try: scan = self.scanner.scan(data)
        except ScannerUnavailable as e:
            log.warning("job=%s scanner unavailable: %s", c.job_id, e.kind); raise Retry("scan_unavailable")
        if scan.verdict == "infected":
            with self._tx(c.tenant_id) as cur:
                self._finish(cur, c); self._decide(cur, c, "rejected", reason="malware_detected", scan_engine=scan.engine, scan_signature=scan.signature)
            return "rejected:malware_detected"
        try: v, released = self.inspect(data)
        except SandboxError as e:
            log.warning("job=%s sandbox unavailable: %s", c.job_id, e.kind); raise Retry("sandbox_unavailable")
        if not v.ok:
            with self._tx(c.tenant_id) as cur:
                self._finish(cur, c); self._decide(cur, c, "rejected", reason=v.reason, scan_engine=scan.engine)
            return f"rejected:{v.reason}"
        return self._release(c, job, filename, v, released, scan.engine)

    def _put_once(self, tenant, oid, data: bytes) -> bytes:
        """Write an object under a derived id. A previous attempt may have written it and then crashed: the bytes already there are kept (and
        returned) when they are identical, or, for a preview (rendering need not be byte-stable), returned for the caller to record instead."""
        try: self.store.put(tenant, oid, data); return data
        except StoreError:
            try: return self.store.get(tenant, oid)
            except (StoreError, ObjectNotFound): raise StoreError("unreadable after a write conflict") from None

    def _previews(self, c: Claim, released: bytes) -> tuple[dict, list[tuple]]:
        """(preview columns for the clean decision, document_previews rows). Never raises for a preview problem: the file is released anyway."""
        try: pv, pages = self.preview(released)
        except SandboxError as e:
            log.warning("job=%s preview sandbox unavailable: %s", c.job_id, e.kind)
            return {"preview_status": "unavailable", "preview_reason": "preview_sandbox_unavailable"}, []
        if not pv.ok:
            reason = "preview_too_complex" if pv.reason == "too_complex" else "preview_failed"
            return {"preview_status": "unavailable", "preview_reason": reason}, []
        out = []
        try:
            for i, pg in enumerate(pages, start=1):
                pid = preview_object_id(c.upload_id, i)
                data = self._put_once(c.tenant_id, pid, pg["data"])
                out.append((str(pid), str(c.tenant_id), str(c.upload_id), i, pg["kind"], object_key(c.tenant_id, pid), pg["width"], pg["height"],
                            len(data), hashlib.sha256(data).hexdigest()))
        except StoreError:
            log.warning("job=%s preview store write failed", c.job_id)
            return {"preview_status": "unavailable", "preview_reason": "preview_store_failed"}, []
        return {"preview_status": "ready", "preview_pages": len(out)}, out

    def _release(self, c: Claim, job, filename, v: Verdict, released: bytes, engine: str) -> str:
        oid = released_object_id(c.upload_id)
        try: same = self._put_once(c.tenant_id, oid, released) == released
        except StoreError: same = False
        if not same: return self._give_up(c, "release_conflict")
        pcols, prows = self._previews(c, released)
        with self._tx(c.tenant_id) as cur:
            self._finish(cur, c)
            cur.execute("""INSERT INTO mda.storage_objects (id, tenant_id, job_id, object_key, filename, content_type, size_bytes, sha256)
                           VALUES (%s, %s, %s, %s, %s, %s, %s, %s) ON CONFLICT (id) DO NOTHING""",
                        (str(oid), str(c.tenant_id), str(job), object_key(c.tenant_id, oid), filename, v.mime, len(released), hashlib.sha256(released).hexdigest()))
            self._decide(cur, c, "clean", released_object_id=oid, detected_type=v.kind, pages=v.pages, formula_cells=v.formula_cells if v.kind == "csv" else None,
                         scan_engine=engine, **pcols)
            for r in prows:                                                  # after the decision row: the preview's FK needs the upload, which exists already
                cur.execute("""INSERT INTO mda.document_previews (id, tenant_id, upload_id, page, kind, object_key, width, height, size_bytes, sha256)
                               VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s) ON CONFLICT (id) DO NOTHING""", r)
        return "clean"

    # ------------------------------------------------------------------ state changes (always fenced on this worker's lease)
    def _finish(self, cur, c: Claim, state="done", error=None, run_after=None):
        cur.execute("""UPDATE mda.intake_jobs SET state = %s, lease_owner = NULL, lease_until = NULL, last_error = %s,
                              run_after = coalesce(%s::timestamptz, run_after)
                       WHERE tenant_id = %s AND id = %s AND state = 'running' AND lease_owner = %s""",
                    (state, error, run_after, str(c.tenant_id), str(c.job_id), self.worker_id))
        if cur.rowcount != 1: raise LostLease()

    def _decide(self, cur, c: Claim, state, **cols):
        names = ["state"] + list(cols)
        if not set(names) <= DECISION_COLUMNS: raise ValueError(f"not a decision column: {sorted(set(names) - DECISION_COLUMNS)}")
        q = sql.SQL("UPDATE mda.uploads SET {} WHERE tenant_id = %s AND id = %s AND state = 'quarantined'").format(
            sql.SQL(", ").join(sql.SQL("{} = %s").format(sql.Identifier(n)) for n in names))
        cur.execute(q, [state] + [str(x) if isinstance(x, uuid.UUID) else x for x in cols.values()] + [str(c.tenant_id), str(c.upload_id)])
        if cur.rowcount != 1: raise LostLease()

    def _give_up(self, c: Claim, code: str) -> str:
        with self._tx(c.tenant_id) as cur:
            self._finish(cur, c, state="dead", error=code); self._decide(cur, c, "needs_attention", reason=code)
        return f"dead:{code}"

    def _retry(self, c: Claim, code: str) -> str:
        delay = min(self.backoff_cap, self.backoff_base * (2 ** (c.attempts - 1)))
        try:
            with self._tx(c.tenant_id) as cur:
                if c.attempts >= c.max_attempts:
                    self._finish(cur, c, state="dead", error=code); self._decide(cur, c, "needs_attention", reason=code); return f"dead:{code}"
                cur.execute("SELECT clock_timestamp() + make_interval(secs => %s)", (delay,))
                self._finish(cur, c, state="queued", error=code, run_after=cur.fetchone()[0])
        except LostLease: return "lost_lease"
        except psycopg2.Error: self._drop_conn(); return "retry:database"
        return f"retry:{code}"


def main(argv=None) -> int:
    """python -m intake.worker [--once]   Runs intake AND extraction (one deployment). Environment: MDA_DB_HOST/PORT/NAME, MDA_SERVICE_PASSWORD, MDA_QUARANTINE_DIR,
    MDA_STORE_DIR, MDA_CLAMD_SOCKET, and the key variables the approved model configs name (e.g. GEMINI_API_KEY)."""
    from mdb.conn import ConfigError, service_connection_from_env
    from mdb.store import LocalObjectStore
    from .scanner import ClamdScanner
    ap = argparse.ArgumentParser(prog="intake.worker", description=main.__doc__)
    ap.add_argument("--once", action="store_true", help="process the jobs that are due now, then exit")
    a = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)                  # no per-request lines (URLs) in the worker's log: ids and outcome codes only
    try:
        q, s, sock = (os.environ.get(k, "") for k in ("MDA_QUARANTINE_DIR", "MDA_STORE_DIR", "MDA_CLAMD_SOCKET"))
        for k, v in (("MDA_QUARANTINE_DIR", q), ("MDA_STORE_DIR", s), ("MDA_CLAMD_SOCKET", sock)):
            if not v: raise ConfigError(f"required environment variable {k} is not set")
        if os.path.realpath(q) == os.path.realpath(s): raise ConfigError("MDA_QUARANTINE_DIR and MDA_STORE_DIR must be different directories")
        service_connection_from_env().close()
        sandbox.self_test()                                                # a host that cannot sandbox correctly takes no jobs at all
    except (ConfigError, psycopg2.Error, sandbox.SelfTestFailed) as e:
        print(f"REFUSED: {e if not isinstance(e, psycopg2.Error) else type(e).__name__}", file=sys.stderr); return 2
    from extraction.worker import Worker as ExtractionWorker              # one worker deployment runs intake and extraction (ADR-010)
    w = Worker(service_connection_from_env, LocalObjectStore(q), LocalObjectStore(s), ClamdScanner(sock))
    x = ExtractionWorker(service_connection_from_env, LocalObjectStore(s))
    counts, xcounts = {}, {}
    try:
        if a.once:
            while True:
                out, xout = w.run_once(), x.run_once()
                if out is not None: counts[out] = counts.get(out, 0) + 1
                if xout is not None: xcounts[xout] = xcounts.get(xout, 0) + 1
                if out is None and xout is None: break
            print({"processed": counts, "extracted": xcounts}); return 0
        stop = threading.Event()
        t = threading.Thread(target=x.run, args=(stop,), daemon=True); t.start()
        try: w.run(stop)
        finally: stop.set(); t.join(30)
    finally: w.close(); x.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
