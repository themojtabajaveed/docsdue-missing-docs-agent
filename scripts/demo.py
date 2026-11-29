"""A local, synthetic, end-to-end demo of the supervised workflow (M6): upload -> intake -> extraction -> checklist -> gaps -> drafted chase ->
human approval -> hand-off to the reviewer's own mailbox (M8: "Open in Gmail", "Open in mail app", "Copy text"). The system sends nothing.

  MDA_DEMO_CONTACT_EMAIL=<your own address> python scripts/demo.py
                                      the same, with the first fictional client's contact address set to YOUR address, for the founder's
                                      acceptance test (M8 plan section 7): you approve the draft, open it in Gmail and press Send yourself.
                                      The address is read at run time and never written to the repository or the evidence.
  MDA_DEMO_NO_NETNS=1 python scripts/demo.py
                                      DEMO ONLY, for a developer machine whose OS has no network namespaces (macOS): the parser sandbox no longer
                                      REQUIRES an empty network namespace (sandbox.Limits(require_network_isolation=False)). Every other sandbox
                                      limit is still asked for, but one the machine cannot apply (macOS refuses RLIMIT_AS) is lowered or left
                                      unenforced and the demo prints each such limit. It also finds Homebrew/Postgres.app PostgreSQL 16, uses a
                                      short socket directory and the C locale where C.UTF-8 is missing, and refuses to run as root off Linux. The
                                      demo prints "network isolation OFF" and every adjustment. If DYLD_LIBRARY_PATH is set (macOS, e.g. Homebrew
                                      expat), that one variable, and nothing else, is passed to the parser child. The demo's work directory is
                                      resolved to its real path (macOS: /var -> /private/var), because the object store refuses symlinked roots.
                                      Never on by default; no deployment uses it.

  python scripts/demo.py              build a throwaway PostgreSQL 16, seed two fictional practices, put three VAT jobs through the real intake and
                                      extraction workers, start the API on http://127.0.0.1:8765 and print one sign-in link per synthetic user
  python scripts/demo.py --dense      the same, plus seventeen more fictional jobs in every state of the M9 review queue (not delivered, needs a
                                      decision, ready to send, waiting on the client, being read, complete), each put there through the API.
                                      Exactly 20 jobs on every run: the practice is seeded without its year-end jobs, the "[alder]" tag is taken
                                      off the three demo clients, and each dense job's synthetic history is moved back by its days in that state
                                      (this throwaway database only) so the queue shows real ages. Its VAT periods are worked out from the
                                      day it runs (see vat_quarter): most jobs on the quarter that has just ended, a few on the quarter in
                                      progress and three genuinely late, so the deadlines look like a real practice's on that day
  python scripts/demo.py --check      the same, then check the screen and the API answer, and stop (used by the tests)

What is real: the database, row-level security, the intake state machine, the parser sandbox, the extraction worker and its evidence checks, the
checklist engine, the draft and approval rules, the staff screen. What is not: the virus scanner is the test FakeScanner (real ClamAV is M3's
evidence), the model is the loopback fake provider (tests/fake_provider.py), and the sign-in links are tokens signed by a key made for this run only
(there is no identity provider yet, R28). Bound to 127.0.0.1 only."""
import argparse, datetime as dt, json, os, pathlib, shutil, sys, tempfile, threading, time
ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "src"), str(ROOT / "tests")]


def demo_contact(env=os.environ):
    """The founder's own address for the acceptance test, or None. One plain address only (the same rule the hand-off links use)."""
    v = env.get("MDA_DEMO_CONTACT_EMAIL", "").strip()
    if not v: return None
    from drafts import handoff
    try: return handoff.plain_address(v)
    except handoff.NoLink: raise SystemExit("MDA_DEMO_CONTACT_EMAIL must be one plain email address")


NO_NETNS_LINE = "network isolation OFF (developer machine, MDA_DEMO_NO_NETNS=1): the parser sandbox does not require a network namespace"


DEMO_CHILD = ROOT / "scripts" / "demo_sandbox_child.py"
PASSTHROUGH = "DYLD_LIBRARY_PATH"            # the ONE variable the switch may hand to the parser child (macOS loader path, e.g. Homebrew expat)
LAUNCHER = """import os, sys
# DEMO ONLY (MDA_DEMO_NO_NETNS=1), written by scripts/demo.py for this run. The sandbox starts this file with env={{LANG}} only; the macOS loader
# reads {name} only when a process starts, so this re-executes the demo sandbox child with exactly LANG and {name}, nothing else.
os.execve(sys.executable, [sys.executable, "-I", {child!r}, *sys.argv[1:]], {{"LANG": "C.UTF-8", {name!r}: {value!r}}})
"""
MAC_PG_BINS = ("/opt/homebrew/opt/postgresql@16/bin", "/usr/local/opt/postgresql@16/bin", "/Applications/Postgres.app/Contents/Versions/16/bin")


