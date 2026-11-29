"""The ClamAV client's fail-closed behaviour, against fake daemons on a unix socket (no ClamAV needed). Part of: make test-intake.
Detection itself is tested against the real clamd in tests/test_scanner_clamav.py (make test-scanner)."""
import datetime as dt, socket, threading
import pytest
from intake.scanner import ClamdScanner, ScannerUnavailable

UTC = dt.timezone.utc
GOOD_VERSION = b"ClamAV 1.5.4/28150/Sun Oct 11 06:26:01 2026\0"
NOW = lambda: dt.datetime(2026, 10, 12, tzinfo=UTC)


class FakeDaemon:
    """Answers VERSION with `version` and INSTREAM with `scan` (None: accept and never answer)."""
    def __init__(self, path, version=GOOD_VERSION, scan=b"stream: OK\0"):
        self.path, self.version, self.scan, self.stop = str(path), version, scan, threading.Event()
        self.srv = socket.socket(socket.AF_UNIX); self.srv.bind(self.path); self.srv.listen(8); self.srv.settimeout(0.2)
        threading.Thread(target=self.loop, daemon=True).start()

    def loop(self):
        while not self.stop.is_set():
            try: c, _ = self.srv.accept()
            except OSError: continue
            threading.Thread(target=self.handle, args=(c,), daemon=True).start()

    def handle(self, c):
        cmd = c.recv(11)
        if cmd.startswith(b"zVERSION"): c.sendall(self.version)
        elif cmd.startswith(b"zINSTREAM"):
            buf = cmd[10:]
            while not buf.endswith(b"\0\0\0\0"):
                d = c.recv(65536)
                if not d: break
                buf += d
            if self.scan is None: self.stop.wait(10); return
            c.sendall(self.scan)
        c.close()

    def close(self): self.stop.set(); self.srv.close()


@pytest.fixture
def daemon(tmp_path):
    made = []
    def make(**kw): d = FakeDaemon(tmp_path / f"d{len(made)}.sock", **kw); made.append(d); return d
    yield make
    for d in made: d.close()


def scanner(d, **kw): return ClamdScanner(d.path, timeout=kw.pop("timeout", 2), now=kw.pop("now", NOW), **kw)


def test_ok_reply_is_clean_and_names_the_engine_and_signature_version(daemon):
    r = scanner(daemon()).scan(b"%PDF-1.7 ...")
    assert (r.verdict, r.engine, r.signature) == ("clean", "ClamAV 1.5.4/28150", None)


def test_found_reply_is_infected_with_the_signature_name(daemon):
    r = scanner(daemon(scan=b"stream: Eicar-Test-Signature FOUND\0")).scan(b"x")
    assert (r.verdict, r.signature) == ("infected", "Eicar-Test-Signature")


@pytest.mark.parametrize("why,kw,kind", [
    ("daemon not running", None, "no_daemon"),
    ("daemon accepts but never answers", {"scan": None}, "timeout"),
    ("daemon reports an error", {"scan": b"INSTREAM size limit exceeded. ERROR\0"}, "scan_error"),
    ("daemon answers something unexpected", {"scan": b"stream: maybe\0"}, "scan_error"),
    ("version reply is unreadable", {"version": b"hello\0"}, "bad_reply"),
    ("signature date is unreadable", {"version": b"ClamAV 1.5.4/28150/yesterday\0"}, "bad_reply"),
    ("reply never ends", {"scan": b"x" * 8192}, "bad_reply"),
])
def test_anything_but_a_clear_answer_fails_closed(daemon, tmp_path, why, kw, kind):
    s = ClamdScanner(str(tmp_path / "absent.sock"), timeout=1, now=NOW) if kw is None else scanner(daemon(**kw), timeout=1)
    with pytest.raises(ScannerUnavailable) as e: s.scan(b"data")
    assert e.value.kind == kind, why


def test_stale_signatures_fail_closed(daemon):
    d = daemon()
    assert scanner(d, now=lambda: dt.datetime(2026, 10, 13, 6, tzinfo=UTC)).scan(b"x").verdict == "clean"              # two days old: allowed
    with pytest.raises(ScannerUnavailable) as e: scanner(d, now=lambda: dt.datetime(2026, 10, 15, 7, tzinfo=UTC)).scan(b"x")
    assert e.value.kind == "stale_signatures"


def test_large_inputs_are_streamed_in_chunks(daemon):
    assert scanner(daemon()).scan(b"a" * (3 * ClamdScanner.CHUNK + 17)).verdict == "clean"
