"""The extraction worker: turns a clean upload's PENDING result into a decision. One job per upload (mda.extraction_jobs), same machinery as intake.

  claim     mda.claim_extraction_job (lease, SKIP LOCKED); then inside that tenant only, under row-level security, as the 'Extraction worker'.
  configs   the tenant's policy lists APPROVED configs; a config is usable only if its prompt hash and schema version are THIS code's (a changed prompt
            makes every config unusable until it has its own eval and approval: the eval gate) and it is not resting after a quota or auth failure.
  text      the released copy's own text, read in the sandbox (intake.textlayer). A picture or a scan has none: its bytes go to a model that takes
            that type, and nothing it reports can be verified, so it goes to review.
  call      chain.run: bounded by calls, deadline and the database budget (each call reserved first, committed at once, so a crash cannot hide
            spending); every attempt, and the raw reply, is recorded and committed as it happens.
  decide    in ONE transaction fenced on the lease: the fields (verify.check: evidence against the document's own text) and the result.
  failure   transient (rate limit, timeout, server error, deadline) -> retry with backoff, then failed_recoverable; permanent (no policy, no usable
            config, auth, model not found or mismatched, nothing could take the input, the budget) -> failed_recoverable at once, with the reason.
            The upload itself is never touched: it stays clean and downloadable; staff can retry later.
Logs carry ids and outcome codes only: never document text, replies or keys."""
import argparse, dataclasses, datetime as dt, logging, os, socket, sys, threading, time, uuid
import psycopg2
from mdb.session import Identity, transaction
from mdb.store import ObjectNotFound, ObjectStore, StoreError
from intake import sandbox
from intake.sandbox import SandboxError
from . import chain, prompt, providers, verify
from .providers import Document, ModelConfig

log = logging.getLogger("mda.extraction")
EXTRACTION_WORKER = uuid.UUID("00000000-0000-4000-8000-000000000004")
MIME = {"pdf": "application/pdf", "png": "image/png", "jpeg": "image/jpeg", "csv": "text/csv"}
TRANSIENT = ("rate_limited", "server_error", "timeout", "network", "quota_exhausted", "deadline", "all_configs_resting")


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
    run: int


