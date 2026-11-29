"""M7 evidence: the send lifecycle through the loopback test transport, the planted-defect negative check, and verify-m7.

  lifecycle       sending off by default; an approved, allowlisted chase handed to the loopback fake mail provider exactly once; a signed delivery
                  receipt; forged and replayed webhooks refused; a timeout after acceptance reconciled without a resend; a document arriving before
                  dispatch cancelling the send. Real throwaway PostgreSQL 16 and the real dispatcher. Writes lifecycle_transcript.txt.
  negative-check  plant defects one at a time in a copy of the tree; each must make a named test fail (with an unmutated control first)
  verify          check every deliverable and that the evidence says what M7 claims"""
import argparse, concurrent.futures as cf, json, os, pathlib, re, shutil, sys, tempfile, time
import xml.etree.ElementTree as ET
ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "src"), str(ROOT / "tests"), str(ROOT / "scripts")]
EVID = ROOT / "artifacts" / "milestones" / "M7"
JUNIT = {"dispatch_junit.xml": 7, "send_races_junit.xml": 13}
MIN_MUTATIONS = 18
MIN_LIFECYCLE_STEPS = 20
SECRET = __import__("secrets").token_hex(16)                     # generated per run; never written to the evidence


def write(name, data):
    EVID.mkdir(parents=True, exist_ok=True)
    (EVID / name).write_text(data if isinstance(data, str) else json.dumps(data, indent=1, sort_keys=True, default=str) + "\n")


