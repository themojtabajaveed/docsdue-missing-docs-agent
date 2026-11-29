/* Staff screen (M6). Plain script, no framework, no third party. Every string from the API is inserted with textContent: document names and
   document text are untrusted. The bearer token arrives in the URL fragment (#token=...), is moved to sessionStorage and removed from the address
   bar at once. Nothing here sends a message: an approved chase is handed to the accountant (a Gmail compose link, a mailto: link or plain text)
   and they send it from their own mailbox (M8). */
"use strict";
(function () {
  const S = { token: null, tenant: null, me: null };
  const main = () => document.getElementById("main");
  const STATE_TEXT = { complete: "Complete", missing: "Missing", unclear: "Unclear: a person decides", not_applicable: "Not applicable", waived: "Waived" };
  const DRAFT_TEXT = { awaiting_approval: "Waiting for approval", approved: "Approved: ready to export for manual sending or to send from your own mailbox", approval_stale: "Approval no longer valid",
                       rejected: "Rejected", superseded: "Replaced by a newer version" };
  // An address names a job only by its id (a UUID): anything else in the address is never put into an API path. Unknown board views fall back to all jobs.
  const JOB_ID = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;
  const VIEWS = ["all", "outstanding", "review", "pending", "not_delivered"];
  const SIGNED_OUT = "Your sign-in has ended. Open a new sign-in link to carry on. Everything saved before now is kept.";
  const TIMEOUT_MS = 60000;                                                // a request with no answer after a minute is given up, so the screen never waits forever

  function h(tag, attrs, ...kids) {
    const e = document.createElement(tag);
    for (const [k, v] of Object.entries(attrs || {})) {
      if (v === null || v === undefined || v === false) continue;
      if (k === "class") e.className = v; else if (k === "text") e.textContent = v;
      else if (k.startsWith("on")) e.addEventListener(k.slice(2), v); else e.setAttribute(k, v === true ? "" : v);
    }
    for (const c of kids.flat()) if (c !== null && c !== undefined && c !== false) e.append(c instanceof Node ? c : document.createTextNode(String(c)));
    return e;
  }
  function say(text, error) {
    const s = document.getElementById("status"); s.replaceChildren(h("p", { class: error ? "error" : "", text }));
  }
  async function api(method, path, body, raw) {
    const write = method !== "GET";
    if (write && S.writing) throw Object.assign(new Error(""), { ignored: true });   // a second press while a write is in flight: ignored
    if (write) { S.writing = true; main().setAttribute("aria-busy", "true"); }
    try { return await request(method, path, body, raw); }
    finally { if (write) { S.writing = false; main().removeAttribute("aria-busy"); } }
  }
  async function request(method, path, body, raw) {
    let r;
    const stop = new AbortController(), timer = setTimeout(() => stop.abort(), TIMEOUT_MS);
    try {
      r = await fetch("/v1/tenants/" + S.tenant + path, {
        method, headers: Object.assign({ Authorization: "Bearer " + S.token }, body ? { "Content-Type": "application/json" } : {}),
        body: body ? JSON.stringify(body) : undefined, cache: "no-store", credentials: "omit", referrerPolicy: "no-referrer", signal: stop.signal });
    } catch (_) { throw failure(0, unreachable(method)); }                 // offline, a dropped connection or no answer in time: fetch rejects
    finally { clearTimeout(timer); }
    if (r.status === 401) { forgetToken(); throw failure(401, SIGNED_OUT); }
    if (raw) return r;
    let data = {}; try { data = await r.json(); } catch (_) { /* not JSON */ }
    if (!r.ok) {
      const text = data.message || (data.error ? data.error.replace(/_/g, " ") : r.status >= 500 ? "The server had a problem (HTTP " + r.status + "). Try again in a moment." : "HTTP " + r.status);
      const err = failure(r.status, text); err.data = data; throw err;
    }
    return data;
  }
  function failure(status, text) { const err = new Error(text); err.status = status; return err; }
  function unreachable(method) {
    // a write that got no answer may or may not have been saved: say so, never guess
    return method === "GET" ? "The server did not answer. Check your connection, then try again."
      : "The server did not answer, so this screen cannot tell whether that was saved. Check the job again before you repeat it.";
  }
  function forgetToken() { S.token = null; try { sessionStorage.removeItem("mda_token"); } catch (_) { /* nothing was stored */ } }
  function signedOutScreen() {
    main().replaceChildren(h("h1", { text: "Signed out" }), h("p", { text: SIGNED_OUT }));
    say("");
  }
  function stateBadge(st) { return h("span", { class: "state " + st, text: STATE_TEXT[st] || st }); }
  function reasonForm(label, button, onSubmit, extra) {
    const id = "r" + Math.random().toString(36).slice(2);
    const input = h("input", { type: "text", id, required: true, minlength: "3", maxlength: "500", autocomplete: "off" });
    const f = h("form", { class: "inline-form", onsubmit: async (ev) => { ev.preventDefault(); await onSubmit(input.value.trim()); } },
                h("label", { for: id, text: label }), input, extra || null, h("button", { type: "submit", text: button }));
    return f;
  }
  async function act(fn, ok) {
    // one write at a time (api() ignores a second one while the first is in flight); reads and the refresh after a write never block a press
    try { say("Working…"); await fn(); if (ok) say(ok); }
    catch (e) { if (e.ignored) return; if (e.status === 401) signedOutScreen(); else { say(e.message, true); if (e.status === 409) await route(); } }
  }

  // ---------------------------------------------------------------- board
  async function board(view) {
    view = view || "all";
    const m = main(); m.replaceChildren(h("h1", { text: "Jobs" }), h("p", { text: "Loading jobs…" }));
    let d; try { d = await api("GET", "/board?view=" + encodeURIComponent(view)); } catch (e) { m.replaceChildren(h("h1", { text: "Jobs" }), h("p", { class: "error", text: "Could not load the jobs: " + e.message })); return; }
    const filters = h("div", { class: "filters", role: "group", "aria-label": "Show" },
      [["all", "All jobs"], ["outstanding", "Something missing"], ["review", "Needs a person"], ["pending", "Documents still being read"], ["not_delivered", "Not delivered"]].map(([k, t]) =>
        h("button", { type: "button", "aria-pressed": String(k === view), onclick: () => { location.hash = "#/board/" + k; } }, t)));
    const body = d.items.length ? h("table", { class: "board" },
      h("thead", {}, h("tr", {}, ["Client", "Job", "Period", "Checklist", "Draft"].map(t => h("th", { scope: "col", text: t })))),
      h("tbody", {}, d.items.map(j => {
        const c = j.checklist;
        const counts = c ? h("div", { class: "counts" }, ["missing", "unclear", "complete", "waived", "not_applicable"].filter(s => c.summary[s]).map(s => h("span", {}, c.summary[s] + " " + STATE_TEXT[s].toLowerCase())),
                             c.still_being_read ? h("span", {}, c.still_being_read + " still being read") : null) : h("span", { text: "No template chosen" });
        return h("tr", {}, h("td", { "data-label": "Client", text: j.client }), h("td", { "data-label": "Job" }, h("a", { href: "#/job/" + j.id, text: j.title })),
                 h("td", { "data-label": "Period", text: j.period_start + " to " + j.period_end }), h("td", { "data-label": "Checklist" }, counts),
                 h("td", { "data-label": "Draft" }, j.latest_draft ? "Version " + j.latest_draft.version + ": " + (DRAFT_TEXT[j.latest_draft.status] || j.latest_draft.status) : "None",
                   j.delivery && j.delivery.not_delivered ? h("span", { class: "flag", text: "⚠ Not delivered" }) : null));
      }))) : h("p", { text: view === "all" ? "There are no jobs yet." : "No job matches this filter." });
    m.replaceChildren(h("h1", { text: "Jobs" }), filters, body, S.role === "admin" ? await approvalPolicy() : null);
    say(d.items.length + " job" + (d.items.length === 1 ? "" : "s") + " shown.");
  }

  // ---------------------------------------------------------------- job
  async function job(jid) {
    const m = main(); m.replaceChildren(h("h1", { text: "Loading the job…" }));
    let j, c, drafts, tl;
    try { j = await api("GET", "/jobs/" + jid); }
    catch (e) { if (e.status !== 404) throw e; m.replaceChildren(h("h1", { text: "Job not found" }), h("p", { text: e.message })); return; }   // only a 404 means "not found"
    try { c = await api("GET", "/jobs/" + jid + "/requirements"); } catch (e) { c = null; if (e.status !== 409) { m.replaceChildren(h("h1", { text: j.title }), h("p", { class: "error", text: e.message })); return; } }
    let sends;
    [drafts, tl, sends] = await Promise.all([api("GET", "/jobs/" + jid + "/drafts"), api("GET", "/jobs/" + jid + "/timeline"), api("GET", "/jobs/" + jid + "/send-intents")]);
    S.sendMode = sends.send_mode; S.sends = sends.items;
    const parts = [h("p", {}, h("a", { href: "#/board", text: "← All jobs" })), h("h1", { text: j.title }), h("p", { class: "meta", text: "Period " + j.period_start + " to " + j.period_end })];
    if (j.delivery && j.delivery.not_delivered) parts.push(h("p", { class: "flag", role: "note", text: "⚠ " + j.delivery.text }));
    if (!c) {
      const t = await api("GET", "/requirement-templates");
      parts.push(h("h2", { text: "Choose a checklist" }), h("ul", { class: "cards" }, t.items.map(x => h("li", { class: "card" }, h("h3", { text: x.title + " (version " + x.version + ")" }),
        h("p", { class: "meta", text: (x.builtin ? "Built-in" : "Practice copy") + "; " + (x.supported_for_pilot ? "supported for the pilot" : "not supported for the pilot") + "; " + (x.practitioner_reviewed ? "reviewed by a practitioner" : "not reviewed by a practitioner") }),
        h("button", { type: "button", onclick: () => act(async () => { await api("PUT", "/jobs/" + jid + "/checklist", { template_id: x.id }); await job(jid); }, "Checklist chosen.") }, "Use this checklist")))));
      m.replaceChildren(...parts); return;
    }
    const v = c.checklist_version;
    parts.push(h("p", { class: "meta" }, c.template.title + " · not tax advice · " + (c.template.practitioner_reviewed ? "practitioner-reviewed" : "not reviewed by a practitioner yet")),
      h("div", { class: "counts", "aria-label": "Checklist summary" }, Object.entries(c.summary).filter(([, n]) => n).map(([s, n]) => h("span", {}, stateBadge(s), String(n)))));
    if (c.documents.still_being_read.length) parts.push(h("p", { text: c.documents.still_being_read.length + " document(s) are still being checked or read. Nothing they might cover is chased until a person has seen them." }));
    if (c.questions.length) parts.push(h("h2", { text: "Questions to answer first" }), h("ul", { class: "cards" }, c.questions.map(q => h("li", { class: "card" }, question(jid, v, q)))));
    parts.push(h("h2", { text: "Checklist" }), h("ul", { class: "cards" }, c.items.map(i => h("li", { class: "card " + i.state }, item(jid, v, i)))));
    parts.push(h("p", { class: "meta", text: c.limits }));
    parts.push(h("h2", { text: "Request to the client" }), draftPanel(jid, c, drafts.items));
    parts.push(h("h2", { text: "Timeline" }), tl.items.length ? h("ol", { class: "timeline" }, tl.items.map(e => h("li", {}, h("span", { class: "meta", text: e.at.replace("T", " ").slice(0, 19) + " · " + e.by + " · " }), e.text))) : h("p", { text: "Nothing has happened on this job yet." }));
    m.replaceChildren(...parts);
    say("Checklist version " + v.slice(0, 12) + ".");
  }

  function question(jid, v, q) {
    const id = "q-" + q.fact;
    let input;
    if (q.type === "boolean") input = h("select", { id }, h("option", { value: "", text: "Choose…" }), h("option", { value: "true", text: "Yes" }), h("option", { value: "false", text: "No" }));
    else if (q.type === "choice") input = h("select", { id }, h("option", { value: "", text: "Choose…" }), q.options.map(o => h("option", { value: o, text: o.replace(/_/g, " ") })));
    else input = h("input", { type: "text", id, placeholder: "Separate names with commas", autocomplete: "off" });
    return h("form", { class: "inline-form", onsubmit: (ev) => { ev.preventDefault();
      const raw = input.value; if (!raw) { say("Choose an answer first.", true); return; }
      const value = q.type === "boolean" ? raw === "true" : q.type === "list" ? raw.split(",").map(s => s.trim()).filter(Boolean) : raw;
      act(async () => { await api("POST", "/jobs/" + jid + "/requirements/facts", { key: q.fact, value, checklist_version: v }); await job(jid); }, "Answer recorded."); } },
      h("label", { for: id, text: q.question }), input, h("button", { type: "submit", text: "Save answer" }));
  }

  function item(jid, v, i) {
    const out = [h("h3", {}, stateBadge(i.state), i.label), h("p", { text: i.explanation })];
    if (i.gaps && i.gaps.length) out.push(h("p", { class: "meta", text: "Days not covered: " + i.gaps.map(g => g.start === g.end ? g.start : g.start + " to " + g.end).join("; ") }));
    if (i.evidence && i.evidence.length) out.push(h("p", { class: "meta", text: "Evidence: " }), h("ul", { class: "docs" }, i.evidence.map(e => h("li", {}, e.filename + " (accepted by " + (e.by === "person" ? "a person" : "the practice's automatic check") + ")", previewButton(e.document)))));
    if (i.candidates && i.candidates.length) out.push(h("ul", { class: "docs", "aria-label": "Documents that may be for this item" }, i.candidates.map(cd => h("li", {},
      h("p", { text: cd.filename + ": " + cd.problems.map(p => p.replace(/_/g, " ")).join("; ") }), previewButton(cd.document),
      cd.problems.includes("outside_period") ? null : reasonForm("Why accept " + cd.filename + "?", "Accept", (r) => act(async () => { await api("POST", "/jobs/" + jid + "/requirements/links", { item_key: i.key, upload_id: cd.document, action: "accept", reason: r, checklist_version: v }); await job(jid); }, "Accepted.")),
      reasonForm("Why reject " + cd.filename + " for this item?", "Reject", (r) => act(async () => { await api("POST", "/jobs/" + jid + "/requirements/links", { item_key: i.key, upload_id: cd.document, action: "reject", reason: r, checklist_version: v }); await job(jid); }, "Rejected."))))));
    const decide = (action, label) => reasonForm(label, action === "confirm_set_complete" ? "Confirm the set" : action === "waive" ? "Waive" : action === "reopen" ? "Reopen" : "Not applicable",
      (r) => act(async () => { await api("POST", "/jobs/" + jid + "/requirements/decisions", { item_key: i.key, action, reason: r, checklist_version: v }); await job(jid); }, "Decision recorded."));
    const d = h("details", {}, h("summary", { text: "Decide this item" }));
    if (i.decision) d.append(decide("reopen", "Why reopen it?"));
    else {
      if (i.kind === "collection" && i.evidence && i.evidence.length) d.append(decide("confirm_set_complete", "Why is the set complete?"));
      d.append(decide("waive", "Why waive it?"), decide("not_applicable", "Why does it not apply?"));
    }
    if (i.state !== "not_applicable" || i.decision) out.push(d);
    return out;
  }

  function previewButton(uid) {
    const holder = h("div", { class: "preview" });
    const b = h("button", { type: "button", onclick: async () => {
      try { const r = await api("GET", "/uploads/" + uid + "/previews/1", null, true);
        if (!r.ok) { holder.replaceChildren(h("p", { class: "meta", text: "No preview for this file." })); return; }
        const blob = await r.blob(); if (blob.type !== "image/png") { holder.replaceChildren(h("p", { class: "meta", text: "This file has no picture preview." })); return; }
        const src = URL.createObjectURL(blob);
        holder.replaceChildren(h("img", { src, alt: "First page of the document", onload: () => URL.revokeObjectURL(src), onerror: () => URL.revokeObjectURL(src) })); b.remove();
      } catch (e) { say(e.message, true); } } }, "Show page 1");
    return h("div", {}, b, holder);
  }

  // ---------------------------------------------------------------- drafts
  function draftPanel(jid, c, drafts) {
    const latest = drafts[0];
    const missing = c.items.filter(i => i.state === "missing");
    const box = h("div", { class: "draft" });
    if (!latest || (latest.status !== "awaiting_approval" && latest.status !== "approved")) {
      box.append(h("p", { text: missing.length ? missing.length + " item(s) can be requested: only items the checklist calls missing are ever asked for." : "Nothing is missing, so there is nothing to ask for." }));
      if (latest) box.append(draftView(jid, latest, c));
      if (missing.length) box.append(h("button", { type: "button", class: "primary", onclick: () => act(async () => { await api("POST", "/jobs/" + jid + "/drafts", { checklist_version: c.checklist_version }); await job(jid); }, "Draft made.") }, "Make a draft from the checklist"));
      return box;
    }
    box.append(draftView(jid, latest, c));
    if (latest.status === "approved" && latest.handoff && latest.handoff.outcome === "not_delivered" && missing.length)
      box.append(h("button", { type: "button", class: "primary", onclick: () => act(async () => { await api("POST", "/jobs/" + jid + "/drafts", { checklist_version: c.checklist_version }); await job(jid); }, "Draft made.") }, "Make a new draft (the last one was not delivered)"));
    return box;
  }

  function draftView(jid, d, c) {
    const out = h("div", {}, h("h3", { text: "Draft version " + d.version + ": " + (DRAFT_TEXT[d.status] || d.status) }),
      h("p", { class: "meta", text: "To " + d.recipient + " · message fingerprint " + d.message_sha256.slice(0, 12) + " · built from checklist version " + d.checklist_version.slice(0, 12) }));
    if (d.stale_text && d.stale_text.length) out.append(h("ul", {}, d.stale_text.map(t => h("li", { text: t }))));
    if (!d.checklist_is_current && d.status === "awaiting_approval") out.append(h("p", { text: "The checklist changed after this draft was made. Make a new draft before approving." }));
    out.append(h("p", { class: "meta", text: "Subject: " + d.subject }), h("pre", { text: d.body }));
    if (d.status === "awaiting_approval" && d.is_latest) {
      const sid = "s" + d.id, bid = "b" + d.id;
      const subj = h("input", { type: "text", id: sid, value: d.subject, maxlength: "200" }), body = h("textarea", { id: bid }); body.value = d.body;
      out.append(h("details", {}, h("summary", { text: "Edit (saves a new version)" }),
        h("form", { onsubmit: (ev) => { ev.preventDefault(); act(async () => { await api("POST", "/drafts/" + d.id + "/versions", { version: d.version, subject: subj.value, body: body.value }); await job(jid); }, "Saved as a new version."); } },
          h("label", { for: sid, text: "Subject" }), subj, h("label", { for: bid, text: "Message" }), body, h("button", { type: "submit", text: "Save as a new version" }))));
      if (d.four_eyes) out.append(h("p", { class: "meta", text: "This practice requires a second person to approve: the person who wrote this version cannot approve it." }));
      if (d.checklist_is_current) out.append(h("button", { type: "button", class: "primary", onclick: () => act(async () => { await api("POST", "/drafts/" + d.id + "/approvals", { message_sha256: d.message_sha256, checklist_version: d.checklist_version }); await job(jid); }, "Approved. Export it to send it yourself.") }, "Approve this exact message"));
      out.append(reasonForm("Why reject this draft?", "Reject", (r) => act(async () => { await api("POST", "/drafts/" + d.id + "/rejections", { message_sha256: d.message_sha256, reason: r }); await job(jid); }, "Draft rejected.")));
    }
    if (d.status === "approved") out.append(h("button", { type: "button", class: "primary", onclick: () => act(async () => {
      const r = await api("GET", "/drafts/" + d.id + "/export", null, true);
      if (!r.ok) { let e = {}; try { e = await r.json(); } catch (_) {} throw Object.assign(new Error(e.message || "Export refused"), { status: r.status }); }
      const url = URL.createObjectURL(await r.blob()); const a = h("a", { href: url, download: "chase-v" + d.version + ".txt" }); document.body.append(a); a.click(); a.remove();
      setTimeout(() => URL.revokeObjectURL(url), 60000);                    // after the browser has taken the download
      await job(jid);
    }, "Exported. The system has not sent it.") }, "Export for manual sending"));
    if (d.handoff && (d.handoff.options || d.handoff.opened_count)) out.append(handoffPanel(jid, d));
    const mine = (S.sends || []).filter(x => x.draft_id === d.id);
    if (mine.length) out.append(h("ul", { "aria-label": "Test transport" }, mine.map(x => h("li", { text: "Test transport: " + x.state_text + (x.reason ? " (" + x.reason.replace(/_/g, " ") + ")" : "") }))));
    else if (d.status === "approved" && S.sendMode === "fake" && !(d.handoff && d.handoff.opened_count)) out.append(h("button", { type: "button", onclick: () => act(async () => {
      await api("POST", "/drafts/" + d.id + "/send-intents", { message_sha256: d.message_sha256, checklist_version: d.checklist_version }); await job(jid);
    }, "Handed to the test transport queue. No real email is sent by this system.") }, "Hand to the test transport (no real email)"));
    return out;
  }

  // ---------------------------------------------------------------- hand-off (M8): the accountant sends it from their own mailbox
  const KIND_TEXT = { gmail: "Open in Gmail", mailto: "Open in mail app", text: "Copy text" };
  function handoffPanel(jid, d) {
    const ho = d.handoff, box = h("section", { class: "handoff", "aria-label": "Send it yourself" });
    box.append(h("h4", { text: "Send it yourself" }), h("p", { text: ho.outcome_text }));
    if (ho.warning) box.append(h("p", { class: "flag", text: ho.warning }));
    const ready = h("div", { class: "ready", "aria-live": "polite" });
    if (ho.options) {
      box.append(h("p", { class: "meta", text: "You are sending this from your own mailbox. Send it once, to " + d.recipient + ", unchanged. Check the From address before you send." }));
      const row = h("div", { class: "buttons" });
      for (const k of ["gmail", "mailto", "text"]) {
        const o = ho.options[k];
        if (!o.available) { row.append(h("p", { class: "meta", text: KIND_TEXT[k] + ": " + (o.text || "not available") })); continue; }
        row.append(h("button", { type: "button", "data-handoff": k, onclick: () => act(async () => {
          const r = await api("POST", "/drafts/" + d.id + "/handoffs", { kind: k });
          if (k === "text") {
            let copied = false; try { await navigator.clipboard.writeText(r.text); copied = true; } catch (_) { /* clipboard unavailable: show it */ }
            ready.replaceChildren(h("p", { text: copied ? "Copied. Paste it into a new message to " + d.recipient + "." : "Select the text below and copy it." }), h("pre", { text: r.text }));
          } else {
            const a = h("a", { href: r.url, target: "_blank", rel: "noopener noreferrer", class: "go", "data-ready": k, text: k === "gmail" ? "Gmail is ready: open the message" : "Your mail app is ready: open the message" });
            ready.replaceChildren(a, r.warning ? h("p", { class: "flag", text: r.warning }) : null); a.focus();
          }
          await refreshReport(jid, d.id, box);
        }, k === "text" ? "Text ready." : "Link ready. The system has not sent anything.") }, KIND_TEXT[k]));
      }
      box.append(row, ready);
    }
    box.append(h("div", { class: "report" }));
    if (ho.opened_count) reportForm(jid, d, box.querySelector(".report"));
    return box;
  }
  async function refreshReport(jid, did, box) {
    const d = await api("GET", "/drafts/" + did); reportForm(jid, d, box.querySelector(".report"));
  }
  function reportForm(jid, d, holder) {
    const ho = d.handoff, outcomes = ho.reports.filter(r => r.kind !== "not_delivered"), bounced = ho.reports.some(r => r.kind === "not_delivered");
    const send = (kind, note) => act(async () => { await api("POST", "/drafts/" + d.id + "/send-report", note ? { kind, note } : { kind }); await job(jid); }, "Recorded.");
    const parts = [h("h4", { text: "Did you send it?" })];
    if (ho.reports.length) parts.push(h("ul", {}, ho.reports.map(r => h("li", { text: r.by + " " + r.text + (r.note ? ": " + r.note : "") }))));
    if (outcomes.length === 0) parts.push(h("div", { class: "buttons" },
      h("button", { type: "button", onclick: () => send("sent_unchanged") }, "Yes, I sent it unchanged"),
      h("button", { type: "button", onclick: () => send("not_sent") }, "Not sent")),
      reasonForm("I changed it before sending. What changed?", "Record: sent with changes", (n) => send("sent_changed", n)));
    else if (outcomes.length === 1) parts.push(h("details", {}, h("summary", { text: "Correct this report (once)" }),
      reasonForm("Correct to: sent unchanged. Why?", "Correct", (n) => send("sent_unchanged", n)),
      reasonForm("Correct to: sent with changes. What changed?", "Correct", (n) => send("sent_changed", n)),
      reasonForm("Correct to: not sent. Why?", "Correct", (n) => send("not_sent", n))));
    if (!bounced) parts.push(reasonForm("It bounced or was not delivered. What did the bounce say?", "Record: not delivered", (n) => send("not_delivered", n)));
    parts.push(h("p", { class: "meta", text: "Not yet? Leave this; it stays as opened, not confirmed. The system cannot see what happens in your mailbox." }));
    holder.replaceChildren(...parts);
  }

  // ---------------------------------------------------------------- the practice's approval policy (R44), admins only
  async function approvalPolicy() {
    let p; try { p = await api("GET", "/approval-policy"); } catch (e) { return null; }
    const box = h("section", { class: "policy", "aria-label": "Approval policy" }, h("h2", { text: "Approval policy" }),
      h("p", { text: p.four_eyes ? "Four-eyes is ON: the person who wrote a draft version cannot approve it." : "Four-eyes is OFF: a single reviewer or admin approves (the default)." }));
    box.append(reasonForm(p.four_eyes ? "Why turn four-eyes off?" : "Why turn four-eyes on?", p.four_eyes ? "Turn four-eyes off" : "Turn four-eyes on",
      (r) => act(async () => { await api("PUT", "/approval-policy", { four_eyes: !p.four_eyes, reason: r, version: p.version }); await board("all"); }, "Approval policy saved.")));
    return box;
  }

  // ---------------------------------------------------------------- start
  async function route() {
    if (location.hash && !location.hash.startsWith("#/")) return;          // an in-page anchor (the skip link), not a screen
    if (!S.token) { signedOutScreen(); return; }                           // signed out: nothing is asked of the API until a new sign-in link is opened
    const parts = (location.hash || "#/board").slice(2).split("/");
    try {
      if (parts[0] === "job" && parts[1]) await (JOB_ID.test(parts[1]) ? job(parts[1]) : notFound());
      else await board(VIEWS.includes(parts[1]) ? parts[1] : "all");
    } catch (e) {
      if (e.status === 401) signedOutScreen();
      else main().replaceChildren(h("h1", { text: "This screen did not load" }), h("p", { class: "error", text: e.message }),
        h("p", {}, h("button", { type: "button", onclick: () => route() }, "Try again"), " ", h("a", { href: "#/board", text: "← All jobs" })));
    }
    if (!S.token) signedOutScreen();                                        // a 401 anywhere while loading ends the session on screen
    main().focus({ preventScroll: true });
  }
  function notFound() {
    main().replaceChildren(h("h1", { text: "Job not found" }), h("p", { text: "This address does not name a job." }), h("p", {}, h("a", { href: "#/board", text: "← All jobs" })));
  }
  function takeToken() {
    const frag = new URLSearchParams((location.hash || "").slice(1));
    if (!frag.get("token")) return false;
    S.token = frag.get("token");
    try { sessionStorage.setItem("mda_token", S.token); } catch (_) { /* kept in memory only */ }
    history.replaceState(null, "", location.pathname + "#/board");
    return true;
  }
  async function start() {
    takeToken();
    S.token = S.token || (function () { try { return sessionStorage.getItem("mda_token"); } catch (_) { return null; } })();
    if (!S.token) { main().replaceChildren(h("h1", { text: "Sign in" }), h("p", { text: "Open this screen from a sign-in link. Each link signs in one person." })); return; }
    let r;
    try { r = await fetch("/v1/me", { headers: { Authorization: "Bearer " + S.token }, cache: "no-store" }); }
    catch (_) {
      main().replaceChildren(h("h1", { text: "Cannot reach the server" }), h("p", { text: unreachable("GET") }),
        h("p", {}, h("button", { type: "button", onclick: () => start().catch(e => say(e.message, true)) }, "Try again")));
      return;
    }
    if (!r.ok) { main().replaceChildren(h("h1", { text: "Signed out" }), h("p", { text: "This sign-in has expired or was not accepted. Open a new sign-in link." })); return; }
    S.me = await r.json();
    const m = S.me.memberships.find(x => !x.mfa_required) || S.me.memberships[0];
    if (!m) { main().replaceChildren(h("h1", { text: "No practice" }), h("p", { text: "You are not a member of any practice." })); return; }
    S.tenant = m.tenant_id; S.role = m.role;
    document.getElementById("who").textContent = (S.me.user.display_name || S.me.user.email) + " · " + m.tenant_name + " · " + m.role.replace("_", "-");
    if (!S.wired) {                          // once per page, however many times someone signs in
      S.wired = true;
      window.addEventListener("hashchange", () => { if (takeToken()) { start().catch(e => say(e.message, true)); return; } route(); });
      document.querySelector(".skip").addEventListener("click", (ev) => { ev.preventDefault(); main().focus(); });
    }
    await route();
  }
  document.addEventListener("DOMContentLoaded", () => { start().catch(e => say("Something went wrong: " + e.message, true)); });
})();
