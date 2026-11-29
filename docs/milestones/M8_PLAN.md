# M8 plan: "Open in Gmail" and `mailto:` hand-off of an approved chase

Status: **plan (revision 3, plus the R44 and R47 decisions in section 8a), written before any M8 code.**

This is revision 3 (13 Oct 2026). It follows this product decision:
- **Build first:** the "Open in Gmail" compose link, plus `mailto:`, pre-filled with the recipient, subject and body. The accountant approves the chase and then clicks Send in their own account.
- **Later phase:** per-accountant mailbox connection. M8 designs for it but does not build it (section 9).

Revision 2 of this plan numbered these options the opposite way round. This revision follows the descriptions above, not the old numbers.

Constraints that bind everything below:
- No credentials in chat; a vault flow supplies any credential.
- The first real send goes only to the operator's own address, and only after that exact test message is approved.
- Nothing paid, nothing published, and nothing sent externally without explicit approval.
- No merge until this plan and the change itself are approved.

**What M8 means for those constraints:**
- **No credentials.** M8 needs no OAuth, no Google Cloud project and no API key.
- **No sending by the system.** M8's code never contacts Google or any mail server. The accountant's own browser and mail client do the sending, when the accountant presses Send.
- **No sending by me.** I will not press Send anywhere.

## 1. What the accountant sees

On an approved draft whose approval is still valid, under the M6 rules, the draft panel shows three buttons:
1. **Open in Gmail.** This opens `https://mail.google.com/mail/?view=cm&fs=1&to=…&su=…&body=…` in a new tab, with the approved recipient, subject and body filled in. The accountant checks the From address and the text, then presses Send in Gmail.
2. **Open in mail app.** This opens `mailto:<recipient>?subject=…&body=…` in the device's default mail client (Outlook, Apple Mail and so on). The accountant presses Send there.
3. **Copy text.** This is the existing M6 export: a plain-text file and the clipboard.

After a hand-off, the panel asks: **"Did you send it?"** It offers "Yes, I sent it unchanged", "I changed it before sending" (a short note is required) and "Not yet". The answer is recorded and audited (section 3).

The screen states the limits plainly:
- "You are sending this from your own mailbox. Send it once, to this address, unchanged."
- "The system cannot see whether it was sent."

## 2. How it fits the existing locks

| Lock | How M8 applies it |
|---|---|
| **Approval is valid, and bound to the exact message, recipient and checklist version (M6)** | The links are built **only by the server**, in a new hand-off endpoint, `POST /drafts/{id}/handoffs` with `{kind: "gmail" \| "mailto" \| "text"}`. It runs the same check as M6's export, under the job's checklist lock. A stale approval (an edit, a document arrival, a contact change, a revoked approver) gets 409 and **no link**. The link is built from the **approved** recipient, subject and body. Before encoding, the database's hash of those three is re-checked against the decision's `message_sha256`. |
| **Recipient** | Exactly one address: the approved one, which equals the client's current contact address. There is no CC or BCC. The address is checked again when the link is built: it must be one plain address, with no `,` `;` `?` `&` `%` CR LF or NUL. Every field is percent-encoded, so nothing in the subject or body can add a header or a recipient (tested with hostile input). |
| **Allowlist (M7)** | **Does not apply.** The system sends nothing, so there is nothing to gate. The M7 allowlist still governs the M7 test transport, unchanged. |
| **One message per approval (M7)** | Enforced for **what we hand over**. All hand-offs for one approval are recorded against that decision in `draft_handoffs`.<br>• Re-opening a link for the same decision is allowed, because a tab may be closed by mistake. It is logged, and the panel warns: "You opened this 2 times. Send it only once."<br>• **A hand-off and a system send cannot both happen for one approval.** A database trigger refuses a `send_intent` for a decision that has a hand-off, and refuses a hand-off for a decision that has a `send_intent` (decision D3).<br>• What the accountant actually does in Gmail is outside the system (section 4). |
| **Re-check before sending (M7)** | Done at the moment the link is built. After that, a stale approval cannot be withdrawn from a Gmail tab that is already open. The panel shows the staleness when the accountant returns, for example "A document arrived after you opened this. Check before sending." |
| **Roles, MFA and other practices** | As for M6 export: a reviewer or admin, admins with MFA; read-only members get 403; another practice gets 404. |

