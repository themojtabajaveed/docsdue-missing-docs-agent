"""A stand-in model provider on a real loopback HTTP socket, speaking the Gemini (generateContent) and OpenAI-compatible (chat/completions) wire
formats. Used by the extraction tests and the M4 lifecycle; it is never a model and nothing it returns is evidence of model quality.

Default behaviour ("reader"): it reads the page-tagged document text it was sent and reports, verbatim, the lines a careful reader would quote
(first line = counterparty; 'Invoice date:' / 'Date:'; 'Total due:' / 'Total:'; 'Billed to:'; 'Statement period: X to Y'). Pictures get a reply
too (with quotes it cannot have checked), so tests can see that such replies are never verified.
A test can script the next answers (`FakeProvider.script`) with:
  ("status", code, headers, json_body)    an HTTP error or any status
  ("reply", text)                         a 200 whose model text is `text` (malformed, injected, hallucinated...)
  ("model", name)                         a valid reader reply that claims to come from model `name`
  ("sleep", seconds)                      wait before answering (timeouts)
  ("reset",)                              close the connection without an answer
  ("truncate",)                           send half a JSON body and close
Every request is kept in `requests` (path, headers without the key value, parsed body) for assertions.
Run standalone:  python tests/fake_provider.py --port 0   (prints the port; script with --script JSON)."""
import argparse, http.server, json, re, socket, sys, threading, time

MODEL_IN_PATH = re.compile(r"/models/([^:/]+):generateContent$")


def reader_reply(user_text: str, has_file: bool) -> dict:
    fields = {k: None for k in ("document_date", "total", "counterparty", "addressed_to", "period_start", "period_end")}
    pages = re.split(r"^=== Page (\d+) ===$", user_text, flags=re.M)
    by_page = [(int(pages[i]), pages[i + 1]) for i in range(1, len(pages) - 1, 2)] if len(pages) > 1 else []
    doc_type = "other"
    for no, text in by_page:
        lines = [l.strip() for l in text.strip().splitlines() if l.strip() and not l.startswith("<<<")]
        first = lines[1] if lines and "," in lines[0] and len(lines) > 1 else lines[0] if lines else ""        # skip a CSV header line
        if no == 1 and first and fields["counterparty"] is None and not re.search(r"\d|,", first): fields["counterparty"] = {"text": first, "page": no, "quote": first}
        for l in lines:
            low = l.lower()
            m = re.match(r"(?:invoice date|date|receipt date|statement date)\s*[:,]\s*(.+)$", l, re.I)
            if m and fields["document_date"] is None: fields["document_date"] = {"text": m[1].strip(), "page": no, "quote": l}
            m = re.match(r"(?:total due|total|amount due|balance)\s*[:,]\s*(.+)$", l, re.I)
            if m and fields["total"] is None: fields["total"] = {"text": m[1].strip(), "page": no, "quote": l}
            m = re.match(r"billed to\s*:\s*(.+)$", l, re.I)
            if m and fields["addressed_to"] is None: fields["addressed_to"] = {"text": m[1].strip(), "page": no, "quote": l}
            m = re.match(r"statement period\s*[:,]?\s*(.+?) to (.+)$", l, re.I)
            if m: fields["period_start"] = {"text": m[1].strip(), "page": no, "quote": l}; fields["period_end"] = {"text": m[2].strip(), "page": no, "quote": l}
            if "invoice" in low and doc_type == "other": doc_type = "purchase_invoice"
            if "statement" in low: doc_type = "bank_statement"
            if "receipt" in low and doc_type == "other": doc_type = "purchase_receipt"
    if has_file and not by_page:                                       # a picture: the fake 'sees' a receipt it cannot quote verifiably
        doc_type = "purchase_receipt"
        fields["total"] = {"text": "£4.20", "page": 1, "quote": "TOTAL £4.20"}
    return {"doc_type": doc_type, "fields": fields, "vat_number_present": None, "confidence": {k: 0.9 for k, v in fields.items() if v}}


