"""Bounded failover across the APPROVED configs of one tenant's policy, in order. Nothing here can add a provider: the list comes in from the
policy, and every config in it must already be approved for the data's purpose (checked by the caller and again in the database).

Caps (per document): at most `max_calls` HTTP calls across the whole chain and `deadline_s` of wall time; each call is first RESERVED in the
database against the per-job and per-tenant-per-day budgets (reserve() returning False ends the run: budget_exhausted).
Per outcome:
  ok + valid reply          done
  ok + invalid reply        one more try on the same config if calls remain, else the next config (malformed_json / schema_invalid)
  rate_limited, server_error, timeout, network    wait Retry-After (or exponential backoff with full jitter) and retry the same config,
                            but only if the wait fits both max_wait and the deadline; otherwise the next config
  quota_exhausted           this config is done for today (block_for_today), next config
  auth/model_not_found/model_mismatch    permanent: open the circuit for this config (open_circuit), next config
  bad_request               this input cannot go to this config, next config
A config that cannot take the input (a picture to a text-only model) is SKIPPED without a call: there is never a call with no document.
If nothing produced a valid reply, the result says why; the caller keeps the upload and shows a recoverable state."""
import dataclasses, random, time
from . import prompt, schema
from .providers import Adapter, CallResult, Document

PERMANENT = {"auth", "model_not_found", "model_mismatch"}
TRANSIENT = {"server_error", "timeout", "network"}


@dataclasses.dataclass
class Attempt:
    config_id: str
    outcome: str                      # a providers outcome, or malformed_json | schema_invalid | refused_budget | skipped_unsupported_input | skipped_blocked
    http_status: int | None = None
    retry_after: float | None = None
    model_seen: str | None = None
    input_tokens: int | None = None
    output_tokens: int | None = None
    latency_ms: int = 0
    reply: str | None = None
    detail: str = ""


@dataclasses.dataclass
class ChainResult:
    ok: bool
    config_id: str | None
    reply: schema.Reply | None
    raw: str | None
    reason: str | None                # when not ok: budget_exhausted | deadline | all_configs_resting | no_provider_could_take_input | all_providers_failed:<last>
    attempts: list


def backoff(k: int, rng, base=1.0, cap=20.0) -> float:
    return rng.uniform(0, min(cap, base * (2 ** k)))


def run(adapters: list[Adapter], doc: Document, *, reserve, record, blocked=lambda cfg: False, block_for_today=lambda cfg: None,
        open_circuit=lambda cfg: None, max_calls=3, deadline_s=90.0, max_wait=30.0, clock=time.monotonic, sleep=time.sleep, rng=None) -> ChainResult:
    rng = rng or random.Random()
    start, calls, attempts, last = clock(), 0, [], None
    user = prompt.frame(doc.pages)

    def note(a: Attempt):
        attempts.append(a); record(a)

    took_any, resting = False, False
    for ad in adapters:
        cfg = ad.cfg
        if not ad.can_take(doc): note(Attempt(cfg.id, "skipped_unsupported_input", detail=f"{doc.mime} to a model without that input")); continue
        if blocked(cfg): resting = True; note(Attempt(cfg.id, "skipped_blocked", detail="quota exhausted today or circuit open")); continue
        took_any, k, invalid_tries = True, 0, 0
        while calls < max_calls:
            left = deadline_s - (clock() - start)
            if left <= 1: return ChainResult(False, None, None, None, "deadline", attempts)
            if not reserve(cfg): note(Attempt(cfg.id, "refused_budget")); return ChainResult(False, None, None, None, "budget_exhausted", attempts)
            calls += 1
            r: CallResult = ad.call(prompt.SYSTEM, user, doc, timeout=min(45.0, left))
            a = Attempt(cfg.id, r.outcome, r.http_status, r.retry_after, r.model_seen, r.input_tokens, r.output_tokens, r.latency_ms, r.reply, r.detail)
            if r.outcome == "ok":
                p = schema.parse(r.reply, doc.n_pages)
                if p.reply is not None: note(a); return ChainResult(True, cfg.id, p.reply, r.reply, None, attempts)
                a.outcome, a.detail = p.error, p.detail; note(a); last = p.error
                invalid_tries += 1
                if invalid_tries >= 2: break
                continue
            note(a); last = r.outcome
            if r.outcome in PERMANENT: open_circuit(cfg); break
            if r.outcome == "quota_exhausted": block_for_today(cfg); break
            if r.outcome == "bad_request": break
            wait = r.retry_after if r.retry_after is not None else backoff(k, rng)
            k += 1
            if wait > max_wait or wait > deadline_s - (clock() - start) - 2: break        # a wait that does not fit: move on, never clip and hammer
            if calls >= max_calls: break
            sleep(wait)
        if calls >= max_calls: break
    if not took_any: return ChainResult(False, None, None, None, "all_configs_resting" if resting else "no_provider_could_take_input", attempts)
    return ChainResult(False, None, None, None, f"all_providers_failed:{last}" if last else "all_providers_failed", attempts)