def no_netns(env=os.environ) -> bool:
    """The demo-only escape hatch for a machine without network namespaces. Only the exact value '1' turns it on; unset or empty leaves it off;
    anything else is refused, so a typo never silently changes what the demo proves."""
    v = env.get("MDA_DEMO_NO_NETNS", "")
    if v == "": return False
    if v == "1": return True
    raise SystemExit("MDA_DEMO_NO_NETNS must be 1 (or unset)")


def sandbox_overrides(off: bool) -> tuple[dict, dict]:
    """(intake worker kwargs, extraction worker kwargs). Off: nothing (the workers use the sandbox exactly as a deployment does). On: the same three
    sandbox calls with their own limits, except that network isolation is not required."""
    if not off: return {}, {}
    import dataclasses, functools
    from intake import sandbox
    lax = lambda lim: dataclasses.replace(lim, require_network_isolation=False)
    return ({"inspect": functools.partial(sandbox.inspect, limits=lax(sandbox.DEFAULT)), "preview": functools.partial(sandbox.preview, limits=lax(sandbox.PREVIEW_LIMITS))},
            {"text_layer": functools.partial(sandbox.text_layer, limits=lax(sandbox.TEXT_LIMITS))})


def has_locale(name="C.UTF-8") -> bool:
    import locale
    old = locale.setlocale(locale.LC_COLLATE)
    try: locale.setlocale(locale.LC_COLLATE, name); return True
    except locale.Error: return False
    finally: locale.setlocale(locale.LC_COLLATE, old)


def prepare_machine(env=os.environ, platform=sys.platform, euid=None, packaged_pg="/usr/lib/postgresql/*/bin/initdb") -> list[str]:
    """Switch on only: make this developer machine able to run the demo, and return one line per thing that differs from a deployment. Swaps the
    sandbox child for scripts/demo_sandbox_child.py (process-wide, demo process only), finds PostgreSQL 16 where macOS package managers put it,
    keeps the socket path short, and refuses root off Linux (no runuser there). Never called when the switch is off."""
    import glob, shutil, tempfile
    from intake import sandbox
    lines = []
    if platform != "linux" and (os.geteuid() if euid is None else euid) == 0:
        raise SystemExit("run the demo as your own user, not root: off Linux there is no runuser to start PostgreSQL as another user")
    sandbox.CHILD = DEMO_CHILD
    lines.append("sandbox child: scripts/demo_sandbox_child.py (the real parser child, with limits this machine cannot apply lowered or skipped, listed below)")
    if env.get(PASSTHROUGH):
        d = pathlib.Path(tempfile.mkdtemp(prefix="mda-demo-child-")); os.chmod(d, 0o755)
        launcher = d / "launch_demo_child.py"
        launcher.write_text(LAUNCHER.format(name=PASSTHROUGH, child=str(DEMO_CHILD), value=env[PASSTHROUGH])); os.chmod(launcher, 0o644)
        sandbox.CHILD = launcher
        lines.append(f"parser child environment: {PASSTHROUGH} passed through ({env[PASSTHROUGH]}); nothing else from this shell reaches the parser")
    if not shutil.which("initdb", path=env.get("PATH")) and not glob.glob(packaged_pg):         # where the PostgreSQL harness already looks
        for d in MAC_PG_BINS:
            if (pathlib.Path(d) / "initdb").is_file():
                env["PATH"] = d + os.pathsep + env.get("PATH", ""); lines.append(f"PostgreSQL: using {d}"); break
    if not env.get("MDA_PG_TMP") and len(tempfile.gettempdir()) > 40:
        env["MDA_PG_TMP"] = "/tmp"; lines.append("PostgreSQL socket directory: /tmp (the default temporary directory is too long for a unix socket path)")
    return lines


def limit_report(limits_list=None, child=None, env=os.environ) -> list[str]:
    """What the demo sandbox child does with each set of limits on THIS machine (lowered, soft only, or not enforced), from a throwaway probe."""
    import subprocess
    from intake import sandbox
    out = []
    for name, lim in (limits_list or (("inspect", sandbox.DEFAULT), ("preview", sandbox.PREVIEW_LIMITS), ("text layer", sandbox.TEXT_LIMITS))):
        cfg = json.dumps({"mem": lim.memory_bytes, "cpu": lim.cpu_seconds, "netns": False})
        penv = {"LANG": "C.UTF-8", **({PASSTHROUGH: env[PASSTHROUGH]} if env.get(PASSTHROUGH) else {})}       # what the parser child gets
        r = subprocess.run([sys.executable, "-I", str(child or DEMO_CHILD), "--probe", cfg], capture_output=True, text=True, timeout=60, env=penv, cwd="/")
        if r.returncode != 0: out.append(f"sandbox limits ({name}): the probe failed: {r.stderr.strip()[-300:]}"); continue
        notes = json.loads(r.stdout or "[]")
        out += [f"sandbox limit ({name}): {n}" for n in notes] or [f"sandbox limits ({name}): all applied as in a deployment"]
    return out