## 3. Data and code changes (after approval)

- **Migration `0011_handoffs`:**
  - **`draft_handoffs`.** Append-only, with tenant, job, draft, decision, `kind` (`gmail`, `mailto` or `text`), `message_sha256`, actor and time.
    - A guard requires the decision to be an `approve` matching the draft's hash, recipient and checklist version (the same rule as `draft_exports`).
    - It also refuses a hand-off if a `send_intent` exists for the decision.
    - The M6 `draft_exports` table is kept unchanged, and the M6 export also writes a `text` hand-off from now on.
  - **`staff_send_reports`.** At most one per decision (`UNIQUE (tenant_id, decision_id)`), recording `sent_unchanged`, `sent_changed` (with a required note) or `not_sent`, plus the actor and time.
    - It is allowed only if a hand-off exists for that decision.
    - It is allowed even if the approval went stale later, because the accountant may already have sent it.
    - It is append-only. A correction is a new row of kind `correction`, with a reason, and is limited to one.
  - **Send intents.** The `send_intents` guard gains a check that refuses an intent for a decision that has a hand-off.
- **`src/drafts/handoff.py`:**
  - pure functions that turn the approved fields into the Gmail URL and the `mailto:` URI;
  - the address check;
  - the length limits: the Gmail button is offered only if its URL is under 8,000 characters, and `mailto:` only under 1,800, otherwise "Copy text" (decision D5).
- **API:**
  - `POST /drafts/{id}/handoffs`, which returns `{kind, url, opened_count}`;
  - `POST /drafts/{id}/send-report`;
  - the draft and board views show `handed_off`, `reported_sent`, `reported_sent_changed` and `reported_not_sent`;
  - the timeline records "Opened in Gmail by X", "X reports it was sent unchanged from their own mailbox" and similar.
- **Screen:**
  - the buttons are `<a target="_blank" rel="noopener noreferrer">` elements whose `href` comes from the API, only after the POST succeeds;
  - the "Did you send it?" prompt and the warnings;
  - the existing strict CSP (`script-src 'self'`) needs no change, because navigation to `mailto:` and `https:` is not script.
- **No new dependency, and no network access** from the server.

## 4. What can and cannot be tracked

| Event | Known? | How |
|---|---|---|
| A valid approval was handed off, by whom, how and how often | **Yes** | `draft_handoffs`, audited |
| The accountant says it was sent, unchanged or changed | **Yes, as their statement** | `staff_send_reports`, audited, shown with their name: "reported by X" |
| It was actually sent | **No** | Nothing reaches the system. Gmail and the mail app are outside it. |
| It was sent unchanged, to the approved recipient only | **No** | The accountant can edit any field, or add CC or BCC, in Gmail before sending. Their report is the only signal. |
| It was sent once | **No** | We warn about repeated opens; we cannot see repeated sends |
| Delivered, bounced, read or replied to | **No** | A bounce lands in the accountant's own inbox |
| The Gmail account it was sent from | **No** | The link opens in whichever Google account the browser is signed into. The panel says "Check the From address before you send." |

Status words never say "sent" without "reported by". The board's "chased" filter counts reported sends, and shows unreported hand-offs separately ("opened, not confirmed").

## 5. Known limits of the links (stated in M8.md)

- **The Gmail compose URL is not an official Google API.**
  - Its parameters (`view=cm`, `fs=1`, `to`, `su`, `body`) are widely used but undocumented, and Google could change them without notice.
  - Reported behaviour: Gmail on mobile web ignores the pre-filled fields, and a pre-filled body can stop Gmail adding the user's signature.
  - The `mailto:` button is the fallback on mobile.
- **The body travels in a URL.**
  - The Gmail link puts the client's name, the period and the list of missing documents into a URL that is sent to Google and kept in browser history.
  - That is acceptable for **synthetic data**. Before **real client data**, the founder decides whether the Gmail link is allowed, or only `mailto:` and copy (decision D4). `mailto:` is handled on the device and not sent to any server by us.