class Worker:
    def __init__(self, connect, store: ObjectStore, *, env=os.environ, text_layer=sandbox.text_layer, adapter_factory=providers.adapter, worker_id=None,
                 lease_seconds: int = 180, backoff_base: float = 30.0, backoff_cap: float = 3600.0, clock=time.monotonic, sleep=time.sleep, today=None):
        self.connect, self.store, self.env, self.text_layer, self.adapter_factory = connect, store, env, text_layer, adapter_factory
        self.worker_id = worker_id or f"{socket.gethostname()[:40]}:{os.getpid()}:{uuid.uuid4().hex[:8]}"
        self.lease, self.backoff_base, self.backoff_cap, self.clock, self.sleep = lease_seconds, backoff_base, backoff_cap, clock, sleep
        self.today = today or (lambda: dt.datetime.now(dt.timezone.utc).date())
        self._conn = None
        self._last_outcome = {}

    # ------------------------------------------------------------------ plumbing
    def conn(self):
        if self._conn is None or self._conn.closed: self._conn = self.connect()
        return self._conn

    def _tx(self, tenant=None): return transaction(self.conn(), "mda_service", Identity(EXTRACTION_WORKER, tenant), switch_role=False)

    def close(self):
        if self._conn is not None and not self._conn.closed: self._conn.close()

    def _drop_conn(self):
        try:
            if self._conn is not None: self._conn.close()
        except Exception: pass
        self._conn = None

    def claim(self) -> Claim | None:
        with self._tx() as cur:
            cur.execute("SELECT job_id, tenant_id, upload_id, attempts, max_attempts, run FROM mda.claim_extraction_job(%s, %s)", (self.worker_id, self.lease))
            r = cur.fetchone()
        if not r: return None
        return Claim(uuid.UUID(str(r[0])), uuid.UUID(str(r[1])), uuid.UUID(str(r[2])), r[3], r[4], r[5])

    def run_once(self) -> str | None:
        try: c = self.claim()
        except psycopg2.Error: self._drop_conn(); raise
        if c is None: return None
        try: out = self._process(c)
        except LostLease: log.warning("job=%s lease lost; the other worker's result stands", c.job_id); return "lost_lease"
        except Retry as r: out = self._retry(c, r.code)
        except psycopg2.Error as e:
            self._drop_conn(); log.warning("job=%s database error %s %s; the lease will expire", c.job_id, type(e).__name__, e.pgcode); return "retry:database"
        log.info("job=%s upload=%s attempt=%d outcome=%s", c.job_id, c.upload_id, c.attempts, out)
        return out

    def run(self, stop: threading.Event, idle_sleep: float = 1.0):
        while not stop.is_set():
            try: out = self.run_once()
            except Exception as e: log.error("extraction loop error %s", type(e).__name__); self._drop_conn(); out = None
            if out is None: stop.wait(idle_sleep)

    # ------------------------------------------------------------------ one job
    def _process(self, c: Claim) -> str:
        with self._tx(c.tenant_id) as cur:
            cur.execute("""SELECT r.state, r.version, r.object_id, u.detected_type, t.is_synthetic FROM mda.extraction_results r
                           JOIN mda.uploads u ON u.tenant_id = r.tenant_id AND u.id = r.upload_id JOIN mda.tenants t ON t.id = r.tenant_id
                           WHERE r.tenant_id = %s AND r.upload_id = %s""", (str(c.tenant_id), str(c.upload_id)))
            row = cur.fetchone()
            if row is None: raise Retry("result_not_visible")
            state, version, object_id, kind, synthetic = row
            if state != "pending": self._finish(cur, c); return "noop"
            if c.attempts > c.max_attempts:
                self._finish(cur, c, "dead", "worker_crashed"); self._fail(cur, c, version, "worker_crashed"); return "failed:worker_crashed"
            cur.execute("SELECT config_ids::text[], max_calls_per_document, deadline_seconds FROM mda.tenant_extraction_policy WHERE tenant_id = %s", (str(c.tenant_id),))
            pol = cur.fetchone()
            if pol is None: return self._give_up(cur, c, version, "no_extraction_policy")
            ids, max_calls, deadline = [str(x) for x in pol[0]], pol[1], pol[2]
            cur.execute("""SELECT id, provider, model_id, key_env, supports_pdf, supports_images, purpose, prompt_sha256, schema_version, status FROM mda.model_configs
                           WHERE id = ANY(%s::uuid[])""", (ids,))
            found = {str(r[0]): r for r in cur.fetchall()}
            cfgs = []
            for i in ids:                                                 # in the policy's order; only approved, for this data, for THIS prompt and schema
                r = found.get(i)
                if r and r[9] == "approved" and r[6] == ("synthetic" if synthetic else "real") and r[7] == prompt.PROMPT_SHA256 and r[8] == prompt.SCHEMA_VERSION:
                    cfgs.append(ModelConfig(i, r[1], r[2], r[3], r[4], r[5], r[6]))
            if not cfgs: return self._give_up(cur, c, version, "no_approved_config_for_this_prompt")
            cur.execute("SELECT coalesce(max(seq), 0) FROM mda.extraction_attempts WHERE tenant_id = %s AND upload_id = %s AND run = %s", (str(c.tenant_id), str(c.upload_id), c.run))
            seq = [cur.fetchone()[0]]
        try: data = self.store.get(c.tenant_id, uuid.UUID(str(object_id)))
        except ObjectNotFound: return self._give_up_tx(c, "released_copy_missing")
        except StoreError: raise Retry("store_unreadable")
        try: tv, pages = self.text_layer(data)
        except SandboxError as e: log.warning("job=%s sandbox unavailable: %s", c.job_id, e.kind); raise Retry("sandbox_unavailable")
        if not tv.ok: return self._give_up_tx(c, "text_layer_failed")
        doc = Document(pages, None if pages is not None else data, MIME.get(kind), len(pages) if pages is not None else (tv.pages if kind == "pdf" else None))
        adapters = []
        try:
            for cfg in cfgs:
                try: adapters.append(self.adapter_factory(cfg, self.env))
                except providers.ConfigError: log.warning("job=%s config %s unusable here", c.job_id, cfg.id)
            if not adapters: return self._give_up_tx(c, "no_usable_config")
            res = chain.run(adapters, doc, reserve=lambda cfg: self._reserve(c), record=lambda a: self._record(c, seq, a),
                            blocked=self._blocked, block_for_today=lambda cfg: self._block(cfg, "quota_exhausted"),
                            open_circuit=lambda cfg: self._block(cfg, None), max_calls=max_calls, deadline_s=float(deadline), clock=self.clock, sleep=self.sleep)
        finally:
            for a in adapters:
                try: a.close()
                except Exception: pass
        if not res.ok:
            code = res.reason
            last = code.split(":", 1)[1] if code.startswith("all_providers_failed:") else code
            if last in TRANSIENT: raise Retry(code if len(code) <= 80 else last)
            return self._give_up_tx(c, code[:80])
        v = verify.check(res.reply, pages, self.today())
        with self._tx(c.tenant_id) as cur:
            cur.execute("SELECT state, version FROM mda.extraction_results WHERE tenant_id = %s AND upload_id = %s FOR UPDATE", (str(c.tenant_id), str(c.upload_id)))
            st, version = cur.fetchone()
            if st != "pending": self._finish(cur, c); return "noop"
            self._finish(cur, c)
            for f in v.candidates:
                cur.execute("""INSERT INTO mda.extraction_fields (tenant_id, upload_id, name, status, original_text, page, quote, value_date, value_amount, currency,
                                   value_text, evidence_verified, flags, alternatives) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)""",
                            (str(c.tenant_id), str(c.upload_id), f.name, f.status, f.original_text, f.page, f.quote, f.value_date,
                             f.value_amount, f.currency, f.value_text, f.evidence_verified, list(f.flags), list(f.alternatives)))
            cur.execute("""UPDATE mda.extraction_results SET state = %s, doc_type = %s, vat_number_present = %s, config_id = %s, prompt_version = %s, prompt_sha256 = %s,
                               schema_version = %s, flags = %s, version = %s WHERE tenant_id = %s AND upload_id = %s AND state = 'pending'""",
                        (v.state, v.doc_type, v.vat_number_present, res.config_id, prompt.PROMPT_VERSION, prompt.PROMPT_SHA256, prompt.SCHEMA_VERSION,
                         list(v.flags)[:40], version + 1, str(c.tenant_id), str(c.upload_id)))
            if cur.rowcount != 1: raise LostLease()
        return v.state

    # ------------------------------------------------------------------ helpers (each committed on its own: spending and evidence survive a crash)
    def _reserve(self, c: Claim) -> bool:
        with self._tx(c.tenant_id) as cur:
            cur.execute("SELECT mda.reserve_extraction_call(%s)", (str(c.upload_id),))
            return bool(cur.fetchone()[0])

    def _record(self, c: Claim, seq: list, a: chain.Attempt):
        seq[0] += 1
        self._last_outcome[a.config_id] = a.outcome
        with self._tx(c.tenant_id) as cur:
            cur.execute("""INSERT INTO mda.extraction_attempts (tenant_id, upload_id, run, seq, config_id, outcome, http_status, retry_after, model_seen,
                               input_tokens, output_tokens, latency_ms, detail) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s) RETURNING id""",
                        (str(c.tenant_id), str(c.upload_id), c.run, seq[0], a.config_id, a.outcome, a.http_status, a.retry_after, a.model_seen,
                         a.input_tokens, a.output_tokens, a.latency_ms, _safe(a.detail)))
            aid = cur.fetchone()[0]
            if a.reply is not None:
                cur.execute("INSERT INTO mda.extraction_raw_replies (tenant_id, attempt_id, raw_reply) VALUES (%s, %s, %s)",
                            (str(c.tenant_id), str(aid), a.reply.encode("utf-8", "replace")[:65536].decode("utf-8", "ignore").replace("\x00", "")))

    def _blocked(self, cfg: ModelConfig) -> bool:
        with self._tx() as cur:
            cur.execute("SELECT 1 FROM mda.model_config_blocks WHERE config_id = %s AND until > now() LIMIT 1", (cfg.id,))
            return cur.fetchone() is not None

    def _block(self, cfg: ModelConfig, reason: str | None):
        """Daily quota: rest until the next UTC midnight. A permanent failure (auth, model not found, model mismatch): rest an hour, then try again."""
        with self._tx() as cur:
            if reason == "quota_exhausted":
                cur.execute("INSERT INTO mda.model_config_blocks (config_id, reason, until) VALUES (%s, 'quota_exhausted', date_trunc('day', now() AT TIME ZONE 'UTC') AT TIME ZONE 'UTC' + interval '1 day')", (cfg.id,))
            else:
                why = self._last_outcome.get(cfg.id)
                if why in ("auth", "model_not_found", "model_mismatch"):
                    cur.execute("INSERT INTO mda.model_config_blocks (config_id, reason, until) VALUES (%s, %s, now() + interval '1 hour')", (cfg.id, why))

    def _finish(self, cur, c: Claim, state="done", error=None, run_after=None):
        cur.execute("""UPDATE mda.extraction_jobs SET state = %s, lease_owner = NULL, lease_until = NULL, last_error = %s, run_after = coalesce(%s::timestamptz, run_after)
                       WHERE tenant_id = %s AND id = %s AND state = 'running' AND lease_owner = %s""",
                    (state, error, run_after, str(c.tenant_id), str(c.job_id), self.worker_id))
        if cur.rowcount != 1: raise LostLease()

    def _fail(self, cur, c: Claim, version: int, reason: str):
        cur.execute("UPDATE mda.extraction_results SET state = 'failed_recoverable', reason = %s, version = %s WHERE tenant_id = %s AND upload_id = %s AND state = 'pending'",
                    (reason, version + 1, str(c.tenant_id), str(c.upload_id)))
        if cur.rowcount != 1: raise LostLease()

    def _give_up(self, cur, c: Claim, version: int, reason: str) -> str:
        self._finish(cur, c); self._fail(cur, c, version, reason); return f"failed:{reason}"

    def _give_up_tx(self, c: Claim, reason: str) -> str:
        with self._tx(c.tenant_id) as cur:
            cur.execute("SELECT state, version FROM mda.extraction_results WHERE tenant_id = %s AND upload_id = %s FOR UPDATE", (str(c.tenant_id), str(c.upload_id)))
            st, version = cur.fetchone()
            if st != "pending": self._finish(cur, c); return "noop"
            return self._give_up(cur, c, version, reason)

    def _retry(self, c: Claim, code: str) -> str:
        code = code[:80]
        delay = min(self.backoff_cap, self.backoff_base * (2 ** (c.attempts - 1)))
        try:
            with self._tx(c.tenant_id) as cur:
                if c.attempts >= c.max_attempts:
                    cur.execute("SELECT version FROM mda.extraction_results WHERE tenant_id = %s AND upload_id = %s FOR UPDATE", (str(c.tenant_id), str(c.upload_id)))
                    version = cur.fetchone()[0]
                    self._finish(cur, c, "dead", code.replace(":", "_")[:80]); self._fail(cur, c, version, code); return f"failed:{code}"
                cur.execute("SELECT clock_timestamp() + make_interval(secs => %s)", (delay,))
                self._finish(cur, c, "queued", code, cur.fetchone()[0])
        except LostLease: return "lost_lease"
        except psycopg2.Error: self._drop_conn(); return "retry:database"
        return f"retry:{code}"


