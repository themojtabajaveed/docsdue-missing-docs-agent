"""The M9 review queue and proof chain. Part of: make test-review.

Pure rules (src/api/queue.py): lanes, severity order, the one-line exception, the derived VAT due date, owner initials and the sort. Then the two
READ-ONLY endpoints over HTTP as the real database roles: GET /queue and GET /drafts/{id}/proof-chain answer for any member (read-only included),
never for another practice, write nothing at all (every table's row count is unchanged), and report the proof chain of one exact message without
claiming that opening is sending or that a report is a receipt."""
import datetime as dt
import pytest
import intake_fixtures as X
from api import queue as Q
from test_drafts_api import world, fake, draft, approve, H, J, D, EMAIL, CID          # noqa: F401 (fixtures)
from test_handoff_api import hand, report
from test_isolation import TA, TB

QURL = f"/v1/tenants/{TA}/queue"


# ============================================================================================ pure rules
@pytest.mark.parametrize("end, due", [("2026-03-31", "2026-05-07"), ("2025-12-31", "2026-02-07"), ("2026-06-30", "2026-08-07"), ("2026-09-30", "2026-11-07"),
                                      ("2026-01-31", "2026-03-07"), ("2026-02-15", "2026-03-22"), ("2024-01-31", "2024-03-07"), ("2026-11-30", "2027-01-07")])
def test_the_vat_due_date_is_one_month_and_seven_days_after_the_period(end, due):
    assert Q.vat_due(dt.date.fromisoformat(end)).isoformat() == due


def item(key="sales_invoices", state="missing", kind="collection", label="Sales invoices issued in the quarter", candidates=(), reasons=(), question=None):
    return {"key": key, "state": state, "kind": kind, "label": label, "candidates": list(candidates), "reasons": list(reasons), "question": question}


def ck(*items, unread=(), unreadable=(), questions=()):
    return {"items": list(items), "documents": {"still_being_read": list(unread), "could_not_be_read": list(unreadable)}, "questions": list(questions)}


def cand(doc="u1", *problems): return {"document": doc, "filename": doc + ".pdf", "problems": list(problems) or ["awaiting_review"], "coverage": None}


def draft_(status, outcome=None, system_send=False): return {"status": status, "handoff": {"outcome": outcome, "opened_count": 1 if outcome else 0, "system_send": system_send}}


CASES = [  # (name, checklist, draft, delivery, group, code)
    ("bounced", ck(item()), draft_("approved", "not_delivered"), {"not_delivered": True}, "not_delivered", "not_delivered"),
    ("bounce beats everything", ck(item(state="unclear", candidates=[cand("u1", "outside_period")])), None, {"not_delivered": True}, "not_delivered", "not_delivered"),
    ("no template", None, None, None, "needs_decision", "no_checklist"),
    ("unreadable", ck(item(), unreadable=["u9"]), None, None, "needs_decision", "unreadable_document"),
    ("wrong period", ck(item(state="unclear", candidates=[cand("u1", "outside_period")])), None, None, "needs_decision", "wrong_period"),
    ("wrong client", ck(item(state="unclear", candidates=[cand("u1", "possible_wrong_client")])), None, None, "needs_decision", "wrong_client"),
    ("waits for a person", ck(item(state="unclear", candidates=[cand("u1")])), None, None, "needs_decision", "needs_review"),
    ("unclear set", ck(item(state="unclear", reasons=["awaiting_set_confirmation"])), None, None, "needs_decision", "needs_review"),
    ("question", ck(item(state="unclear", reasons=["question_unanswered:vat_scheme"], question={"fact": "vat_scheme", "question": "Which scheme?"})), None, None, "needs_decision", "question"),
    ("checklist question", ck(item(state="complete"), questions=[{"fact": "x"}]), None, None, "needs_decision", "question"),
    ("missing, no draft", ck(item()), None, None, "needs_decision", "missing"),
    ("draft waiting", ck(item()), draft_("awaiting_approval"), None, "needs_decision", "awaiting_approval"),
    ("approval stale", ck(item()), draft_("approval_stale"), None, "needs_decision", "approval_stale"),
    ("approved", ck(item()), draft_("approved"), None, "ready_to_send", "ready_to_send"),
    ("reported not sent", ck(item()), draft_("approved", "not_sent"), None, "ready_to_send", "reported_not_sent"),
    ("opened", ck(item()), draft_("approved", "handed_off"), None, "waiting_on_client", "waiting_on_client"),
    ("sent", ck(item()), draft_("approved", "sent_unchanged"), None, "waiting_on_client", "waiting_on_client"),
    ("sent changed", ck(item()), draft_("approved", "sent_changed"), None, "waiting_on_client", "waiting_on_client"),
    ("test transport", ck(item()), draft_("approved", system_send=True), None, "waiting_on_client", "waiting_on_client"),
    ("still reading, missing", ck(item(), unread=["u2"]), None, None, "being_read", "being_read"),
    ("still reading, unclear only for that", ck(item(state="unclear", reasons=["documents_still_being_read"]), unread=["u2"]), None, None, "being_read", "being_read"),
    ("complete", ck(item(state="complete"), item("x", "waived"), item("y", "not_applicable")), None, None, "complete", "complete"),
]