- **Length:** the limits in section 3 are deliberately conservative, and will be measured in the browser tests.
- **Line endings:** `mailto:` bodies use `%0D%0A`, as RFC 6068 requires, and the Gmail body uses `%0A`. Both decode to exactly the approved text (property-tested).

## 6. Tests (no network, no credentials)

- **`make test-handoff`**, covering units and properties:
  - For arbitrary Unicode subjects and bodies, including `& ? # % + = ;`, newlines and emoji, decoding the Gmail URL's `to`, `su` and `body`, and the `mailto:` URI, gives **exactly** the approved recipient, subject and body (Hypothesis).
  - No input can produce a second recipient, a `cc` or `bcc` parameter, or a header. Hostile recipients (`a@b.example,c@d.example`, `a@b.example?bcc=x`, CR/LF) are refused.
  - The length limits and their fallbacks.
- **API and database:**
  - hand-off only for a valid approval;
  - 409 after an edit, a document arrival, a contact change or a revoked approver;
  - roles, MFA and another practice;
  - re-opens counted;
  - a hand-off and a send intent are mutually exclusive, in both orders, enforced in the database without the application;
  - one send report per decision, only after a hand-off, a changed send needs a note, and corrections are limited;
  - the guards hold against a superuser (triggers).
- **Browser (Chromium, 390 px and 1280 px):**
  - the buttons appear only on a valid approval, and their `href` equals the API's value;
  - `rel="noopener noreferrer"`;
  - the "Did you send it?" flow;
  - keyboard reach and axe (no serious or critical issue);
  - screenshots;
  - the browser is stopped at navigation to `mail.google.com` and to `mailto:`, recording the URL. No request leaves the test machine.
- **R44 and R47:**
  - With four-eyes off (the default), an author can approve, unchanged from M6.
  - With it on, an author's approval is refused at the API and the database, a different reviewer's approval is accepted, and switching it on makes an author's existing approval stale.
  - Only an admin with MFA can change the setting, and the change is audited.
  - A reported bounce marks the chase failed and flags the job "not delivered" (on the board, the job page and the filter); nothing is re-sent; the flag clears only after a new chase. An M7 `bounced` event behaves the same way.
- **Regressions:** the M7 send-intent tests still pass, plus a new test that an exported or handed-off approval cannot get a send intent. The full M0–M7 suite still passes.
- **Negative check:** about 20 planted defects, including:
  - a link for a stale approval;
  - an unencoded subject;
  - a second recipient let through;
  - `cc` or `bcc` accepted;
  - a dropped hand-off and send-intent exclusion;
  - a report without a hand-off;
  - two reports per decision;
  - an `href` set before the POST;
  - `noopener` dropped.
- **`make verify-m8`:**
  - the junit floors;
  - the lifecycle transcript: approve, hand off through Gmail and `mailto:`, report it sent, and see a stale approval refused;
  - the negative check, the M0–M7 regressions, and the evidence scan.

## 7. The founder's acceptance test (a real email, sent by the founder)

M8's code sends nothing. The only real email in M8 is one the founder sends personally, from their own Gmail, to their own address. Steps:

1. **Start the demo with the founder's address.** The founder runs `MDA_DEMO_CONTACT_EMAIL=<their own address> python scripts/demo.py` on their own machine.
   - That one synthetic client's contact address becomes theirs. The variable is read at run time and never written to the repo or the evidence.
   - Without it, the demo keeps `.example.test` addresses, which go nowhere.
