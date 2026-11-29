"""Build the public demo's fixed dataset (M10): run the M9 dense demo (20 fictional VAT jobs through the real intake and extraction workers, with
the fake scanner and the loopback fake model) on a throwaway PostgreSQL 16, then record the exact GET answers the review screen needs into
src/public/demo_snapshot/ (index.json plus page-preview PNGs). The public app serves those answers read-only: no database, no model, no cost.

  python scripts/build_demo_snapshot.py            (or: make demo-snapshot)

Everything recorded is synthetic. The recording is scanned for tokens and keys before it is written; the build fails if any appears. The ages in
the queue are frozen at build time, so the dataset carries its build date and the public screen shows it."""
import datetime as dt, json, pathlib, re, shutil, sys, tempfile
ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "src"), str(ROOT / "tests"), str(ROOT / "scripts")]
OUT = ROOT / "tests" / "fixtures" / "m10_demo_snapshot"           # the M10 dense demo, kept as the review screen's test dataset; the live demo is
                                                                  # the sample cases (scripts/build_sample_demo.py)
SECRET = re.compile(r"eyJ[A-Za-z0-9_\-]{10,}\.|AIza[0-9A-Za-z_\-]{20,}|sk-[A-Za-z0-9_\-]{20,}|gsk_[A-Za-z0-9]{20,}|-----BEGIN [A-Z ]*PRIVATE KEY-----|Bearer\s+[A-Za-z0-9]")
VISITOR_ID = "00000000-0000-4000-8000-00000000d3e0"


def record(api, T, hdr) -> tuple[dict, dict]:
    responses, files = {}, {}

    def get(path, binary=False):
        r = api.get(f"/v1/tenants/{T}{path}", headers=hdr)
        key = f"/v1/tenants/{T}{path.split('?')[0]}"
        if binary and r.status_code == 200:
            name = "previews/" + re.sub(r"[^0-9a-f-]", "", path.split("/")[2]) + "-1.png"
            files[name] = r.content
            responses[key] = {"status": 200, "file": name, "type": r.headers["content-type"].split(";")[0]}
        else:
            responses[key] = {"status": r.status_code, "json": r.json()}
        return r.json() if not binary and r.status_code == 200 else None

    q = get("/queue")
    get("/clients?limit=200")
    docs = set()
    for row in q["items"]:
        jid = row["id"]
        get(f"/jobs/{jid}"); get(f"/jobs/{jid}/timeline")
        c = get(f"/jobs/{jid}/requirements")
        for it in (c or {}).get("items", []):
            docs |= {x["document"] for x in it.get("candidates") or []} | {x["document"] for x in it.get("evidence") or [] if x.get("document")}
        for k in ("still_being_read", "could_not_be_read"): docs |= set(((c or {}).get("documents") or {}).get(k, []))
        if row["exception"].get("document"): docs.add(row["exception"]["document"])
        for d in (get(f"/jobs/{jid}/drafts") or {}).get("items", []):
            get(f"/drafts/{d['id']}"); get(f"/drafts/{d['id']}/proof-chain")
    for uid in sorted(docs):
        get(f"/documents/{uid}/extraction"); get(f"/uploads/{uid}"); get(f"/uploads/{uid}/previews/1", binary=True)
    return responses, files


def main() -> int:
    import demo
    from mdb import seed
    import mda_support as M
    work = pathlib.Path(tempfile.mkdtemp(prefix="mda-snapshot-"))
    c = env = None
    try:
        off = demo.no_netns()
        if off: work, _ = demo.resolve_workdir(work)
        c, env, jobs = demo.build(work, off, dense=True)
        T = seed.tenant_id("alder")
        api = env.client()
        responses, files = record(api, T, M.bearer(seed.user_id("alder", "reviewer")))
        practice = next(m["tenant_name"] for m in api.get("/v1/me", headers=M.bearer(seed.user_id("alder", "reviewer"))).json()["memberships"] if m["tenant_id"] == str(T))
    finally:
        try:
            if env: env.close()
        finally:
            if c: c.destroy()
            shutil.rmtree(work, ignore_errors=True)
    me = {"user": {"id": VISITOR_ID, "kind": "staff", "email": None, "display_name": "Demo visitor"}, "mfa": False, "demo": True,
          "memberships": [{"tenant_id": str(T), "tenant_name": practice, "role": "read_only", "mfa_required": False}], "session_expires_at": None}
    index = {"format": 1, "built_at": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"), "tenant_id": str(T), "jobs": len(jobs),
             "note": "Synthetic data recorded from the M9 dense demo. Read-only; nothing here is real.", "me": me, "responses": responses}
    text = json.dumps(index, indent=None, sort_keys=True, separators=(",", ":"))
    hit = SECRET.search(text)
    if hit: print(f"REFUSED: something that looks like a token or key is in the recording (at offset {hit.start()})", file=sys.stderr); return 2
    if OUT.exists(): shutil.rmtree(OUT)
    (OUT / "previews").mkdir(parents=True)
    (OUT / "index.json").write_text(text + "\n")
    for name, data in files.items(): (OUT / name).write_bytes(data)
    size = sum(p.stat().st_size for p in OUT.rglob("*") if p.is_file())
    print(json.dumps({"ok": True, "jobs": len(jobs), "responses": len(responses), "previews": len(files), "bytes": size, "built_at": index["built_at"]}))
    return 0


if __name__ == "__main__": sys.exit(main())
