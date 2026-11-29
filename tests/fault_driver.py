"""Crash driver for tests/test_upload_faults.py: runs ONE real step in a separate process and kills that process (os._exit, no cleanup, no
rollback, no finally blocks) at a chosen point, the way a power cut or an OOM kill would. Configuration comes from environment variables
set by the test. Never used outside the tests."""
import os, pathlib, sys
sys.path[:0] = [str(pathlib.Path(__file__).resolve().parent), str(pathlib.Path(__file__).resolve().parents[1] / "src")]
import psycopg2
from mdb.store import LocalObjectStore
from intake.worker import Worker
from intake.scanner import ScanResult

CRASH = 137


def svc():
    return psycopg2.connect(host=os.environ["T_HOST"], port=int(os.environ["T_PORT"]), dbname=os.environ["T_DB"], user="mda_service", password=os.environ["T_SVC_PW"])


class CrashingStore:
    """Writes the object for real, then dies before the caller can record it (after the `after`-th write: 1 is the first)."""
    def __init__(self, inner, after=1): self.inner, self.left = inner, after
    def put(self, *a):
        self.inner.put(*a); self.left -= 1
        if self.left == 0: os._exit(CRASH)
    def get(self, *a): return self.inner.get(*a)
    def delete(self, *a): return self.inner.delete(*a)


class CrashingScanner:
    def scan(self, data): os._exit(CRASH)


class CleanScanner:
    def scan(self, data): return ScanResult("clean", "FakeAV 1/1")


def worker(mode):
    q, s = LocalObjectStore(os.environ["T_QUARANTINE"]), LocalObjectStore(os.environ["T_STORE"])
    lease = int(os.environ.get("T_LEASE", "1"))
    if mode == "worker_crash_during_scan": w = Worker(svc, q, s, CrashingScanner(), lease_seconds=lease, worker_id="doomed-worker")
    elif mode in ("worker_crash_after_release_write", "worker_crash_after_preview_write"): w = Worker(svc, q, s, CleanScanner(), lease_seconds=lease, worker_id="doomed-worker")
    else: raise SystemExit(f"unknown mode {mode}")
    if mode == "worker_crash_after_release_write": w.store = CrashingStore(s)
    if mode == "worker_crash_after_preview_write": w.store = CrashingStore(s, after=int(os.environ["T_PUTS"]))    # the release, then preview pages
    w.run_once()
    sys.exit(3)                                                   # reaching this line means the crash point was never hit


def api_crash_after_quarantine_write():
    """POST an upload through the real app; the quarantine write succeeds and the process dies before the database transaction commits."""
    import mda_support as M
    from api.app import create_app
    from api.auth import StaticJwks, TokenVerifier
    from api.config import Settings
    from api.db import Database
    from intake.quarantine import QuarantineWriter
    from fastapi.testclient import TestClient
    st = Settings(db_host=os.environ["T_HOST"], db_port=int(os.environ["T_PORT"]), db_name=os.environ["T_DB"], db_user="mda_authenticator",
                  db_password=os.environ["T_AUTH_PW"], db_sslmode="disable", jwt_issuer=M.ISS, jwt_audience=M.AUD, jwks_file=None, jwks_url=None,
                  store_dir=os.environ["T_STORE"], quarantine_dir=os.environ["T_QUARANTINE"])
    app = create_app(st, TokenVerifier(StaticJwks(M.KEYS.jwks()), M.ISS, M.AUD), Database(st), LocalObjectStore(st.store_dir),
                     QuarantineWriter(CrashingStore(LocalObjectStore(st.quarantine_dir))))
    TestClient(app).post(os.environ["T_PATH"], params={"filename": "crash.pdf"}, headers={"Authorization": "Bearer " + M.KEYS.mint(os.environ["T_USER"])},
                         content=pathlib.Path(os.environ["T_FILE"]).read_bytes())
    sys.exit(3)


def link_crash_after_quarantine_write():
    """POST a file to the CLIENT page (/u/<token>/files) through the real app; the quarantine write succeeds and the process dies before the
    link transaction (which also counts the file against the link) commits."""
    import mda_support as M
    from api.app import create_app
    from api.auth import StaticJwks, TokenVerifier
    from api.config import Settings
    from api.db import Database
    from intake.quarantine import QuarantineWriter
    from fastapi.testclient import TestClient
    st = Settings(db_host=os.environ["T_HOST"], db_port=int(os.environ["T_PORT"]), db_name=os.environ["T_DB"], db_user="mda_authenticator",
                  db_password=os.environ["T_AUTH_PW"], db_sslmode="disable", jwt_issuer=M.ISS, jwt_audience=M.AUD, jwks_file=None, jwks_url=None,
                  store_dir=os.environ["T_STORE"], quarantine_dir=os.environ["T_QUARANTINE"], link_cookie_secure=False)
    app = create_app(st, TokenVerifier(StaticJwks(M.KEYS.jwks()), M.ISS, M.AUD), Database(st), LocalObjectStore(st.store_dir),
                     QuarantineWriter(CrashingStore(LocalObjectStore(st.quarantine_dir))))
    TestClient(app).post(os.environ["T_PATH"] + "/files", files=[("files", ("crash.pdf", pathlib.Path(os.environ["T_FILE"]).read_bytes(), "application/pdf"))])
    sys.exit(3)


def extraction_crash_after_provider_call():
    """The extraction worker gets a valid reply, records the attempt (committed), and dies before its decision transaction."""
    from extraction.worker import Worker as XWorker
    class Doomed(XWorker):
        def _record(self, c, seq, a):
            super()._record(c, seq, a)
            if a.outcome == "ok": os._exit(CRASH)
    env = {"GEMINI_API_KEY": os.environ["T_KEY"], "MDA_PROVIDER_URL_GEMINI": os.environ["T_PROVIDER_URL"]}
    w = Doomed(svc, LocalObjectStore(os.environ["T_STORE"]), env=env, lease_seconds=int(os.environ.get("T_LEASE", "1")), worker_id="doomed-extractor")
    w.run_once()
    sys.exit(3)


if __name__ == "__main__":
    m = sys.argv[1]
    if m == "extraction_crash_after_provider_call": extraction_crash_after_provider_call(); sys.exit(3)
    {"api_crash_after_quarantine_write": api_crash_after_quarantine_write, "link_crash_after_quarantine_write": link_crash_after_quarantine_write}.get(m, lambda: worker(m))()
