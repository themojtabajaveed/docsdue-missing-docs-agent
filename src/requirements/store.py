"""Reading a job's checklist inputs from the database, and storing the computed result as an immutable, content-addressed snapshot.

Every function takes a cursor already inside a tenant-scoped transaction (row-level security decides what is visible). The inputs are gathered into
one canonical JSON document; its SHA-256 is the checklist's version. The engine is a pure function of that document, so a stored snapshot with the
same inputs hash is exactly the current checklist, and any change to any input yields a new version."""
import datetime as dt, json
from decimal import Decimal
from . import engine as E
from . import template as T
from .periods import Range


class NotFound(LookupError): pass
class NoTemplate(LookupError): pass
class Integrity(RuntimeError): pass


def _iso(v):
    if isinstance(v, (dt.date, dt.datetime)): return v.isoformat()
    if isinstance(v, Decimal): return str(v)
    raise TypeError(type(v).__name__)


def _dates(xs):
    out = []
    for a in xs or ():
        try: out.append(dt.date.fromisoformat(a))
        except (TypeError, ValueError): pass
    return tuple(out)


def gather(cur, tid, jid) -> dict:
    """Every input of the job's checklist, as plain JSON-able data (the thing that is hashed)."""
    t, j = str(tid), str(jid)
    cur.execute("""SELECT j.period_start, j.period_end, j.client_id, c.name FROM mda.jobs j JOIN mda.clients c ON c.tenant_id = j.tenant_id AND c.id = j.client_id
                   WHERE j.tenant_id = %s AND j.id = %s""", (t, j))
    r = cur.fetchone()
    if r is None: raise NotFound("job")
    ps, pe, cid, cname = r
    cur.execute("""SELECT k.id, k.version, rt.id, rt.content, rt.content_sha256, rt.version, rt.tenant_id FROM mda.job_checklists k
                   JOIN mda.requirement_templates rt ON rt.id = k.template_id WHERE k.tenant_id = %s AND k.job_id = %s""", (t, j))
    k = cur.fetchone()
    if k is None: raise NoTemplate("no template assigned")
    checklist_id, checklist_version, template_id, content, content_sha, template_version, template_tenant = k
    cur.execute("SELECT alias FROM mda.client_aliases WHERE tenant_id = %s AND client_id = %s AND revoked_at IS NULL ORDER BY lower(alias)", (t, str(cid)))
    aliases = [a for (a,) in cur.fetchall()]
    cur.execute("SELECT DISTINCT ON (key) key, value FROM mda.job_facts WHERE tenant_id = %s AND job_id = %s ORDER BY key, seq DESC", (t, j))
    facts = {kk: v for kk, v in cur.fetchall() if v is not None}
    cur.execute("""SELECT u.id, u.filename, u.state, u.duplicate_of, x.state, x.doc_type, x.vat_number_present
                   FROM mda.uploads u LEFT JOIN mda.extraction_results x ON x.tenant_id = u.tenant_id AND x.upload_id = u.id
                   WHERE u.tenant_id = %s AND u.job_id = %s ORDER BY u.id""", (t, j))
    docs = [dict(id=str(a), filename=b, upload_state=c, duplicate_of=str(d) if d else None, extraction_state=e, doc_type=f, vat_number_present=g, fields={})
            for a, b, c, d, e, f, g in cur.fetchall()]
    by = {d["id"]: d for d in docs}
    if docs:
        cur.execute("""SELECT upload_id, name, status, value_date, alternatives, value_amount, currency, value_text FROM mda.extraction_fields
                       WHERE tenant_id = %s AND upload_id = ANY(%s::uuid[]) ORDER BY upload_id, name""", (t, list(by)))
        for uid, name, status, vd, alts, va, cur_, vt in cur.fetchall():
            by[str(uid)]["fields"][name] = dict(status=status, date=vd.isoformat() if vd else None,
                                                alternatives=[a for a in (alts or []) if name in ("document_date", "period_start", "period_end")],
                                                amount=str(va) if va is not None else None, currency=cur_, text=vt)
    cur.execute("SELECT item_key, upload_id, action, item_sha256, reason, created_by, seq FROM mda.evidence_links WHERE tenant_id = %s AND job_id = %s ORDER BY seq", (t, j))
    links = [dict(item=a, document=str(b), action=c, item_sha=d, reason=e, actor=str(f), seq=g) for a, b, c, d, e, f, g in cur.fetchall()]
    cur.execute("SELECT item_key, action, item_sha256, reason, created_by, seq FROM mda.requirement_decisions WHERE tenant_id = %s AND job_id = %s ORDER BY seq", (t, j))
    decisions = [dict(item=a, action=b, item_sha=c, reason=d, actor=str(e), seq=f) for a, b, c, d, e, f in cur.fetchall()]
    cur.execute("SELECT item_key, label, request, severity FROM mda.job_manual_items WHERE tenant_id = %s AND job_id = %s ORDER BY item_key", (t, j))
    manual = [dict(key=a, label=b, request=c, severity=d) for a, b, c, d in cur.fetchall()]
    cur.execute("SELECT auto_accept FROM mda.tenant_checklist_policy WHERE tenant_id = %s", (t,))
    pol = cur.fetchone()
    return {"engine_version": E.ENGINE_VERSION, "template": {"id": str(template_id), "sha256": content_sha, "version": template_version,
            "builtin": template_tenant is None, "content": content}, "checklist": {"id": str(checklist_id), "version": checklist_version},
            "period": {"start": ps.isoformat(), "end": pe.isoformat()}, "client_names": [cname, *aliases], "facts": facts, "documents": docs,
            "links": links, "decisions": decisions, "manual_items": manual, "auto_accept": bool(pol and pol[0])}


