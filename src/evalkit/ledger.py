"""Held-out ledger: a held-out manifest is scored once per (manifest hash, provider spec, prompt hash).
A repeat is allowed only with a written reason, which is recorded. This is a speed bump against tuning on the release set, not a lock: the file is
committed, so a quiet repeat shows up in review."""
import datetime as dt, json, pathlib
from . import ROOT

LEDGER = ROOT / "evals" / "m1" / "heldout_ledger.json"


def load(path=LEDGER):
    p = pathlib.Path(path)
    return json.loads(p.read_text())["entries"] if p.exists() else []


def previous(entries, content_sha256, spec, prompt_sha256):
    return [e for e in entries if (e["content_sha256"], e["provider_spec"], e["prompt_sha256"]) == (content_sha256, spec, prompt_sha256)]


def check(path, content_sha256, spec, prompt_sha256, repeat_reason, deterministic_offline):
    prev = previous(load(path), content_sha256, spec, prompt_sha256)
    if prev and not repeat_reason and not deterministic_offline:
        raise SystemExit(f"held-out set already scored for this provider/prompt (run {prev[-1]['run_id']}). Re-scoring a release set is how it stops being a release set; "
                         "pass --repeat-reason '<why>' if this is a genuine repeat. The reason is recorded in the ledger.")
    return prev


def record(path, entry):
    p = pathlib.Path(path); entries = [e for e in load(p) if e["run_id"] != entry["run_id"]]      # same run id = same run regenerated (fixed-id evidence runs), not a new look
    entries.append(entry); p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps({"entries": entries}, indent=1, sort_keys=True) + "\n")


def entry(run_id, content_sha256, spec, model_ids, prompt_sha256, kind, repeat_reason, prev, headline):
    return dict(run_id=run_id, created_utc=dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"), content_sha256=content_sha256, provider_spec=spec, model_ids=model_ids,
                prompt_sha256=prompt_sha256, kind=kind, repeat_reason=repeat_reason, repeat_of=[e["run_id"] for e in prev], headline=headline)