def demo_cluster(off: bool):
    """The throwaway PostgreSQL cluster. Off: exactly the tests' cluster. On: the same, but with the C locale where this machine lacks C.UTF-8."""
    import mda_support as M
    if not off or has_locale("C.UTF-8"): return M.new_cluster(), None
    from mdb.pgharness import Cluster

    class DemoCluster(Cluster):
        def _run(self, args, *a, **kw):
            return super()._run(["--locale=C" if str(x) == "--locale=C.UTF-8" else x for x in args], *a, **kw)
    c = DemoCluster().init().start(); c.new_passwords()
    return c, "PostgreSQL locale: C (this machine has no C.UTF-8 locale)"


def resolve_workdir(work: pathlib.Path) -> tuple[pathlib.Path, str | None]:
    """Switch on only. The object store refuses a root path with a symlink in it (a security check, src/mdb/store.py, unchanged). On macOS the
    default temporary directory is under /var, a symlink to /private/var, so the demo hands the store the real path instead. Returns
    (path, the line to print when it changed)."""
    real = pathlib.Path(os.path.realpath(work))
    return real, (f"demo workdir: {work} resolved to {real} (a symlink in the path; the object store refuses those)" if real != work else None)


def preflight(intake_kw: dict) -> str | None:
    """With the switch on, push one tiny CSV through the relaxed sandbox before building anything, and say exactly why if it cannot run (the intake
    worker logs only the error kind, then retries, so a machine-specific failure would otherwise just leave every upload quarantined). None = it ran."""
    from intake import sandbox
    try: v, _ = intake_kw["inspect"](b"a,b\n1,2\n")
    except sandbox.SandboxError as e: return f"the parser sandbox cannot run on this machine ({e.kind}): {e.detail.strip()[-300:]}"
    return None if v.ok else f"the parser sandbox refused a known-good file: {v.reason}"


