"""M5 evidence: the checklist lifecycle on a real throwaway PostgreSQL 16, the planted-defect negative check, and verify-m5.

  lifecycle       one VAT quarter from an empty checklist to a precise one, over the staff API, on documents that went through the real intake and
                  extraction workers. Offline: the scanner is the test FakeScanner (the real ClamAV is M3's evidence) and the model is the loopback
                  fake provider (tests/fake_provider.py), so nothing here is evidence about a model. Writes artifacts/milestones/M5/lifecycle_transcript.txt.
  negative-check  plant defects one at a time in a copy of the tree; each must make a named test fail (with an unmutated control first)
  verify          check every deliverable and that the evidence says what M5 claims"""
import argparse, concurrent.futures as cf, copy, json, os, pathlib, re, shutil, subprocess, sys, tempfile
import xml.etree.ElementTree as ET
ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "src"), str(ROOT / "tests"), str(ROOT / "scripts")]
EVID = ROOT / "artifacts" / "milestones" / "M5"
JUNIT = {"checklist_junit.xml": 145, "checklist_properties_junit.xml": 9}
MIN_MUTATIONS = 30
MIN_LIFECYCLE_STEPS = 30


def write(name, text):
    EVID.mkdir(parents=True, exist_ok=True)
    (EVID / name).write_text(text if isinstance(text, str) else json.dumps(text, indent=1, sort_keys=True, default=str) + "\n")


