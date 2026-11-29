"""Malware scanning behind a small interface. ClamAV (clamd, free and open source) over its local unix socket, INSTREAM protocol: the bytes are
streamed to the daemon, nothing is written to a shared path.

Fail closed. Only two answers let a file move on: "clean" and "infected". Anything else - no socket, a timeout, an ERROR reply, an unparseable
reply, or signatures older than the allowed age - raises ScannerUnavailable, the worker retries later, and the file stays quarantined.
A clean scan means "no known signature matched", not "safe" (R32)."""
import dataclasses, datetime as dt, re, socket, struct
from typing import Protocol

UTC = dt.timezone.utc


class ScannerUnavailable(RuntimeError):
    def __init__(self, kind, detail=""):
        super().__init__(f"{kind}: {detail}" if detail else kind); self.kind, self.detail = kind, detail


@dataclasses.dataclass(frozen=True)
class ScanResult:
    verdict: str                 # "clean" | "infected"
    engine: str                  # e.g. "ClamAV 1.5.4/28150" (engine and signature database version)
    signature: str | None = None


class Scanner(Protocol):
    def scan(self, data: bytes) -> ScanResult: ...


_VERSION = re.compile(r"^ClamAV (?P<engine>[0-9][^/]*)/(?P<db>\d+)/(?P<date>.+)$")
_FOUND = re.compile(r"^stream: (?P<sig>[A-Za-z0-9._:/+\-]{1,200}) FOUND$")


class ClamdScanner:
    CHUNK = 64 * 1024

    def __init__(self, socket_path: str, timeout: float = 60.0, max_signature_age: dt.timedelta = dt.timedelta(days=3), now=lambda: dt.datetime.now(UTC)):
        self.socket_path, self.timeout, self.max_age, self.now = socket_path, timeout, max_signature_age, now

    def _call(self, payload_writer) -> str:
        s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        s.settimeout(self.timeout)
        try:
            try: s.connect(self.socket_path)
            except OSError as e: raise ScannerUnavailable("no_daemon", type(e).__name__) from None
            payload_writer(s)
            buf = b""
            while not buf.endswith(b"\0"):
                c = s.recv(4096)
                if not c: break
                buf += c
                if len(buf) > 4096: raise ScannerUnavailable("bad_reply", "reply too long")
            return buf.rstrip(b"\0").decode("utf-8", "replace").strip()
        except socket.timeout: raise ScannerUnavailable("timeout", f"{self.timeout:g} s") from None
        except ScannerUnavailable: raise
        except OSError as e: raise ScannerUnavailable("io_error", type(e).__name__) from None
        finally: s.close()

    def version(self) -> tuple[str, dt.datetime]:
        """('ClamAV 1.5.4/28150', signature build time). Raises ScannerUnavailable if the reply cannot be read."""
        r = self._call(lambda s: s.sendall(b"zVERSION\0"))
        m = _VERSION.match(r)
        if not m: raise ScannerUnavailable("bad_reply", "version")
        try: when = dt.datetime.strptime(m["date"].strip(), "%a %b %d %H:%M:%S %Y").replace(tzinfo=UTC)
        except ValueError: raise ScannerUnavailable("bad_reply", "signature date") from None
        return f"ClamAV {m['engine']}/{m['db']}", when

    def scan(self, data: bytes) -> ScanResult:
        engine, built = self.version()
        age = self.now() - built
        if age > self.max_age: raise ScannerUnavailable("stale_signatures", f"signatures are {age.days} days old (limit {self.max_age.days})")

        def send(s):
            s.sendall(b"zINSTREAM\0")
            for i in range(0, len(data), self.CHUNK):
                c = data[i:i + self.CHUNK]; s.sendall(struct.pack("!L", len(c)) + c)
            s.sendall(struct.pack("!L", 0))
        r = self._call(send)
        if r == "stream: OK": return ScanResult("clean", engine)
        m = _FOUND.match(r)
        if m: return ScanResult("infected", engine, m["sig"])
        raise ScannerUnavailable("scan_error", r[:120])          # e.g. "INSTREAM size limit exceeded. ERROR": never treated as clean