class Handler(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    def log_message(self, *a): pass

    def do_POST(self):
        srv: "FakeProvider" = self.server.owner
        n = int(self.headers.get("content-length") or 0)
        raw = self.rfile.read(n)
        try: body = json.loads(raw)
        except ValueError: body = None
        headers = {k.lower(): ("<present>" if k.lower() in ("x-goog-api-key", "authorization") else v) for k, v in self.headers.items()}
        srv.requests.append({"path": self.path, "headers": headers, "body": body, "key_ok": srv.key is None or self.headers.get("x-goog-api-key") == srv.key
                             or self.headers.get("authorization") == f"Bearer {srv.key}"})
        step = srv.script.pop(0) if srv.script else None
        gemini = bool(MODEL_IN_PATH.search(self.path))
        model = MODEL_IN_PATH.search(self.path)[1] if gemini else (body or {}).get("model")
        if step and step[0] == "sleep": time.sleep(step[1]); step = srv.script.pop(0) if srv.script else None
        if step and step[0] == "reset":
            try: self.connection.shutdown(socket.SHUT_RDWR)
            except OSError: pass
            self.close_connection = True; return
        if step and step[0] == "status": return self._send(step[1], step[3] if len(step) > 3 else {}, step[2] if len(step) > 2 else {})
        if step and step[0] == "model": model = step[1]; step = None
        if step and step[0] == "reply": text = step[1]
        else:
            if gemini:
                parts = (body or {}).get("contents", [{}])[0].get("parts", [])
                user, has_file = " ".join(p.get("text", "") for p in parts), any("inline_data" in p for p in parts)
            else:
                c = (body or {}).get("messages", [{}, {}])[-1].get("content", "")
                user, has_file = (c if isinstance(c, str) else " ".join(x.get("text", "") for x in c if x.get("type") == "text")), not isinstance(c, str)
            text = json.dumps(reader_reply(user, has_file))
        if step and step[0] == "truncate":
            payload = json.dumps(self._wrap(gemini, model, text)).encode()
            self.send_response(200); self.send_header("content-type", "application/json"); self.send_header("content-length", str(len(payload))); self.end_headers()
            self.wfile.write(payload[: len(payload) // 2]); self.wfile.flush(); self.close_connection = True
            try: self.connection.shutdown(socket.SHUT_RDWR)
            except OSError: pass
            return
        self._send(200, self._wrap(gemini, model, text))

    @staticmethod
    def _wrap(gemini, model, text):
        if gemini:
            return {"candidates": [{"content": {"parts": [{"text": text}], "role": "model"}, "finishReason": "STOP"}], "modelVersion": model,
                    "usageMetadata": {"promptTokenCount": 100, "candidatesTokenCount": 40}}
        return {"model": model, "choices": [{"message": {"role": "assistant", "content": text}}], "usage": {"prompt_tokens": 100, "completion_tokens": 40}}

    def _send(self, code, body, headers=None):
        payload = json.dumps(body).encode()
        self.send_response(code)
        for k, v in (headers or {}).items(): self.send_header(k, v)
        self.send_header("content-type", "application/json"); self.send_header("content-length", str(len(payload))); self.end_headers()
        self.wfile.write(payload)


class FakeProvider:
    def __init__(self, key=None, port=0):
        self.script, self.requests, self.key = [], [], key
        self.httpd = http.server.ThreadingHTTPServer(("127.0.0.1", port), Handler)
        self.httpd.owner = self; self.httpd.daemon_threads = True
        self.port = self.httpd.server_address[1]
        self.url = f"http://127.0.0.1:{self.port}"
        self._t = threading.Thread(target=self.httpd.serve_forever, daemon=True)

    def __enter__(self): self._t.start(); return self
    def __exit__(self, *a): self.httpd.shutdown(); self.httpd.server_close()


if __name__ == "__main__":
    ap = argparse.ArgumentParser(); ap.add_argument("--port", type=int, default=0); ap.add_argument("--key"); ap.add_argument("--script", default="[]")
    a = ap.parse_args()
    f = FakeProvider(a.key, a.port); f.script = [tuple(x) for x in json.loads(a.script)]
    print(f.port, flush=True)
    try: f.httpd.serve_forever()
    except KeyboardInterrupt: pass