# ============================================================================================ lifecycle
def cmd_lifecycle(a):
    import intake_fixtures as X
    import mda_support as M
    from fake_provider import FakeProvider
    from mdb import seed
    out, failures, steps = [], [], [0]
    T, TB = seed.tenant_id("alder"), seed.tenant_id("brindle")
    CID = seed.client_id("alder", seed.CLIENTS[0][1])
    tok = lambda who, practice="alder", **kw: M.bearer(seed.user_id(practice, who), **kw)
    c = M.new_cluster()
    work = pathlib.Path(tempfile.mkdtemp(prefix="m5-life-"))
    try:
        env = M.build_database(c, "checklist", work / "store")
        base = {**os.environ, "PYTHONPATH": str(ROOT / "src"), "MDA_DB_HOST": str(c.sock), "MDA_DB_PORT": str(c.port), "MDA_DB_NAME": "checklist",
                "MDA_SERVICE_PASSWORD": c.passwords["mda_service"]}

        def cli(title, args, expect):
            r = subprocess.run([sys.executable, "-m", *args], capture_output=True, text=True, env=base, cwd=ROOT, timeout=300); steps[0] += 1
            out.append(f"\n$ python -m {' '.join(args)}   # {title}\n{(r.stdout + r.stderr).strip()}\nexit status: {r.returncode}")
            if r.returncode != expect: failures.append(f"{title}: exit {r.returncode}, expected {expect}")
            return r

        api = env.client()

        def http(title, method, path, status, headers=None, show=None, **kw):
            r = getattr(api, method)(path, headers=headers if headers is not None else tok("reviewer"), **kw); steps[0] += 1
            body = r.json() if r.headers.get("content-type", "").startswith("application/json") else {}
            shown = show(body) if (show and r.status_code < 300) else body if r.status_code >= 300 else {k: body[k] for k in list(body)[:3]}
            out.append(f"\n> {method.upper()} {path}   # {title}\n< {r.status_code} {json.dumps(shown, default=str)[:1500]}")
            if r.status_code != status: failures.append(f"{title}: HTTP {r.status_code}, expected {status}: {r.text[:200]}")
            return body

        def summary(c_):
            return {"checklist_version": c_["checklist_version"][:16], "summary": c_["summary"],
                    "items": {i["key"]: [i["state"], i["reasons"], i["gaps"] or None] for i in c_["items"]}, "questions": [q["fact"] for q in c_.get("questions", [])]}

        def item(c_, k): return next(i for i in c_["items"] if i["key"] == k)

        def expect(cond, what):
            out.append(f"  check: {what}: {'ok' if cond else 'FAILED'}")
            if not cond: failures.append(what)

        out.append("# M5 lifecycle: one VAT quarter, from no checklist to a precise one. Real PostgreSQL 16, real intake and extraction workers;\n"
                   "# FakeScanner (real ClamAV is M3's evidence) and the loopback FAKE provider (no model, no key, no network).")
        cli("validate the built-in templates without a database", ["requirements.ops", "check-builtins"], 0)
        cli("publish the built-in templates (operator)", ["requirements.ops", "publish-builtins"], 0)
        r = cli("publishing again changes nothing", ["requirements.ops", "publish-builtins"], 0)
        expect('"published": true' not in r.stdout, "a second publish is a no-op")
        rep = "evals/m4/runs/dev_v1__v3__gemini-gemini-3.5-flash-lite__20261012T130040Z/report.json"
        r = cli("approve the reviewed extraction config on its live eval report (synthetic purpose)", ["extraction.ops", "approve-config", "--provider", "gemini", "--model", "gemini-3.5-flash-lite",
                "--key-env", "GEMINI_API_KEY", "--pdf", "--images", "--eval-report", rep, "--approved-by", "M5 lifecycle, re-applying the reviewer's approval of the named run"], 0)
        cfg = json.loads(r.stdout)["config_id"]
        http("an admin chooses that config for the practice", "put", f"/v1/tenants/{T}/extraction-policy", 200, tok("admin"), json={"config_ids": [cfg]})
        http("an admin records the trading name documents use for the client", "post", f"/v1/tenants/{T}/clients/{CID}/aliases", 201, tok("admin"), json={"alias": "Fenwick Bakery Ltd"})
        job = http("a reviewer opens a VAT job for January to March 2026", "post", f"/v1/tenants/{T}/jobs", 201,
                   json={"client_id": str(CID), "title": "VAT Q1 2026", "period_start": "2026-01-01", "period_end": "2026-03-31", "status": "open"})
        J = lambda tail="": f"/v1/tenants/{T}/jobs/{job['id']}" + tail
        http("before a template is chosen there is no checklist", "get", J("/requirements"), 409)
        tpls = http("the templates the practice may use", "get", f"/v1/tenants/{T}/requirement-templates", 200, show=lambda b: [(t["key"], t["version"], t["supported_for_pilot"], t["practitioner_reviewed"]) for t in b["items"]])
        vat = next(t["id"] for t in tpls["items"] if t["builtin"] and t["key"] == "vat_quarterly")
        ck = http("the reviewer pins the job to the built-in VAT template", "put", J("/checklist"), 200, json={"template_id": vat}, show=summary)
        expect(set(q["fact"] for q in ck["questions"]) == {"bank_accounts", "issued_credit_notes", "vat_scheme"} and item(ck, "credit_notes")["state"] == "unclear",
               "unanswered questions are asked, and their items are unclear (never silently not applicable)")
        v0 = ck["checklist_version"]
        for k, v in (("bank_accounts", ["Main current account"]), ("issued_credit_notes", False), ("vat_scheme", "standard")):
            ck = http(f"answer: {k}", "post", J("/requirements/facts"), 200, json={"key": k, "value": v, "checklist_version": ck["checklist_version"]}, show=summary)
        http("an answer sent against an old version is refused: version_conflict", "post", J("/requirements/facts"), 409, json={"key": "vat_scheme", "value": "retail", "checklist_version": v0})

        def up(lines, name):
            b = http(f"the client uploads {name}", "post", J("/uploads"), 202, params={"filename": name}, content=X.text_pdf([lines]))
            return b["id"]
        stmt = lambda a, b: ["NORTHGATE BANK PLC", f"Statement date: {b}", "Billed to: Fenwick Bakery Ltd", f"Statement period: {a} to {b}", "Balance: £1,000.00"]
        jan = up(stmt("1 January 2026", "31 January 2026"), "statement-jan.pdf")
        mar = up(stmt("1 March 2026", "31 March 2026"), "statement-mar.pdf")
        inv = up(["ACME SUPPLIES LTD", "Invoice date: 14 February 2026", "Billed to: Fenwick Bakery Ltd", "Total due: £120.00", "VAT number: GB123456789"], "invoice-feb.pdf")
        old = up(["ACME SUPPLIES LTD", "Invoice date: 14 December 2025", "Billed to: Fenwick Bakery Ltd", "Total due: £80.00"], "invoice-dec-2025.pdf")
        other = up(["ACME SUPPLIES LTD", "Invoice date: 20 February 2026", "Billed to: Ridgeway Plumbing Ltd", "Total due: £55.00"], "invoice-other-client.pdf")
        ck = http("while files are still in quarantine nothing is chased", "get", J("/requirements"), 200, show=summary)
        expect(item(ck, "sales_invoices")["state"] == "unclear" and "documents_still_being_read" in item(ck, "sales_invoices")["reasons"], "receipt is not a chase: unread files hold missing items at unclear")
        with FakeProvider() as fake:
            r1 = env.drain(); r2 = env.drain_extraction(fake.url)
            out.append(f"\n# intake worker: {r1}\n# extraction worker (FAKE provider): {r2}"); steps[0] += 1
            ck = http("the checklist after reading, with the default policy (a person accepts)", "get", J("/requirements"), 200, show=summary)
            bank = item(ck, "bank_statements@main_current_account")
            expect(bank["state"] == "missing" and bank["nothing_received_for"] == [{"start": "2026-02-01", "end": "2026-02-28"}], "February: nothing received covers it, so it is missing, to the day")
            expect("1 February 2026 to 28 February 2026" in bank["request"], "the request names the exact days")
            pi = item(ck, "purchase_invoices")
            expect(pi["state"] == "unclear" and not pi["evidence"], "nothing counts until a person accepts it")
            probs = {c_["filename"]: c_["problems"] for c_ in pi["candidates"]}
            out.append(f"  bank statements: state {bank['state']}, nothing received for {bank['nothing_received_for']}; request: \"{bank['request']}\"")
            out.append(f"  purchase invoice candidates and why none counts yet: {probs}")
            expect(probs.get("invoice-dec-2025.pdf") == ["outside_period"] and "possible_wrong_client" in probs.get("invoice-other-client.pdf", []), "out-of-period and wrong-client documents are named and never evidence")
            ck = http("the reviewer accepts the February invoice", "post", J("/requirements/links"), 200,
                      json={"item_key": "purchase_invoices", "upload_id": inv, "action": "accept", "reason": "checked supplier, date and total", "checklist_version": ck["checklist_version"]}, show=summary)
            ck = http("and rejects the one addressed to another business", "post", J("/requirements/links"), 200,
                      json={"item_key": "purchase_invoices", "upload_id": other, "action": "reject", "reason": "billed to another business", "checklist_version": ck["checklist_version"]}, show=summary)
            expect(item(ck, "purchase_invoices")["state"] == "unclear" and "awaiting_set_confirmation" in item(ck, "purchase_invoices")["reasons"], "a set is never complete from a count")
            http("confirming a set of bank statements makes no sense", "post", J("/requirements/decisions"), 422,
                 json={"item_key": "bank_statements@main_current_account", "action": "confirm_set_complete", "reason": "x" * 5, "checklist_version": ck["checklist_version"]})
            http("confirming sales invoices with none accepted is refused", "post", J("/requirements/decisions"), 422,
                 json={"item_key": "sales_invoices", "action": "confirm_set_complete", "reason": "x" * 5, "checklist_version": ck["checklist_version"]})
            ck = http("the practitioner confirms the purchase set with a reason", "post", J("/requirements/decisions"), 200,
                      json={"item_key": "purchase_invoices", "action": "confirm_set_complete", "reason": "client confirmed one purchase this quarter", "checklist_version": ck["checklist_version"]}, show=summary)
            expect(item(ck, "purchase_invoices")["state"] == "complete", "confirmed by a practitioner: complete")
            ck = http("no sales this quarter: waived, with a reason", "post", J("/requirements/decisions"), 200,
                      json={"item_key": "sales_invoices", "action": "waive", "reason": "client made no sales this quarter (dormant)", "checklist_version": ck["checklist_version"]}, show=summary)
            feb = up(stmt("1 February 2026", "28 February 2026"), "statement-feb.pdf")
            dup = up(stmt("1 February 2026", "28 February 2026") + ["(copy)"], "statement-feb-copy.pdf")
            env.drain(); env.drain_extraction(fake.url); steps[0] += 1; out.append("\n# workers ran again")
            ck = http("all three statements are in; a person has not looked at them yet", "get", J("/requirements"), 200, show=summary)
            expect(item(ck, "bank_statements@main_current_account")["state"] == "unclear", "with the default policy, statements waiting for review keep the item unclear, never complete")
            http("a reviewer cannot change the acceptance policy", "put", f"/v1/tenants/{T}/checklist-policy", 403, json={"auto_accept": True, "reason": "try"})
            http("an admin without MFA cannot either", "put", f"/v1/tenants/{T}/checklist-policy", 403, tok("admin", mfa=False), json={"auto_accept": True, "reason": "try"})
            http("an admin turns on automatic acceptance for this synthetic practice, with a reason", "put", f"/v1/tenants/{T}/checklist-policy", 200, tok("admin"),
                 json={"auto_accept": True, "reason": "synthetic demo practice: statements that pass every check"})
            ck = http("statements that passed every automatic check now count", "get", J("/requirements"), 200, show=summary)
            bank = item(ck, "bank_statements@main_current_account")
            expect(bank["state"] == "complete" and bank["gaps"] == [], "every day of the quarter covered by accepted statements")
            expect(ck["summary"]["complete"] == 2 and ck["summary"]["waived"] == 1 and ck["summary"]["missing"] == 0, "nothing left to chase: 2 complete, 1 waived, 3 not applicable")
            sid = ck["snapshot"]["id"]
            snap = http("a read-only member opens the stored snapshot (immutable, content-addressed)", "get", f"/v1/tenants/{T}/checklist-snapshots/{sid}", 200, tok("readonly"),
                        show=lambda b: {"inputs_sha256": b["inputs_sha256"][:16], "summary": b["result"]["summary"]})
            expect(snap["inputs_sha256"] == ck["checklist_version"], "the snapshot is exactly this checklist version")
            http("a read-only member cannot record decisions", "post", J("/requirements/decisions"), 403, tok("readonly"),
                 json={"item_key": "sales_invoices", "action": "reopen", "reason": "try", "checklist_version": ck["checklist_version"]})
            http("another practice cannot see this job's checklist", "get", J("/requirements"), 404, tok("admin", "brindle"))
            http("or its history", "get", J("/requirements/history"), 404, tok("admin", "brindle"))
            # ---- a rule update
            from requirements import template as Tm
            d = copy.deepcopy(Tm.builtins()["vat_quarterly"].content); d["items"][0]["label"] = "Every sales invoice the business issued in the quarter"
            nt = http("an admin publishes a practice copy with a changed sales item", "post", f"/v1/tenants/{T}/requirement-templates", 201, tok("admin"), json={"content": d, "based_on": vat},
                      show=lambda b: {"key": b["key"], "version": b["version"], "builtin": b["builtin"], "sha": b["content_sha256"][:16]})
            bad = copy.deepcopy(d); bad["items"][1]["label"] = "Purchase invoices (VAT cannot be reclaimed without a number)"
            http("a template stating a tax conclusion is refused (R10)", "post", f"/v1/tenants/{T}/requirement-templates", 422, tok("admin"), json={"content": bad})
            ck2 = http("the job moves to the new version (explicitly, with the version seen)", "put", J("/checklist"), 200, json={"template_id": nt["id"], "version": ck["checklist"]["version"]}, show=summary)
            expect(item(ck2, "sales_invoices")["state"] == "missing" and item(ck2, "purchase_invoices")["state"] == "complete", "the waiver on the changed item no longer applies; the unchanged item keeps its confirmation")
            out.append(f"  notices: {[n['code'] + ':' + n.get('item', '') for n in ck2['notices']]}")
            expect(any(n["code"] == "decision_from_other_item_version_not_applied" for n in ck2["notices"]), "and the checklist says so")
            h = http("the full history: answers, links, decisions, snapshots", "get", J("/requirements/history"), 200,
                     show=lambda b: {k: len(v) for k, v in b.items()})
            expect(len(h["decisions"]) == 2 and len(h["links"]) == 2 and len(h["facts"]) == 3, "every practitioner input is kept")
            ck3 = http("a re-sent copy of the February statement", "get", J("/requirements"), 200, show=lambda b: item(b, "bank_statements@main_current_account")["evidence"])
            b3 = item(ck3, "bank_statements@main_current_account")
            expect(b3["state"] == "complete" and b3["gaps"] == [] and len(b3["evidence"]) == 4, "a second copy of February is evidence of the same days: coverage does not change")
        joined = "\n".join(out)
        key = os.environ.get("GEMINI_API_KEY", "")
        found = int(bool(key) and key in joined)
        out.append(f"\n# key values found in it: {found}")
        if found: failures.append("a key value appeared in the transcript")
    finally:
        try: env.close()
        except Exception: pass
        c.destroy(); shutil.rmtree(work, ignore_errors=True)
    text = "\n".join(out) + f"\n\n# steps: {steps[0]}; failures: {len(failures)}\n" + "".join(f"#   - {f}\n" for f in failures)
    write("lifecycle_transcript.txt", text)
    write("lifecycle.json", {"ok": not failures, "steps": steps[0], "problems": failures})
    print(f"lifecycle: {'PASS' if not failures else 'FAIL'} ({steps[0]} steps)"); [print("  -", f) for f in failures]
    return 1 if failures else 0


