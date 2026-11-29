"""Parser isolation. Untrusted bytes are parsed (formats.process) only in a short-lived child process that, BEFORE it reads a single byte:
  * caps its own address space, CPU time, file size (0: it cannot write files), open files and core dumps (setrlimit);
  * moves into a new, empty network namespace (no interfaces up: no route to the proxy, the database or the internet);
  * loads the parser code, then drops root to the unprivileged 'nobody' user when started as root, so it cannot read the quarantine, the object store
    or (if they are private) the code and the virtualenv;
  * starts with an empty environment (no database password, no API key) under `python -I` (no PYTHONPATH, no user site, no cwd on the path).
The parent adds a wall-clock timeout and kills the child on expiry.

Outcomes. A file that exhausts a limit (memory, CPU, wall time) or crashes the parser is the FILE's property: it becomes a `too_complex` refusal.
Anything that says the sandbox itself could not run (isolation unavailable, unreadable output, a spawn failure) is the ENVIRONMENT's property: it
raises SandboxError, the worker retries later and the upload stays quarantined (fail closed). This is process isolation on one kernel, not a VM (R33)."""
import base64, dataclasses, json, os, pathlib, signal, subprocess, sys
from .formats import Verdict

CHILD = pathlib.Path(__file__).with_name("_child.py")
SRC = pathlib.Path(__file__).resolve().parents[1]
FILE_FAULT_SIGNALS = {signal.SIGXCPU, signal.SIGSEGV, signal.SIGBUS, signal.SIGABRT, signal.SIGKILL, signal.SIGFPE, signal.SIGILL}
EXIT_MEMORY, EXIT_ISOLATION, EXIT_USAGE = 70, 71, 72


class SandboxError(RuntimeError):
    def __init__(self, kind, detail=""):
        super().__init__(f"{kind}: {detail}" if detail else kind); self.kind, self.detail = kind, detail


@dataclasses.dataclass(frozen=True)
class Limits:
    memory_bytes: int = 1024 * 1024 * 1024
    cpu_seconds: int = 20
    wall_seconds: float = 45.0
    max_input: int = 20 * 1024 * 1024 + 1
    require_network_isolation: bool = True        # False only for a developer machine without namespaces; never in a deployment


DEFAULT = Limits()


def run(data: bytes, limits: Limits = DEFAULT, target: str = "intake.formats:process", extra_path: str | None = None) -> dict:
    """Run `target(data)` in the sandbox and return its JSON-able result. Raises SandboxError for environmental failures."""
    if len(data) > limits.max_input: return {"verdict": Verdict(False, reason="too_large", detail=f"{len(data)} bytes").to_dict(), "released": None}
    cfg = json.dumps({"mem": limits.memory_bytes, "cpu": limits.cpu_seconds, "netns": limits.require_network_isolation, "target": target,
                      "paths": [str(SRC)] + ([extra_path] if extra_path else []), "max_input": limits.max_input})
    try:
        p = subprocess.run([sys.executable, "-I", str(CHILD), cfg], input=data, capture_output=True, timeout=limits.wall_seconds,
                           env={"LANG": "C.UTF-8"}, cwd="/", close_fds=True, start_new_session=True)
    except subprocess.TimeoutExpired:
        return _too_complex(f"no answer within {limits.wall_seconds:g} s")
    except OSError as e:
        raise SandboxError("spawn_failed", type(e).__name__) from None
    if p.returncode < 0 and -p.returncode in FILE_FAULT_SIGNALS: return _too_complex(f"parser stopped by {signal.Signals(-p.returncode).name}")
    if p.returncode == EXIT_MEMORY: return _too_complex(f"memory limit {limits.memory_bytes // 2**20} MiB")
    if p.returncode == EXIT_ISOLATION: raise SandboxError("isolation_unavailable", p.stderr.decode("utf-8", "replace")[-200:])
    if p.returncode != 0: raise SandboxError("crashed", f"exit {p.returncode}: {p.stderr.decode('utf-8', 'replace')[-200:]}")
    try:
        out = json.loads(p.stdout)
        v = Verdict(**out["verdict"])
        rel = base64.b64decode(out["released"]) if out.get("released") is not None else None
        pages = [{**pg, "data": base64.b64decode(pg["data"])} for pg in out["pages"]] if out.get("pages") is not None else None
    except Exception as e:
        raise SandboxError("bad_output", type(e).__name__) from None
    if pages is None and v.ok != (rel is not None): raise SandboxError("bad_output", "accepted without released bytes, or refused with them")
    if pages is not None and (not v.ok or not pages or rel is not None): raise SandboxError("bad_output", "a preview answer must be pages only")
    return {"verdict": v.to_dict(), "released": rel, **({"pages": pages} if pages is not None else {})}