def build(work: pathlib.Path, off: bool = False, dense: bool = False):
    import intake_fixtures as X
    import mda_support as M
    from fake_provider import FakeProvider
    from mdb import seed, session as S
    from extraction import ops as xops
    from requirements import store
    c, note = demo_cluster(off)
    if note: print(note, flush=True)
    env = M.build_database(c, "demo", work / "store", seed_jobs=not dense)          # --dense: no seeded year-end jobs, only the jobs built below
    svc = env.conn("mda_service")
    try:
        with S.transaction(svc, "mda_service", S.Identity(S.SYSTEM_PRINCIPAL), switch_role=False) as cur: store.publish_builtins(cur)
        cfg = xops.approve_config(svc, provider="gemini", model="gemini-3.5-flash-lite", key_env="GEMINI_API_KEY", supports_pdf=True, supports_images=True,
                                  report_path=ROOT / "evals/m4/runs/dev_v1__v3__gemini-gemini-3.5-flash-lite__20261012T130040Z/report.json",
                                  approved_by="local demo, re-applying the reviewer's approval of the named run")["config_id"]
    finally: svc.close()
    T = seed.tenant_id("alder")
    H = lambda who="reviewer": M.bearer(seed.user_id("alder", who))
    api = env.client()
    ok = lambda r, code: r if r.status_code == code else (_ for _ in ()).throw(RuntimeError(f"{r.request.method} {r.request.url.path}: {r.status_code} {r.text[:200]}"))
    ok(api.put(f"/v1/tenants/{T}/extraction-policy", headers=H("admin"), json={"config_ids": [cfg]}), 200)
    vat = next(t["id"] for t in ok(api.get(f"/v1/tenants/{T}/requirement-templates", headers=H()), 200).json()["items"] if t["builtin"] and t["key"] == "vat_quarterly")
    stmt = lambda name, a, b: (["NORTHGATE BANK PLC", f"Statement date: {b}", f"Billed to: {name}", f"Statement period: {a} to {b}", "Balance: £1,000.00"])
    inv = lambda name, d, total, sup="ACME SUPPLIES LTD": [sup, f"Invoice date: {d}", f"Billed to: {name}", f"Total due: {total}", "VAT number: GB123456789"]
    jobs, unread = [], []
    intake_kw, extract_kw = sandbox_overrides(off)
    mine = demo_contact()
    if dense:
        n = len(ok(api.get(f"/v1/tenants/{T}/queue", headers=H()), 200).json()["items"])
        if n: raise RuntimeError(f"the dense demo needs an empty practice, but this fresh database already has {n} jobs")
        for cname, ref in seed.CLIENTS:                                            # the seed tags names with the practice ("[alder]"); the dense demo does not
            ok(api.patch(f"/v1/tenants/{T}/clients/{seed.client_id('alder', ref)}", headers=H(), json={"name": cname}), 200)
    bq = vat_quarter(1) if dense else None                                         # --dense: dated like the rest of the dense practice (see DENSE)
    for (cname, ref), plan in zip(seed.CLIENTS, ("gaps", "nearly", "pending")):
        cid = seed.client_id("alder", ref)
        short = cname
        title = f"VAT {bq['name']} - {short}" if bq else f"VAT Q1 2026 - {short}"
        contact = mine if (mine and plan == "gaps") else f"accounts@{ref.lower()}.example.test"
        ok(api.patch(f"/v1/tenants/{T}/clients/{cid}", headers=H(), json={"contact_email": contact}), 200)
        ok(api.post(f"/v1/tenants/{T}/clients/{cid}/aliases", headers=H("admin"), json={"alias": short}), 201)
        j = ok(api.post(f"/v1/tenants/{T}/jobs", headers=H(), json={"client_id": str(cid), "title": title, "period_start": bq["start"] if bq else "2026-01-01",
                                                                   "period_end": bq["end"] if bq else "2026-03-31", "status": "open"}), 201).json()["id"]
        c_ = ok(api.put(f"/v1/tenants/{T}/jobs/{j}/checklist", headers=H(), json={"template_id": vat}), 200).json()
        for k, v in (("bank_accounts", ["Main current account"]), ("issued_credit_notes", False), ("vat_scheme", "standard")):
            c_ = ok(api.post(f"/v1/tenants/{T}/jobs/{j}/requirements/facts", headers=H(), json={"key": k, "value": v, "checklist_version": c_["checklist_version"]}), 200).json()
        files = {"gaps": [("statement-jan.pdf", stmt(short, "1 January 2026", "31 January 2026")), ("statement-mar.pdf", stmt(short, "1 March 2026", "31 March 2026")),
                          ("invoice-feb.pdf", inv(short, "14 February 2026", "£120.00")), ("invoice-dec-2025.pdf", inv(short, "14 December 2025", "£80.00")),
                          ("invoice-other-business.pdf", inv("Ridgeway Plumbing Ltd", "20 February 2026", "£55.00"))],
                 "nearly": [("statement-q1.pdf", stmt(short, "1 January 2026", "31 March 2026")), ("invoice-jan.pdf", inv(short, "9 January 2026", "£64.20")),
                            ("sales-invoice-001.pdf", [short.upper(), "SALES INVOICE", "Invoice date: 3 February 2026", "Billed to: Ashby Surveyors", "Total due: £950.00"])],
                 "pending": [("photo-of-receipt.pdf", inv(short, "2 March 2026", "£12.00"))]}[plan] if not bq else base_files(plan, short, bq, stmt, inv)
        for name, lines in files:
            if plan == "pending": unread.append((j, name, lines)); continue           # uploaded last of all, so no later drain reads it
            ok(api.post(f"/v1/tenants/{T}/jobs/{j}/uploads", params={"filename": name}, headers=H(), content=X.text_pdf([lines])), 202)
        if plan != "pending":
            with FakeProvider() as fake:
                env.drain(**intake_kw); env.drain_extraction(fake.url, **extract_kw)
        jobs.append({"id": j, "title": title, "plan": plan, "contact_is_yours": bool(mine and plan == "gaps")})
    if dense:
        extra = seed_dense(env, api, ok, T, H, vat, stmt, inv, intake_kw, extract_kw)
        backdate(env, [(x["id"], x["client_id"], x["days"]) for x in extra])
        jobs += extra
    for j, name, lines in unread:
        ok(api.post(f"/v1/tenants/{T}/jobs/{j}/uploads", params={"filename": name}, headers=H(), content=X.text_pdf([lines])), 202)
    return c, env, jobs


# --dense (M9): seventeen more fictional VAT jobs, every one put in its state through the same API a person would use (uploads through the real
# intake and extraction workers, drafts, approvals, hand-offs and send reports through their endpoints), so the review queue has a realistic spread.
# Names and addresses are invented; every contact is an .example.test address, which goes nowhere. The default demo does not run this.
MONTHS = ("January", "February", "March", "April", "May", "June", "July", "August", "September", "October", "November", "December")
STAGGERS = {1: (3, 6, 9, 12), 2: (1, 4, 7, 10), 3: (2, 5, 8, 11)}               # the months a VAT quarter ends in, for each of HMRC's three staggers


def _months(y: int, m: int, k: int) -> tuple[int, int]:
    t = y * 12 + (m - 1) + k
    return t // 12, t % 12 + 1


