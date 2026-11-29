"""Build the hands-on sample demo's dataset (docsdue/sample-only-hands-on): every case scripts/sample_cases.py can build from the manifest, put
into a throwaway PostgreSQL 16 exactly as its fixture says, then the real API's GET answers recorded into src/public/demo_snapshot/ (as
scripts/build_demo_snapshot.py does for the dense demo). The public app serves those answers read-only: no database, no model, no cost.

  python scripts/build_sample_demo.py        (or: make sample-demo)

How a case goes in:
  - its client and job, the checklist template and the job's facts through the API, as a person would set them up;
  - its documents as database rows that say exactly what the fixture says: the upload's state and file name, the reading's state and document
    type, each field's status, date, alternatives and text. They are written directly (as the operator, with the intake triggers off for these
    inserts only, in this throwaway database), because a fixture states a reading's outcome, not the file that produced it;
  - its evidence links and decisions through the API, in the fixture's order and with the fixture's reasons, so the API's own rules apply.
The checklist on every screen is then the real engine's answer (src/requirements), worked out by the real API from those rows. The build
checks each recorded checklist against the engine's own result for the fixture (scripts/sample_cases.py Case.expected) and stops on any
difference. The recording is scanned for tokens and keys before it is written. Nothing here is real: every client, document and reason is
the fixtures' synthetic data."""
import datetime as dt, hashlib, json, pathlib, re, shutil, sys, tempfile, uuid
ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "src"), str(ROOT / "tests"), str(ROOT / "scripts")]
OUT = ROOT / "src" / "public" / "demo_snapshot"
NS = uuid.UUID("6f1c3a52-5d0e-4c3e-9a7e-2b8d6c0f4e11")                       # deterministic ids: the same case gets the same ids on every build
SCANNER = "FakeAV 1/1"                                                       # the test scanner the local demo uses (tests/mda_support.py)
UPLOAD_TYPE = "application/pdf"


def sid(*parts) -> str: return str(uuid.uuid5(NS, "/".join(parts)))


REASON = "Sample decision made in the demo (what a visitor types stays in their browser tab)"


def contact(name: str) -> str:
    """A made-up address on the reserved .example.test domain (RFC 2606/6761): it cannot receive mail. Agreed for the demo only."""
    return "accounts@" + re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-") + ".example.test"


def offered(row: dict, req: dict) -> list[dict]:
    """The steps the evidence screen offers for this job's current finding, as app.js findingCard builds them (the same item and document,
    the same verbs). A step that needs a value the visitor types (a corrected date or name, a list of account names) is not offered."""
    exc, items = row["exception"], req["items"]
    item = (next((i for i in items if i["key"] == exc["item"]), None) or next((i for i in items if i.get("candidates")), None)
            or next((i for i in items if i["state"] in ("missing", "unclear")), None) or (items[0] if items else None))
    if not item: return []
    cands = item.get("candidates") or []
    cand = next((x for x in cands if x["document"] == exc["document"]), None) or (cands[0] if cands else None)
    waive = [] if item.get("decision") or item["state"] == "complete" else [
        {"op": "decision", "item": item["key"], "action": "waive", "label": "Waive item"},
        {"op": "decision", "item": item["key"], "action": "not_applicable", "label": "Not applicable"}]
    out = []
    if cand:
        if not [p for p in cand["problems"] if p != "awaiting_review"]:
            out += [{"op": "link", "item": item["key"], "document": cand["document"], "action": "reject", "label": "Reject document"},
                    {"op": "link", "item": item["key"], "document": cand["document"], "action": "accept", "label": "Accept document"}]
        else:
            if "outside_period" not in cand["problems"]:
                out.append({"op": "link", "item": item["key"], "document": cand["document"], "action": "accept", "label": "Accept anyway"})
            out.append({"op": "link", "item": item["key"], "document": cand["document"], "action": "reject", "label": "Confirm and exclude document"})
    else:
        q = item.get("question") and next((x for x in req.get("questions") or [] if x["fact"] == item["question"]["fact"]), None)
        if q and q["type"] == "boolean": out += [{"op": "fact", "key": q["fact"], "value": v, "label": "Answer: " + ("yes" if v else "no")} for v in (True, False)]
        elif q and q["type"] == "choice": out += [{"op": "fact", "key": q["fact"], "value": o, "label": "Answer: " + o.replace("_", " ")} for o in q["options"]]
        if exc["code"] == "unreadable_document" and exc["document"]: out.append({"op": "retry", "document": exc["document"], "label": "Retry reading"})
    return out + waive


