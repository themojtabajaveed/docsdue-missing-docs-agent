"""Sandbox child (see sandbox.py). Started as `python -I _child.py CONFIG_JSON`, untrusted bytes on stdin, one JSON object on stdout.
Order: resource limits and an empty network namespace; load the parser code; drop root; only then read the untrusted bytes."""
import base64, importlib, json, os, resource, signal, sys

EXIT_MEMORY, EXIT_ISOLATION, EXIT_USAGE = 70, 71, 72


def _warm(cfg):
    """Load everything the parser needs while the code is still readable: after the drop to 'nobody' the child may not be able to read the code or the
    virtualenv at all (that is the point). Nothing untrusted has been read yet. Pillow loads its format plugins lazily, so they are loaded here too."""
    sys.path[:0] = cfg["paths"]
    mod = importlib.import_module(cfg["target"].split(":")[0])
    try:
        from PIL import Image
        Image.init()
        import pypdf, pypdf.generic, pypdf.filters  # noqa: F401
        import pypdfium2  # noqa: F401  (loads the PDFium shared library now, while it is readable)
    except ImportError: pass
    return mod


def _limit_and_unshare(cfg):
    for lim, val in ((resource.RLIMIT_AS, cfg["mem"]), (resource.RLIMIT_FSIZE, 0), (resource.RLIMIT_CORE, 0), (resource.RLIMIT_NOFILE, 64)):
        resource.setrlimit(lim, (val, val))
    resource.setrlimit(resource.RLIMIT_CPU, (cfg["cpu"], cfg["cpu"] + 1))
    signal.signal(signal.SIGXFSZ, signal.SIG_IGN)                     # a write past RLIMIT_FSIZE (0) then fails with EFBIG instead of killing the child
    try: os.unshare(os.CLONE_NEWNET)                                    # privileged path: a fresh namespace with only a downed loopback
    except (OSError, AttributeError):
        try: os.unshare(os.CLONE_NEWUSER | os.CLONE_NEWNET)            # unprivileged path: user namespace first
        except (OSError, AttributeError) as e:
            if cfg["netns"]: sys.stderr.write(f"network isolation unavailable: {type(e).__name__}"); sys.exit(EXIT_ISOLATION)


def _drop_root():
    if os.geteuid() == 0:                                               # never parse as root: drop to nobody (cannot read the 0700 quarantine/object store)
        try: os.setgroups([]); os.setgid(65534); os.setuid(65534)
        except OSError as e:                                            # e.g. 'root' inside a user namespace, where setgroups is denied: refuse, never parse as root
            sys.stderr.write(f"could not drop root: {type(e).__name__}"); sys.exit(EXIT_ISOLATION)
        if os.geteuid() == 0 or os.getuid() == 0: sys.stderr.write("could not drop root"); sys.exit(EXIT_ISOLATION)


def main():
    if len(sys.argv) != 2: sys.exit(EXIT_USAGE)
    cfg = json.loads(sys.argv[1])
    _limit_and_unshare(cfg)
    mod = _warm(cfg)
    _drop_root()
    data = sys.stdin.buffer.read(cfg["max_input"])
    try:
        res = getattr(mod, cfg["target"].split(":")[1])(data)
        rel = res.get("released")
        msg = {"verdict": res["verdict"], "released": base64.b64encode(rel).decode() if rel is not None else None}
        if res.get("pages") is not None: msg["pages"] = [{**pg, "data": base64.b64encode(pg["data"]).decode()} for pg in res["pages"]]
        out = json.dumps(msg)
    except MemoryError:
        os._exit(EXIT_MEMORY)
    sys.stdout.write(out); sys.stdout.flush()
    os._exit(0)


if __name__ == "__main__":
    main()