def vat_quarter(stagger: int, back: int = 0, today: dt.date | None = None) -> dict:
    """A VAT quarter of one stagger, named by its months as a practice names it ("Jul–Sep 2026"; "Q3" is ambiguous across staggers). back=0 is
    the latest quarter that has ended before today, 1 the one before it, -1 the quarter in progress. Dated from the day the demo runs, so the
    dense practice's deadlines (period end + 1 month + 7 days) look like a real practice's on that day, whenever it is built."""
    today = today or dt.datetime.now(dt.timezone.utc).date()
    y, m = _months(today.year, today.month, -1)
    while m not in STAGGERS[stagger]: y, m = _months(y, m, -1)
    y, m = _months(y, m, -3 * back)
    sy, sm = _months(y, m, -2)
    start, end = dt.date(sy, sm, 1), dt.date(*_months(y, m, 1), 1) - dt.timedelta(days=1)
    name = f"{MONTHS[sm - 1][:3]}–{MONTHS[m - 1][:3]} {y}" if sy == y else f"{MONTHS[sm - 1][:3]} {sy}–{MONTHS[m - 1][:3]} {y}"
    long = lambda d: f"{d.day} {MONTHS[d.month - 1]} {d.year}"
    return {"name": name, "start": start.isoformat(), "end": end.isoformat(), "a": long(start), "b": long(end),
            "month": [f"{MONTHS[mm - 1]} {yy}" for yy, mm in (_months(sy, sm, k) for k in (-1, 0, 1, 2))]}   # the month before, then its three months


def base_files(plan: str, short: str, q: dict, stmt, inv) -> list:
    """The three base demo jobs' documents, as in the plain demo but dated inside quarter q (--dense only)."""
    before, m1, m2, m3 = q["month"]
    ab = lambda m: m.split()[0][:3].lower()
    last1 = (dt.date.fromisoformat(q["start"]).replace(day=28) + dt.timedelta(days=4)).replace(day=1) - dt.timedelta(days=1)
    return {"gaps": [(f"statement-{ab(m1)}.pdf", stmt(short, f"1 {m1}", f"{last1.day} {m1}")), (f"statement-{ab(m3)}.pdf", stmt(short, f"1 {m3}", q["b"])),
                     (f"invoice-{ab(m2)}.pdf", inv(short, f"14 {m2}", "£120.00")), (f"invoice-{ab(before)}-{before.split()[1]}.pdf", inv(short, f"14 {before}", "£80.00")),
                     ("invoice-other-business.pdf", inv("Ridgeway Plumbing Ltd", f"20 {m2}", "£55.00"))],
            "nearly": [(f"statement-{ab(m1)}-{ab(m3)}.pdf", stmt(short, q["a"], q["b"])), (f"invoice-{ab(m1)}.pdf", inv(short, f"9 {m1}", "£64.20")),
                       ("sales-invoice-001.pdf", [short.upper(), "SALES INVOICE", f"Invoice date: 3 {m2}", "Billed to: Ashby Surveyors", "Total due: £950.00"])],
            "pending": [("photo-of-receipt.pdf", inv(short, f"2 {m3}", "£12.00"))]}[plan]


# (client, reference, (stagger, back), owner, plan, days in that state: the job's synthetic history is moved this far back, see backdate()).
# Dated from the day the demo runs (vat_quarter). On 14 Oct 2026, when the public snapshot was built: thirteen jobs on stagger 1's Jul–Sep
# quarter (due 7 Nov), four on stagger 2's Aug–Oct quarter in progress (due 7 Dec; no documents dated after the build), and three genuinely
# late: stagger 3's Jun–Aug (due 7 Oct) for the bounced chase and the client who has sent nothing in three weeks, and stagger 2's May–Jul
# (due 7 Sep) for the client chased again with a line about the deadline. The review screen marks those three as overdue.
LATEST, PREVIOUS_S2, IN_PROGRESS = (1, 0), (2, 0), (2, -1)
DENSE = (
    ("Harrowgate Joinery", "HJ10", (3, 0), "reviewer", "not_delivered", 9),
    ("Pellow & Daughters Florists", "PD11", LATEST, "admin", "not_delivered", 3),
    ("Saltmarsh Veterinary Practice", "SV12", LATEST, "reviewer", "wrong_period", 2),
    ("Corbel Architects", "CA13", LATEST, "admin", "wrong_client", 5),
    ("Linden Lane Nursery", "LL14", LATEST, "reviewer", "unreadable", 1),
    ("Brackwater Cycles", "BC15", LATEST, "reviewer", "needs_review", 0),
    ("Tolland Coffee Roasters", "TC16", LATEST, "admin", "question", 12),
    ("Ember & Oak Kitchens", "EO17", (3, 0), "reviewer", "missing", 21),
    ("Greyfriars Print Studio", "GP18", IN_PROGRESS, "reviewer", "awaiting_approval", 1),
    ("Moorcroft Dental Care", "MD19", IN_PROGRESS, "admin", "approval_stale", 4),
    ("Kestrel Lane Removals", "KL20", LATEST, "reviewer", "ready", 2),
    ("Whitlow Garden Design", "WG21", IN_PROGRESS, "admin", "ready", 6),
    ("Fernhill Yoga Studio", "FY22", IN_PROGRESS, "reviewer", "reported_not_sent", 3),
    ("Ashdown Electrical", "AE23", LATEST, "reviewer", "waiting", 14),
    ("Penrose Tailoring", "PT24", PREVIOUS_S2, "admin", "waiting_changed", 27),
    ("Calder Bridge Bakehouse", "CB25", LATEST, "reviewer", "being_read", 0),
    ("Orchard Row Physiotherapy", "OR26", LATEST, "admin", "complete", 8),
)
DENSE_PLANS = [d[4] for d in DENSE]


