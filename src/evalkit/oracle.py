"""Harness self-test provider. Returns the manifest's own labels for a document, found by the sha256 of the content it RECEIVES.
So an oracle run scores 100% only if every document's exact bytes (text, PNG, JPEG or PDF) really reached the adapter; any altered, re-encoded or
substituted payload raises. It is a test of the harness, never evidence about a model."""
import json
from . import manifest


class Oracle:
    name, model = "oracle", "oracle-v1"
    supports_images = supports_pdf = True
    last_usage = None

    def __init__(self, m):
        self.by_sha = {d["sha256"]: d for d in m["docs"] if d["expected_outcome"] == "extract"}
        self.seen = []

    def supports_mime(self, mime): return True

    def extract(self, system, text, image=None, mime=None):
        payload = image if image is not None else (text or "").encode("utf-8")
        sha = manifest.sha256_bytes(payload); self.seen.append((sha, mime))
        d = self.by_sha.get(sha)
        if d is None: raise LookupError(f"oracle received content (sha256 {sha[:12]}, {len(payload)} bytes, mime {mime}) that is not in the manifest")
        lab = d["labels"]
        return json.dumps(dict(**{k: lab[k] for k in ("doc_type", "date", "total", "counterparty", "addressed_to")}, vat_number_present=lab.get("vat_number_present", False),
                               confidence={k: 1.0 for k in ("doc_type", "date", "total", "counterparty")}))
