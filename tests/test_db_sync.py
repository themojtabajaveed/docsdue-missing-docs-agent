import sys, json, pathlib
ROOT = pathlib.Path(__file__).resolve().parents[1]; sys.path.insert(0, str(ROOT / "src")); import db_sync, pipeline
class R:
    def __init__(s, b=None): s._b = b
    def raise_for_status(s): pass
    def json(s): return s._b
class Fake:
    def __init__(s): s.calls = []
    def post(s, url, headers=None, json=None, timeout=None): s.calls.append((url, headers, json)); return R([{"id": "uuid-1"}])
def test_sync_uses_upserts_and_service_key_only_in_headers():
    o = pipeline.process(ROOT / "data/synthetic_clients/vat02"); f = Fake(); assert db_sync.sync([o], "https://x.supabase.co", "SERVICEKEY", f) == 1
    urls = [c[0] for c in f.calls]
    assert "on_conflict=external_id" in urls[0] and "on_conflict=client_id,rule_id" in urls[1] and urls[2].endswith("/audit_log")
    assert all("SERVICEKEY" not in u for u in urls) and f.calls[1][2][0]["client_id"] == "uuid-1" and len(f.calls[1][2]) == len(o["checklist"])
def test_schema_has_rls_and_idempotence():
    s = (ROOT / "db_schema.sql").read_text()
    assert s.count("enable row level security") == 6 and "create table clients" not in s and "external_id text unique" in s
if __name__ == "__main__": test_sync_uses_upserts_and_service_key_only_in_headers(); test_schema_has_rls_and_idempotence(); print("ok db sync")
