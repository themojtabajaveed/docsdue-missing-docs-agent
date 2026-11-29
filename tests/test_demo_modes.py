"""The demo's developer-machine switch, MDA_DEMO_NO_NETNS=1 (for macOS). Part of: make test-handoff.

Off (the default) the demo runs exactly as before: the workers use the sandbox as a deployment does, the real parser child, the tests' PostgreSQL
cluster. On, everything that differs is in scripts/ and is printed: no network namespace required, the demo sandbox child (limits the machine cannot
apply are lowered or skipped, and listed), PostgreSQL found where macOS puts it, a short socket directory, the C locale where C.UTF-8 is missing.

macOS is simulated on Linux by a stub that runs before the sandbox child: no os.unshare / CLONE_*, setrlimit(RLIMIT_AS) refused with the exact error
the founder's Mac gave ("current limit exceeds maximum limit"), and a CPU hard limit below what the sandbox asks for."""
import dataclasses, json, os, pathlib, re, shutil, subprocess, sys, tempfile, uuid
import pytest
from intake import sandbox

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import demo  # noqa: E402

REAL_CHILD = sandbox.CHILD
MAC_STUB = """import os, resource, runpy, sys
for name in ("unshare", "CLONE_NEWNET", "CLONE_NEWUSER"):           # macOS has no namespaces
    if hasattr(os, name): delattr(os, name)
_set, _get = resource.setrlimit, resource.getrlimit
def _setrlimit(kind, value):
    if kind == resource.RLIMIT_AS: raise ValueError("current limit exceeds maximum limit")     # what the founder's Mac said
    return _set(kind, value)
def _getrlimit(kind):
    soft, hard = _get(kind)
    return (min(soft, 10), 10) if kind == resource.RLIMIT_CPU else (soft, hard)               # a hard cap below what the sandbox asks for
resource.setrlimit, resource.getrlimit = _setrlimit, _getrlimit
runpy.run_path({target!r}, run_name="__main__")
"""


def stub(tmp_path, target, name="mac_stub.py"):
    os.chmod(tmp_path, 0o755)
    w = tmp_path / name; w.write_text(MAC_STUB.format(target=str(target))); os.chmod(w, 0o644)
    return w


@pytest.fixture(autouse=True)
def _restore_child(monkeypatch):
    monkeypatch.setattr(sandbox, "CHILD", REAL_CHILD)                 # prepare_machine swaps it process-wide; every test starts from the real child


CSV = b"a,b\n1,2\n"
COLLATE = "SELECT datcollate FROM pg_database WHERE datname = 'template1'"      # PostgreSQL 16 has no lc_collate setting; the cluster's locale is template1's


# ============================================================================================ the switch itself
def test_the_switch_is_off_unless_it_is_exactly_1():
    assert demo.no_netns({}) is False and demo.no_netns({"MDA_DEMO_NO_NETNS": ""}) is False
    assert demo.no_netns({"MDA_DEMO_NO_NETNS": "1"}) is True
    for bad in ("0", "true", "yes", "on", " 1", "2"):
        with pytest.raises(SystemExit, match="must be 1"): demo.no_netns({"MDA_DEMO_NO_NETNS": bad})


def test_off_leaves_the_sandbox_exactly_as_deployed_and_on_relaxes_only_the_namespace():
    assert demo.sandbox_overrides(False) == ({}, {}), "off: the workers get their default sandbox calls, untouched"
    intake_kw, extract_kw = demo.sandbox_overrides(True)
    pairs = [(intake_kw["inspect"], sandbox.inspect, sandbox.DEFAULT), (intake_kw["preview"], sandbox.preview, sandbox.PREVIEW_LIMITS),
             (extract_kw["text_layer"], sandbox.text_layer, sandbox.TEXT_LIMITS)]
    for fn, real, base in pairs:
        assert fn.func is real and fn.keywords["limits"] == dataclasses.replace(base, require_network_isolation=False), "every other limit is still asked for"
    assert sandbox.DEFAULT.require_network_isolation and sandbox.PREVIEW_LIMITS.require_network_isolation and sandbox.TEXT_LIMITS.require_network_isolation
    assert sandbox.CHILD == REAL_CHILD == ROOT / "src/intake/_child.py"