# ============================================================================================ negative check
def M(name, file, old, new, tests, expect): return dict(name=name, file=file, old=old, new=new, tests=tests, expect=expect)


def ML(name, file, pairs, tests, expect):
    """One planted defect made of several replacements (a defence with two layers: removing one alone proves nothing)."""
    return dict(name=name, file=file, old=[a for a, _ in pairs], new=[b for _, b in pairs], tests=tests, expect=expect)


EN, TP, PE, NA, ST, SF, EV = ("src/requirements/" + f for f in ("engine.py", "template.py", "periods.py", "names.py", "store.py", "safety.py", "evalset.py"))
AP, MG = "src/api/app.py", "db/migrations/0008_checklist.up.sql"
TU, TPR, TS, TD, TA_ = ("tests/test_checklist_" + f + ".py" for f in ("units", "properties", "safety", "db", "api"))
MUT = [
    M("engine: an out-of-period date passes", EN, 'elif where == "outside": probs.append("outside_period")', 'elif where == "outside": pass', [TPR, TS, TU], ["good_evidence", "bad_document", "boundary", "scenario"]),
    M("engine: any addressee counts as the client", EN, 'elif not names.matches(f.text, job.client_names): probs.append("possible_wrong_client")', "elif False: pass", [TPR, TS, TU], ["good_evidence", "bad_document", "wrong_client", "scenario"]),
    M("engine: an ambiguous date is placed by its first reading", EN, 'if f.status in ("confirmed", "corrected"): return [f.date]', "return [f.date]", [TU, TS], ["ambiguous", "scenario"]),
    M("engine: an unchecked date is trusted", EN, 'elif f.status not in OK_FIELD: probs.append("date_not_checked")', "elif False: pass", [TPR, TU], ["good_evidence", "unchecked_date"]),
    M("engine: the policy is always on", EN, "if not probs and job.auto_accept:", "if not probs:", [TU, TPR, TS], ["policy_off", "good_evidence", "scenario"]),
    M("engine: a rejection is ignored", EN, 'if l.action == "reject": rejected.append(did); continue', "pass", [TU, TA_], ["amended", "latest_word"]),
    M("engine: a set completes from a count", EN, 'if accepted and d and d.action == "confirm_set_complete":', "if accepted:", [TU, TPR, TS], ["sets_wait", "partial", "scenario", "bad_document"]),
    M("engine: decisions from another item version apply", EN, "if d and d.item_sha != sha:", "if False:", [TU, TPR], ["rule_update", "changed_item"]),
    M("engine: links from another item version apply", EN, "if l.item_sha != sha:", "if False:", [TU, TPR], ["other_item_version", "changed_item"]),
    M("engine: an unanswered question means not applicable", EN, 'return {**base, "state": "unclear", "reasons": [f"question_unanswered:{w[\'fact\']}"], "question": {"fact": w["fact"], "question": q["question"]}}',
      'return {**base, "state": "not_applicable", "reasons": []}', [TU, TPR, TS], ["unanswered", "unknown_stays", "scenario"]),
    M("engine: unread documents do not hold items back", EN, 'if unread: waiting.append("documents_still_being_read")', "pass", [TU, TS, TA_], ["still_being_read", "scenario", "uploads_to_a_precise"]),
    M("engine: unreadable documents do not hold items back", EN, 'if unreadable: waiting.append("documents_could_not_be_read")', "pass", [TU], ["still_being_read", "decided_about"]),
    M("engine: a period of the wrong shape still completes", EN, 'if r["state"] == "complete": r["state"] = "unclear"', "pass", [TU, TPR, TS], ["boundary", "unknown_stays", "scenario", "nonstandard"]),
    M("engine: unknown accounts are taken as one", EN, 'if accounts is None: state, reasons = "unclear", [*reasons, "accounts_not_confirmed"]', "pass", [TU], ["unknown_bank_accounts"]),
    M("engine: one statement serves every account", EN, 'if multi_account: probs.append("statement_needs_account")', "pass", [TU, TS], ["two_accounts", "scenario"]),
    M("engine: a waiting statement no longer protects a gap", EN, 'state = "missing" if unfilled and not waiting else "unclear"', 'state = "missing"', [TU, TS], ["month_nothing_covers", "scenario", "documents_still"]),
    ML("engine: a link to a duplicate or unreleased document counts", EN, [('            notices.append({"code": "link_to_document_not_counted", "item": key, "document": did}); continue', "            pass"),
       ('            notices.append({"code": "link_to_document_not_released", "item": key, "document": did}); continue', "            pass")], [TU], ["duplicate_or_from_another"]),
    M("engine: a statement's period is not clipped to the job", EN, "cover = periods.clip(Range(rs[0], re_[0]), job.period)", "cover = Range(rs[0], re_[0])", [TPR, TU], ["coverage_arithmetic", "running_past"]),
    M("engine: the VAT-number flag changes the state", EN, 'if v is not True: flags.append', 'if v is not True: state = "unclear"; flags.append', [TU], ["vat_number"]),
    M("periods: touching ranges do not merge", PE, "if out and r.start <= out[-1].end + ONE:", "if out and r.start <= out[-1].end:", [TPR, TU], ["gaps_and_merge", "touching"]),
    M("periods: a tax year may start on 5 April", PE, "if (p.start.month, p.start.day) != (4, 6):", "if (p.start.month, p.start.day) not in ((4, 6), (4, 5)):", [TU], ["tax_year_is"]),
    M("periods: a VAT quarter ignores leap Februaries", PE, "return D(y, m, min(d.day, calendar.monthrange(y, m)[1]))", "return D(y, m, min(d.day, 28))", [TU, TPR], ["vat_quarter", "clip", "leap"]),
    M("names: fuzzy matching", NA, "return bool(v) and any(v == tidy(n) for n in names if n)", "return bool(v) and any(v[:5] == tidy(n)[:5] for n in names if n)", [TU, TS], ["names_match", "scenario"]),
    M("template: advice wording allowed", TP, 'if w_ in blob: p.append(', "if False: p.append(", [TU, TA_], ["any_defect", "bad_template"]),
    M("template: any document type may be matched", TP, "bad = [d for d in dts if d not in MATCHABLE]", "bad = []", [TU, TA_], ["any_defect", "bad_template"]),
    M("store: the template integrity check is gone", ST, 'if t.sha256 != inp["template"]["sha256"]: raise Integrity(', "if False: raise Integrity(", [TD], ["tampered"]),
    M("store: facts are not part of the version", ST, 'return T.sha256({k: v for k, v in inp.items() if k != "checklist"})', 'return T.sha256({k: v for k, v in inp.items() if k not in ("checklist", "facts")})', [TA_], ["stale_checklist"]),
    M("api: no version check on decisions", AP, "if req_store.inputs_sha256(inp) != seen:", "if False:", [TA_], ["stale_checklist"]),
    M("api: a set may be confirmed with nothing accepted", AP, 'if not now["evidence"]: raise HTTPException(422', "if False: raise HTTPException(422", [TA_], ["make_no_sense"]),
    M("api: any item key is accepted", AP, 'if cur_item is None: raise HTTPException(422, detail={"error": "unknown_item"})\n            if body.action == "confirm_set_complete":',
      'if cur_item is None: cur_item = {"item": {"kind": "single"}, "sha256": "0" * 64}\n            if body.action == "confirm_set_complete":', [TA_], ["make_no_sense"]),
    M("api: history answers for a job you cannot see", AP, '''            cur.execute("SELECT 1 FROM mda.jobs WHERE tenant_id = %s AND id = %s", (str(tid), str(jid)))
            if cur.fetchone() is None: raise err(404, "not_found")
            out, args''', "            out, args", [TA_], ["roles_and_other"]),
    M("db: decisions can be edited", MG, "EXECUTE format('CREATE TRIGGER %I BEFORE UPDATE OR DELETE OR TRUNCATE ON mda.%I FOR EACH STATEMENT EXECUTE FUNCTION mda.forbid_change()', t || '_immutable', t);",
      "NULL;", [TD], ["append_only"]),
    M("db: read-only members may write history", MG, "mda.actor_role(tenant_id) IN (''admin'',''reviewer''))', t || '_staff_insert', t);", "mda.actor_role(tenant_id) IS NOT NULL)', t || '_staff_insert', t);", [TD, TA_], ["append_only", "roles_and_other"]),
    M("db: a link may name another job's document", MG, "IF j IS DISTINCT FROM NEW.job_id THEN RAISE EXCEPTION", "IF false THEN RAISE EXCEPTION", [TD], ["same_job"]),
    M("db: any service user may publish a built-in", MG, "WITH CHECK (tenant_id IS NULL AND mda.current_actor_id() = '00000000-0000-4000-8000-000000000001');", "WITH CHECK (tenant_id IS NULL);", [TD], ["only_by_the_operator"]),
    M("db: a job may use another practice's template", MG, "IF NOT coalesce(found, false) OR (tt IS NOT NULL AND tt <> NEW.tenant_id) THEN", "IF NOT coalesce(found, false) THEN", [TD], ["only_to_its_own", "guard_holds"]),
    M("db: snapshots can be rewritten", MG, "CREATE TRIGGER checklist_snapshots_immutable BEFORE UPDATE OR DELETE OR TRUNCATE ON mda.checklist_snapshots FOR EACH STATEMENT EXECUTE FUNCTION mda.forbid_change();", "", [TD], ["snapshots_are"]),
    M("db: reviewers may switch on automatic acceptance", MG, "CREATE POLICY tenant_checklist_policy_admin_insert ON mda.tenant_checklist_policy FOR INSERT TO mda_authenticated WITH CHECK (tenant_id = mda.current_tenant_id() AND mda.actor_role(tenant_id) = 'admin');",
      "CREATE POLICY tenant_checklist_policy_admin_insert ON mda.tenant_checklist_policy FOR INSERT TO mda_authenticated WITH CHECK (tenant_id = mda.current_tenant_id() AND mda.actor_role(tenant_id) IN ('admin','reviewer'));", [TD], ["acceptance_policy"]),
    M("eval: a false complete passes the gate", EV, '(f"{c}: zero false completes", r["false_complete"] == 0),', '(f"{c}: zero false completes", True),', ["tests/test_checklist_eval.py"], ["gate"]),
]