def cmd_lifecycle(a):
    import intake_fixtures as X
    import mda_support as M
    from dispatch.worker import Worker
    from fake_mail_provider import FakeMailProvider, emit
    from mdb import seed
    from test_checklist_db import publish
    from test_extraction_worker import approve as approve_config, policy
    out, failures, steps = [], [], [0]
    T = seed.tenant_id("alder"); CID = seed.client_id("alder", seed.CLIENTS[0][1]); EMAIL = "accounts@fenwick-bakery.example.test"
    tok = lambda who="reviewer", practice="alder", **kw: M.bearer(seed.user_id(practice, who), **kw)
    saved = {k: os.environ.get(k) for k in ("MDA_SEND_MODE", "MDA_MAIL_URL", "MDA_MAIL_KEY", "MDA_MAIL_WEBHOOK_SECRET")}
    c = M.new_cluster(); work = pathlib.Path(tempfile.mkdtemp(prefix="m7-life-"))
    try:
        os.environ.pop("MDA_SEND_MODE", None)
        env = M.build_database(c, "dispatch", work / "store")
        publish(env); policy(env, [approve_config(env)])
        api = env.client()

        def http(title, method, path, status, headers=None, show=None, **kw):
            r = getattr(api, method)(path, headers=headers if headers is not None else tok(), **kw); steps[0] += 1
            body = r.json() if r.headers.get("content-type", "").startswith("application/json") else r.text
            shown = (show(body) if show and r.status_code < 300 else body) if isinstance(body, dict) else body[:600]
            out.append(f"\n> {method.upper()} {path}   # {title}\n< {r.status_code} {json.dumps(shown, default=str)[:1200] if isinstance(shown, (dict, list)) else shown}")
            if r.status_code != status: failures.append(f"{title}: HTTP {r.status_code}, expected {status}: {str(body)[:200]}")
            return body

        def expect(cond, what):
            out.append(f"  check: {what}: {'ok' if cond else 'FAILED'}")
            if not cond: failures.append(what)

        def dispatch(title, **kw):
            w = Worker(lambda: env.conn("mda_service"), env=dict(os.environ), sleep=lambda s: None, lease_seconds=1, unknown_delay_seconds=0, **kw); res = []
            try:
                while (o := w.run_once()) is not None and len(res) < 10: res.append(o)
            finally: w.close()
            steps[0] += 1; out.append(f"\n# dispatcher ran ({title}): {res}")
            return res
        ist = lambda b: {k: b[k] for k in ("state", "reason", "attempts", "provider_message_id", "real_email_sent", "state_text") if k in b}
        out.append("# M7 lifecycle: an approved chase through the LOOPBACK TEST TRANSPORT. Real PostgreSQL 16, the real dispatcher, and a fake mail\n"
                   "# provider on 127.0.0.1 that keeps messages in memory. No real email can be sent: the transport refuses any non-loopback address.")
        http("the client's contact address", "patch", f"/v1/tenants/{T}/clients/{CID}", 200, json={"contact_email": EMAIL})
        job = http("a VAT job for Q1 2026", "post", f"/v1/tenants/{T}/jobs", 201, json={"client_id": str(CID), "title": "VAT Q1 2026", "period_start": "2026-01-01", "period_end": "2026-03-31", "status": "open"})
        J = lambda t="": f"/v1/tenants/{T}/jobs/{job['id']}" + t; D = lambda did, t="": f"/v1/tenants/{T}/drafts/{did}" + t
        vat = next(t["id"] for t in http("templates", "get", f"/v1/tenants/{T}/requirement-templates", 200, show=lambda b: len(b["items"]))["items"] if t["builtin"] and t["key"] == "vat_quarterly")
        ck = http("pin the VAT template", "put", J("/checklist"), 200, json={"template_id": vat}, show=lambda b: b["summary"])
        for k, v in (("bank_accounts", ["Main current account"]), ("issued_credit_notes", False), ("vat_scheme", "standard")):
            ck = http(f"answer {k}", "post", J("/requirements/facts"), 200, json={"key": k, "value": v, "checklist_version": ck["checklist_version"]}, show=lambda b: b["summary"])
        d1 = http("a draft from the checklist", "post", J("/drafts"), 201, json={"checklist_version": ck["checklist_version"]}, show=lambda b: {"version": b["version"], "status": b["status"]})
        bind = lambda d: {"message_sha256": d["message_sha256"], "checklist_version": d["checklist_version"]}
        http("the reviewer approves it", "post", D(d1["id"], "/approvals"), 201, json=bind(d1), show=lambda b: b["status"])
        r = http("sending is off by default", "post", D(d1["id"], "/send-intents"), 409, json=bind(d1))
        expect(r.get("detail", r).get("error") == "sending_disabled" if isinstance(r, dict) else False, "with MDA_SEND_MODE unset there is no send at all")
        with FakeMailProvider() as mail:
            os.environ.update({"MDA_SEND_MODE": "fake", "MDA_MAIL_URL": mail.url, "MDA_MAIL_KEY": mail.key, "MDA_MAIL_WEBHOOK_SECRET": SECRET})
            out.append("\n# MDA_SEND_MODE=fake; the transport points at the loopback fake provider")
            r = http("not on the allowlist yet", "post", D(d1["id"], "/send-intents"), 409, json=bind(d1))
            http("a reviewer cannot change the allowlist", "post", f"/v1/tenants/{T}/send-allowlist", 403, json={"address": EMAIL, "reason": "try"})
            http("an admin allowlists the sandbox address", "post", f"/v1/tenants/{T}/send-allowlist", 201, tok("admin"), json={"address": EMAIL, "reason": "founder's sandbox address for the test transport"}, show=lambda b: {"address": b["address"]})
            http("a message other than the approved one is refused", "post", D(d1["id"], "/send-intents"), 409, json={**bind(d1), "message_sha256": "e" * 64})
            i1 = http("the send intent", "post", D(d1["id"], "/send-intents"), 201, json=bind(d1), show=ist)
            i1b = http("a double click is the same intent", "post", D(d1["id"], "/send-intents"), 200, tok("admin"), json=bind(d1), show=ist)
            expect(i1["id"] == i1b["id"], "one intent per approval")
            res = dispatch("first send")
            st = http("after dispatch", "get", f"/v1/tenants/{T}/send-intents/{i1['id']}", 200, show=ist)
            expect(res == ["accepted"] and len(mail.messages) == 1 and mail.messages[0]["idempotency_key"] == i1["id"] and mail.messages[0]["text"] == d1["body"],
                   "exactly the approved text reached the fake provider once, keyed by the intent id")
            expect("not proof of delivery" in st["state_text"], "'accepted' is shown as the provider's receipt, not as delivery")
            mid = st["provider_message_id"]
            for title, kw, code in (("a forged signature", dict(secret="wrong"), 401), ("a tampered body", dict(tamper=True), 401), ("a replayed old event", dict(ts=int(time.time()) - 3600), 401)):
                w = emit(api, kw.pop("secret", SECRET), "delivered", mid, **kw); steps[0] += 1
                out.append(f"\n> POST /v1/webhooks/mail   # {title}\n< {w.status_code}"); expect(w.status_code == code, f"{title} is refused")
            w = emit(api, SECRET, "delivered", mid, event_id="evt_delivered_1"); steps[0] += 1
            out.append(f"\n> POST /v1/webhooks/mail   # a signed delivery receipt\n< {w.status_code} {w.json()}")
            w2 = emit(api, SECRET, "delivered", mid, event_id="evt_delivered_1"); steps[0] += 1
            out.append(f"\n> POST /v1/webhooks/mail   # the same event again\n< {w2.status_code} {w2.json()}")
            expect(w.json()["outcome"] == "applied" and w2.json()["outcome"] == "duplicate", "a receipt is applied once")
            st = http("delivered", "get", f"/v1/tenants/{T}/send-intents/{i1['id']}", 200, show=ist)
            expect(st["state"] == "delivered" and "not proof it was read" in st["state_text"], "delivered is shown honestly")

            d2 = http("an edited follow-up (a new version)", "post", D(d1["id"], "/versions"), 201, json={"version": 1, "subject": d1["subject"], "body": d1["body"] + "\nA gentle reminder."}, show=lambda b: b["version"])
            http("approve the follow-up", "post", D(d2["id"], "/approvals"), 201, json=bind(d2), show=lambda b: b["status"])
            i2 = http("its send intent", "post", D(d2["id"], "/send-intents"), 201, json=bind(d2), show=ist)
            mail.script = [("accept_then_drop",)]
            out.append("\n# the fake provider will accept the next message and then drop the connection without answering (a timeout after acceptance)")
            res = dispatch("timeout after acceptance")
            st = http("after the reconciliation", "get", f"/v1/tenants/{T}/send-intents/{i2['id']}", 200, show=ist)
            posts = [q for q in mail.requests if q["path"] == "/v1/messages" and q["body"].get("idempotency_key") == i2["id"]]
            expect(res[:2] == ["unknown", "reconciled_accepted"] and st["state"] == "accepted" and len(posts) == 1,
                   "an unknown outcome is reconciled by asking the provider, never by sending again")

            d3 = http("another follow-up", "post", D(d2["id"], "/versions"), 201, json={"version": 2, "subject": d2["subject"], "body": d2["body"] + "\nThank you."}, show=lambda b: b["version"])
            http("approve it", "post", D(d3["id"], "/approvals"), 201, json=bind(d3), show=lambda b: b["status"])
            i3 = http("its send intent", "post", D(d3["id"], "/send-intents"), 201, json=bind(d3), show=ist)
            http("a document arrives before the dispatcher runs", "post", J("/uploads"), 202, params={"filename": "statement-feb.pdf"}, content=X.text_pdf([["NORTHGATE BANK PLC", "Statement"]]), show=lambda b: b["state"])
            n = len(mail.messages); res = dispatch("after the document arrived")
            st = http("the send was cancelled", "get", f"/v1/tenants/{T}/send-intents/{i3['id']}", 200, show=ist)
            expect(res == ["cancelled"] and st["reason"] == "stale_before_dispatch:the_checklist_changed_since_approval" and len(mail.messages) == n,
                   "nothing stale is sent: the approval is re-checked at dispatch")
            http("another practice cannot see an intent", "get", f"/v1/tenants/{T}/send-intents/{i1['id']}", 404, tok("admin", "brindle"))
            http("the job's send intents", "get", J("/send-intents"), 200, show=lambda b: [(x["state"], x.get("reason")) for x in b["items"]])
            out.append(f"\n# messages held by the fake provider (all in memory, none left this machine): {len(mail.messages)}; to: {sorted({m['to'] for m in mail.messages})}")
            expect(len(mail.messages) == 2 and all(m["to"] == EMAIL for m in mail.messages), "two messages in all, both to the allowlisted sandbox address")
        key = os.environ.get("GEMINI_API_KEY", "")
        found = int(bool(key) and key in "\n".join(out)); out.append(f"\n# key values found in it: {found}")
        if found: failures.append("a key value appeared in the transcript")
    finally:
        for k, v in saved.items():
            if v is None: os.environ.pop(k, None)
            else: os.environ[k] = v
        try: env.close()
        except Exception: pass
        c.destroy(); shutil.rmtree(work, ignore_errors=True)
    write("lifecycle_transcript.txt", "\n".join(out) + f"\n\n# steps: {steps[0]}; failures: {len(failures)}\n" + "".join(f"#   - {f}\n" for f in failures))
    write("lifecycle.json", {"ok": not failures, "steps": steps[0], "problems": failures})
    print(f"lifecycle: {'PASS' if not failures else 'FAIL'} ({steps[0]} steps)"); [print("  -", f) for f in failures]
    return 1 if failures else 0