def test_everything_the_switch_does_lives_in_scripts():
    hits = []
    for f in [*ROOT.joinpath("src").rglob("*.py"), *ROOT.joinpath("scripts").rglob("*.py")]:
        t = f.read_text()
        if "MDA_DEMO_NO_NETNS" in t or "demo_sandbox_child" in t or re.search(r"require_network_isolation\s*=\s*False", t): hits.append(str(f.relative_to(ROOT)))
    assert sorted(hits) == ["scripts/demo.py", "scripts/demo_sandbox_child.py", "scripts/m6_audit.py"], hits
    import inspect
    code = (ROOT / "scripts/demo.py").read_text().replace(demo.__doc__, "")
    assert code.count('"MDA_DEMO_NO_NETNS"') == 1 and "MDA_DEMO_NO_NETNS" in inspect.getsource(demo.no_netns), "read in exactly one place"
    main_src = inspect.getsource(demo.main)
    assert "if off:" in main_src and main_src.index("prepare_machine()") > main_src.index("if off:"), "the machine adjustments run only with the switch on"
    m6 = (ROOT / "scripts/m6_audit.py").read_text()
    assert 'env["MDA_DEMO_NO_NETNS"] = mode' in m6 and "demo_sandbox_child" not in m6, "the M6 audit only sets the switch for the demo subprocess"


# ============================================================================================ macOS, simulated
def test_on_macos_the_strict_child_crashes_as_reported_and_the_demo_child_runs(tmp_path, monkeypatch):
    monkeypatch.setattr(sandbox, "CHILD", stub(tmp_path, REAL_CHILD))
    lax = dataclasses.replace(sandbox.DEFAULT, require_network_isolation=False)
    with pytest.raises(sandbox.SandboxError) as e: sandbox.inspect(CSV, lax)
    assert e.value.kind == "crashed" and "current limit exceeds maximum limit" in e.value.detail, "the founder's error, reproduced"
    with pytest.raises(sandbox.SandboxError): sandbox.inspect(CSV)                      # and the default refuses too
    monkeypatch.setattr(sandbox, "CHILD", stub(tmp_path, demo.DEMO_CHILD, "mac_stub_demo.py"))
    v, rel = sandbox.inspect(CSV, lax)
    assert v.ok and rel is not None, "the demo child runs the same parser on the same machine"
    with pytest.raises(sandbox.SandboxError) as e: sandbox.inspect(CSV)
    assert e.value.kind == "isolation_unavailable", "even through the demo child, the default limits still refuse without a network namespace"


def test_the_demo_names_every_limit_it_lowered_or_could_not_enforce(tmp_path):
    lines = demo.limit_report(child=stub(tmp_path, demo.DEMO_CHILD))
    assert any("RLIMIT_AS (memory): NOT ENFORCED on this machine" in l and "current limit exceeds maximum limit" in l for l in lines), lines
    assert any("RLIMIT_CPU (CPU seconds): lowered from 21 to this machine's maximum 10" in l for l in lines), lines
    assert {l.split(")")[0] for l in lines} == {"sandbox limit (inspect", "sandbox limit (preview", "sandbox limit (text layer"}, "each of the three sandbox calls"
    linux = demo.limit_report()
    assert linux == [f"sandbox limits ({n}): all applied as in a deployment" for n in ("inspect", "preview", "text layer")], "on this Linux machine nothing is relaxed"


def test_the_demo_child_relaxes_only_the_limits_the_machine_refuses(tmp_path):
    """Per limit: with RLIMIT_AS refused and a CPU request under the cap, only the memory limit goes unenforced; file size, core dumps, open files
    and CPU still hold."""
    out = subprocess.run([sys.executable, "-I", str(stub(tmp_path, demo.DEMO_CHILD)), "--probe", json.dumps({"mem": 1 << 30, "cpu": 5, "netns": False})],
                         capture_output=True, text=True, timeout=60, cwd="/")
    notes = json.loads(out.stdout)
    assert [n.split(":")[0] for n in notes] == ["RLIMIT_AS (memory)"], notes