def cmd_negative_check(a):
    import m2_audit as m2
    files = sorted({f for m in MUT for f in m["tests"]}); ks = sorted({e for m in MUT for e in m["expect"]})
    d = m2._copy_tree()
    try: rc, n, bad = m2._pytest(d, files, ks)
    finally: shutil.rmtree(d, ignore_errors=True)
    control = dict(name="control: unmutated copy passes the same test selection", ok=rc == 0 and n > 0 and not bad, tests_run=n, failing=bad)
    only = os.environ.get("M5_NEG_ONLY")
    todo = [m for m in MUT if not only or only.lower() in m["name"].lower()]
    import m4_audit as m4
    with cf.ThreadPoolExecutor(max_workers=int(os.environ.get("M5_NEG_WORKERS", "4"))) as ex: results = list(ex.map(m4._run_mutation, todo))
    problems = [] if control["ok"] else [f"control failed: {bad[:5]}"]
    problems += [f"NOT DETECTED: {r['name']} ({r.get('note', '')})" for r in results if not r["detected"]]
    if not only: write("negative_check.json", dict(ok=not problems, problems=problems, control=control, mutations=results, n_mutations=len(results)))
    print(f"negative-check-m5: {sum(r['detected'] for r in results)}/{len(results)} planted defects detected; control {'passes' if control['ok'] else 'FAILS'}")
    for r in results: print(f"  [{'x' if r['detected'] else ' '}] {r['name']}  ({r.get('failing_total', 0)} failing tests)")
    [print("  -", p) for p in problems]
    return 1 if problems else 0


