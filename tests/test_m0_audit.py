"""Failure-path tests for the M0 baseline runner (scripts/m0_audit.py). Fully deterministic: no subprocess for the steps, no network,
no clock, nothing written outside tmp_path. A fake `run` stands in for each step so exactly one can be made to fail.
Run: python -m pytest tests/test_m0_audit.py -q"""
import importlib.util, json, pathlib, shutil, types
import pytest

ROOT = pathlib.Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("m0_audit", ROOT / "scripts" / "m0_audit.py")
m0 = importlib.util.module_from_spec(spec); spec.loader.exec_module(m0)

PASSING_JUNIT = '<testsuites><testsuite tests="1"><testcase classname="t" name="ok"/></testsuite></testsuites>'
FAILING_JUNIT = '<testsuites><testsuite tests="1"><testcase classname="t" name="bad"><failure message="boom"/></testcase></testsuite></testsuites>'

STEPS = {                         # label -> substring that identifies the step's command line
    "make_report": "make_report.py",
    "pytest": "-m pytest tests",
    "eval_clean": "run_eval.py --set clean",
    "eval_evalset": "run_eval.py --set evalset",
    "engine_cli": "src/checklist/engine.py",
}


@pytest.fixture
def harness(tmp_path, monkeypatch):
    out = tmp_path / "out"
    monkeypatch.setattr(m0, "OUT", out)
    monkeypatch.setattr(m0, "can_isolate_network", lambda: False)

    def stage():
        d = tmp_path / "copy"; shutil.rmtree(d, ignore_errors=True); (d / "evals").mkdir(parents=True)
        for f in ("report_clean_text_regex_baseline_v2.json", "report_evalset_text_regex_baseline_v2.json", "REPORT.md"):
            shutil.copy2(ROOT / "evals" / f, d / "evals" / f)
        return d
    monkeypatch.setattr(m0, "stage_copy", stage)

    def install(fail=None, junit_for_pytest=True):
        calls = []
        def fake_run(cmd, cwd, env, isolate, log_name):
            line = " ".join(map(str, cmd)); calls.append(line)
            rc = 1 if fail and STEPS[fail] in line else 0
            if STEPS["pytest"] in line and junit_for_pytest:
                out.mkdir(parents=True, exist_ok=True)
                (out / "baseline_junit.xml").write_text(FAILING_JUNIT if rc else PASSING_JUNIT)
            return dict(command=line, exit_code=rc, seconds=0.0, log=log_name), types.SimpleNamespace(returncode=rc, stdout="", stderr="")
        monkeypatch.setattr(m0, "run", fake_run)
        return calls
    install.out = out
    return install


def run_baseline():
    try:
        m0.cmd_baseline(None)
    except SystemExit as e:
        return e.code
    return 0


def result(out): return json.loads((out / "baseline.json").read_text())


def test_all_steps_green_is_ok(harness):
    calls = harness()
    assert run_baseline() == 0
    r = result(harness.out)
    assert r["ok"] is True and r["failed_steps"] == [] and len(r["steps"]) == len(STEPS) and len(calls) == len(STEPS)


@pytest.mark.parametrize("step", sorted(STEPS))
def test_any_single_failing_step_fails_the_baseline(harness, step):
    """The M0 review finding: make_report.py's exit code used to be recorded but ignored. Every step must be able to turn the baseline red."""
    harness(fail=step)
    assert run_baseline() == 1, f"baseline stayed green although '{step}' exited 1"
    r = result(harness.out)
    assert r["ok"] is False
    assert len(r["failed_steps"]) == 1 and STEPS[step] in r["failed_steps"][0], r["failed_steps"]


def test_missing_junit_cannot_pass_even_if_every_exit_code_is_zero(harness):
    harness(junit_for_pytest=False)
    harness.out.mkdir(parents=True, exist_ok=True)
    (harness.out / "baseline_junit.xml").write_text(PASSING_JUNIT)      # stale file from an earlier green run
    assert run_baseline() == 1
    r = result(harness.out)
    assert r["ok"] is False and r["tests"].get("junit_missing_or_unreadable") is True


@pytest.mark.parametrize("steps,counts,expected", [
    ([dict(exit_code=0, command="a")], dict(tests=3, failed=0, errors=0), True),
    ([dict(exit_code=0, command="a"), dict(exit_code=2, command="b")], dict(tests=3, failed=0, errors=0), False),
    ([dict(exit_code=0, command="a")], dict(tests=0, failed=0, errors=0), False),
    ([dict(exit_code=0, command="a")], dict(tests=3, failed=1, errors=0), False),
    ([dict(exit_code=0, command="a")], dict(tests=3, failed=0, errors=1), False),
    ([], dict(tests=3, failed=0, errors=0), False),
])
def test_baseline_ok_truth_table(steps, counts, expected):
    assert m0.baseline_ok(steps, counts) is expected
