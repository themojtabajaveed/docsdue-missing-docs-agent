"""Email transport for send intents (M7). ONE adapter exists: the loopback test fake (tests/fake_mail_provider.py). It refuses any address that is not
http://127.0.0.1 or http://localhost, so this code cannot reach a real provider; adding a real one is a separate, authorised change (ADR-013).

Every answer is classified, so the dispatcher never guesses:
  accepted(id)   the provider took the message (2xx with an id)
  retry(after)   the provider did NOT take it and said try later (429, 5xx before any acceptance)
  permanent      the provider refused it for good (401/403 = credential problem, 4xx = bad request); never retried, escalated to staff
  unknown        the request may have been accepted but no answer came (timeout, reset, truncated reply): reconcile, never resend blindly"""
import dataclasses, os
from urllib.parse import urlparse
import httpx

MODES = ("off", "fake")


@dataclasses.dataclass(frozen=True)
class Outcome:
    kind: str                       # accepted | retry | permanent | unknown
    message_id: str | None = None
    detail: str = ""
    retry_after: float | None = None


class TransportError(RuntimeError): pass


def mode(env=os.environ) -> str:
    m = env.get("MDA_SEND_MODE", "off")
    if m not in MODES: raise TransportError(f"MDA_SEND_MODE must be one of {MODES} (there is no live mode)")
    return m


class FakeTransport:
    name = "fake"

    def __init__(self, env=os.environ, timeout=5.0):
        url = env.get("MDA_MAIL_URL", "")
        u = urlparse(url)
        if u.scheme != "http" or u.hostname not in ("127.0.0.1", "localhost"): raise TransportError("the fake transport only talks to a loopback address")
        self.url, self.key, self.timeout = url.rstrip("/"), env.get("MDA_MAIL_KEY", ""), timeout
        if not self.key: raise TransportError("MDA_MAIL_KEY is not set")

    def _h(self): return {"Authorization": f"Bearer {self.key}"}

    def send(self, idempotency_key: str, to: str, subject: str, text: str) -> Outcome:
        try:
            r = httpx.post(f"{self.url}/v1/messages", headers=self._h(), json={"to": to, "subject": subject, "text": text, "idempotency_key": idempotency_key}, timeout=self.timeout)
        except (httpx.TimeoutException, httpx.RemoteProtocolError, httpx.ReadError, httpx.WriteError) as e:
            return Outcome("unknown", detail=type(e).__name__)                    # it may have arrived: reconcile, do not resend
        except httpx.ConnectError as e:
            return Outcome("retry", detail="connect_error", retry_after=30)       # nothing reached the provider
        if r.status_code in (200, 202):
            try: mid = r.json()["id"]
            except Exception: return Outcome("unknown", detail="accepted_without_a_readable_id")
            return Outcome("accepted", message_id=mid)
        if r.status_code == 429 or 500 <= r.status_code < 600:
            ra = r.headers.get("Retry-After")
            try: after = float(ra) if ra else 60.0
            except ValueError: after = 60.0
            return Outcome("retry", detail=f"http_{r.status_code}", retry_after=min(max(after, 1.0), 3600.0))
        return Outcome("permanent", detail="credential_rejected" if r.status_code in (401, 403) else f"http_{r.status_code}")

    def lookup(self, idempotency_key: str) -> Outcome:
        """Did the provider accept a message with this key? accepted(id) | permanent (it has none: safe to queue again) | unknown (cannot tell)."""
        try: r = httpx.get(f"{self.url}/v1/messages", params={"idempotency_key": idempotency_key}, headers=self._h(), timeout=self.timeout)
        except httpx.HTTPError as e: return Outcome("unknown", detail=type(e).__name__)
        if r.status_code == 200:
            try: return Outcome("accepted", message_id=r.json()["id"])
            except Exception: return Outcome("unknown", detail="unreadable_lookup")
        if r.status_code == 404: return Outcome("permanent", detail="not_found")
        return Outcome("unknown", detail=f"http_{r.status_code}")


def transport_for(m: str, env=os.environ):
    if m == "fake": return FakeTransport(env)
    raise TransportError("sending is off (review-only)")