@pytest.mark.parametrize("name, checklist, d, delivery, group, code", CASES, ids=[c[0] for c in CASES])
def test_every_job_gets_exactly_one_lane_and_exception(name, checklist, d, delivery, group, code):
    c = Q.classify(checklist, d, delivery)
    assert (c["group"], c["exception"]["code"]) == (group, code)
    assert c["lane"] == (group if group in Q.LANES else None)
    assert c["tone"] == Q.TONE[group] and c["exception"]["severity"] == Q.SEVERITY[code]
    assert c["tone"] != "green" or group == "complete", "green means complete and nothing else"


def test_a_missing_item_names_what_is_missing():
    assert Q.classify(ck(item(kind="coverage", label="Bank statements")), None, None)["exception"]["chip"] == "Missing statement"
    assert Q.classify(ck(item(label="Purchase invoices received")), None, None)["exception"]["chip"] == "Missing invoices"
    assert Q.classify(ck(item(label="Something else")), None, None)["exception"]["chip"] == "Missing document"


def test_the_most_specific_problem_wins_and_the_choice_is_stable():
    c = ck(item("a", "unclear", candidates=[cand("u0")]), item("b", "unclear", candidates=[cand("u3", "possible_wrong_client"), cand("u1", "outside_period")]))
    e = Q.classify(c, None, None)["exception"]
    assert (e["code"], e["item"], e["document"]) == ("wrong_period", "b", "u1"), "a named problem beats a plain review, whatever the item order"
    assert Q.classify(ck(*reversed(c["items"])), None, None)["exception"] == e, "and the choice does not depend on the order items arrive in"
    one = ck(item("a", "unclear", candidates=[cand("u3", "possible_wrong_client"), cand("u1", "outside_period")]))
    assert Q.classify(one, None, None)["exception"]["document"] == "u1", "ties on severity break on the file name"
    named = lambda doc, fn, *p: {**cand(doc, *p), "filename": fn}
    two = ck(item("a", "unclear", candidates=[named("u1", "z-invoice.pdf", "outside_period"), named("u9", "a-invoice.pdf", "possible_wrong_client")]))
    assert Q.classify(two, None, None)["exception"]["document"] == "u9", "the file name decides before the random document id, so every run picks the same"


def test_initials_and_the_sort_order():
    assert Q.initials("Reviewer Alder (SYNTHETIC)") == "RA" and Q.initials(None) == "—" and Q.initials("  ") == "—" and Q.initials("Ann") == "A"
    row = lambda i, sev, due, age, client="b": {"id": i, "exception": {"severity": sev}, "due_date": due, "age_days": age, "client": client}
    rows = [row("5", 9, None, 1), row("4", 1, None, 9), row("3", 1, "2026-05-07", 0), row("2", 1, "2026-05-07", 4), row("1", 0, "2027-01-01", 0)]
    assert [r["id"] for r in sorted(rows, key=Q.sort_key)] == ["1", "2", "3", "4", "5"], "severity, then due date (none last), then the oldest first"



def test_age_counts_from_the_event_that_started_the_state():
    now = dt.datetime(2026, 10, 13, 12, tzinfo=dt.timezone.utc)
    ago = lambda d: now - dt.timedelta(days=d, hours=1)
    ev = {"job_created": ago(30), "document": ago(5), "latest_upload": ago(2), "draft_created": ago(4), "approved": ago(3), "first_opened": ago(9),
          "last_report": ago(1), "last_activity": ago(0)}
    expect = {"not_delivered": 1, "unreadable_document": 5, "needs_review": 5, "wrong_period": 5, "wrong_client": 5, "no_checklist": 30, "question": 30,
              "missing": 30, "awaiting_approval": 4, "approval_stale": 0, "ready_to_send": 3, "reported_not_sent": 1, "waiting_on_client": 9, "being_read": 2, "complete": 0}
    assert set(expect) == set(Q.SEVERITY) == set(Q.AGE_BASIS), "every exception has an age rule"
    for code, days in expect.items():
        n, since, basis = Q.age(code, ev, now)
        assert (n, since) == (days, ev[Q.AGE_BASIS[code][0]]) and basis.startswith("since "), code
    assert Q.age("wrong_period", {"last_activity": ago(6)}, now)[::2] == (6, "since the last change"), "a missing event falls back to the last change, and says so"
    assert Q.age("missing", {}, now) == (None, None, None)
    assert Q.age("missing", {"job_created": now + dt.timedelta(hours=3)}, now)[0] == 0, "never negative"