def M(name, file, old, new, tests, expect): return dict(name=name, file=file, old=old, new=new, tests=tests, expect=expect)


WK, TR, AP, MG = "src/dispatch/worker.py", "src/dispatch/transport.py", "src/api/app.py", "db/migrations/0010_dispatch.up.sql"
TD, TS = "tests/test_dispatch.py", "tests/test_send_races.py"
MUT = [
    M("worker: a stale approval is sent anyway", WK, "            if stale:\n", "            if False:\n", [TS], ["arriving_before_dispatch", "contact_change_or_revoked", "switching_sending_off"]),
    M("worker: switching sending off is ignored at dispatch", WK, 'if m == "off": stale = stale or ["sending_is_off"]', "pass", [TS], ["switching_sending_off"]),
    M("worker: the allowlist is not re-checked at dispatch", WK, 'if cur.fetchone() is None: out.append("recipient_not_on_the_send_allowlist")', "pass", [TS], ["contact_change_or_revoked"]),
    M("worker: a dead worker's intent is not reconciled", WK, 'if st == "unknown" or (st == "dispatching" and expired):', 'if st == "unknown":', [TS], ["crash_after", "crash_before"]),
    M("worker: reconciliation resends blindly", WK, "        found = t.lookup(str(iid))", '        found = T.Outcome("permanent")', [TS], ["timeout_after_acceptance", "crash_after"]),
    M("worker: the idempotency key changes per attempt", WK, "out = t.send(str(iid), to, subject, body)", 'out = t.send(f"{iid}-{attempts}", to, subject, body)', [TD, TS], ["handed_over_once", "same_key"]),
    M("worker: Retry-After is ignored", WK, "(out.retry_after or 60, ver + 1", "(0, ver + 1", [TS], ["same_key"]),
    M("worker: a failure is not escalated", WK, """        cur.execute("SELECT mda.record_event('send_intent.failed', 'send_intents', %s, %s::jsonb)", (str(iid), '{"escalate": "staff"}'))\n""", "", [TS], ["revoked_credential"]),
    M("transport: a timeout is treated as 'not sent'", TR, 'return Outcome("unknown", detail=type(e).__name__)                    # it may', 'return Outcome("retry", detail="x", retry_after=1)                    # it may', [TS], ["timeout_after_acceptance"]),
    M("transport: a rejected credential is retried", TR, 'return Outcome("permanent", detail="credential_rejected" if', 'return Outcome("retry", retry_after=1, detail="credential_rejected" if', [TS], ["revoked_credential"]),
    M("transport: a non-loopback provider is allowed", TR, 'if u.scheme != "http" or u.hostname not in ("127.0.0.1", "localhost"): raise', "if False: raise", [TD], ["leave_this_machine", "no_live_mode"]),
    M("transport: a live mode exists", TR, 'MODES = ("off", "fake")', 'MODES = ("off", "fake", "live")', [TD], ["no_live_mode"]),
    M("api: sending is on by default", AP, 'if m == "off": raise HTTPException(409, detail={"error": "sending_disabled"', 'if False: raise HTTPException(409, detail={"error": "sending_disabled"', [TD], ["no_live_mode"]),
    M("api: the allowlist is not checked", AP, 'if cur.fetchone() is None: raise HTTPException(409, detail={"error": "not_allowlisted"', 'if False: raise HTTPException(409, detail={"error": "not_allowlisted"', [TD], ["allowlisted_address"]),
    M("api: an intent for a message other than the approved one", AP, 'if body.message_sha256 != d["message_sha256"] or body.checklist_version != d["checklist_version"]:\n                raise HTTPException(409, detail={"error": "message_changed", "message": "This is not the message you approved.',
      'if False:\n                raise HTTPException(409, detail={"error": "message_changed", "message": "This is not the message you approved.', [TD], ["other_than_the_approved"]),
    M("api: a stale approval can be sent", AP, '            if st["status"] != "approved":\n                raise HTTPException(409, detail={"error": "not_sendable"', '            if st["status"] not in ("approved", "approval_stale", "awaiting_approval"):\n                raise HTTPException(409, detail={"error": "not_sendable"', [TD], ["allowlisted_address"]),
    M("api: webhooks are not signature-checked", AP, "if age > 300 or not hmac.compare_digest(good, sig): raise", "if age > 300: raise", [TS], ["signed_deduplicated"]),
    M("api: an old webhook can be replayed", AP, "if age > 300 or not hmac.compare_digest(good, sig): raise", "if not hmac.compare_digest(good, sig): raise", [TS], ["signed_deduplicated"]),
    M("db: two intents for one approval", MG, "  UNIQUE (tenant_id, decision_id),                                     -- one intent per approval: the idempotency of 'send'\n", "", [TD], ["double_click"]),
    M("db: an unsigned event is recorded", MG, "IF current_setting('app.webhook_verified', true) IS DISTINCT FROM 'yes' THEN RAISE", "IF false THEN RAISE", [TS], ["holds_the_line"]),
    M("db: a webhook event is applied twice", MG, "IF EXISTS (SELECT 1 FROM mda.send_events e WHERE e.provider_event_id = p_event_id) THEN RETURN 'duplicate'; END IF;", "", [TS], ["signed_deduplicated"]),
    M("db: a late 'delivered' undoes a bounce", MG, "ok := (s.state = 'accepted' AND nxt IN ('delivered','bounced','failed')) OR (s.state = 'delivered' AND nxt = 'bounced');",
      "ok := s.state IN ('accepted','delivered','bounced');", [TS], ["signed_deduplicated"]),
    M("db: an intent may name another recipient", MG, "OR k.message_sha256 IS DISTINCT FROM NEW.message_sha256 OR k.recipient IS DISTINCT FROM NEW.recipient THEN", "THEN", [TS], ["holds_the_line"]),
    M("db: an intent can be rewritten", MG, "    RAISE EXCEPTION 'what an intent sends, and to whom, never changes' USING ERRCODE = '42501';", "    NULL;", [TS], ["cannot_be_rewritten"]),
    M("db: an accepted message can be queued again", MG, "       OR (OLD.state = 'accepted' AND NEW.state IN ('delivered','bounced','failed'))", "       OR (OLD.state = 'accepted' AND NEW.state IN ('delivered','bounced','failed','queued'))", [TS], ["holds_the_line"]),
    M("db: staff can claim send intents", MG, "  IF NOT mda.actor_is_service() THEN RAISE EXCEPTION 'only the internal service may claim send intents'", "  IF false THEN RAISE EXCEPTION 'only the internal service may claim send intents'", [TS], ["holds_the_line"]),
]