# ============================================================================================ safety + eval evidence
def cmd_safety(a):
    from requirements import safety
    s = safety.suite()
    write("safety_suite.json", s)
    print(f"safety suite: {'PASS' if s['passed'] else 'FAIL'} ({s['scenarios']} scenarios x 2 policies; mismatches {s['mismatches']}, gated false completes {s['false_completes_gated']}; known limits {len(s['known_limits'])})")
    return 0 if s["passed"] else 1


# ============================================================================================ verify
def cmd_verify(a):
    problems = []
    need = lambda p: (ROOT / p).exists() or problems.append(f"missing deliverable: {p}")
    for p in ("db/migrations/0008_checklist.up.sql", "db/migrations/0008_checklist.down.sql", *[f"src/requirements/{f}" for f in ("engine.py", "template.py", "periods.py", "names.py",
              "store.py", "safety.py", "evalset.py", "ops.py", "templates/vat_quarterly.yaml", "templates/sole_trader_sa.yaml", "templates/ltd_year_end.yaml")],
              "data/checklist_eval/dev_v1.json", "data/checklist_eval/heldout_v1.json", "data/checklist_eval/FROZEN.json", "docs/milestones/M5.md",
              *[f"artifacts/milestones/M5/{n}" for n in (*JUNIT, "negative_check.json", "lifecycle.json", "lifecycle_transcript.txt", "safety_suite.json")]): need(p)
    if problems: return finish(problems)
    for n in ("negative_check.json", "lifecycle.json"):
        j = json.loads((EVID / n).read_text())
        if not j["ok"]: problems.append(f"{n} records a failure: {j['problems']}")
    nc = json.loads((EVID / "negative_check.json").read_text())
    if nc["n_mutations"] < MIN_MUTATIONS or not nc["control"]["ok"] or any(not m["detected"] for m in nc["mutations"]):
        problems.append(f"negative check is incomplete ({nc['n_mutations']} mutations, expected at least {MIN_MUTATIONS}) or has an undetected defect")
    lc = json.loads((EVID / "lifecycle.json").read_text())
    if lc.get("steps", 0) < MIN_LIFECYCLE_STEPS: problems.append(f"lifecycle ran {lc.get('steps')} steps (expected at least {MIN_LIFECYCLE_STEPS})")
    ss = json.loads((EVID / "safety_suite.json").read_text())
    if not ss["passed"] or ss["false_completes_gated"]: problems.append("the named safety suite does not pass")
    names = set()
    for fn, minimum in JUNIT.items():
        cases = list(ET.parse(EVID / fn).getroot().iter("testcase"))
        bad = [c for c in cases if c.find("failure") is not None or c.find("error") is not None]
        skipped = [c for c in cases if c.find("skipped") is not None]
        if len(cases) < minimum: problems.append(f"{fn}: only {len(cases)} tests (expected at least {minimum})")
        if bad: problems.append(f"{fn}: {len(bad)} failed/errored tests")
        if skipped: problems.append(f"{fn}: {len(skipped)} skipped tests (a skipped test is not evidence)")
        names |= {c.get("name", "").split("[")[0] for c in cases}
    # eval: a dev run and exactly one held-out run with this engine, both passing the gate, both reproducible now
    from requirements import evalset as V
    sha = V.engine_sha()
    led = json.loads(V.LEDGER.read_text()) if V.LEDGER.exists() else {"entries": []}
    held = [e for e in led["entries"] if e["dataset"] == "heldout_v1" and e["engine_sha256"] == sha]
    if len(held) != 1: problems.append(f"expected exactly one held-out run with the current engine in evals/m5/heldout_ledger.json, found {len(held)}")
    for ds in ("dev_v1", "heldout_v1"):
        rp = V.RUNS / f"{ds}__{sha[:12]}" / "report.json"
        if not rp.exists(): problems.append(f"no committed {ds} run for the current engine ({rp.relative_to(ROOT)})"); continue
        rep = json.loads(rp.read_text())
        if not rep["gate"]["passed"]: problems.append(f"{ds}: the gate does not pass: {[c for c in rep['gate']['checks'] if not c['ok']]}")
        with tempfile.TemporaryDirectory() as t:
            ds_ = json.loads((V.DATA / f"{ds}.json").read_text()); tpl = V.T.builtins()[ds_["template"]]
            fresh = {c: V.score(tpl, ds_, c) for c in V.CONFIGS}
            if json.dumps(fresh, sort_keys=True) != json.dumps(rep["results"], sort_keys=True): problems.append(f"{ds}: re-scoring now does not reproduce the committed report")
    tr = (EVID / "lifecycle_transcript.txt").read_text()
    for must in ("version_conflict", "documents_still_being_read", "outside_period", "possible_wrong_client", "awaiting_set_confirmation", "1 February 2026 to 28 February 2026",
                 "decision_from_other_item_version_not_applied", "cannot be reclaimed", "key values found in it: 0", "FAKE provider", "FakeScanner"):
        if must not in tr: problems.append(f"lifecycle transcript lacks {must!r}")
    status = (ROOT / "docs/STATUS.md").read_text()
    cited = set(re.findall(r"tests/test_checklist_\w+\.py::(\w+)", status))
    if len(cited) < 10: problems.append(f"docs/STATUS.md cites {len(cited)} M5 test ids (expected at least 10)")
    for t in cited - names: problems.append(f"docs/STATUS.md cites a test that is not in the junit evidence: {t}")
    m5 = (ROOT / "docs/milestones/M5.md").read_text()
    for h in ("## Five-line founder summary", "## Public-post fact sheet", "## Mocked versus live evidence", "## Known gaps", "## Verified"):
        if h not in m5: problems.append(f"docs/milestones/M5.md lacks '{h}'")
    five = re.search(r"## Five-line founder summary\n+((?:.+\n?){1,8})", m5)
    if not five or len([l for l in five.group(1).splitlines() if l.strip().startswith(("1.", "2.", "3.", "4.", "5."))]) != 5: problems.append("founder summary is not exactly five numbered lines")
    if "PENDING" in m5: problems.append("docs/milestones/M5.md still has PENDING results")
    if "ADR-011" not in (ROOT / "docs/DECISIONS.md").read_text(): problems.append("ADR-011 is missing from docs/DECISIONS.md")
    risks = (ROOT / "docs/RISK_REGISTER.md").read_text()
    for r in ("R1", "R2", "R4", "R10", "R11"):
        row = next((l for l in risks.splitlines() if l.startswith(f"| {r} |")), "")
        if "M5" not in row: problems.append(f"docs/RISK_REGISTER.md: {r} is not updated for M5")
    readme = (ROOT / "README.md").read_text()
    for t in ("make verify-m5", "requirements.ops publish-builtins", "/requirements"):
        if t not in readme: problems.append(f"README.md does not document {t}")
    for p in EVID.rglob("*"):
        if p.is_file() and re.search(r"-----BEGIN [A-Z ]*PRIVATE KEY-----|AIza[0-9A-Za-z_\-]{20,}|sk-[A-Za-z0-9_\-]{20,}|gsk_[A-Za-z0-9]{20,}|PASSWORD '[^']{8,}'|Bearer ey", p.read_text(errors="ignore")):
            problems.append(f"credential-like string in {p.relative_to(ROOT)}")
    return finish(problems)


def finish(problems):
    write("verify.json", dict(ok=not problems, problems=problems))
    print("verify-m5:", "PASS" if not problems else "FAIL"); [print("  -", p) for p in problems]; return 1 if problems else 0


if __name__ == "__main__":
    ap = argparse.ArgumentParser(); ap.add_argument("cmd", choices=["lifecycle", "negative-check", "safety", "verify"]); a = ap.parse_args()
    sys.exit({"lifecycle": cmd_lifecycle, "negative-check": cmd_negative_check, "safety": cmd_safety, "verify": cmd_verify}[a.cmd](a))