# ============================================================================================ the endpoints
def counts(env):
    """Every table's row count in the mda schema (as the database owner)."""
    c = env.admin()
    try:
        with c.cursor() as cur:
            cur.execute("SELECT tablename FROM pg_tables WHERE schemaname = 'mda' ORDER BY 1")
            out = {}
            for (t,) in cur.fetchall():
                cur.execute(f'SELECT count(*) FROM mda."{t}"'); out[t] = cur.fetchone()[0]
            return out
    finally: c.close()


def row_for(api, jid, who="reviewer"):
    r = api.get(QURL, headers=H(who)); assert r.status_code == 200, r.text
    return next(x for x in r.json()["items"] if x["id"] == jid), r.json()


def test_the_queue_follows_a_job_through_every_lane_on_the_real_api(world):
    api, jid, c = world
    r, q = row_for(api, jid)
    assert q["read_only"] is True and set(q["counts"]) == set(Q.GROUPS) and q["lanes"] == list(Q.LANES) and q["truncated"] is False and q["max_jobs"] == 500
    assert (r["group"], r["exception"]["code"], r["exception"]["chip"]) == ("needs_decision", "missing", "Missing invoices")
    assert r["due_date"] == "2026-05-07" and "derived" in r["due_rule"] and r["template"]["key"] == "vat_quarterly"
    assert r["owner"]["initials"] == "RA" and r["checklist_version"] == c["checklist_version"] and len(r["missing"]) == 3
    d = draft(api, jid)
    assert row_for(api, jid)[0]["exception"]["code"] == "awaiting_approval"
    assert approve(api, d).status_code == 201
    r = row_for(api, jid)[0]
    assert (r["lane"], r["latest_draft"]["status"], r["latest_draft"]["message_sha256"]) == ("ready_to_send", "approved", d["message_sha256"])
    assert hand(api, d).status_code == 201
    assert row_for(api, jid)[0]["lane"] == "waiting_on_client", "opened in Gmail: the queue waits on the client (not proof it was sent)"
    assert report(api, d, "not_sent").status_code == 201
    assert row_for(api, jid)[0]["exception"]["code"] == "reported_not_sent"
    assert report(api, d, "not_delivered", "bounced: mailbox full").status_code == 201
    r = row_for(api, jid)[0]
    assert (r["lane"], r["tone"], r["delivery"]["not_delivered"]) == ("not_delivered", "red", True)


def test_a_document_that_needs_a_person_is_the_exception_shown(env, world, fake):
    api, jid, c = world
    assert api.post(f"/v1/tenants/{TA}/clients/{CID}/aliases", headers=H("admin"), json={"alias": "Fenwick Bakery Ltd"}).status_code == 201
    lines = ["ACME SUPPLIES LTD", "Invoice date: 14 December 2025", "Billed to: Fenwick Bakery Ltd", "Total due: £80.00"]
    assert api.post(J(jid, "/uploads"), params={"filename": "invoice-dec.pdf"}, headers=H(), content=X.text_pdf([lines])).status_code == 202
    assert row_for(api, jid)[0]["group"] == "being_read"
    env.drain(); env.drain_extraction(fake.url)
    r = row_for(api, jid)[0]
    assert (r["exception"]["code"], r["exception"]["chip"]) == ("wrong_period", "Wrong period") and r["exception"]["document"]
    assert r["exception"]["item_label"] and r["exception"]["explanation"]
    assert (r["age_days"], r["age_basis"]) == (0, "since the document arrived") and r["age_since"]
    shift(env, "uploads", r["exception"]["document"], 5)                     # the document arrived five days ago
    assert row_for(api, jid)[0]["age_days"] == 5
    v = api.get(J(jid, "/requirements"), headers=H()).json()["checklist_version"]
    assert api.post(J(jid, "/requirements/facts"), headers=H(), json={"key": "vat_scheme", "value": "standard", "checklist_version": v}).status_code == 200
    r = row_for(api, jid)[0]
    assert r["age_days"] == 5 and r["last_activity"] > r["age_since"], "unrelated activity today does not make a five-day-old problem look new"


