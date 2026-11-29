"""A stand-in transactional email provider on a real loopback HTTP socket (M7). It behaves like a real one in the ways that matter for safety, and it
sends nothing anywhere: messages are kept in memory.

  POST /v1/messages   {"to", "subject", "text", "idempotency_key"} with "Authorization: Bearer <key>" -> 202 {"id"}; the same idempotency key again
                      -> 200 with the SAME id (a provider-side duplicate guard, as real providers offer)
  GET  /v1/messages?idempotency_key=K -> 200 {"id", "status"} or 404   (used to reconcile an unknown outcome)
  Webhooks: `emit(url, secret, kind, message_id)` POSTs a signed event (HMAC-SHA256 over "<timestamp>.<body>") to the app.

A test scripts the next answers with `script`: ("status", code[, headers]), ("accept_then_drop",) = accept and record the message, then close the
connection without an answer (a timeout after acceptance), ("drop",) = close without accepting, ("sleep", s)."""
import hashlib, hmac, http.server, json, socket, threading, time, uuid
import httpx


class Handler(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *a): pass

    def _json(self, code, body):
        b = json.dumps(body).encode()
        self.send_response(code); self.send_header("Content-Type", "application/json"); self.send_header("Content-Length", str(len(b))); self.end_headers(); self.wfile.write(b)

    def do_GET(self):
        srv = self.server.owner
        if self.headers.get("Authorization") != f"Bearer {srv.key}": return self._json(401, {"error": "unauthorized"})
        from urllib.parse import parse_qs, urlparse
        k = (parse_qs(urlparse(self.path).query).get("idempotency_key") or [""])[0]
        m = srv.by_key.get(k)
        return self._json(200, {"id": m["id"], "status": "accepted"}) if m else self._json(404, {"error": "not_found"})

    def do_POST(self):
        srv = self.server.owner
        n = int(self.headers.get("Content-Length", "0")); raw = self.rfile.read(n)
        step = srv.script.pop(0) if srv.script else None
        srv.requests.append({"path": self.path, "auth_ok": self.headers.get("Authorization") == f"Bearer {srv.key}", "body": json.loads(raw or b"{}")})
        if step and step[0] == "sleep": time.sleep(step[1]); step = srv.script.pop(0) if srv.script else None
        if step and step[0] == "drop": self.close_connection = True; self.connection.shutdown(socket.SHUT_RDWR); return
        if step and step[0] == "status":
            hdr = step[2] if len(step) > 2 else {}
            b = json.dumps({"error": "scripted"}).encode()
            self.send_response(step[1]); [self.send_header(k, v) for k, v in hdr.items()]
            self.send_header("Content-Length", str(len(b))); self.end_headers(); self.wfile.write(b); return
        if self.headers.get("Authorization") != f"Bearer {srv.key}": return self._json(401, {"error": "unauthorized"})
        body = json.loads(raw or b"{}")
        k = body.get("idempotency_key")
        if not k or not body.get("to") or not body.get("text"): return self._json(422, {"error": "invalid"})
        if k in srv.by_key: return self._json(200, {"id": srv.by_key[k]["id"], "duplicate": True})
        m = {"id": "msg_" + uuid.uuid4().hex, "to": body["to"], "subject": body.get("subject"), "text": body["text"], "idempotency_key": k}
        srv.by_key[k] = m; srv.messages.append(m)
        if step and step[0] == "accept_then_drop": self.close_connection = True; self.connection.shutdown(socket.SHUT_RDWR); return
        return self._json(202, {"id": m["id"]})


class FakeMailProvider:
    def __init__(self, key="fake-mail-key-not-real"):
        self.key, self.script, self.requests, self.messages, self.by_key = key, [], [], [], {}

    def __enter__(self):
        self.httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler); self.httpd.owner = self
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.httpd.server_address[1]}"
        return self

    def __exit__(self, *a): self.httpd.shutdown(); self.httpd.server_close()


def sign(secret: str, body: bytes, ts: int | None = None) -> dict:
    ts = int(time.time()) if ts is None else ts
    sig = hmac.new(secret.encode(), f"{ts}.".encode() + body, hashlib.sha256).hexdigest()
    return {"X-Mail-Timestamp": str(ts), "X-Mail-Signature": sig, "Content-Type": "application/json"}


def event(kind: str, message_id: str, event_id: str | None = None) -> bytes:
    return json.dumps({"id": event_id or "evt_" + uuid.uuid4().hex, "type": kind, "message_id": message_id,
                       "occurred_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())}).encode()


def emit(client_or_url, secret, kind, message_id, event_id=None, ts=None, tamper=False):
    body = event(kind, message_id, event_id)
    h = sign(secret, body, ts)
    if tamper: body = body.replace(b'"type": "', b'"type": "x', 1)
    if hasattr(client_or_url, "post"): return client_or_url.post("/v1/webhooks/mail", content=body, headers=h)
    return httpx.post(client_or_url + "/v1/webhooks/mail", content=body, headers=h)
