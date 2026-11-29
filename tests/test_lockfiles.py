"""Supply chain and source hygiene (offline; part of the baseline). The runtime requirements are pinned with hashes in requirements.lock, at
the same versions as the tested development lock, so an install for running the app cannot drift from what the tests ran on; and no source
file contains invisible or bidirectional-override characters (the "Trojan Source" class of hidden code), which belong in escapes."""
import pathlib, re
ROOT = pathlib.Path(__file__).resolve().parents[1]
PIN = re.compile(r"^([A-Za-z0-9_.\-]+)==([^\s\\]+)", re.M)
INVISIBLE = re.compile("[\u200b-\u200f\u202a-\u202e\u2060-\u2064\u2066-\u2069\ufeff]")


def pins(path):
    text = (ROOT / path).read_text()
    blocks = re.split(r"\n(?=[A-Za-z0-9_.\-]+==)", text)
    out = {}
    for b in blocks:
        m = PIN.match(b.strip())
        if m: out[m.group(1).lower().replace("_", "-")] = (m.group(2), b.count("--hash=sha256:"))
    return out


def test_the_runtime_lock_pins_every_requirement_with_hashes_at_the_tested_versions():
    lock, dev = pins("requirements.lock"), pins("requirements-dev.lock")
    wanted = {re.split(r"[\[<>=;\s]", l.strip())[0].lower().replace("_", "-") for l in (ROOT / "requirements.txt").read_text().splitlines()
              if l.strip() and not l.startswith("#")}
    assert wanted <= set(lock), f"not pinned in requirements.lock: {sorted(wanted - set(lock))}"
    assert all(n >= 1 for _, n in lock.values()), [k for k, (_, n) in lock.items() if n < 1]
    drift = {k: (v, dev[k][0]) for k, (v, _) in lock.items() if k in dev and dev[k][0] != v}
    assert not drift and set(lock) <= set(dev), (drift, sorted(set(lock) - set(dev)))


def test_no_source_file_hides_invisible_or_bidirectional_characters():
    files = [p for d in ("src", "scripts", "tests", "db") for p in (ROOT / d).rglob("*") if p.suffix in (".py", ".js", ".sql", ".html", ".css", ".yaml", ".yml")]
    bad = [str(p.relative_to(ROOT)) for p in files if INVISIBLE.search(p.read_text(errors="ignore"))]
    assert files and not bad, f"write these as escapes (e.g. \\u200b): {bad}"
