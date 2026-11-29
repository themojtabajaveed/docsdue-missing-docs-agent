"""The dispatcher (M7): claims one due send intent at a time across practices (SKIP LOCKED), then in that practice's transaction, with the job's
checklist row locked, re-checks that the approval is STILL usable (latest draft version, unchanged checklist version, unchanged contact address,
approver still a reviewer or admin), that the recipient is on the practice's send allowlist, and that sending is on. Only then does it call the
transport with the intent id as the idempotency key, and it records what happened in the same fenced transaction.

  queued      -> dispatching (lease) -> accepted | queued (retry, backoff) | failed (permanent; escalated) | unknown (no answer)
  unknown     -> reconcile: ask the provider by idempotency key -> accepted | queued (provider has none) | stays unknown (cannot tell)
  dispatching -> (lease expired: a worker died) -> reconcile first, exactly like unknown: a crash after acceptance never sends twice
  anything stale before dispatch -> cancelled (reason), never sent
Run: python -m dispatch.worker [--once]  (connects as the internal service; MDA_SEND_MODE must be 'fake')."""
import argparse, logging, os, random, socket, sys, time
from mdb.session import Identity, transaction
from drafts import compose as drafting
from requirements import store as req_store
from . import transport as T

log = logging.getLogger("mda.dispatch")
DISPATCHER = "00000000-0000-4000-8000-000000000005"
MAX_ATTEMPTS = 6


