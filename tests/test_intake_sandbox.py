"""Parser isolation (src/intake/sandbox.py) against stand-ins for a hostile parser (tests/sandbox_probes.py). Part of: make test-intake.
Every fixture is also run through the real sandbox and must reach the same verdict as in-process."""
import json, os, pathlib, tempfile
import pytest
import intake_fixtures as X
from intake import formats as F, sandbox
from intake.sandbox import Limits, SandboxError

PROBES = str(pathlib.Path(__file__).resolve().parent)


def probe(name, data=b"", **limits):
    r = sandbox.run(data, Limits(**limits) if limits else sandbox.DEFAULT, target=f"sandbox_probes:{name}", extra_path=PROBES)
    v = r["verdict"]
    return json.loads(v["detail"]) if v["reason"] == "corrupt_file" else v


@pytest.mark.parametrize("name,factory,ok,reason", X.FIXTURES, ids=[f[0] for f in X.FIXTURES])
def test_the_sandbox_reaches_the_same_verdict_as_in_process(name, factory, ok, reason):
    data = factory()
    v, rel = sandbox.inspect(data)
    assert (v.ok, v.reason) == (ok, reason)
    assert rel == (F.release(F.inspect(data), data) if ok else None)


def test_the_parser_has_no_network_at_all():
    proxy_port = int(os.environ.get("HTTPS_PROXY", "http://127.0.0.1:1").rsplit(":", 1)[1].strip("/") or 1)
    targets = [["127.0.0.1", proxy_port], ["127.0.0.1", 5432], ["1.1.1.1", 443], ["8.8.8.8", 53]]
    r = probe("reach", json.dumps(targets).encode())
    assert all(r[f"{h}:{p}"] != "connected" for h, p in targets), r
    assert r["dns"] != "resolved", r


def test_the_parser_runs_unprivileged_without_secrets_and_cannot_write_or_read_the_quarantine(tmp_path):
    q = tmp_path / "quarantine"; q.mkdir(mode=0o700); (q / "f").write_bytes(b"secret bytes")
    os.environ["MDA_DB_PASSWORD"] = "must-not-leak-into-the-sandbox-xxxxxxxx"
    try: r = probe("identity", str(q).encode())
    finally: del os.environ["MDA_DB_PASSWORD"]
    assert r["uid"] != 0 and r["euid"] != 0, "the parser must never run as root"
    assert not any(k.startswith(("MDA_", "GEMINI", "GROQ", "PG", "HTTPS_PROXY", "HTTP_PROXY")) for k in r["env"]), r["env"]
    assert r["env"] == ["LANG"] or set(r["env"]) <= {"LANG", "LC_CTYPE"}
    assert r["read_quarantine"] == "PermissionError"
    assert r["write"] != "wrote" and not r["sys_path_has_cwd"]


def test_memory_exhaustion_is_the_files_fault_and_refused():
    v = probe("allocate", str(3 * 2**30).encode(), memory_bytes=512 * 2**20)
    assert (v["ok"], v["reason"]) == (False, "too_complex") and "memory" in v["detail"]


def test_cpu_exhaustion_is_refused():
    v = probe("spin", cpu_seconds=1, wall_seconds=20)
    assert v["reason"] == "too_complex" and "SIGXCPU" in v["detail"]


def test_a_parser_that_never_answers_is_killed_and_refused():
    v = probe("sleep", b"30", wall_seconds=1.5)
    assert v["reason"] == "too_complex" and "no answer" in v["detail"]


def test_a_parser_crash_is_refused_not_retried_forever():
    assert probe("segfault")["reason"] == "too_complex"


@pytest.mark.parametrize("name,data,kind", [("garbage", b"", "bad_output"), ("exit_code", b"3", "crashed"), ("exit_code", b"71", "isolation_unavailable"),
                                            ("accept_without_bytes", b"", "bad_output")])
def test_environmental_failures_raise_so_the_file_stays_quarantined(name, data, kind):
    with pytest.raises(SandboxError) as e: probe(name, data)
    assert e.value.kind == kind


def test_deployments_require_network_isolation_by_default():
    assert sandbox.DEFAULT.require_network_isolation is True
    assert sandbox.DEFAULT.memory_bytes <= 2 * 2**30 and sandbox.DEFAULT.cpu_seconds <= 60


def test_a_parser_that_cannot_drop_root_refuses_to_run():
    """Inside a user namespace 'root' cannot give up its groups: the child must refuse (isolation unavailable), never parse as root.
    `unshare -r` makes any caller namespace-root, so this runs the same whoever runs the tests."""
    import shutil, subprocess, sys
    assert shutil.which("unshare"), "util-linux unshare is required for this test"
    code = ("import sys; sys.path.insert(0, %r); from intake import sandbox; import intake_fixtures as X\n"
            "try: sandbox.inspect(X.mini_pdf()); print('PARSED')\n"
            "except sandbox.SandboxError as e: print(e.kind)") % str(pathlib.Path(sandbox.SRC))
    p = subprocess.run(["unshare", "-r", sys.executable, "-c", code], capture_output=True, text=True, timeout=60, cwd=PROBES)
    assert p.stdout.strip() == "isolation_unavailable", (p.stdout, p.stderr[-300:])


def test_the_worker_self_test_passes_here_and_fails_on_a_host_that_cannot_sandbox():
    assert sandbox.self_test() == ["pdf", "png", "csv", "zip"]
    with pytest.raises(sandbox.SelfTestFailed): sandbox.self_test(Limits(memory_bytes=8 * 2**20))      # too little memory to even load the parsers


def test_the_parser_needs_no_read_access_to_the_code_after_dropping_root(tmp_path):
    """The code and the virtualenv can be private (0700): the child loads what it needs before it drops to nobody, and still gets the right verdicts."""
    import shutil, subprocess, sys
    private = tmp_path / "private"; private.mkdir(mode=0o700)
    shutil.copytree(sandbox.SRC / "intake", private / "src" / "intake", ignore=shutil.ignore_patterns("__pycache__"))
    code = ("import sys; sys.path.insert(0, %r); from intake import sandbox; print(sandbox.self_test())") % str(private / "src")
    p = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=120)
    assert p.returncode == 0 and "['pdf', 'png', 'csv', 'zip']" in p.stdout, p.stderr[-400:]