def period_name(start: dt.date, end: dt.date) -> str:
    m = lambda d: d.strftime("%b")
    return f"VAT {m(start)}–{m(end)} {end.year}" if start.year == end.year else f"VAT {m(start)} {start.year}–{m(end)} {end.year}"


class Builder:
    def __init__(self, env, T, admin, reviewer):
        import mda_support as M
        self.env, self.T, self.api = env, T, env.client()
        self.H = {"admin": M.bearer(admin), "reviewer": M.bearer(reviewer)}
        self.reviewer, self.templates = reviewer, {}
        self.vat = next(t["id"] for t in self.ok(self.api.get(f"/v1/tenants/{T}/requirement-templates", headers=self.H["reviewer"]), 200)["items"]
                        if t["builtin"] and t["key"] == "vat_quarterly")

    def ok(self, r, code):
        if r.status_code != code: raise RuntimeError(f"{r.request.method} {r.request.url.path}: {r.status_code} {r.text[:300]}")
        return r.json()

    def call(self, method, path, body=None, who="reviewer", code=200):
        return self.ok(self.api.request(method, f"/v1/tenants/{self.T}{path}", headers=self.H[who], json=body), code)

    def version(self, jid): return self.call("GET", f"/jobs/{jid}/requirements")["checklist_version"]

    def seed(self, case, tag="base") -> dict:
        """One case as a fresh job. tag names the copy (each hands-on branch is a separate copy of the same case). Returns its ids."""
        cid = self.call("POST", "/clients", {"name": case.client, "contact_email": contact(case.client)}, code=201)["id"]
        jid = self.call("POST", "/jobs", {"client_id": cid, "title": f"{case.id} {case.row['scenario']} - {case.client}",
                                          "period_start": case.period.start.isoformat(), "period_end": case.period.end.isoformat(), "status": "open"}, code=201)["id"]
        self.call("PUT", f"/jobs/{jid}/checklist", {"template_id": self.vat})
        for k, v in case.facts.items():
            self.call("POST", f"/jobs/{jid}/requirements/facts", {"key": k, "value": v, "checklist_version": self.version(jid)})
        docs = {d.id: str(uuid.uuid4()) for d in case.docs}
        self.documents(case, jid, docs)
        refused = []
        steps = sorted([("link", l.seq, l) for l in case.links] + [("decision", d.seq, d) for d in case.decisions], key=lambda x: x[1])
        for kind, _, x in steps:
            if kind == "link":
                self.call("POST", f"/jobs/{jid}/requirements/links", {"item_key": x.item, "upload_id": docs[x.document], "action": x.action, "reason": x.reason,
                                                                       "checklist_version": self.version(jid)})
            else:
                r = self.api.post(f"/v1/tenants/{self.T}/jobs/{jid}/requirements/decisions", headers=self.H["reviewer"],
                                  json={"item_key": x.item, "action": x.action, "reason": x.reason, "checklist_version": self.version(jid)})
                if r.status_code == 422 and r.json().get("error") == "nothing_accepted":
                    # the fixture was written for both policies; with a person accepting (the default) the API refuses to confirm a set that has
                    # nothing accepted yet. That refusal is the product's behaviour, so it is recorded with the case, not worked around.
                    refused.append({"item": x.item, "action": x.action, "error": "nothing_accepted", "message": r.json().get("message")})
                else: self.ok(r, 200)
        if case.template.sha256 != case.decided_on.sha256:                  # the rule-update case: decisions made, then the checklist's rule changes
            if case.template.sha256 not in self.templates:                   # one practice copy of the changed rule, used by every copy of the case
                self.templates[case.template.sha256] = self.call("POST", "/requirement-templates", {"content": case.template.content}, who="admin", code=201)["id"]
            t2 = self.templates[case.template.sha256]
            k = self.call("GET", f"/jobs/{jid}/requirements")
            self.call("PUT", f"/jobs/{jid}/checklist", {"template_id": t2, "version": k["checklist"]["version"]})
        return {"client": cid, "job": jid, "docs": docs, "refused": refused}

    def step(self, ids: dict, jid: str, st: dict):
        """Apply one step to a job copy through the API. Returns (status, json). ids maps the case's recorded document ids to this copy's."""
        T, H = self.T, self.H["reviewer"]
        if st["op"] == "draft":
            r = self.api.post(f"/v1/tenants/{T}/jobs/{jid}/drafts", headers=H, json={"checklist_version": self.version(jid)})
        elif st["op"] == "approve":
            d = self.call("GET", f"/jobs/{jid}/drafts")["items"][0]
            r = self.api.post(f"/v1/tenants/{T}/drafts/{d['id']}/approvals", headers=H, json={"message_sha256": d["message_sha256"], "checklist_version": d["checklist_version"]})
        elif st["op"] == "retry":
            r = self.api.post(f"/v1/tenants/{T}/documents/{ids[st['document']]}/extraction/retry", headers=H)
        elif st["op"] == "link":
            r = self.api.post(f"/v1/tenants/{T}/jobs/{jid}/requirements/links", headers=H, json={"item_key": st["item"], "upload_id": ids[st["document"]], "action": st["action"],
                                                                                                 "reason": REASON, "checklist_version": self.version(jid)})
        elif st["op"] == "decision":
            r = self.api.post(f"/v1/tenants/{T}/jobs/{jid}/requirements/decisions", headers=H, json={"item_key": st["item"], "action": st["action"], "reason": REASON,
                                                                                                     "checklist_version": self.version(jid)})
        else:
            r = self.api.post(f"/v1/tenants/{T}/jobs/{jid}/requirements/facts", headers=H, json={"key": st["key"], "value": st["value"], "checklist_version": self.version(jid)})
        if r.status_code >= 500: raise RuntimeError(f"{st}: the API failed ({r.status_code}) {r.text[:200]}")
        return r.status_code, r.json()

    def job_answers(self, jid: str, docs=()) -> dict:
        """Every GET answer the screens need for one job, keyed by the path after /v1/tenants/{T}, plus its queue row."""
        out = {}
        def get(path):
            r = self.api.get(f"/v1/tenants/{self.T}{path}", headers=self.H["reviewer"]); out[path] = {"status": r.status_code, "json": r.json()}; return r.json()
        get(f"/jobs/{jid}"); get(f"/jobs/{jid}/timeline"); get(f"/jobs/{jid}/requirements")
        for d in (get(f"/jobs/{jid}/drafts") or {}).get("items", []):
            get(f"/drafts/{d['id']}"); get(f"/drafts/{d['id']}/proof-chain")
        for uid in docs: get(f"/documents/{uid}/extraction"); get(f"/uploads/{uid}")
        row = next(x for x in self.call("GET", "/queue")["items"] if x["id"] == jid)
        out["/queue-row"] = {"status": 200, "json": row}
        return out

    def documents(self, case, jid, ids):
        """The fixture's documents as the rows the engine reads (src/requirements/store.py gather), written as the operator."""
        if not case.docs: return
        from extraction import prompt
        a = self.env.admin()
        try:
            with a.cursor() as cur:
                cur.execute("SET session_replication_role = replica")          # this transaction only: the intake triggers would refuse a stated outcome
                cur.execute("SELECT id FROM mda.model_configs ORDER BY created_at LIMIT 1"); cfg = cur.fetchone()[0]
                now, who, T, cfg = dt.datetime.now(dt.timezone.utc), str(self.reviewer), str(self.T), str(cfg)
                for d in case.docs:
                    uid = ids[d.id]; sha = hashlib.sha256(f"{case.id}/{jid}/{d.id}".encode()).hexdigest()
                    obj = str(uuid.uuid4()) if d.upload_state == "clean" else None
                    if obj:
                        cur.execute("""INSERT INTO mda.storage_objects (id, tenant_id, job_id, object_key, filename, content_type, size_bytes, sha256, created_at, created_by, updated_at, updated_by)
                                       VALUES (%s,%s,%s,%s,%s,%s,0,%s,%s,%s,%s,%s)""", (obj, T, jid, f"{T}/{obj}", d.filename, UPLOAD_TYPE, sha, now, who, now, who))
                    clean = d.upload_state == "clean"
                    cur.execute("""INSERT INTO mda.uploads (id, tenant_id, job_id, filename, declared_content_type, size_bytes, sha256, quarantine_key, state, reason,
                                   detected_type, pages, scan_engine, duplicate_of, released_object_id, decided_at, created_at, created_by, updated_at, updated_by)
                                   VALUES (%s,%s,%s,%s,%s,1,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
                                (uid, T, jid, d.filename, UPLOAD_TYPE, sha, f"{T}/{uid}", d.upload_state,
                                 __import__("sample_cases").REJECTED_REASON if d.upload_state == "rejected" else None,
                                 "pdf" if clean else None, 1 if clean else None, SCANNER if clean else None, d.duplicate_of, obj,
                                 None if d.upload_state == "quarantined" else now, now, who, now, who))
                    if not d.extraction_state: continue
                    done = d.extraction_state in ("extracted", "needs_review", "reviewed")
                    cur.execute("""INSERT INTO mda.extraction_results (tenant_id, upload_id, object_id, state, reason, doc_type, vat_number_present, config_id, prompt_version,
                                   prompt_sha256, schema_version, decided_at, created_at, created_by, updated_at, updated_by)
                                   VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
                                (T, uid, obj or str(uuid.uuid4()), d.extraction_state, case.failure_reason if d.extraction_state == "failed_recoverable" else None,
                                 d.doc_type if done else None, d.vat_number_present if done else None, cfg if done else None, prompt.PROMPT_VERSION if done else None,
                                 prompt.PROMPT_SHA256 if done else None, prompt.SCHEMA_VERSION if done else None, now if done else None, now, who, now, who))
                    for name, f in (d.fields or {}).items():
                        cur.execute("""INSERT INTO mda.extraction_fields (tenant_id, upload_id, name, status, value_date, value_text, evidence_verified, alternatives,
                                       created_at, created_by, updated_at, updated_by) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
                                    (T, uid, name, f.status, f.date, f.text, f.status == "verified", [x.isoformat() for x in f.alternatives], now, who, now, who))
            a.commit()
        finally: a.close()


def branches(b: "Builder", case, base: dict, responses: dict, T) -> dict:
    """The case's hands-on tree: the root (the case as recorded), one node per step the evidence screen offers, and from the root and each of
    those a chase draft and its approval where the API allows them. Each node is recorded from its own copy of the case, built the same way and
    then changed only by that node's steps through the API; its answers are stored under /v1/tenants/{T}/sample/{job}/{node}/..., with the
    copy's ids replaced by the case's own, and only where they differ from the case as recorded. A step the API refuses is recorded as that
    refusal (the product's answer), and nothing follows it."""
    J, P = base["job"], f"/v1/tenants/{T}"
    root_row = next(x for x in responses[f"{P}/queue"]["json"]["items"] if x["id"] == J)
    root_req = responses[f"{P}/jobs/{J}/requirements"]["json"]
    nodes = {"r": {"parent": None, "step": None}}
    ids = lambda copy: {base["docs"][k]: copy["docs"][k] for k in base["docs"]}       # the case's document ids -> this copy's
    # only a retry changes what was read from a document; every other node keeps the case's own readings (served from the case as recorded)
    docs = lambda copy: list(copy["docs"].values()) if copy.get("retried") else []
    def store(node, copy, answers, extra_ids=()):
        m = {copy["job"]: J, copy["client"]: base["client"], **{copy["docs"][k]: base["docs"][k] for k in base["docs"]}}
        text = json.dumps(answers)
        for a, z in m.items(): text = text.replace(a, z)
        answers = json.loads(text)
        keys = []
        for path, ans in answers.items():
            if path != "/queue-row" and responses.get(P + path) == ans: continue        # unchanged from the case as recorded
            responses[f"{P}/sample/{J}/{node}{path}"] = ans; keys.append(path)
        nodes[node]["keys"] = sorted(keys)
        return answers
    def chain(node, copy, req):
        """make a draft, then approve it, on this copy, if the screen would offer each"""
        if not any(i["state"] == "missing" for i in req["items"]): return
        n1 = f"{node}d"; nodes[n1] = {"parent": node, "step": {"op": "draft", "label": "Make a draft from the checklist"}}
        status, j = b.step(ids(copy), copy["job"], {"op": "draft"})
        if status >= 400: nodes[n1]["error"] = {"status": status, "json": j}; return
        a = store(n1, copy, b.job_answers(copy["job"], docs(copy)))
        d = (a.get(f"/jobs/{J}/drafts", {}).get("json") or {}).get("items", [{}])[0]
        if d.get("status") != "awaiting_approval": return
        n2 = f"{n1}a"; nodes[n2] = {"parent": n1, "step": {"op": "approve", "label": "Approve this exact message"}}
        status, j = b.step(ids(copy), copy["job"], {"op": "approve"})
        if status >= 400: nodes[n2]["error"] = {"status": status, "json": j}; return
        store(n2, copy, b.job_answers(copy["job"], docs(copy)))
    chain("r", base, root_req)                                                       # the base job itself, after the base recording
    for i, st in enumerate(offered(root_row, root_req), 1):
        node = f"r{i}"; nodes[node] = {"parent": "r", "step": st}
        copy = b.seed(case, tag=node); copy["retried"] = st["op"] == "retry"
        status, j = b.step(ids(copy), copy["job"], st)
        if status >= 400: nodes[node]["error"] = {"status": status, "json": j}; continue
        a = store(node, copy, b.job_answers(copy["job"], docs(copy)))
        chain(node, copy, a[f"/jobs/{J}/requirements"]["json"])
    return {"job_id": J, "docs": base["docs"], "nodes": nodes}


def check(case, got: dict) -> list[str]:
    """The recorded checklist must be the engine's own answer for the fixture: same items, states, reasons and candidates' problems."""
    exp = case.expected()
    key = lambda r: {i["key"]: (i["state"], sorted(i.get("reasons") or []), sorted(p for c in i.get("candidates") or [] for p in c.get("problems") or [])) for i in r["items"]}
    e, g = key(exp), key(got)
    return [f"{case.id} {k}: expected {e.get(k)}, recorded {g.get(k)}" for k in sorted(set(e) | set(g)) if e.get(k) != g.get(k)]


def main() -> int:
    import demo, sample_cases as SC
    import mda_support as M
    from mdb import seed, session as S
    from requirements import store
    from extraction import ops as xops
    from build_demo_snapshot import record, SECRET, VISITOR_ID
    work = pathlib.Path(tempfile.mkdtemp(prefix="mda-sample-"))
    c = env = None
    try:
        off = demo.no_netns()
        if off: work, _ = demo.resolve_workdir(work)
        c, note = demo.demo_cluster(off)
        env = M.build_database(c, "sample", work / "store", seed_jobs=False)
        svc = env.conn("mda_service")
        try:
            with S.transaction(svc, "mda_service", S.Identity(S.SYSTEM_PRINCIPAL), switch_role=False) as cur: store.publish_builtins(cur)
            xops.approve_config(svc, provider="gemini", model="gemini-3.5-flash-lite", key_env="GEMINI_API_KEY", supports_pdf=True, supports_images=True,
                                report_path=ROOT / "evals/m4/runs/dev_v1__v3__gemini-gemini-3.5-flash-lite__20261012T130040Z/report.json",
                                approved_by="local demo, re-applying the reviewer's approval of the named run")
        finally: svc.close()
        T = seed.tenant_id("alder")
        b = Builder(env, T, seed.user_id("alder", "admin"), seed.user_id("alder", "reviewer"))
        cases = SC.cases()
        seeded = {x.id: b.seed(x) for x in cases}
        responses, files = record(b.api, T, b.H["reviewer"])
        practice = next(m["tenant_name"] for m in b.api.get("/v1/me", headers=b.H["reviewer"]).json()["memberships"] if m["tenant_id"] == str(T))
        problems = []
        for x in cases:
            problems += check(x, responses[f"/v1/tenants/{T}/jobs/{seeded[x.id]['job']}/requirements"]["json"])
        if problems: print("REFUSED: a recorded checklist differs from the engine's answer for its fixture:\n  " + "\n  ".join(problems), file=sys.stderr); return 2
        trees = {x.id: branches(b, x, seeded[x.id], responses, T) for x in cases}
        mine = {s["client"] for s in seeded.values()}
        cl = responses[f"/v1/tenants/{T}/clients"]["json"]
        cl["items"] = [x for x in cl["items"] if x["id"] in mine]           # the seed's three practice clients have no case: they are not in the sample
    finally:
        try:
            if env: env.close()
        finally:
            if c: c.destroy()
            shutil.rmtree(work, ignore_errors=True)
    me = {"user": {"id": VISITOR_ID, "kind": "staff", "email": None, "display_name": "Demo visitor"}, "mfa": False, "demo": True,
          "memberships": [{"tenant_id": str(T), "tenant_name": practice, "role": "read_only", "mfa_required": False}], "session_expires_at": None}
    summary = SC.summary()
    cases_index = [{"id": x.id, "job_id": seeded[x.id]["job"], "client": x.client, "group": x.group, "scenario": x.row["scenario"],
                    "expected_behavior": x.row["expected_behavior"], "source": x.source, "known_limit": x.known_limit,
                    "refused_by_api": seeded[x.id]["refused"], "contact_email": contact(x.client), "tree": trees[x.id]} for x in cases]
    index = {"format": 2, "kind": "sample_cases", "built_at": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"), "tenant_id": str(T), "jobs": len(cases),
             "note": "Synthetic sample cases, each built from one fixture named in docs/sample_demo/docsdue-fixture-test-manifest.csv and recorded from the real "
                     "API. Read-only; nothing here is real.",
             "cases": cases_index, "not_built": summary["not_built"], "me": me, "responses": responses}
    text = json.dumps(index, indent=None, sort_keys=True, separators=(",", ":"))
    hit = SECRET.search(text)
    if hit: print(f"REFUSED: something that looks like a token or key is in the recording (at offset {hit.start()})", file=sys.stderr); return 2
    if OUT.exists(): shutil.rmtree(OUT)
    (OUT / "previews").mkdir(parents=True)
    (OUT / "index.json").write_text(text + "\n")
    for name, data in files.items(): (OUT / name).write_bytes(data)
    size = sum(p.stat().st_size for p in OUT.rglob("*") if p.is_file())
    print(json.dumps({"ok": True, "cases": len(cases), "not_built": sorted(summary["not_built"]), "responses": len(responses), "bytes": size, "built_at": index["built_at"]}))
    return 0


if __name__ == "__main__": sys.exit(main())