class Worker:
    def __init__(self, connect, env=os.environ, worker_id=None, sleep=time.sleep, crash_after_send=False, crash_before_send=False, transport=None,
                 lease_seconds=60, unknown_delay_seconds=30):
        self.connect, self.env, self.sleep = connect, env, sleep
        self.crash_before_send = crash_before_send          # fault injection: die after the lease is committed, before the provider is called
        self.lease, self.unknown_delay = lease_seconds, unknown_delay_seconds
        self.worker_id = worker_id or f"{socket.gethostname()}:{os.getpid()}:{random.randrange(1 << 30)}"
        self.crash_after_send = crash_after_send            # fault injection for the race tests: die after the provider answered, before recording it
        self.transport = transport
        self.conn = None

    def close(self):
        if self.conn: self.conn.close(); self.conn = None

    def _c(self):
        if self.conn is None or self.conn.closed: self.conn = self.connect()
        return self.conn

    def run_once(self) -> str | None:
        c = self._c()
        with transaction(c, "mda_service", Identity(DISPATCHER), switch_role=False) as cur:
            cur.execute("SELECT intent_id, tenant_id, state, attempts FROM mda.claim_send_intent(%s, %s)", (self.worker_id, self.lease))
            row = cur.fetchone()
        if row is None: return None
        iid, tid, state, attempts = row
        return self._handle(iid, tid, state, attempts)

    def _handle(self, iid, tid, state, attempts):
        c = self._c()
        ident = Identity(DISPATCHER, tid)
        with transaction(c, "mda_service", ident, switch_role=False) as cur:
            cur.execute("""SELECT s.state, s.version, s.job_id, s.draft_id, s.decision_id, s.recipient, s.message_sha256, s.attempts, s.provider_message_id, s.lease_owner, s.lease_until < now()
                           FROM mda.send_intents s WHERE s.tenant_id = %s AND s.id = %s FOR UPDATE""", (str(tid), str(iid)))
            st, ver, job, draft_id, dec_id, to, sha, att, pmid, owner, expired = cur.fetchone()
            # a worker died mid-dispatch (lease expired) or the provider gave no answer: find out before anything else
            if st == "unknown" or (st == "dispatching" and expired):
                return self._reconcile(cur, tid, iid, ver, att)
            if st != "queued": return "skipped"
            try: m = T.mode(self.env)
            except T.TransportError: m = "off"
            stale = self._still_usable(cur, tid, job, draft_id, dec_id, to, sha)
            if m == "off": stale = stale or ["sending_is_off"]
            if stale:
                cur.execute("UPDATE mda.send_intents SET state = 'cancelled', reason = %s, version = %s WHERE tenant_id = %s AND id = %s",
                            (("stale_before_dispatch:" + stale[0])[:80], ver + 1, str(tid), str(iid)))
                return "cancelled"
            cur.execute("UPDATE mda.send_intents SET state = 'dispatching', lease_owner = %s, lease_until = now() + make_interval(secs => %s), attempts = attempts + 1, version = %s "
                        "WHERE tenant_id = %s AND id = %s", (self.worker_id, self.lease, ver + 1, str(tid), str(iid)))
            cur.execute("SELECT subject, body FROM mda.chase_drafts WHERE tenant_id = %s AND id = %s", (str(tid), str(draft_id)))
            subject, body = cur.fetchone()
        # the provider call happens OUTSIDE any transaction: the 'dispatching' lease is committed first, so a crash here leaves a visible,
        # reconcilable intent; the idempotency key (the intent id) makes a repeated request a duplicate the provider recognises
        if self.crash_before_send: raise SystemExit("crash injected after the lease, before the provider call")
        t = self.transport or T.transport_for("fake", self.env)
        out = t.send(str(iid), to, subject, body)
        if self.crash_after_send: raise SystemExit("crash injected after the provider call, before recording it")
        with transaction(c, "mda_service", ident, switch_role=False) as cur:
            cur.execute("SELECT state, version, lease_owner FROM mda.send_intents WHERE tenant_id = %s AND id = %s FOR UPDATE", (str(tid), str(iid)))
            st, ver, owner = cur.fetchone()
            if st != "dispatching" or owner != self.worker_id: return "fenced"           # another worker took over after our lease ran out
            return self._record(cur, tid, iid, ver, att + 1, out)

    def _record(self, cur, tid, iid, ver, attempts, out):
        if out.kind == "accepted":
            cur.execute("UPDATE mda.send_intents SET state = 'accepted', provider_message_id = %s, reason = NULL, lease_owner = NULL, lease_until = NULL, version = %s WHERE tenant_id = %s AND id = %s",
                        (out.message_id, ver + 1, str(tid), str(iid))); return "accepted"
        if out.kind == "retry" and attempts < MAX_ATTEMPTS:
            cur.execute("UPDATE mda.send_intents SET state = 'queued', reason = NULL, lease_owner = NULL, lease_until = NULL, run_after = now() + make_interval(secs => %s), version = %s "
                        "WHERE tenant_id = %s AND id = %s", (out.retry_after or 60, ver + 1, str(tid), str(iid))); return "retry"
        if out.kind == "unknown":
            cur.execute("UPDATE mda.send_intents SET state = 'unknown', reason = %s, lease_owner = NULL, lease_until = NULL, run_after = now() + make_interval(secs => %s), version = %s "
                        "WHERE tenant_id = %s AND id = %s", (("no_answer:" + out.detail)[:80].lower(), self.unknown_delay, ver + 1, str(tid), str(iid))); return "unknown"
        reason = ("permanent:" + out.detail) if out.kind == "permanent" else "too_many_attempts"
        cur.execute("UPDATE mda.send_intents SET state = 'failed', reason = %s, lease_owner = NULL, lease_until = NULL, version = %s WHERE tenant_id = %s AND id = %s",
                    (reason[:80].lower(), ver + 1, str(tid), str(iid)))
        cur.execute("SELECT mda.record_event('send_intent.failed', 'send_intents', %s, %s::jsonb)", (str(iid), '{"escalate": "staff"}'))
        return "failed"

    def _reconcile(self, cur, tid, iid, ver, att):
        t = self.transport or T.transport_for("fake", self.env)
        found = t.lookup(str(iid))
        if found.kind == "accepted":
            cur.execute("UPDATE mda.send_intents SET state = 'accepted', provider_message_id = %s, reason = NULL, lease_owner = NULL, lease_until = NULL, version = %s WHERE tenant_id = %s AND id = %s",
                        (found.message_id, ver + 1, str(tid), str(iid))); return "reconciled_accepted"
        if found.kind == "permanent":            # the provider has no message with this key: it never arrived, so it is safe to queue it again (same key)
            cur.execute("UPDATE mda.send_intents SET state = 'queued', reason = NULL, lease_owner = NULL, lease_until = NULL, run_after = now(), version = %s WHERE tenant_id = %s AND id = %s",
                        (ver + 1, str(tid), str(iid))); return "reconciled_not_sent"
        cur.execute("UPDATE mda.send_intents SET state = 'unknown', reason = %s, lease_owner = NULL, lease_until = NULL, run_after = now() + interval '5 minutes', version = %s WHERE tenant_id = %s AND id = %s",
                    ("still_unknown:" + found.detail[:60].lower(), ver + 1, str(tid), str(iid)))
        return "still_unknown"

    def _still_usable(self, cur, tid, job, draft_id, dec_id, to, sha) -> list[str]:
        cur.execute("SELECT 1 FROM mda.job_checklists WHERE tenant_id = %s AND job_id = %s FOR UPDATE", (str(tid), str(job)))
        cur.execute("SELECT id, version, recipient, subject, body, checklist_version, created_by FROM mda.chase_drafts WHERE tenant_id = %s AND id = %s", (str(tid), str(draft_id)))
        d = dict(zip(("id", "version", "recipient", "subject", "body", "checklist_version", "created_by"), cur.fetchone()))
        cur.execute("SELECT max(version) FROM mda.chase_drafts WHERE tenant_id = %s AND job_id = %s", (str(tid), str(job)))
        latest = cur.fetchone()[0]
        cur.execute("SELECT action, message_sha256, recipient, checklist_version, created_by, created_at FROM mda.draft_decisions WHERE tenant_id = %s AND id = %s", (str(tid), str(dec_id)))
        dec = dict(zip(("action", "message_sha256", "recipient", "checklist_version", "created_by", "created_at"), cur.fetchone()))
        cur.execute("SELECT c.contact_email FROM mda.jobs j JOIN mda.clients c ON c.tenant_id = j.tenant_id AND c.id = j.client_id WHERE j.tenant_id = %s AND j.id = %s", (str(tid), str(job)))
        email = cur.fetchone()[0]
        cur.execute("SELECT role FROM mda.memberships WHERE tenant_id = %s AND user_id = %s AND revoked_at IS NULL", (str(tid), str(dec["created_by"])))
        r = cur.fetchone()
        current = req_store.inputs_sha256(req_store.gather(cur, tid, job))
        cur.execute("SELECT last_enabled_at FROM mda.tenant_approval_policy WHERE tenant_id = %s", (str(tid),))
        pol = cur.fetchone()
        out = drafting.staleness(d, latest, dec, current, email, r[0] if r else None, four_eyes_since=pol[0] if pol else None)
        cur.execute("SELECT 1 FROM mda.send_allowlist WHERE tenant_id = %s AND address = lower(%s) AND revoked_at IS NULL", (str(tid), to))
        if cur.fetchone() is None: out.append("recipient_not_on_the_send_allowlist")
        if dec["message_sha256"] != sha or d["recipient"] != to: out.append("the_intent_does_not_match_the_approval")
        return out


def main(argv=None):
    ap = argparse.ArgumentParser(prog="dispatch.worker"); ap.add_argument("--once", action="store_true"); a = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    from mdb.conn import service_connection_from_env
    if T.mode() != "fake": print("REFUSED: MDA_SEND_MODE is not 'fake' (sending is off; there is no live mode)", file=sys.stderr); return 2
    w = Worker(service_connection_from_env)
    try:
        while True:
            r = w.run_once()
            if r is None:
                if a.once: return 0
                time.sleep(2)
            else: log.info("send intent: %s", r)
    finally: w.close()


if __name__ == "__main__": sys.exit(main())
