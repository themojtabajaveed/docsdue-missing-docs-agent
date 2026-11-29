"""Eval manifests: every document with sha256, size, sniffed MIME, modality, labels, period and review status.
A manifest is the unit of reproducibility: a run is 'on manifest X' only if X's content hash matches and every file matches its recorded hash."""
import datetime as dt, hashlib, json, pathlib
from . import ROOT
from . import inputs

SPLITS = ("regression", "dev", "heldout")
OUTCOMES = ("extract", "unsupported")
ISSUES = ("none", "wrong_year", "wrong_client", "not_a_business_doc")
LABEL_KEYS = ("doc_type", "date", "total", "counterparty", "addressed_to", "issue")
MANIFEST_DIR = ROOT / "data" / "eval" / "manifests"


def sha256_bytes(b: bytes) -> str: return hashlib.sha256(b).hexdigest()


def content_sha256(docs) -> str:
    """Hash of the canonical JSON of the document list. Changes if any path, hash, label, flag or review status changes."""
    return sha256_bytes(json.dumps(docs, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8"))


def load(path) -> dict:
    return json.loads(pathlib.Path(path).read_text())


def dump(manifest: dict, path) -> None:
    manifest["content_sha256"] = content_sha256(manifest["docs"])
    pathlib.Path(path).write_text(json.dumps(manifest, indent=1, sort_keys=True, ensure_ascii=False) + "\n")


def validate(m: dict, root=ROOT, check_files=True) -> list[str]:
    """Return a list of problems (empty = valid). Never raises on bad data: a bad manifest must be reportable."""
    p = []
    for k in ("manifest_version", "name", "split", "synthetic", "client", "period", "label_provenance", "docs", "content_sha256"):
        if k not in m: p.append(f"manifest lacks '{k}'")
    if p: return p
    if m["split"] not in SPLITS: p.append(f"split {m['split']!r} not in {SPLITS}")
    if m["synthetic"] is not True: p.append("manifest is not marked synthetic")
    if content_sha256(m["docs"]) != m["content_sha256"]: p.append("content_sha256 does not match the documents")
    lo, hi = m["period"]
    seen_ids, seen_paths = set(), set()
    for d in m["docs"]:
        i = d.get("id", "?")
        for k in ("id", "path", "sha256", "bytes", "category", "expected_outcome", "review"):
            if k not in d: p.append(f"{i}: lacks '{k}'")
        if "id" not in d or "path" not in d: continue
        if d["id"] in seen_ids: p.append(f"{i}: duplicate id")
        if d["path"] in seen_paths: p.append(f"{i}: duplicate path {d['path']}")
        seen_ids.add(d["id"]); seen_paths.add(d["path"])
        if d.get("expected_outcome") not in OUTCOMES: p.append(f"{i}: expected_outcome {d.get('expected_outcome')!r} invalid"); continue
        if d["expected_outcome"] == "unsupported":
            if d.get("unsupported_reason") not in inputs.REASONS: p.append(f"{i}: unsupported_reason {d.get('unsupported_reason')!r} invalid")
        else:
            lab = d.get("labels") or {}
            for k in LABEL_KEYS:
                if k not in lab: p.append(f"{i}: label '{k}' missing (use null for 'no value')")
            if lab.get("issue") not in ISSUES: p.append(f"{i}: issue {lab.get('issue')!r} invalid")
            dd = lab.get("date")
            if dd is not None and lab.get("issue") in ("none", "wrong_client") and not (lo <= dd <= hi): p.append(f"{i}: date {dd} outside period but issue={lab.get('issue')}")
            if dd is not None and lab.get("issue") == "wrong_year" and lo <= dd <= hi: p.append(f"{i}: wrong_year but date {dd} is inside the period")
            if lab.get("issue") == "none" and lab.get("doc_type") == "other": p.append(f"{i}: doc_type other must not have issue none")
            for fld in d.get("flags", {}).get("ambiguous_fields", []):
                if fld not in lab: p.append(f"{i}: ambiguous field {fld!r} is not a label")
        if check_files:
            f = pathlib.Path(root) / d["path"]
            if not f.is_file(): p.append(f"{i}: file missing {d['path']}"); continue
            raw = f.read_bytes()
            if sha256_bytes(raw) != d["sha256"]: p.append(f"{i}: sha256 mismatch for {d['path']}")
            if len(raw) != d["bytes"]: p.append(f"{i}: byte size mismatch")
            c = inputs.check_bytes(raw)
            if d["expected_outcome"] == "unsupported":
                if c.ok or c.reason != d.get("unsupported_reason"): p.append(f"{i}: pre-flight says ok={c.ok} reason={c.reason}, manifest says {d.get('unsupported_reason')}")
            else:
                if not c.ok: p.append(f"{i}: expected extractable but pre-flight refuses: {c.reason}")
                elif c.modality != d.get("modality") or c.mime != d.get("mime"): p.append(f"{i}: modality/mime {c.modality}/{c.mime} != recorded {d.get('modality')}/{d.get('mime')}")
    return p


def doc_key(d):
    l = d.get("labels") or {}
    return (l.get("doc_type"), l.get("date"), l.get("total"), l.get("counterparty")) if l and all(l.get(k) is not None for k in ("date", "total", "counterparty")) else None


def check_disjoint(manifests: list[dict]) -> list[str]:
    """Splits must not share a document id, identical file bytes, or an identical (type, date, total, counterparty) record."""
    p, ids, shas, keys = [], {}, {}, {}
    for m in manifests:
        for d in m["docs"]:
            for table, k, what in ((ids, d["id"], "id"), (shas, d["sha256"], "file bytes"), (keys, doc_key(d), "record")):
                if k is None: continue
                if k in table and table[k] != m["name"]: p.append(f"{what} shared by '{table[k]}' and '{m['name']}': {d['id']}")
                table.setdefault(k, m["name"])
    return p


def frozen_problems(manifests: list[dict]) -> list[str]:
    """Compare against data/eval/manifests/FROZEN.json. Changing a frozen split is a deliberate, reviewed edit of that file."""
    fz = json.loads((MANIFEST_DIR / "FROZEN.json").read_text())["content_sha256"]
    out = []
    for m in manifests:
        if fz.get(m["name"]) != m["content_sha256"]: out.append(f"{m['name']}: content_sha256 differs from FROZEN.json (changed after freezing?)")
    for n in fz:
        if n not in {m["name"] for m in manifests}: out.append(f"{n} is frozen but its manifest was not provided")
    return out
