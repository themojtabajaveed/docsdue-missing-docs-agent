# M7 plan: optional sandbox email transport and send reconciliation

Status: **built**, 12 Oct 2026.
- **Not approved, so not done:** sending any external message, choosing or paying for a provider, creating an account.
- **Consequence:** M7 is built and tested **only against a loopback fake email provider**.
- **What the brief says for this case:** "If credentials/authorization missing, keep this milestone blocked and retain the usable review-only mode". So the real-provider adapter and the founder-owned sandbox send are **blocked**, and review-only export stays the default.

## What the brief asks for (M7)

- **Build:**
  - ONE approved provider adapter: least privilege, a fixed sending identity, approved recipient configuration;
  - a transactional outbox with idempotency and a receipt status;
  - a sandbox allowlist, with at most one controlled test message per intent;
  - drafting and approval kept separate from dispatch, and live mode off by default.
- **Tests:** `make test-dispatch`, `make test-send-races`, `make verify-m7`.
  - Deterministic tests against a fake provider, plus a separately authorised sandbox account.
  - Failure cases: a crash before and after the provider accepts, repeated webhooks, a bounce, a revoked credential, a double click, a document arriving before dispatch.
  - Authenticated webhook signatures.
  - A timeout after acceptance gives an unknown status and reconciliation, not a blind resend.
- **Acceptance:**
  - Unapproved, stale and wrong-recipient sends are blocked.
  - Duplicate external sends are prevented or reconciled.
  - A receipt means accepted, not necessarily delivered or read.

## Decisions taken

| # | Decision | Taken |
|---|---|---|
| 1 | Provider | **None chosen.** A provider-neutral adapter interface plus a loopback fake that behaves like a real transactional email API: idempotency keys, message ids, delivery and bounce webhooks signed with HMAC, lookup by idempotency key. The real adapter waits for the founder to choose a provider and authorise an account. |
| 2 | Modes | `MDA_SEND_MODE` = `off` (the default: review-only, the send-intent endpoint answers 409 `sending_disabled`) or `fake` (the loopback fake, tests and demo only). A live mode **does not exist** in code; adding one is a separate, authorised change. |
| 3 | Recipients | Even in fake mode, an intent is created only for a recipient on the practice's **send allowlist** (admin-managed, audited). It must also equal the client's current contact address and the approved recipient. |
| 4 | Outbox | A `send_intents` row is created in the same transaction that re-checks the approval, then dispatched by a worker with a lease. The idempotency key is the intent id. One intent per approval: a double click returns the same intent. |
| 5 | Before dispatch | Under a lock the worker re-checks the approval's validity (latest version, checklist version, contact, approver role), the allowlist and the mode. Anything stale cancels the intent with a reason (`stale_before_dispatch`), so a document arriving before dispatch stops the send. |
| 6 | Unknown outcomes | A timeout or connection loss after the request may have been accepted marks the intent `unknown`. Reconciliation asks the provider by idempotency key and never sends blindly again. A permanent error (401, 403, 422) is final and escalated. A 429 or 5xx *before* acceptance is retried with backoff, under the same idempotency key. |
| 7 | Webhooks | `POST /v1/webhooks/email` with an HMAC-SHA256 signature over the timestamp and body (secret from the environment, never logged), a 5-minute tolerance, and dedupe by provider event id. Repeated or reordered events cannot move a status backwards: accepted, then delivered or bounced. A bounce raises a notice for staff. |
| 8 | Status words | `queued`, `dispatching`, `accepted` (handed to the provider), `delivered` (the provider says so), `bounced`, `failed`, `unknown`, `cancelled`. Nothing says "read". |

## Build order

1. **Migration 0010:**
   - `send_allowlist`;
   - `send_intents` (state machine, idempotency, lease, a fence);
   - `send_events` (append-only provider events, deduped);
   - forced row-level security, plus a narrow definer role for the dispatcher's cross-tenant claim (the M3 and M4 pattern).
2. **Transport:** `src/dispatch/` with the adapter interface, the fake adapter, the dispatcher worker (claim, re-check, send, record, reconcile) and webhook verification. Plus `tests/fake_mail_provider.py`, the loopback fake.
3. **API:**
   - `POST /drafts/{id}/send-intents` (the brief's endpoint) and `GET /send-intents/{id}`;
   - admin allowlist endpoints;
   - the webhook endpoint.
   - The staff screen shows "Send through the test transport" only when the mode is `fake`.
4. **Tests:**
   - **Dispatch:** happy path, allowlist, modes, roles, other practices.
   - **Send races:** crash before or after acceptance (fault injection), timeout after acceptance (unknown, then reconcile), double click, concurrent dispatchers, document arrival before dispatch, revoked credential, repeated, reordered and forged webhooks, bounce.
5. **Evidence and docs:** a lifecycle transcript, a negative check and `make verify-m7`; M0–M6 regressions; ADR-013, M7.md, STATUS and risks. Then a PR, merged when green.

## Not in M7

- A real provider, an account or any real message (blocked).
- Reminders (M8).
- Inbound replies.
- Attachments.
- CC.
