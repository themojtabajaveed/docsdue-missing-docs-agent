"""DEMO ONLY: the parser sandbox child for a developer machine (scripts/demo.py uses it only when MDA_DEMO_NO_NETNS=1; nothing in src/ knows it).

It runs the real child (src/intake/_child.py) unchanged, except that a resource limit the machine cannot apply does not stop it:
  * a limit above the machine's hard maximum is lowered to that maximum;
  * a limit the OS refuses outright (macOS refuses RLIMIT_AS below the process's already-reserved address space) is tried as a soft limit, and
    if that is refused too it is left unenforced.
Every such change is reported by `--probe` (which applies the same limits in a throwaway process and prints what happened), and the demo prints
each line, so the evidence says exactly which limits did not hold on this machine.

  python -I demo_sandbox_child.py CONFIG_JSON           as the sandbox child (untrusted bytes on stdin), exactly like _child.py
  python -I demo_sandbox_child.py --probe CONFIG_JSON   apply the limits, print a JSON list of what was lowered or not enforced, and exit"""
import json, pathlib, resource, runpy, sys

REAL = pathlib.Path(__file__).resolve().parents[1] / "src" / "intake" / "_child.py"
NAMES = {resource.RLIMIT_AS: "RLIMIT_AS (memory)", resource.RLIMIT_CPU: "RLIMIT_CPU (CPU seconds)", resource.RLIMIT_FSIZE: "RLIMIT_FSIZE (file size)",
         resource.RLIMIT_CORE: "RLIMIT_CORE (core dumps)", resource.RLIMIT_NOFILE: "RLIMIT_NOFILE (open files)"}


def _fmt(v): return "unlimited" if v == resource.RLIM_INFINITY else str(v)


def soften(notes: list) -> None:
    strict = resource.setrlimit

    def setrlimit(kind, value):
        soft, hard = value
        name = NAMES.get(kind, str(kind))
        _, max_hard = resource.getrlimit(kind)
        if max_hard != resource.RLIM_INFINITY and hard > max_hard:
            hard, soft = max_hard, min(soft, max_hard)
            notes.append(f"{name}: lowered from {_fmt(value[1])} to this machine's maximum {_fmt(max_hard)}")
        try: strict(kind, (soft, hard)); return
        except (ValueError, OSError) as e: first = e
        try:
            strict(kind, (soft, max_hard))
            notes.append(f"{name}: enforced as a soft limit only ({_fmt(soft)}; the hard limit stays {_fmt(max_hard)}): {first}"); return
        except (ValueError, OSError): pass
        notes.append(f"{name}: NOT ENFORCED on this machine (asked for {_fmt(value[0])}): {type(first).__name__}: {first}")

    resource.setrlimit = setrlimit


def main():
    probe = len(sys.argv) == 3 and sys.argv[1] == "--probe"
    if probe: sys.argv = [str(REAL), sys.argv[2]]
    notes = []
    soften(notes)
    if probe:
        g = runpy.run_path(str(REAL), run_name="mda_sandbox_child_probe")
        g["_limit_and_unshare"](json.loads(sys.argv[1]))
        sys.stdout.write(json.dumps(notes)); sys.stdout.flush()
        return
    sys.argv[0] = str(REAL)
    runpy.run_path(str(REAL), run_name="__main__")


if __name__ == "__main__":
    main()