def test_machine_preparation_off_linux(monkeypatch, tmp_path):
    with pytest.raises(SystemExit, match="not root"): demo.prepare_machine({}, platform="darwin", euid=0)
    long_tmp = tmp_path / ("x" * 60); long_tmp.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(long_tmp))
    fake_pg = tmp_path / "brew" / "postgresql@16" / "bin"; fake_pg.mkdir(parents=True)
    for b in ("initdb", "pg_ctl", "postgres"): (fake_pg / b).write_text(""); os.chmod(fake_pg / b, 0o755)
    monkeypatch.setattr(demo, "MAC_PG_BINS", (str(tmp_path / "nowhere"), str(fake_pg)))
    env = {"PATH": str(tmp_path / "empty")}
    lines = demo.prepare_machine(env, platform="darwin", euid=501, packaged_pg=str(tmp_path / "no-apt-postgres" / "initdb"))
    assert sandbox.CHILD == demo.DEMO_CHILD
    assert env["PATH"].startswith(str(fake_pg) + os.pathsep) and f"PostgreSQL: using {fake_pg}" in lines
    assert env["MDA_PG_TMP"] == "/tmp" and any("socket directory: /tmp" in l for l in lines)
    env2 = {"PATH": os.environ["PATH"], "MDA_PG_TMP": "/var/tmp"}
    demo.prepare_machine(env2, platform="darwin", euid=501)                      # PostgreSQL is found where the harness looks already
    assert env2["MDA_PG_TMP"] == "/var/tmp" and env2["PATH"] == os.environ["PATH"], "an explicit setting and a PostgreSQL already on PATH are left alone"


def test_the_c_locale_fallback_makes_a_working_cluster(monkeypatch):
    monkeypatch.setattr(demo, "has_locale", lambda name="C.UTF-8": False)
    c, note = demo.demo_cluster(True)
    try:
        assert note == "PostgreSQL locale: C (this machine has no C.UTF-8 locale)"
        assert c.admin_scalar(COLLATE) == "C" and c.admin_scalar("SHOW server_encoding") == "UTF8"
    finally: c.destroy()
    monkeypatch.undo()
    assert demo.has_locale("C.UTF-8") is True, "this Linux machine has C.UTF-8, so the switch keeps the tests' locale here"


# ============================================================================================ the whole demo, both modes
def _build(off):
    work = pathlib.Path(tempfile.mkdtemp(prefix="mda-demo-mode-"))
    c = env = None
    try:
        c, env, jobs = demo.build(work, off)
        import mda_support as M
        from mdb import seed
        T, H = seed.tenant_id("alder"), M.bearer(seed.user_id("alder", "reviewer"))
        api, first = env.client(), next(j for j in jobs if j["plan"] == "gaps")
        ups = sorted(u["state"] for u in api.get(f"/v1/tenants/{T}/jobs/{first['id']}/uploads", headers=H).json()["items"])
        ck = api.get(f"/v1/tenants/{T}/jobs/{first['id']}/requirements", headers=H).json()
        r = api.post(f"/v1/tenants/{T}/jobs/{first['id']}/drafts", headers=H, json={"checklist_version": ck["checklist_version"]})
        d = r.json() if r.status_code == 201 else None
        lc = c.admin_scalar(COLLATE)
        return ups, ck["summary"], (d and (d["recipient"], d["subject"], d["body"], d["message_sha256"])), lc
    finally:
        try:
            if env: env.close()
        finally:
            if c: c.destroy()
            shutil.rmtree(work, ignore_errors=True)


def test_on_a_simulated_mac_the_demo_needs_the_switch_and_then_matches_linux(monkeypatch, tmp_path):
    monkeypatch.delenv("MDA_DEMO_CONTACT_EMAIL", raising=False)
    linux = _build(False)                                                         # this machine, exactly as before
    assert linux[0] == ["clean"] * 5 and linux[2] is not None and linux[3] == "C.UTF-8" and sandbox.CHILD == REAL_CHILD
    monkeypatch.setattr(sandbox, "CHILD", stub(tmp_path, REAL_CHILD))            # a Mac, switch off
    refused = _build(False)
    assert "clean" not in refused[0], f"without the switch nothing is released from quarantine: {refused[0]}"
    env = dict(os.environ)
    demo.prepare_machine(env, platform="darwin", euid=501)                        # a Mac, switch on (what main() does)
    assert sandbox.CHILD == demo.DEMO_CHILD
    monkeypatch.setattr(sandbox, "CHILD", stub(tmp_path, demo.DEMO_CHILD, "mac_stub_demo.py"))
    monkeypatch.setattr(demo, "has_locale", lambda name="C.UTF-8": False)        # and no C.UTF-8
    mac = _build(True)
    assert mac[0] == ["clean"] * 5, mac[0]
    assert mac[3] == "C"
    assert mac[1] == linux[1] and mac[2] == linux[2], "same checklist, and the same recipient, subject, body and message fingerprint"