def shift(env, table, row_id, days):
    """TEST ONLY: move one row's timestamps back (as the database owner, triggers off for this transaction), to give it an age."""
    c = env.admin()
    try:
        with c.cursor() as cur:
            cur.execute("SET LOCAL session_replication_role = replica")
            cur.execute(f"UPDATE mda.{table} SET created_at = created_at - make_interval(days => %s) WHERE id = %s", (days, row_id))
            assert cur.rowcount == 1
        c.commit()
    finally: c.close()


def test_the_two_views_write_nothing_and_any_member_may_read_them(env, world):
    api, jid, c = world
    d = draft(api, jid); approve(api, d); hand(api, d)
    before = counts(env)
    for who in ("reviewer", "admin", "readonly"):
        assert api.get(QURL, headers=H(who)).status_code == 200, who
        assert api.get(D(d["id"], "/proof-chain"), headers=H(who)).status_code == 200, who
    assert counts(env) == before, "the queue and the proof chain are pure reads: no snapshot, no audit row, nothing"


def test_another_practice_and_a_stranger_see_nothing(world):
    api, jid, c = world
    d = draft(api, jid)
    assert api.get(f"/v1/tenants/{TB}/queue", headers=H()).status_code == 404
    assert api.get(f"/v1/tenants/{TB}/drafts/{d['id']}/proof-chain", headers=H()).status_code == 404
    assert api.get(D(d["id"], "/proof-chain"), headers=H("reviewer", "brindle")).status_code == 404
    assert api.get(QURL).status_code == 401 and api.get(D(d["id"], "/proof-chain")).status_code == 401
    other = api.get(f"/v1/tenants/{TB}/queue", headers=H("reviewer", "brindle"))
    assert other.status_code == 200 and jid not in {x["id"] for x in other.json()["items"]}


def test_the_proof_chain_of_one_exact_message(world):
    api, jid, c = world
    d = draft(api, jid)
    ch = api.get(D(d["id"], "/proof-chain"), headers=H()).json()
    assert [s["step"] for s in ch["steps"]] == ["draft", "approved", "opened", "reported_sent"] and ch["sent_by_system"] is False
    assert ch["note"] == "Opening Gmail is not proof of sending. Reported sent is an explicit user report, not a delivery receipt."
    dr, ap, op, rs = ch["steps"]
    assert dr["done"] and dr["checklist_version"] == d["checklist_version"] and dr["by"] == "Reviewer Alder (SYNTHETIC)" and dr["items"] == [i["key"] for i in d["items"]]
    assert not ap["done"] and ap["message_sha256"] is None and not op["done"] and not rs["done"]
    approve(api, d)
    ap = api.get(D(d["id"], "/proof-chain"), headers=H()).json()["steps"][1]
    assert ap["done"] and ap["valid"] and ap["message_sha256"] == d["message_sha256"] and len(ap["message_sha256"]) == 64 and ap["by"] == "Reviewer Alder (SYNTHETIC)"
    hand(api, d); hand(api, d, "mailto")
    op, rs = api.get(D(d["id"], "/proof-chain"), headers=H()).json()["steps"][2:]
    assert op["done"] and op["count"] == 2 and op["first"]["kind"] == "gmail" and op["latest"]["kind"] == "mailto" and not rs["done"], "opened is not sent"
    assert report(api, d, "not_sent").status_code == 201
    rs = api.get(D(d["id"], "/proof-chain"), headers=H()).json()["steps"][3]
    assert not rs["done"] and rs["outcome"] == "not_sent", "a 'not sent' report is not a send"
    assert report(api, d, "sent_unchanged", "sent it after all, from my own mailbox").status_code == 201
    rs = api.get(D(d["id"], "/proof-chain"), headers=H()).json()["steps"][3]
    assert rs["done"] and rs["outcome"] == "sent_unchanged" and [x["kind"] for x in rs["reports"]] == ["not_sent", "sent_unchanged"]


def test_an_edit_breaks_the_chain_back_to_a_new_draft(world):
    api, jid, c = world
    d = draft(api, jid); approve(api, d)
    v2 = api.post(D(d["id"], "/versions"), headers=H(), json={"version": d["version"], "subject": d["subject"], "body": d["body"] + "\nThanks again."})
    assert v2.status_code == 201, v2.text
    n = v2.json()
    assert n["id"] != d["id"] or n["version"] == 2
    old = api.get(D(d["id"], "/proof-chain"), headers=H()).json()
    new = api.get(D(n["id"], "/proof-chain"), headers=H()).json()
    assert old["status"] != "approved" and not old["steps"][1]["valid"], "the old approval no longer counts"
    assert not new["steps"][1]["done"] and new["steps"][1]["message_sha256"] is None, "the new version starts unapproved: Gmail stays locked"
    r = row_for(api, jid)[0]
    assert r["exception"]["code"] == "awaiting_approval" and r["latest_draft"]["status"] == "awaiting_approval"
