"""Sync pipeline outputs (outputs/*.json) to Supabase through its REST API (PostgREST). Backend only.
  export SUPABASE_URL='https://<ref>.supabase.co'
  export SUPABASE_SERVICE_ROLE_KEY='...'     # bypasses RLS: never put in a browser/app, never commit
  python src/db_sync.py
Upserts clients and checklist results, and appends one audit_log row per run. Never touches the anon key."""
import os, sys, json, pathlib, httpx
ROOT = pathlib.Path(__file__).resolve().parents[1]

def sync(outputs, url=None, key=None, client=None):
    url = (url or os.environ.get("SUPABASE_URL") or "").rstrip("/"); key = key or os.environ.get("SUPABASE_SERVICE_ROLE_KEY")
    if not url or not key: raise SystemExit("SUPABASE_URL and SUPABASE_SERVICE_ROLE_KEY must be set")
    h = {"apikey": key, "Authorization": f"Bearer {key}", "Content-Type": "application/json"}; http = client or httpx; n = 0
    for o in outputs:
        r = http.post(f"{url}/rest/v1/clients?on_conflict=external_id", headers={**h, "Prefer": "resolution=merge-duplicates,return=representation"},
                      json=[dict(external_id=o["client_id"], name=o["name"], client_type=o["client_type"], is_synthetic=bool(o.get("synthetic", True)))], timeout=30)
        r.raise_for_status(); cid = r.json()[0]["id"]
        rows = [dict(client_id=cid, rule_id=c["rule"], status=c["status"], detail=c["detail"], severity=c["severity"], source=c["source"]) for c in o["checklist"]]
        r = http.post(f"{url}/rest/v1/checklist_results?on_conflict=client_id,rule_id", headers={**h, "Prefer": "resolution=merge-duplicates"}, json=rows, timeout=30); r.raise_for_status()
        r = http.post(f"{url}/rest/v1/audit_log", headers=h, json=[dict(actor="system", action="pipeline_synced", client_id=cid,
                      payload=dict(provider=o["provider"], chase_status=o["chase_status"], failovers=len(o.get("failovers", []))))], timeout=30); r.raise_for_status(); n += 1
    return n

if __name__ == "__main__":
    outs = [json.loads(p.read_text()) for p in sorted((ROOT / "outputs").glob("*.json"))] or sys.exit("no outputs/ yet: run src/pipeline.py first")
    print("synced", sync(outs), "clients")