def test_the_demo_self_check_says_which_mode_it_ran_in_and_what_it_relaxed():
    outs = {}
    for mode in ("", "1"):
        env = {k: v for k, v in os.environ.items() if k not in ("MDA_DEMO_CONTACT_EMAIL", "MDA_DEMO_NO_NETNS")}
        if mode: env["MDA_DEMO_NO_NETNS"] = mode
        r = subprocess.run([sys.executable, str(ROOT / "scripts/demo.py"), "--check", "--port", "8796"], capture_output=True, text=True, env=env, cwd=ROOT, timeout=900)
        assert r.returncode == 0, r.stdout[-500:] + r.stderr[-500:]
        assert (demo.NO_NETNS_LINE in r.stdout) == bool(mode), "the OFF line is printed exactly when the switch is on"
        assert ("sandbox child: scripts/demo_sandbox_child.py" in r.stdout) == bool(mode) and ("sandbox limits (inspect): all applied" in r.stdout) == bool(mode)
        outs[mode] = json.loads(r.stdout[r.stdout.index("{"):])
    assert outs[""]["network_isolation_required"] is True and outs["1"]["network_isolation_required"] is False
    assert outs[""]["jobs"] == outs["1"]["jobs"] and outs[""]["first_job_draft"] == outs["1"]["first_job_draft"]


# ============================================================================================ DYLD_LIBRARY_PATH (macOS loader path), switch only
ENVPROBE = "import os, json\ndef process(data):\n    return {'verdict': {'ok': False, 'reason': 'env', 'detail': json.dumps(dict(os.environ))}, 'released': None}\n"


def child_env(tmp_path, limits=None):
    """The environment the parser child actually sees, read from inside the sandbox by a probe target."""
    d = tmp_path / "probe_mod"; d.mkdir(exist_ok=True); os.chmod(tmp_path, 0o755); os.chmod(d, 0o755)
    (d / "envprobe.py").write_text(ENVPROBE); os.chmod(d / "envprobe.py", 0o644)
    return json.loads(sandbox.run(b"x", limits or sandbox.DEFAULT, target="envprobe:process", extra_path=str(d))["verdict"]["detail"])


SHELL = {"DYLD_LIBRARY_PATH": "/opt/homebrew/opt/expat/lib", "DYLD_INSERT_LIBRARIES": "/tmp/evil.dylib", "LD_LIBRARY_PATH": "/tmp/x",
         "GEMINI_API_KEY": "not-a-real-key", "PGPASSWORD": "not-a-real-password", "HOME": "/Users/founder"}


def test_without_the_switch_the_parser_child_gets_only_lang(tmp_path, monkeypatch):
    for k, v in SHELL.items(): monkeypatch.setenv(k, v)
    assert child_env(tmp_path) == {"LANG": "C.UTF-8"}, "the deployed spawn environment, whatever the shell holds"
    assert 'env={"LANG": "C.UTF-8"}, cwd="/"' in (ROOT / "src/intake/sandbox.py").read_text(), "sandbox.py's spawn environment is unchanged"


def test_with_the_switch_dyld_library_path_and_nothing_else_reaches_the_parser(tmp_path, monkeypatch):
    for k, v in SHELL.items(): monkeypatch.setenv(k, v)
    lax = dataclasses.replace(sandbox.DEFAULT, require_network_isolation=False)
    lines = demo.prepare_machine({**os.environ}, platform="darwin", euid=501)
    assert "parser child environment: DYLD_LIBRARY_PATH passed through (/opt/homebrew/opt/expat/lib); nothing else from this shell reaches the parser" in lines
    assert sandbox.CHILD.name == "launch_demo_child.py" and sandbox.CHILD.parent != ROOT / "scripts"
    assert child_env(tmp_path, lax) == {"LANG": "C.UTF-8", "DYLD_LIBRARY_PATH": "/opt/homebrew/opt/expat/lib"}, "one variable, not DYLD_INSERT_LIBRARIES, keys or HOME"
    v, rel = sandbox.inspect(CSV, lax)
    assert v.ok and rel is not None, "the parser runs through the launcher"
    assert any("all applied" in l for l in demo.limit_report(env={**os.environ})), "the limit probe runs with the same environment"