def backdate(env, plan):
    """DENSE DEMO ONLY, on its throwaway database: move each dense job's whole synthetic history back by its number of days, so the queue shows
    how long each job has been in its state (otherwise everything happened a minute ago and every age is "today"). Every timestamp of the job,
    its client and every row hanging off it moves by the same amount, so their order, and every approval and staleness rule (which compare
    versions and hashes, not clocks; four-eyes is off), are unchanged. The audit log is not
    touched. Run as the database owner with triggers off for this one transaction, because those rows are otherwise append-only."""
    con = env.admin()
    try:
        with con.cursor() as cur:
            cur.execute("SET LOCAL session_replication_role = replica")
            cur.execute("""SELECT c.table_name, array_agg(c.column_name::text) FILTER (WHERE c.data_type = 'timestamp with time zone'),
                                  array_agg(c.column_name::text) FROM information_schema.columns c JOIN information_schema.tables t USING (table_schema, table_name)
                           WHERE c.table_schema = 'mda' AND t.table_type = 'BASE TABLE' AND c.table_name NOT LIKE 'audit%' GROUP BY c.table_name""")
            tables = {t: (ts or [], cols) for t, ts, cols in cur.fetchall()}
            def shift(table, where, params, days):
                ts = tables[table][0]
                if ts: cur.execute(f'UPDATE mda."{table}" SET ' + ", ".join(f'"{x}" = "{x}" - make_interval(days => %s)' for x in ts) + f" WHERE {where}", [days] * len(ts) + params)
            for jid, cid, days in plan:
                for table, (ts, cols) in tables.items():
                    if table in ("jobs", "clients"): continue
                    if "job_id" in cols: shift(table, "job_id = %s", [jid], days)
                    elif "upload_id" in cols: shift(table, "upload_id IN (SELECT id FROM mda.uploads WHERE job_id = %s)", [jid], days)
                    elif "draft_id" in cols: shift(table, "draft_id IN (SELECT id FROM mda.chase_drafts WHERE job_id = %s)", [jid], days)
                shift("jobs", "id = %s", [jid], days)
                shift("clients", "id = %s", [cid], days)
        con.commit()
    finally: con.close()


