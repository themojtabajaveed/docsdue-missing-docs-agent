"""Human approval step. Usage: python src/approve.py <client_id> --user <name> [--reject]
Reads outputs/<id>.json, records approval in the audit trail and writes outbox/<id>.json (READY_FOR_HUMAN_SEND). Never sends."""
import argparse, json, pathlib, sys, datetime as dt
ROOT = pathlib.Path(__file__).resolve().parents[1]; sys.path.insert(0, str(ROOT / "src" / "chase")); import chase
ap = argparse.ArgumentParser(); ap.add_argument("client_id"); ap.add_argument("--user", required=True); ap.add_argument("--reject", action="store_true"); a = ap.parse_args()
o = json.loads((ROOT / "outputs" / f"{a.client_id}.json").read_text()); d = o["chase_draft"]
if not d: sys.exit("nothing to approve")
c = chase.create(a.client_id, d)
if a.reject: chase.reject(c, a.user); print("rejected")
else:
    out = chase.approve(c, a.user); (ROOT / "outbox").mkdir(exist_ok=True)
    (ROOT / "outbox" / f"{a.client_id}.json").write_text(json.dumps(dict(outbox=out, reminders=c.reminders, audit=c.audit), indent=2)); print("approved ->", out["state"])