def cmd_negative_check(a):
    import m2_audit as m2
    import m4_audit as m4
    files = sorted({f for m in MUT for f in m["tests"]}); ks = sorted({e for m in MUT for e in m["expect"]})
    d = m2._copy_tree()
    try: rc, n, bad = m2._pytest(d, files, ks)
    finally: shutil.rmtree(d, ignore_errors=True)
    control = dict(name="control: unmutated copy passes the same test selection", ok=rc == 0 and n > 0 and not bad, tests_run=n, failing=bad)
    only = os.environ.get("M7_NEG_ONLY")
    todo = [m for m in MUT if not only or only.lower() in m["name"].lower()]
    with cf.ThreadPoolExecutor(max_workers=int(os.environ.get("M7_NEG_WORKERS", "3"))) as ex: results = list(ex.map(m4._run_mutation, todo))
    problems = [] if control["ok"] else [f"control failed: {bad[:5]}"]
    problems += [f"NOT DETECTED: {r['name']} ({r.get('note', '')})" for r in results if not r["detected"]]
    if not only: write("negative_check.json", dict(ok=not problems, problems=problems, control=control, mutations=results, n_mutations=len(results)))
    print(f"negative-check-m7: {sum(r['detected'] for r in results)}/{len(results)} planted defects detected; control {'passes' if control['ok'] else 'FAILS'}")
    for r in results: print(f"  [{'x' if r['detected'] else ' '}] {r['name']}  ({r.get('failing_total', 0)} failing tests)")
    [print("  -", p) for p in problems]
    return 1 if problems else 0