def seed_dense(env, api, ok, T, H, vat, stmt, inv, intake_kw, extract_kw):
    import intake_fixtures as X
    from fake_provider import FakeProvider
    out, later = [], []
    for name, ref, (stagger, back), owner, plan, days in DENSE:
        q = vat_quarter(stagger, back)
        ps, pe, a, b, quarter = q["start"], q["end"], q["a"], q["b"], q["name"]
        cid = ok(api.post(f"/v1/tenants/{T}/clients", headers=H(), json={"name": name, "reference": ref, "contact_email": f"accounts@{ref.lower()}.example.test"}), 201).json()["id"]
        ok(api.post(f"/v1/tenants/{T}/clients/{cid}/aliases", headers=H("admin"), json={"alias": name}), 201)
        title = f"VAT {quarter} - {name}"
        j = ok(api.post(f"/v1/tenants/{T}/jobs", headers=H(owner), json={"client_id": cid, "title": title, "period_start": ps, "period_end": pe, "status": "open"}), 201).json()["id"]
        c = ok(api.put(f"/v1/tenants/{T}/jobs/{j}/checklist", headers=H(), json={"template_id": vat}), 200).json()
        facts = (("bank_accounts", ["Main current account"]), ("issued_credit_notes", False), ("vat_scheme", "standard"))
        for k, v in (facts if plan != "question" else facts[:1]):
            c = ok(api.post(f"/v1/tenants/{T}/jobs/{j}/requirements/facts", headers=H(), json={"key": k, "value": v, "checklist_version": c["checklist_version"]}), 200).json()
        up = lambda fname, lines: ok(api.post(f"/v1/tenants/{T}/jobs/{j}/uploads", params={"filename": fname}, headers=H(), content=X.text_pdf([lines])), 202)
        mid = f"14 {b.split(' ', 1)[1]}"                                                  # a date inside the quarter's last month
        if plan == "wrong_period": up("invoice-old.pdf", inv(name, "14 March 2025", "£210.00"))
        if plan == "wrong_client": up("invoice-elsewhere.pdf", inv("Halvergate Holdings Ltd", mid, "£75.00"))
        if plan == "needs_review": up("statement-quarter.pdf", stmt(name, a, b))
        if plan == "being_read": later.append((j, "statement-quarter.pdf", stmt(name, a, b)))
        if plan in ("wrong_period", "wrong_client", "needs_review"):
            with FakeProvider() as fake: env.drain(**intake_kw); env.drain_extraction(fake.url, **extract_kw)
        if plan == "unreadable":
            up("scan-unclear.pdf", inv(name, mid, "£48.00"))
            with FakeProvider() as fake:
                fake.script = [("reply", "not json at all"), ("reply", "not json at all")]   # malformed twice: a recoverable failure, the config keeps working
                env.drain(**intake_kw); env.drain_extraction(fake.url, **extract_kw)
        if plan == "complete":
            c = ok(api.get(f"/v1/tenants/{T}/jobs/{j}/requirements", headers=H()), 200).json()
            for it in [i for i in c["items"] if i["state"] in ("missing", "unclear")]:
                c = ok(api.post(f"/v1/tenants/{T}/jobs/{j}/requirements/decisions", headers=H(), json={"item_key": it["key"], "action": "waive",
                        "reason": "synthetic demo: the client confirmed nothing else exists this quarter", "checklist_version": c["checklist_version"]}), 200).json()
        if plan in ("not_delivered", "awaiting_approval", "approval_stale", "ready", "reported_not_sent", "waiting", "waiting_changed"):
            c = ok(api.get(f"/v1/tenants/{T}/jobs/{j}/requirements", headers=H()), 200).json()
            d = ok(api.post(f"/v1/tenants/{T}/jobs/{j}/drafts", headers=H(), json={"checklist_version": c["checklist_version"]}), 201).json()
            if plan != "awaiting_approval":
                ok(api.post(f"/v1/tenants/{T}/drafts/{d['id']}/approvals", headers=H(), json={"message_sha256": d["message_sha256"], "checklist_version": d["checklist_version"]}), 201)
            if plan == "approval_stale":                                            # the checklist moves on after approval: the approval stops counting
                ok(api.post(f"/v1/tenants/{T}/jobs/{j}/requirements/facts", headers=H(), json={"key": "issued_credit_notes", "value": True, "checklist_version": c["checklist_version"]}), 200)
            if plan in ("not_delivered", "reported_not_sent", "waiting", "waiting_changed"):
                ok(api.post(f"/v1/tenants/{T}/drafts/{d['id']}/handoffs", headers=H(), json={"kind": "gmail"}), 201)
                report = {"not_delivered": {"kind": "not_delivered", "note": "synthetic bounce: mailbox unavailable"}, "reported_not_sent": {"kind": "not_sent"},
                          "waiting": {"kind": "sent_unchanged"}, "waiting_changed": {"kind": "sent_changed", "note": "added a line about the deadline"}}[plan]
                ok(api.post(f"/v1/tenants/{T}/drafts/{d['id']}/send-report", headers=H(), json=report), 201)
        out.append({"id": j, "title": title, "plan": plan, "contact_is_yours": False, "client_id": cid, "days": days})
    for j, fname, lines in later:                                                  # uploaded last and not drained: still being read
        ok(api.post(f"/v1/tenants/{T}/jobs/{j}/uploads", params={"filename": fname}, headers=H(), content=X.text_pdf([lines])), 202)
    return out


def serve(env, port):
    import uvicorn
    srv = uvicorn.Server(uvicorn.Config(env.app(), host="127.0.0.1", port=port, log_level="warning", access_log=False))
    t = threading.Thread(target=srv.run, daemon=True); t.start()
    for _ in range(400):
        if srv.started: break
        time.sleep(0.05)
    if not srv.started: raise RuntimeError("the server did not start")
    return srv, t