def inputs_sha256(inp: dict) -> str:
    """The checklist version. The checklist row's own version counter is excluded: it moves only when the template changes, which the template sha covers."""
    return T.sha256({k: v for k, v in inp.items() if k != "checklist"})


def to_engine(inp: dict) -> tuple[T.Template, E.Job]:
    t = T.from_dict(inp["template"]["content"])
    if t.sha256 != inp["template"]["sha256"]: raise Integrity("the stored template does not match its recorded hash")
    F = lambda f: E.Field(f["status"], dt.date.fromisoformat(f["date"]) if f["date"] else None, _dates(f["alternatives"]),
                          Decimal(f["amount"]) if f["amount"] is not None else None, f["currency"], f["text"])
    docs = tuple(E.Document(d["id"], d["filename"], d["upload_state"], d["extraction_state"], d["doc_type"], {n: F(f) for n, f in d["fields"].items()},
                            d["vat_number_present"], d["duplicate_of"]) for d in inp["documents"])
    job = E.Job(Range(dt.date.fromisoformat(inp["period"]["start"]), dt.date.fromisoformat(inp["period"]["end"])), tuple(inp["client_names"]), inp["facts"], docs,
                tuple(E.Link(**l) for l in inp["links"]), tuple(E.Decision(**d) for d in inp["decisions"]), inp["auto_accept"], tuple(inp["manual_items"]))
    return t, job


def compute(cur, tid, jid, persist: bool) -> dict:
    """The current checklist. With persist, store it as a snapshot (once per inputs hash) and return its id; a read-only caller gets the result
    and the id of a stored snapshot only if one already exists for exactly these inputs."""
    inp = gather(cur, tid, jid)
    sha = inputs_sha256(inp)
    t, job = to_engine(inp)
    result = E.evaluate(t, job)
    snap = None
    if persist:
        cur.execute("""INSERT INTO mda.checklist_snapshots (tenant_id, job_id, template_id, template_sha256, engine_version, inputs_sha256, result)
                       VALUES (%s, %s, %s, %s, %s, %s, %s::jsonb) ON CONFLICT (tenant_id, job_id, inputs_sha256) DO NOTHING""",
                    (str(tid), str(jid), inp["template"]["id"], t.sha256, E.ENGINE_VERSION, sha, json.dumps(result, default=_iso)))
    cur.execute("SELECT id, created_at FROM mda.checklist_snapshots WHERE tenant_id = %s AND job_id = %s AND inputs_sha256 = %s", (str(tid), str(jid), sha))
    r = cur.fetchone()
    if r: snap = {"id": str(r[0]), "created_at": r[1].isoformat()}
    return {"checklist_version": sha, "snapshot": snap, "checklist": {**inp["checklist"], "template_id": inp["template"]["id"],
            "template_version": inp["template"]["version"], "template_builtin": inp["template"]["builtin"]},
            "engine_version": E.ENGINE_VERSION, **result}


def current_item(inp: dict, key: str) -> dict | None:
    """The item definition (and its hash) a key refers to in the CURRENT inputs, including an account form 'item@account' and manual items."""
    t = T.from_dict(inp["template"]["content"])
    base, _, acct = key.partition("@")
    for it in t.items:
        if it["key"] == base:
            if it["kind"] == "coverage":
                accts = inp["facts"].get("bank_accounts")
                ok = (acct == "" and not (isinstance(accts, list) and accts)) or (isinstance(accts, list) and acct in [E.slug(a) for a in accts])
                if not ok: return None
            elif acct: return None
            return {"item": it, "sha256": T.sha256(it)}
    for m in inp["manual_items"]:
        if m["key"] == key:
            it = E.manual_item(m)
            return {"item": it, "sha256": T.sha256(it)}
    return None


def publish_builtins(cur) -> list[dict]:
    """Insert each built-in template as a new version when its content differs from the latest stored one (idempotent). Operator only:
    the database accepts built-ins only from the system principal."""
    out = []
    for key, t in T.builtins().items():
        cur.execute("SELECT version, content_sha256 FROM mda.requirement_templates WHERE tenant_id IS NULL AND key = %s ORDER BY version DESC LIMIT 1", (key,))
        r = cur.fetchone()
        if r and r[1] == t.sha256: out.append({"key": key, "version": r[0], "sha256": t.sha256, "published": False}); continue
        v = (r[0] + 1) if r else 1
        cur.execute("""INSERT INTO mda.requirement_templates (tenant_id, key, version, title, period_kind, supported_for_pilot, practitioner_reviewed, content, content_sha256)
                       VALUES (NULL, %s, %s, %s, %s, %s, %s, %s::jsonb, %s)""",
                    (key, v, t.content["title"], t.content["period_kind"], t.content["supported_for_pilot"], t.content["practitioner_reviewed"], json.dumps(t.content), t.sha256))
        out.append({"key": key, "version": v, "sha256": t.sha256, "published": True})
    return out
