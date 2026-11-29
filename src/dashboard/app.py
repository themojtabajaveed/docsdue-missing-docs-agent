"""Streamlit board. Run: streamlit run src/dashboard/app.py
Shows each client's checklist (complete / missing / unclear) and the chase draft. Approve button records approval only; it never sends."""
import json, pathlib, sys
import streamlit as st
ROOT = pathlib.Path(__file__).resolve().parents[2]
for sub in ("", "chase", "checklist", "extract"): sys.path.insert(0, str(ROOT / "src" / sub))
import pipeline, chase
import product

st.set_page_config(page_title=product.NAME, layout="wide")
st.title(product.NAME)
st.warning("SYNTHETIC DEMO DATA. No real clients. Nothing is ever sent from this screen.")
provider = st.sidebar.text_input("Extraction provider", "regex_baseline", help="regex_baseline = offline, not AI. Use gemini,gemini_backup,groq with API keys in env.")
if st.sidebar.button("Re-run all clients"):
    for c in sorted((ROOT / "data" / "synthetic_clients").iterdir()): pipeline.process(c, provider)
files = sorted((ROOT / "outputs").glob("*.json")) if (ROOT / "outputs").exists() else []
if not files:
    for c in sorted((ROOT / "data" / "synthetic_clients").iterdir()): pipeline.process(c, provider)
    files = sorted((ROOT / "outputs").glob("*.json"))
outs = [json.loads(f.read_text()) for f in files]
ICON = {"complete": "OK", "missing": "MISSING", "unclear": "UNCLEAR"}
st.subheader("Board")
cols = st.columns(3)
for i, o in enumerate(outs):
    bad = [r for r in o["checklist"] if r["status"] != "complete"]
    with cols[i % 3]:
        with st.container(border=True):
            st.markdown(f"**{o['name']}**  \n`{o['client_type']}`")
            st.markdown(("All complete" if not bad else f"{len(bad)} item(s) need attention") + f"  \n{o['documents']} documents received")
st.subheader("Client detail")
sel = st.selectbox("Client", [o["client_id"] for o in outs], format_func=lambda x: next(o["name"] for o in outs if o["client_id"] == x))
o = next(o for o in outs if o["client_id"] == sel)
cdir = ROOT / "data" / "synthetic_clients" / sel
if cdir.exists():
    st.markdown("**Documents received (fake files)**")
    st.write(", ".join(p.name for p in sorted(cdir.iterdir()) if p.suffix in (".txt", ".csv", ".pdf", ".png")) or "none")
st.markdown("**Missing-item result**")
st.table([dict(Status=ICON[r["status"]], Item=r["label"], Detail=r["detail"], Severity=r["severity"], Source=r["source"]) for r in o["checklist"]])
st.subheader("Chase draft (needs human approval)")
if not o["chase_draft"]: st.success("Nothing to chase.")
else:
    st.text_input("Subject", o["chase_draft"]["subject"], disabled=True)
    st.text_area("Body", o["chase_draft"]["body"], height=300, disabled=True)
    who = st.text_input("Your name (required to approve)")
    c1, c2 = st.columns(2)
    if c1.button("Approve (writes outbox, does not send)") and who.strip():
        c = chase.create(o["client_id"], o["chase_draft"]); out = chase.approve(c, who.strip())
        (ROOT / "outbox").mkdir(exist_ok=True); (ROOT / "outbox" / f"{o['client_id']}.json").write_text(json.dumps(dict(outbox=out, reminders=c.reminders, audit=c.audit), indent=2))
        st.success(f"Approved by {who}. Reminders: " + ", ".join(r["due"] for r in c.reminders))
    if c2.button("Reject"): st.info("Rejected. Nothing sent.")
ob = ROOT / "outbox" / f"{sel}.json"
if ob.exists(): st.subheader("Audit trail"); st.json(json.loads(ob.read_text())["audit"])


st.divider()
st.subheader("How accurate is the AI? (eval results and limits)")
st.caption("Measured on 53 synthetic test documents, not real client data. Real scans will be harder. Treat these numbers as a first signal, not a guarantee.")
rep = ROOT / "evals" / "REPORT.md"
if rep.exists(): st.markdown(rep.read_text(), unsafe_allow_html=True)
else: st.info("No eval report yet. Run src/extract/run_eval.py then src/extract/make_report.py.")