def _too_complex(detail): return {"verdict": Verdict(False, reason="too_complex", detail=detail).to_dict(), "released": None}


PREVIEW_LIMITS = Limits(memory_bytes=1536 * 1024 * 1024, cpu_seconds=40, wall_seconds=90.0)


def preview(data: bytes, limits: Limits = PREVIEW_LIMITS) -> tuple[Verdict, list[dict]]:
    """Render previews (intake/preview.py) in the sandbox: (verdict, [{kind, width, height, data}]). A file that exhausts a limit is a refusal
    (too_complex); SandboxError means the sandbox itself could not run."""
    r = run(data, limits, target="intake.preview:render")
    v = Verdict(**r["verdict"])
    pages = r.get("pages") or []
    for pg in pages:
        if pg["kind"] not in ("png", "rows") or (pg["kind"] == "png" and not (0 < pg["width"] <= 1600 and 0 < pg["height"] <= 1600 and pg["data"].startswith(b"\x89PNG"))):
            raise SandboxError("bad_output", "preview page out of bounds")
    return v, pages


TEXT_LIMITS = Limits(memory_bytes=1024 * 1024 * 1024, cpu_seconds=20, wall_seconds=45.0)


def text_layer(data: bytes, limits: Limits = TEXT_LIMITS) -> tuple[Verdict, list[str] | None]:
    """The document's own text per page (intake/textlayer.py), read in the sandbox: (verdict, pages) where pages is None for a picture.
    A PDF whose pages carry no text at all (a scan) also gives None. SandboxError means the sandbox itself could not run."""
    r = run(data, limits, target="intake.textlayer:extract")
    v = Verdict(**r["verdict"])
    if not v.ok: return v, None
    pages = r.get("pages") or []
    if any(pg["kind"] not in ("text", "none") for pg in pages) or sum(len(pg["data"]) for pg in pages) > 4 * 1024 * 1024:
        raise SandboxError("bad_output", "text layer out of bounds")
    if not pages or pages[0]["kind"] == "none": return v, None
    try: texts = [pg["data"].decode("utf-8") for pg in pages]
    except UnicodeDecodeError: raise SandboxError("bad_output", "text layer is not UTF-8") from None
    return v, (texts if any(t.strip() for t in texts) else None)


def inspect(data: bytes, limits: Limits = DEFAULT) -> tuple[Verdict, bytes | None]:
    r = run(data, limits)
    return Verdict(**r["verdict"]), r["released"]


class SelfTestFailed(RuntimeError): pass


def self_test(limits: Limits = DEFAULT) -> list[str]:
    """Run known files through the sandbox and check every verdict. Run before a worker takes jobs: a host where the sandbox cannot isolate, import its
    parsers or reach the right answers must refuse to process uploads at all, rather than mis-judge them one by one. Returns the checks that ran."""
    from .formats import release
    import io, zipfile
    from PIL import Image
    png = io.BytesIO(); Image.new("RGB", (8, 8), (1, 2, 3)).save(png, "PNG")
    objs = [b"<</Type/Catalog/Pages 2 0 R>>", b"<</Type/Pages/Kids[3 0 R]/Count 1>>", b"<</Type/Page/Parent 2 0 R/MediaBox[0 0 10 10]>>"]
    pdf, offs = bytearray(b"%PDF-1.4\n"), []
    for i, o in enumerate(objs, 1): offs.append(len(pdf)); pdf += b"%d 0 obj\n" % i + o + b"\nendobj\n"
    x = len(pdf)
    pdf += b"xref\n0 4\n0000000000 65535 f \n" + b"".join(b"%010d 00000 n \n" % o for o in offs) + b"trailer\n<</Size 4/Root 1 0 R>>\nstartxref\n%d\n%%%%EOF\n" % x
    pdf = bytes(pdf)
    zb = io.BytesIO(); zipfile.ZipFile(zb, "w").writestr("a.txt", "x")
    cases = [("pdf", pdf, True, None), ("png", png.getvalue(), True, None), ("csv", b"a,b\n=1,2\n", True, None), ("zip", zb.getvalue(), False, "archive_refused")]
    done = []
    for name, data, ok, reason in cases:
        try: v, rel = inspect(data, limits)
        except SandboxError as e: raise SelfTestFailed(f"{name}: sandbox unavailable ({e.kind})") from None
        if (v.ok, v.reason) != (ok, reason): raise SelfTestFailed(f"{name}: expected {(ok, reason)}, got {(v.ok, v.reason)} {v.detail[:80]}")
        if ok and rel != release(v, data): raise SelfTestFailed(f"{name}: released bytes differ")
        done.append(name)
    return done