def test_with_the_switch_but_no_dyld_library_path_nothing_is_passed(tmp_path, monkeypatch):
    monkeypatch.delenv("DYLD_LIBRARY_PATH", raising=False); monkeypatch.setenv("GEMINI_API_KEY", "not-a-real-key")
    lines = demo.prepare_machine({**os.environ}, platform="darwin", euid=501)
    assert sandbox.CHILD == demo.DEMO_CHILD and not any("DYLD_LIBRARY_PATH" in l for l in lines)
    assert child_env(tmp_path, dataclasses.replace(sandbox.DEFAULT, require_network_isolation=False)) == {"LANG": "C.UTF-8"}


# ============================================================================================ a symlinked TMPDIR (macOS: /var -> /private/var), switch only
@pytest.fixture
def symlinked_tmp(tmp_path):
    real = tmp_path / "private" / "var" / "folders" / "T"; real.mkdir(parents=True)
    link = tmp_path / "var"; link.symlink_to(tmp_path / "private" / "var")        # like macOS: /var is a symlink to /private/var
    for d in (tmp_path, tmp_path / "private", tmp_path / "private" / "var", tmp_path / "private" / "var" / "folders", real): os.chmod(d, 0o755)
    return link / "folders" / "T", real


def test_the_workdir_is_resolved_only_where_a_symlink_is_in_the_way(symlinked_tmp):
    through_link, real = symlinked_tmp
    w = through_link / "mda-demo-x"; w.mkdir()
    got, line = demo.resolve_workdir(w)
    assert got == real / "mda-demo-x" and line == f"demo workdir: {w} resolved to {real / 'mda-demo-x'} (a symlink in the path; the object store refuses those)"
    assert demo.resolve_workdir(real / "mda-demo-x") == (real / "mda-demo-x", None), "nothing to say when the path is already real"


def test_the_object_store_still_refuses_a_symlinked_root_and_accepts_the_resolved_one(symlinked_tmp):
    from mdb.store import LocalObjectStore, StoreError
    through_link, real = symlinked_tmp
    with pytest.raises(StoreError, match="symlink"): LocalObjectStore(through_link / "store").put(seed_tenant(), uuid.uuid4(), b"x")
    assert (ROOT / "src/mdb/store.py").read_text().count("O_NOFOLLOW") >= 1, "the store's check is unchanged"
    LocalObjectStore(demo.resolve_workdir(through_link)[0] / "store").put(seed_tenant(), uuid.uuid4(), b"x")


def seed_tenant():
    from mdb import seed
    return seed.tenant_id("alder")


def test_with_a_symlinked_tmpdir_the_demo_fails_as_before_without_the_switch_and_runs_with_it(symlinked_tmp):
    through_link, real = symlinked_tmp
    runs = {}
    for mode in ("", "1"):
        env = {k: v for k, v in os.environ.items() if k not in ("MDA_DEMO_CONTACT_EMAIL", "MDA_DEMO_NO_NETNS", "MDA_PG_TMP")}
        env["TMPDIR"] = str(through_link)
        env["MDA_PG_TMP"] = "/tmp"           # the cluster outside pytest's private tmp (as root the server runs as 'postgres'); the store stays under TMPDIR
        if mode: env["MDA_DEMO_NO_NETNS"] = mode
        runs[mode] = subprocess.run([sys.executable, str(ROOT / "scripts/demo.py"), "--check", "--port", "8795"], capture_output=True, text=True, env=env, cwd=ROOT, timeout=900)
    off, on = runs[""], runs["1"]
    assert off.returncode != 0 and "object store root path contains a symlink" in off.stderr, "without the switch: exactly today's behaviour (the store refuses)"
    assert "resolved to" not in off.stdout
    assert on.returncode == 0, on.stdout[-600:] + on.stderr[-600:]
    assert re.search(r"demo workdir: \S+/var/folders/T/mda-demo-\S+ resolved to \S+/private/var/folders/T/mda-demo-\S+", on.stdout), on.stdout[:800]
    assert json.loads(on.stdout[on.stdout.index("{"):])["ok"] is True
