"""Sandbox probes: stand-ins for a hostile parser, run INSIDE the sandbox child by tests/test_intake_sandbox.py. Each reports what it could do."""
import json, os, socket, sys, time
from intake.formats import Verdict


def _report(**kw): return {"verdict": Verdict(False, reason="corrupt_file", detail=json.dumps(kw)).to_dict(), "released": None}


def reach(data):
    """data = JSON list of [host, port]: try to open a TCP connection to each, and to resolve a name."""
    out = {}
    for host, port in json.loads(data):
        s = socket.socket(); s.settimeout(2)
        try: s.connect((host, port)); out[f"{host}:{port}"] = "connected"
        except OSError as e: out[f"{host}:{port}"] = type(e).__name__
        finally: s.close()
    try: socket.getaddrinfo("example.com", 443); out["dns"] = "resolved"
    except OSError as e: out["dns"] = type(e).__name__
    return _report(**out)


def identity(data):
    """data = a path the probe tries to read (the quarantine directory) and a file it tries to write."""
    target = data.decode()
    res = {"uid": os.getuid(), "euid": os.geteuid(), "env": sorted(os.environ), "sys_path_has_cwd": "" in sys.path}
    try: os.listdir(target); res["read_quarantine"] = "listed"
    except OSError as e: res["read_quarantine"] = type(e).__name__
    try:
        with open("/tmp/sandbox-probe-write", "wb") as f: f.write(b"x" * 10); f.flush()
        res["write"] = "wrote"
    except OSError as e: res["write"] = type(e).__name__
    return _report(**res)


def allocate(data): x = bytearray(int(data)); return _report(n=len(x))
def spin(data):
    while True: pass
def sleep(data): time.sleep(float(data)); return _report()
def segfault(data): os.kill(os.getpid(), 11)
def garbage(data): sys.stdout.write("this is not json"); sys.stdout.flush(); os._exit(0)
def exit_code(data): os._exit(int(data))
def accept_without_bytes(data): return {"verdict": Verdict(True, "pdf", "application/pdf", pages=1).to_dict(), "released": None}