def cmd_verify(a):
    problems = []
    need = lambda p: (ROOT / p).exists() or problems.append(f"missing deliverable: {p}")
    for p in ("db/migrations/0010_dispatch.up.sql", "db/migrations/0010_dispatch.down.sql", "src/dispatch/transport.py", "src/dispatch/worker.py", "tests/fake_mail_provider.py",
              "docs/milestones/M7.md", "docs/milestones/M7_PLAN.md", *[f"artifacts/milestones/M7/{n}" for n in (*JUNIT, "negative_check.json", "lifecycle.json", "lifecycle_transcript.txt")]): need(p)
    if problems: return finish(problems)
    for n in ("negative_check.json", "lifecycle.json"):
        j = json.loads((EVID / n).read_text())
        if not j["ok"]: problems.append(f"{n} records a failure: {j['problems']}")
    nc = json.loads((EVID / "negative_check.json").read_text())
    if nc["n_mutations"] < MIN_MUTATIONS or not nc["control"]["ok"] or any(not m["detected"] for m in nc["mutations"]): problems.append("negative check incomplete or a defect went undetected")
    lc = json.loads((EVID / "lifecycle.json").read_text())
    if lc.get("steps", 0) < MIN_LIFECYCLE_STEPS: problems.append(f"lifecycle ran {lc.get('steps')} steps (expected at least {MIN_LIFECYCLE_STEPS})")
    names = set()
    for fn, minimum in JUNIT.items():
        cases = list(ET.parse(EVID / fn).getroot().iter("testcase"))
        bad = [c for c in cases if c.find("failure") is not None or c.find("error") is not None]
        skipped = [c for c in cases if c.find("skipped") is not None]
        if len(cases) < minimum: problems.append(f"{fn}: only {len(cases)} tests (expected at least {minimum})")
        if bad: problems.append(f"{fn}: {len(bad)} failed/errored tests")
        if skipped: problems.append(f"{fn}: {len(skipped)} skipped tests (a skipped test is not evidence)")
        names |= {c.get("name", "").split("[")[0] for c in cases}
    tr = (EVID / "lifecycle_transcript.txt").read_text()
    for must in ("sending_disabled", "not_allowlisted", "reconciled_accepted", "stale_before_dispatch:the_checklist_changed_since_approval", "not proof of delivery",
                 "LOOPBACK TEST TRANSPORT", "key values found in it: 0", "'duplicate'"):
        if must not in tr: problems.append(f"lifecycle transcript lacks {must!r}")
    status = (ROOT / "docs/STATUS.md").read_text()
    cited = set(re.findall(r"tests/test_(?:dispatch|send_races)\.py::(\w+)", status))
    if len(cited) < 8: problems.append(f"docs/STATUS.md cites {len(cited)} M7 test ids (expected at least 8)")
    for t in cited - names: problems.append(f"docs/STATUS.md cites a test that is not in the junit evidence: {t}")
    m7 = (ROOT / "docs/milestones/M7.md").read_text()
    for h in ("## Five-line founder summary", "## Public-post fact sheet", "## Mocked versus live evidence", "## Known gaps", "## Verified", "## Human acceptance still to do"):
        if h not in m7: problems.append(f"docs/milestones/M7.md lacks '{h}'")
    five = re.search(r"## Five-line founder summary\n+((?:.+\n?){1,8})", m7)
    if not five or len([l for l in five.group(1).splitlines() if l.strip().startswith(("1.", "2.", "3.", "4.", "5."))]) != 5: problems.append("founder summary is not exactly five numbered lines")
    if "ADR-013" not in (ROOT / "docs/DECISIONS.md").read_text(): problems.append("ADR-013 is missing from docs/DECISIONS.md")
    if "make verify-m7" not in (ROOT / "README.md").read_text(): problems.append("README.md does not document make verify-m7")
    src = (ROOT / "src/dispatch/transport.py").read_text()
    if re.search(r"class \w+Transport", src) and len(re.findall(r"class \w+Transport", src)) != 1: problems.append("more than one transport exists (only the loopback fake is authorised)")
    for p in EVID.rglob("*"):
        if p.is_file() and re.search(r"-----BEGIN [A-Z ]*PRIVATE KEY-----|AIza[0-9A-Za-z_\-]{20,}|sk-[A-Za-z0-9_\-]{20,}|gsk_[A-Za-z0-9]{20,}|Bearer ey|token=ey", p.read_text(errors="ignore")):
            problems.append(f"credential-like string in {p.relative_to(ROOT)}")
    return finish(problems)


def finish(problems):
    write("verify.json", dict(ok=not problems, problems=problems))
    print("verify-m7:", "PASS" if not problems else "FAIL"); [print("  -", p) for p in problems]; return 1 if problems else 0


if __name__ == "__main__":
    ap = argparse.ArgumentParser(); ap.add_argument("cmd", choices=["lifecycle", "negative-check", "verify"]); a = ap.parse_args()
    sys.exit({"lifecycle": cmd_lifecycle, "negative-check": cmd_negative_check, "verify": cmd_verify}[a.cmd](a))