2. **Approve the draft.** The tester signs in with the reviewer role and approves that client's draft. The panel shows the exact recipient, subject, body and message hash.
3. **Approve the test.** I post that preview (the hash, the fields and the founder's own address as recipient) and stop. The founder approves that exact test.
4. **Send.** The founder clicks **Open in Gmail**, checks that the pre-filled message matches the preview, and presses Send in Gmail. Then they click "Yes, I sent it unchanged".
5. **Repeat for `mailto:`**, if wanted.
6. **Record the result.** The founder confirms receipt. That confirmation, with the hash and the time but no address, goes into `artifacts/milestones/M8/acceptance.md` as a human acceptance step.

## 8. Open decisions

| # | Decision | Recommendation |
|---|---|---|
| D1 | Which buttons | **Gmail, `mailto:` and Copy text.** `mailto:` covers Outlook and Apple Mail users and mobile, and Copy is the universal fallback. |
| D2 | Is the "Did you send it?" report required? | **Optional but prompted.** An unreported hand-off shows as "opened, not confirmed" and never as sent. Making it mandatory would only produce reflexive clicks. |
| D3 | Can one approval be both handed off and sent by the system? | **No: they are mutually exclusive in the database.** It is the only way to keep "one message per approval" across both paths. A new approval (a new draft version) is needed to switch path. This tightens M7: an exported approval can no longer get a send intent. |
| D4 | Real client data in the Gmail URL | **Synthetic data only in M8.** Before real data, the founder decides between allowing the Gmail link and `mailto:` plus Copy only. Either way, a per-practice switch is planned. |
| D5 | Length limits | **8,000 characters for the Gmail URL and 1,800 for `mailto:`, or fall back to Copy.** These are conservative; the browser tests record actual behaviour. |
| D6 | Re-opening a link | **Allowed, counted and warned about.** Blocking it would trap an accountant whose tab closed. |
| D7 | Selecting the Google account (`authuser=`) | **Not in M8.** It needs each user's Gmail address, which only arrives with the mailbox-connection phase. The panel tells the user to check the From address instead. |
| D8 | Milestone numbering | **M8 is the hand-off links. M9 is per-accountant mailbox connection.** Reminders move to M10. |

## 8a. Decisions recorded on 13 Oct 2026 (built in M8)

| Item | Decision | How M8 applies it |
|---|---|---|
| **R44: four-eyes approval** | Four-eyes is an **optional per-firm setting**. A **single approver is the default.** | **The setting.** A per-practice setting, `four_eyes_approval` (default **off**), changed only by an admin with MFA and audited. The database guard on `draft_decisions` enforces it.<br>**When it is on:**<br>• an approval is refused unless the approver is **not** the author of that draft version (the person who generated or edited it);<br>• the refusal is `four_eyes_required`, at both the API and the database;<br>• a rejection is still allowed by anyone with the right role.<br>**Switching it on:** this makes any existing approval by an author stale (reason `four_eyes_now_required`), so neither a hand-off nor a send can use it. Switching it off does not revive old approvals.<br>**When it is off:** today's M6 behaviour, unchanged. |
| **R47: bounce handling** | **No automatic retry.** A bounce marks the chase as **failed** and shows a clear **"not delivered"** flag on the job for the accountant. | **For the hand-off path (M8), the bounce is reported by a person.** The system cannot see a bounce: it lands in the accountant's own inbox. So the "Did you send it?" report gains **"It bounced / was not delivered"** (a short note is required), which can also be recorded after a "sent" report.<br>**For the M7 test transport and the later M9 system sends:** a `bounced` provider event sets the chase to failed in the same way.<br>**In every case:**<br>• the chase shows **Failed: not delivered**;<br>• the job shows a **"not delivered"** flag on the board and the job page, with words and an icon, not just colour;<br>• the board gets a "Not delivered" filter;<br>• the flag stays until a **new** chase for that job is handed off or sent (a new draft version and a new approval);<br>• **nothing is retried or re-sent automatically**, and the M7 dispatcher's retry logic never applies to a bounce;<br>• the timeline records who reported it, or which provider event, and when. |

## 9. Later phase (M9, designed here and not built): per-accountant mailbox connection

**What it is.** Each staff user connects their own Gmail (OAuth, `gmail.send` only) or Outlook (Microsoft Graph `Mail.Send`, delegated). An approved chase is sent by the system **from the approver's own address**.

**What M8 does to make it easy later.** Nothing that M8 does not need for itself:
- The `draft_handoffs.kind` and `send_intents.transport` vocabularies can grow.
- The hand-off and send-intent exclusion already covers a future system send.
- The approval's `message_sha256` keeps its definition (recipient, subject and body). M9 adds a versioned hash scheme instead of redefining it (below).

**M9 design, to keep in view:**
- **Connections.** A `mailbox_connections` table (user, provider, address, granted scopes, connected and revoked times), with the refresh token **encrypted** using a key the dispatcher gets from the vault. Tokens never go to the API process, logs, evidence or chat.
- **Binding the sender.** The approval binds the sending mailbox. A new `hash_scheme = 2` covers `from \n to \n subject \n body`, so a chase approved by one person cannot go out from another person's mailbox.
- **Staleness.** A disconnected mailbox or a revoked token makes the send stale. It cancels the send and never fails over to another mailbox.
- **Dispatch.** The M7 dispatcher is reused unchanged in shape: the re-check under the lock, the lease and fence, and human resolution of `unknown`, because Gmail and Graph do not deduplicate.
  - A Gmail send returns a message id.
  - A Graph `sendMail` call returns `202` with **no** id. Getting an id would need create-draft-then-send, which needs the much broader `Mail.ReadWrite` permission. Not recommended.
- **Recipients.** Real client addresses replace the sandbox allowlist with a **verified client contact** rule: entered and confirmed by an admin, never taken from a document. This is a separate decision.
- **Google's limits for `gmail.send`:**
  - It is a *sensitive* scope (not *restricted*), so production use needs Google's OAuth app verification: a verified domain homepage, a privacy policy, a scope justification and a demo video. It does **not** need the paid CASA security assessment.
  - Adding any restricted scope (`gmail.readonly`, `gmail.metadata`, `gmail.modify`, `gmail.compose`) would make the app restricted.
  - Until the app is verified: a lifetime cap of 100 users who can grant the scope, and an "unverified app" warning.
  - In "Testing" status, authorisations and refresh tokens **expire 7 days after consent**.
  - A practice on Google Workspace could instead use an Internal app, which needs no verification but must be set up per organisation.
  - Verification publishes a homepage and a privacy policy, so it needs the founder's approval.
- **Microsoft's limits (Outlook):** a multi-tenant app needs Microsoft publisher verification (a free partner account) before users in other organisations can consent, and many organisations allow only admin consent.
- **First real system send in M9:** one message from the operator's own connected Gmail to the operator's own address, with that exact message's hash approved first. This carries over the constraint in section 1 as written.

Sources for the OAuth limits, checked 13 Oct 2026 and to be re-checked when M9 starts:
- [Google Cloud Help: Manage app audience](https://support.google.com/cloud/answer/15549945)
- [Gmail API scopes](https://developers.google.com/workspace/gmail/api/auth/scopes), corroborated by [EmailEngine's scope reference](https://learn.emailengine.app/docs/accounts/gmail/gmail-api-scopes)
- The Gmail compose URL parameters: [community write-up](https://til.simonwillison.net/google/gmail-compose-url) (not documented by Google)

## 10. Build order (after approval; each step tested before the next)

1. `src/drafts/handoff.py` with its unit and property tests.
2. Migration 0011 and its database tests (also the per-practice `four_eyes_approval` setting and the decision guard, and the bounce → failed state), including the exclusion with send intents and the guards against a superuser.
3. API: hand-offs, send reports (including "not delivered"), the four-eyes setting and its guard, the "not delivered" job flag and filter, and the views and timeline; API tests; the M7 regression for the exclusion.
4. Screen: the buttons, the prompt and the warnings; browser tests with axe and screenshots.
5. Demo: `MDA_DEMO_CONTACT_EMAIL`.
6. Evidence and docs: the lifecycle, the negative check, `make verify-m8`, the M0–M7 regressions, ADR-014, M8.md and STATUS. In the risk register, R46 and R47 are updated, and new risks are added for the Gmail URL being undocumented, the body in a URL, and the unverifiable last mile.
7. **A reviewed change, not merged until approved.**
8. **The founder's acceptance test** (section 7): the preview, then the founder's approval of that exact test, then the founder sends it themselves.

## Not in M8

- Any send by the system to a real mailbox.
- OAuth, any credential, or any Google or Microsoft API call.
- Per-accountant mailbox connection (M9).
- A central Gmail account.
- Reading mail, bounces or replies.
- Attachments.
- Reminders (M10).
- Anything paid, public or deployed.
