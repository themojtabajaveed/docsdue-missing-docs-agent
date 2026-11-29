import sys, json, pathlib, datetime as dt
ROOT = pathlib.Path(__file__).resolve().parents[1]
for sub in ("checklist", "chase"): sys.path.insert(0, str(ROOT / "src" / sub))
import engine, chase

def results(cid):
    d = ROOT / "data" / "synthetic_clients" / cid
    p = json.loads((d / "profile.json").read_text()); e = json.loads((d / "expected.json").read_text())
    return p, engine.run(p, e["present"])

def test_no_draft_when_complete():
    p, r = results("st01"); assert chase.draft(p["name"], p["client_type"], r) is None

def test_draft_content_vat02():
    p, r = results("vat02"); d = chase.draft(p["name"], p["client_type"], r)
    assert "2026-03" in d["body"] and "credit notes" in d["body"] and "SYNTHETIC" in d["body"] and "VAT number" in d["body"]
    assert "tax advice" not in d["body"].lower()

def test_approval_gate_and_reminders():
    p, r = results("st02"); c = chase.create("st02", chase.draft(p["name"], p["client_type"], r))
    for bad in ("", "system", "llm"):
        try: chase.approve(c, bad); raise AssertionError("approved without a human")
        except PermissionError: pass
    t0 = dt.datetime(2026, 4, 1, 9, 0); out = chase.approve(c, "Reviewer Alder (SYNTHETIC)", now=t0)
    assert c.status == "approved" and out["state"] == "READY_FOR_HUMAN_SEND"
    assert [x["due"] for x in c.reminders] == ["2026-04-04", "2026-04-08", "2026-04-15"]
    assert chase.due_reminders(c, dt.date(2026, 4, 3), r) == []
    assert len(chase.due_reminders(c, dt.date(2026, 4, 4), r)) == 1

def test_reminders_cancel_when_resolved():
    p, r = results("st02"); c = chase.create("st02", chase.draft(p["name"], p["client_type"], r)); chase.approve(c, "m", now=dt.datetime(2026, 4, 1))
    _, complete = results("st01")
    assert chase.due_reminders(c, dt.date(2026, 5, 1), complete) == [] and all(x["state"] == "cancelled_resolved" for x in c.reminders)

def test_no_send_function():
    assert not [n for n in dir(chase) if "send" in n.lower() and callable(getattr(chase, n)) and not n.startswith("_")]
if __name__ == "__main__":
    for n, f in list(globals().items()):
        if n.startswith("test_"): f(); print("ok", n)