def _safe(s):
    s = "".join(ch for ch in str(s or "") if ch.isprintable())[:300]
    return s or None


def main(argv=None) -> int:
    """python -m extraction.worker [--once]   Environment: MDA_DB_HOST/PORT/NAME, MDA_SERVICE_PASSWORD, MDA_STORE_DIR, and the key variables the approved
    model configs name (e.g. GEMINI_API_KEY). Runs in the same deployment as intake.worker (python -m intake.worker runs both)."""
    from mdb.conn import ConfigError, service_connection_from_env
    from mdb.store import LocalObjectStore
    ap = argparse.ArgumentParser(prog="extraction.worker", description=main.__doc__)
    ap.add_argument("--once", action="store_true", help="process the jobs that are due now, then exit")
    a = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)                  # no per-request lines (URLs) in the worker's log: ids and outcome codes only
    try:
        s = os.environ.get("MDA_STORE_DIR", "")
        if not s: raise ConfigError("required environment variable MDA_STORE_DIR is not set")
        service_connection_from_env().close()
        sandbox.self_test()
    except (ConfigError, psycopg2.Error, sandbox.SelfTestFailed) as e:
        print(f"REFUSED: {e if not isinstance(e, psycopg2.Error) else type(e).__name__}", file=sys.stderr); return 2
    w = Worker(service_connection_from_env, LocalObjectStore(s))
    counts = {}
    try:
        if a.once:
            while (out := w.run_once()) is not None: counts[out] = counts.get(out, 0) + 1
            print({"processed": counts}); return 0
        w.run(threading.Event())
    finally: w.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