def links(base):
    import mda_support as M
    from mdb import seed
    return {who: f"{base}/staff#token={M.KEYS.mint(seed.user_id('alder', who), ttl=8 * 3600)}" for who in ("reviewer", "admin", "readonly")}


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--port", type=int, default=8765); ap.add_argument("--check", action="store_true")
    ap.add_argument("--dense", action="store_true", help="exactly 20 fictional jobs in every review-queue state (M9): the three demo jobs and seventeen more")
    a = ap.parse_args(argv)
    work = pathlib.Path(tempfile.mkdtemp(prefix="mda-demo-"))
    c = env = srv = t = None
    try:
        off = no_netns()
        if off:
            print(NO_NETNS_LINE, flush=True)
            work, moved = resolve_workdir(work)
            for line in prepare_machine() + limit_report() + ([moved] if moved else []): print(line, flush=True)
            why = preflight(sandbox_overrides(True)[0])
            if why: print("STOPPED: " + why, file=sys.stderr, flush=True); return 2
        print("building a throwaway synthetic database and putting " + ("twenty" if a.dense else "three") + " jobs through intake and extraction (fake scanner, fake model)...", flush=True)
        c, env, jobs = build(work, off, a.dense)
        srv, t = serve(env, a.port)
        base = f"http://127.0.0.1:{a.port}"
        L = links(base)
        if a.check:
            import httpx, mda_support as M
            from mdb import seed
            r = httpx.get(f"{base}/staff"); assert r.status_code == 200 and "script-src 'self'" in r.headers["content-security-policy"], r.status_code
            b = httpx.get(f"{base}/v1/tenants/{seed.tenant_id('alder')}/board", headers=M.bearer(seed.user_id("alder", "reviewer"))).json()
            base_titles = {j["title"] for j in jobs if j["plan"] in ("gaps", "nearly", "pending")}
            got = {x["title"]: x["checklist"]["summary"] for x in b["items"] if x["title"] in base_titles}
            assert len(got) == 3 and all(s["missing"] + s["unclear"] > 0 for s in got.values()), got
            r = httpx.get(f"{base}/review"); assert r.status_code == 200 and "script-src 'self'" in r.headers["content-security-policy"], r.status_code
            if a.dense:
                q = httpx.get(f"{base}/v1/tenants/{seed.tenant_id('alder')}/queue", headers=M.bearer(seed.user_id("alder", "reviewer"))).json()
                ids = [x["id"] for x in q["items"]]
                assert sorted(ids) == sorted(j["id"] for j in jobs) and len(ids) == 3 + len(DENSE), ("exactly the demo's own jobs", len(ids))
                assert not [x for x in q["items"] if "[" in x["client"] or x["title"].startswith("Year end")], "no seeded year-end job and no practice tag"
                by_plan = {j["plan"] + ("" if list(DENSE_PLANS).count(j["plan"]) == 1 else ":" + j["title"].split(" - ")[1]): (j, next(x for x in q["items"] if x["id"] == j["id"]))
                           for j in jobs if j["plan"] not in ("gaps", "nearly", "pending")}
                ages = {k: v["age_days"] for k, (_, v) in by_plan.items()}
                assert all(v["age_days"] == j["days"] for j, v in by_plan.values()), ("each job's age is its days in that state", ages)
                base = {x["title"]: [x["group"], x["exception"]["code"]] for x in q["items"] if x["id"] in {j["id"] for j in jobs if j["plan"] in ("gaps", "nearly", "pending")}}
                print(json.dumps({"ok": True, "dense": True, "jobs_total": len(ids), "titles": sorted(x["title"] for x in q["items"]), "counts": q["counts"], "base": base,
                                  "plans": {k: [v["group"], v["exception"]["code"], v["age_days"], v["age_basis"]] for k, (_, v) in by_plan.items()}}, indent=1))
                return 0
            T, hdr = seed.tenant_id("alder"), M.bearer(seed.user_id("alder", "reviewer"))
            first = next(j for j in jobs if j["plan"] == "gaps")
            read = httpx.get(f"{base}/v1/tenants/{T}/jobs/{first['id']}/requirements", headers=hdr).json()
            d = httpx.post(f"{base}/v1/tenants/{T}/jobs/{first['id']}/drafts", headers=hdr, json={"checklist_version": read["checklist_version"]}).json()
            ups = httpx.get(f"{base}/v1/tenants/{T}/jobs/{first['id']}/uploads", headers=hdr).json()["items"]
            print(json.dumps({"ok": True, "network_isolation_required": not off, "jobs": got, "first_job_uploads": sorted(u["state"] for u in ups),
                              "first_job_draft": {"subject": d["subject"], "message_sha256": d["message_sha256"]}}, indent=1))
            return 0
        print(f"\nThe review screen (M9) is at {base}/review and the M6 staff screen at {base}/staff (this machine only). Open one of these links in a browser;\n"
              "each signs in one fictional person for 8 hours (the /staff links sign in the same way):")
        for who, url in L.items(): print(f"\n  {who:8} {url.replace('/staff#', '/review#')}\n  {'':8} {url}")
        print("\nJobs: " + "; ".join(f"{j['title']} ({j['plan']})" for j in jobs))
        if any(j["contact_is_yours"] for j in jobs):
            print("\nThe first job's client contact is the address in MDA_DEMO_CONTACT_EMAIL. Approve its draft, open it in Gmail and press Send yourself;\n"
                  "the system sends nothing. Every other client uses an .example.test address, which goes nowhere.")
        print("\nPress Ctrl-C to stop. Everything is deleted when the demo stops.", flush=True)
        while True: time.sleep(3600)
    except KeyboardInterrupt: return 0
    finally:
        if srv:
            srv.should_exit = True                     # stop the server (it closes its own pool) before the database goes away
            if t: t.join(15)
        try:
            if env: env._dbs.clear(); env.close()         # the server already closed the pools it opened
        finally:
            if c: c.destroy()
            shutil.rmtree(work, ignore_errors=True)


if __name__ == "__main__": sys.exit(main())
