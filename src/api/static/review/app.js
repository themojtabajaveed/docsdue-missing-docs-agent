/* The accountant review screen (M9): split-triage queue, evidence review, chase draft with its proof chain. Plain script, no framework, no third
   party. Every string from the API is inserted with textContent (document names and text are untrusted). The bearer token arrives in the URL
   fragment (#token=...), moves to sessionStorage (shared with the /staff fallback in this tab) and leaves the address bar at once.
   Nothing here sends a message: an approved chase opens pre-filled in the accountant's own Gmail or mail app, and they press Send themselves. */
"use strict";
(function () {
  // the public demo site (M10) serves this screen with <meta name="mda-demo">: a fixed synthetic dataset, read-only, no sign-in
  const DEMO = !!document.querySelector('meta[name="mda-demo"]');
  const DEMO_NOTE = "Demo only: nothing is saved or sent.";
  // the hands-on sample demo (docsdue/sample-only-hands-on): sample cases you can act on, each step recorded from the real API in advance
  const SAMPLE = DEMO && !!document.querySelector('meta[name="mda-sample-cases"]');
  const SAMPLE_NOTE = "Sample case: what you decide here changes this browser tab only, and Reset demo puts it back. Nothing is saved or sent.";
  // every screen of the public demo carries this label in words, in the sample-case note's style; the staff product never shows it
  const sampleLabel = (short) => DEMO ? h("p", { class: "sample-label", "data-sample-label": "" }, h("strong", { text: "Sample data" }), short ? null : " · made-up clients and documents, not real client records") : "";
  const SAMPLE_END = "This sample case does not go further this way: each case is recorded for one decision, then a chase draft and its approval. Reset demo to try another path.";
  const S = { token: null, tenant: null, me: null, role: null, q: null, sel: 0, view: "all", lane: null, owner: "everyone", search: "", picked: new Set(), docs: {}, sandbox: {}, idJob: {}, cases: null };
  const main = () => document.getElementById("main");
  const LANE_TEXT = { not_delivered: "Not delivered", needs_decision: "Needs decision", ready_to_send: "Ready to send", waiting_on_client: "Waiting on client" };
  const LANE_TONE = { not_delivered: "red", needs_decision: "amber", ready_to_send: "neutral", waiting_on_client: "neutral" };
  const ITEM_STATE = { missing: "Outstanding", unclear: "Needs a person", complete: "Complete", not_applicable: "Not applicable", waived: "Waived" };
  const ITEM_TONE = { missing: "neutral", unclear: "amber", complete: "green", not_applicable: "neutral", waived: "neutral" };
  const DRAFT_TEXT = { awaiting_approval: "Draft", approved: "Approved", approval_stale: "Approval no longer valid", rejected: "Rejected", superseded: "Replaced" };
  const DRAFT_TONE = { awaiting_approval: "neutral", approved: "green", approval_stale: "amber", rejected: "neutral", superseded: "neutral" };
  // what a person SAID happened to the chase; the system itself never sends, so nothing here is a delivery receipt
  const SENT = { handed_off: ["Opened, not confirmed", "neutral"], sent_unchanged: ["Reported sent", "neutral"], sent_changed: ["Reported sent (changed)", "neutral"],
                 not_sent: ["Reported not sent", "neutral"], not_delivered: ["Not delivered", "red"] };
  const sentChip = (outcome) => chip(...(SENT[outcome] || ["Not sent", "neutral"]));
  const PROOF_NOTE = "Opening Gmail is not proof of sending. Reported sent is an explicit user report, not a delivery receipt.";
  const MONTHS = ["January", "February", "March", "April", "May", "June", "July", "August", "September", "October", "November", "December"];

  // ---------------------------------------------------------------- helpers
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
  const chip = (text, tone) => h("span", { class: "chip " + (tone || "neutral"), text });
  function say(text, error, kind) { document.getElementById("status").replaceChildren(text ? h("p", { class: error ? "error" : (kind || ""), text }) : ""); }
  async function slow(promise) {
    if (!DEMO) return promise;                                          // only the public demo sleeps between visitors
    // a sleeping free host takes about a minute to wake: say so instead of looking broken
    const t = setTimeout(() => say("Waking up the demo server, this can take about a minute…", false, "waking"), 3000);
    try { return await promise; } finally { clearTimeout(t); }
  }
  async function api(method, path, body, raw) {
    if (navigator.onLine === false) { const err = new Error("You are offline"); err.offline = true; throw err; }
    if (SAMPLE) {
      await loadCases();
      if (method !== "GET") return sampleStep(path, body || {});              // never sent: the step's outcome was recorded from the real API
      if (path === "/queue") return sampleQueue();
      path = samplePath(path);
    }
    const data = await fetchApi(method, path, body, raw);
    if (SAMPLE && !raw) { const m = path.match(/\/jobs\/([^/]+)\/drafts$/); if (m && data.items) for (const d of data.items) S.idJob[d.id] = m[1]; }
    return data;
  }
  async function fetchApi(method, path, body, raw) {
    const r = await slow(fetch("/v1/tenants/" + S.tenant + path, {
      method, headers: Object.assign(S.token ? { Authorization: "Bearer " + S.token } : {}, body ? { "Content-Type": "application/json" } : {}),
      body: body ? JSON.stringify(body) : undefined, cache: "no-store", credentials: "omit", referrerPolicy: "no-referrer" }));
    if (raw) return r;
    let data = {}; try { data = await r.json(); } catch (_) { /* not JSON */ }
    if (!r.ok) { const err = new Error(data.message || (data.error ? data.error.replace(/_/g, " ") : "HTTP " + r.status)); err.status = r.status; err.data = data; throw err; }
    return data;
  }
  // ---- the sample demo's tab state. S.sandbox maps a case's job to the step it has reached in its recorded tree ("r" is the case as it starts).
  // Nothing of it is stored or sent: a reload or Reset demo starts again. Reads of that job come from what the real API answered at that step.
  async function loadCases() {
    if (S.cases) return;
    if (!S.casesLoading) S.casesLoading = fetch("/demo/cases.json", { cache: "no-store", credentials: "omit", referrerPolicy: "no-referrer" }).then(r => r.json()).then(d => {
      S.cases = {}; S.caseList = d.cases || []; S.notBuilt = d.not_built || {};
      for (const c of S.caseList) { S.cases[c.job_id] = c; for (const u of Object.values(c.tree.docs)) S.idJob[u] = c.job_id; }
    });
    await S.casesLoading;
  }
  const caseOf = (jid) => (SAMPLE && S.cases && S.cases[jid]) || null;
  const nodeOf = (jid) => { const c = caseOf(jid); return c ? c.tree.nodes[S.sandbox[jid] || "r"] : null; };
  function ownerOf(path) {
    const m = path.match(/^\/jobs\/([^/?]+)/); if (m) return m[1];
    const n = path.match(/^\/(?:drafts|documents|uploads)\/([^/?]+)/); return n ? S.idJob[n[1]] || null : null;
  }
  function samplePath(path) {
    const jid = ownerOf(path), node = jid ? nodeOf(jid) : null, key = jid ? S.sandbox[jid] : null;
    return node && key && (node.keys || []).includes(path.split("?")[0]) ? "/sample/" + jid + "/" + key + path : path;
  }
  async function sampleQueue() {
    const q = JSON.parse(JSON.stringify(await fetchApi("GET", "/queue")));
    for (const [jid, key] of Object.entries(S.sandbox)) {
      const i = q.items.findIndex(r => r.id === jid); if (i >= 0) q.items[i] = await fetchApi("GET", "/sample/" + jid + "/" + key + "/queue-row");
    }
    // the server's own order (src/api/queue.py sort_key): severity, due date (none last), age (oldest first), client, id
    const due = (r) => r.due_date || "9999-12-31";
    q.items.sort((a, b) => a.exception.severity - b.exception.severity || (due(a) < due(b) ? -1 : due(a) > due(b) ? 1 : 0) || (b.age_days || 0) - (a.age_days || 0)
      || a.client.toLowerCase().localeCompare(b.client.toLowerCase()) || (a.id < b.id ? -1 : 1));
    q.counts = Object.fromEntries(Object.keys(q.counts).map(k => [k, q.items.filter(r => r.group === k).length]));
    // sample cases are fixtures with their own fixed periods: no deadline is counted against them (display only; the order above keeps it)
    for (const r of q.items) { r.due_date = null; r.due_rule = null; }
    return q;
  }
  function sampleStep(path, body) {
    let m, jid = null, step = null;
    if ((m = path.match(/^\/jobs\/([^/]+)\/requirements\/links$/))) { jid = m[1]; step = { op: "link", item: body.item_key, document: body.upload_id, action: body.action }; }
    else if ((m = path.match(/^\/jobs\/([^/]+)\/requirements\/decisions$/))) { jid = m[1]; step = { op: "decision", item: body.item_key, action: body.action }; }
    else if ((m = path.match(/^\/jobs\/([^/]+)\/requirements\/facts$/))) { jid = m[1]; step = { op: "fact", key: body.key, value: body.value }; }
    else if ((m = path.match(/^\/documents\/([^/]+)\/extraction\/retry$/))) { jid = S.idJob[m[1]]; step = { op: "retry", document: m[1] }; }
    else if ((m = path.match(/^\/jobs\/([^/]+)\/drafts$/))) { jid = m[1]; step = { op: "draft" }; }
    else if ((m = path.match(/^\/drafts\/([^/]+)\/approvals$/))) { jid = S.idJob[m[1]]; step = { op: "approve" }; }
    const c = jid ? caseOf(jid) : null, here = S.sandbox[jid] || "r";
    const same = (a, b) => Object.keys(b).every(k => k === "label" || a[k] === b[k]) && Object.keys(a).every(k => k in b);
    const hit = c && step && Object.entries(c.tree.nodes).find(([, n]) => n.parent === here && n.step && same(step, n.step));
    if (!hit) { const e = new Error(SAMPLE_END); e.status = 409; throw e; }
    const [key, node] = hit;
    if (node.error) { const e = new Error(node.error.json.message || node.error.json.error); e.status = node.error.status; e.data = node.error.json; throw e; }
    S.sandbox[jid] = key; S.q = null; S.docs = {};
    return Promise.resolve({ sample: true });
  }
  function caseNote(jid) {
    const c = caseOf(jid); if (!c) return null;
    return h("section", { class: "casenote", "aria-label": "About this sample case", "data-case": c.id },
      h("p", { class: "label", text: "Sample case " + c.id + (c.known_limit ? " · labelled known limit" : "") }),
      c.known_limit ? h("p", { class: "limit", "data-known-limit": "" }, h("strong", { text: "Known limit. " }), c.known_limit) : null,
      h("p", { class: "small", text: "Scenario: " + c.scenario + ". What the product should do: " + c.expected_behavior.replace(/\.$/, "") + "." }),
      h("p", { class: "small muted", text: "Built from " + c.source + ", with this sample client's name. " + SAMPLE_NOTE }),
      c.refused_by_api && c.refused_by_api.length ? h("p", { class: "small muted", text: "The fixture also confirms a set of invoices as complete. With a person accepting evidence (the default), the product refuses that until a document is accepted, so it is not part of this case." }) : null);
  }
  async function act(fn, ok) { if (DEMO && !SAMPLE) { say(DEMO_NOTE); return; } try { say("Working…"); await fn(); if (ok) say(ok); } catch (e) { say(e.message, true); } }
  function day(iso) { if (!iso) return "—"; const [y, m, d] = iso.slice(0, 10).split("-").map(Number); return d + " " + MONTHS[m - 1] + " " + y; }
  function dayShort(iso) { if (!iso) return "—"; const [y, m, d] = iso.slice(0, 10).split("-").map(Number); return d + " " + MONTHS[m - 1].slice(0, 3) + " " + y; }
  // timestamps arrive in UTC; a UK practice reads them in UK time (GMT or BST), 24-hour
  const UK = (function () { try { return new Intl.DateTimeFormat("en-GB", { timeZone: "Europe/London", year: "numeric", month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit", hourCycle: "h23" }); } catch (_) { return null; } })();
  function ukParts(iso) {
    if (!UK || !/T\d\d:\d\d/.test(iso)) return { date: iso.slice(0, 10), time: iso.slice(11, 16) };
    const p = Object.fromEntries(UK.formatToParts(new Date(iso)).map(x => [x.type, x.value]));
    return { date: p.year + "-" + p.month + "-" + p.day, time: p.hour + ":" + p.minute };
  }
  function when(iso) { if (!iso) return "—"; const u = ukParts(iso); return dayShort(u.date) + ", " + u.time; }
  const whenLong = (iso) => { const u = ukParts(iso); return day(u.date) + " at " + u.time; };
  const short = (sha) => (sha || "").slice(0, 12);
  // age = days in the current state, counted from the event that started it (the API says which)
  const ageShort = (r) => r.age_days === null || r.age_days === undefined ? "age unknown" : r.age_days === 0 ? "new today" : r.age_days === 1 ? "1 day" : r.age_days + " days";
  const ageLong = (r) => r.age_since ? (r.age_days === 0 ? "Today" : (r.age_days === 1 ? "1 day" : r.age_days + " days")) + " in this state, " + r.age_basis + " (" + dayShort(r.age_since) + ")" : "";
  const jobName = (r) => r.title.replace(" - " + r.client, "");
  // the day deadlines are counted from: the public demo's own dataset date (its ages are frozen on that day too), otherwise today in the UK
  const AS_OF = (function () {
    const m = document.querySelector('meta[name="mda-as-of"]'); if (m && /^\d{4}-\d{2}-\d{2}$/.test(m.content)) return m.content;
    try { return new Intl.DateTimeFormat("en-CA", { timeZone: "Europe/London" }).format(new Date()); } catch (_) { return new Date().toISOString().slice(0, 10); }
  })();
  const daysBetween = (a, b) => Math.round((Date.parse(b.slice(0, 10) + "T00:00:00Z") - Date.parse(a.slice(0, 10) + "T00:00:00Z")) / 86400000);
  const daysUntil = (iso) => daysBetween(AS_OF, iso);
  // display only: an unfinished job whose deadline has passed is marked overdue (the order and the lanes are the server's)
  const overdue = (r) => !!(r.due_date && r.group !== "complete" && daysUntil(r.due_date) < 0);
  const nDays = (n) => n === 1 ? "1 day" : n + " days";
  const dueLine = (r) => r.due_date && r.group !== "complete" ? (overdue(r)
      ? h("p", { class: "flag overdue-flag", "data-overdue": String(-daysUntil(r.due_date)) }, "Overdue: VAT was due " + day(r.due_date) + ", " + nDays(-daysUntil(r.due_date)) + (DEMO ? " before this dataset's date." : " ago."))
      : h("p", { class: "small muted", "data-due-in": String(daysUntil(r.due_date)) }, daysUntil(r.due_date) === 0 ? "VAT is due today." : "VAT due in " + nDays(daysUntil(r.due_date)) + (DEMO ? ", counted from this dataset's date." : "."))) : null;
  function reasonForm(label, button, onSubmit, opts) {
    const id = "f" + Math.random().toString(36).slice(2);
    const input = h("input", { type: "text", id, required: true, minlength: "3", maxlength: "500", autocomplete: "off" });
    const extra = (opts && opts.extra) || null;
    const err = h("p", { class: "field-error", id: id + "-err", "aria-live": "polite" });
    return h("form", { class: "form", onsubmit: async (ev) => { ev.preventDefault();
        const v = input.value.trim();
        if (v.length < 3) { err.textContent = "Give a reason of at least 3 characters."; input.setAttribute("aria-invalid", "true"); input.setAttribute("aria-describedby", id + "-err"); input.focus(); return; }
        err.textContent = ""; input.removeAttribute("aria-invalid");
        await onSubmit(v); } },
      extra, h("label", { for: id, text: label }), input, err,
      h("div", { class: "row-actions" }, h("button", { type: "submit", class: opts && opts.primary ? "primary" : "", text: button }),
        h("button", { type: "button", onclick: (ev) => ev.target.closest("form").remove() }, "Cancel")));
  }
  // a read-only member sees everything and decides nothing: the API refuses their writes anyway; the screen does not offer them
  const READ_ONLY_NOTE = "You have read-only access: you can see this, but deciding, approving and opening a chase are for reviewers and admins.";
  function readOnly(...els) {
    if (SAMPLE) {                     // the sample demo: the recorded steps work in this tab; steps that need a mailbox or typed values stay off
      for (const el of els.filter(Boolean)) {
        el.querySelectorAll("[data-verb='edit'], [data-verb='edit-draft'], [data-gmail], [data-verb='handoff'], #report button").forEach(b => {
          b.disabled = true; b.setAttribute("aria-disabled", "true"); b.title = "Not in the sample demo: it needs a mailbox or a value you type."; });
        if (!el.querySelector(".demo-note")) el.append(h("p", { class: "small demo-note", text: SAMPLE_NOTE }));
      }
      return;
    }
    if (DEMO) {                       // the demo shows what a reviewer would see, with every action switched off and labelled
      for (const el of els.filter(Boolean)) {
        el.querySelectorAll("button:not([data-nav-only])").forEach(b => { b.disabled = true; b.setAttribute("aria-disabled", "true"); b.title = DEMO_NOTE; });
        el.querySelectorAll("form").forEach(f => f.remove());
        if (!el.querySelector(".demo-note")) el.append(h("p", { class: "small demo-note", text: DEMO_NOTE + " In the real product a reviewer or admin can act here." }));
      }
      return;
    }
    if (S.role !== "read_only") return;
    for (const el of els.filter(Boolean)) {
      el.querySelectorAll("button:not([data-nav-only]), form").forEach(b => b.remove());
      if (!el.querySelector(".ro-note")) el.append(h("p", { class: "small ro-note", text: READ_ONLY_NOTE }));
    }
  }
  // UX P1.3: nothing appears for a wait under a second; then a loading line. Returns the function that cancels it.
  function later(parent, make, ms) {
    const t = setTimeout(() => { if (parent.isConnected) parent.append(make()); }, ms === undefined ? 1000 : ms);
    return () => clearTimeout(t);
  }
  // UX P1.6: every failure says what happened, whether anything was lost, and what to do, with a way to try again
  function problem(title, e) {
    const notInDemo = DEMO && e && e.status === 404;
    const signedOut = !DEMO && e && e.status === 401;
    const what = notInDemo ? "This job is not in the demo dataset." : signedOut ? "Your sign-in has ended." : e && e.offline ? "You are offline." : e && e.status >= 500 ? "The server could not answer this time (error " + e.status + ")."
      : (e && e.message ? e.message.charAt(0).toUpperCase() + e.message.slice(1) + "." : "Something went wrong.");
    const lost = DEMO ? "Nothing in the demo is saved, so nothing is lost." : "Nothing you decided is lost: each decision is saved the moment you make it.";
    const todo = notInDemo ? "Go back to the queue to choose a job." : signedOut ? "Open a new sign-in link to carry on." : "Try again in a moment.";
    return h("div", { class: "problem", role: "alert", "data-problem": notInDemo ? "not-in-demo" : signedOut ? "signed-out" : "error" },
      h("h1", { text: notInDemo ? "Not in the demo" : title }), h("p", { class: "what", text: what }), h("p", { class: "small muted", text: lost + " " + todo }),
      h("div", { class: "buttons" }, notInDemo || signedOut ? null : h("button", { type: "button", class: "primary", "data-nav-only": true, onclick: () => route() }, "Try again"),
        h("a", { class: "btn", href: "#/queue" }, "Back to the queue")));
  }
  function busy(on) { const m = main(); if (m) m.toggleAttribute("aria-busy", !!on); }
  function toggleForm(holder, makeForm) {
    const open = holder.querySelector("form"); if (open) { open.remove(); return; }
    const f = makeForm(); holder.append(f); const first = f.querySelector("input, textarea, select"); if (first) first.focus();
  }

  // ---------------------------------------------------------------- data
  async function loadQueue(force) { if (!S.q || force) S.q = await api("GET", "/queue"); return S.q; }
  function visible() {
    const q = S.q; if (!q) return [];
    const s = S.search.trim().toLowerCase();
    return q.items.filter(r => (S.view === "all" || (S.view === "review" && r.group !== "complete") || (S.view === "complete" && r.group === "complete"))
      && (!S.lane || r.lane === S.lane) && (S.owner === "everyone" || r.owner.id === S.owner)
      && (!s || (r.client + " " + r.title).toLowerCase().includes(s)));
  }
  async function extraction(uid) {
    if (!uid) return null;
    if (!(uid in S.docs)) { try { S.docs[uid] = await api("GET", "/documents/" + uid + "/extraction"); } catch (_) { S.docs[uid] = null; } }
    return S.docs[uid];
  }
  const fieldFor = (x, name) => x && (x.fields || []).find(f => f.name === name);
  function observed(r, x) {
    // what the document says for the finding, from its extracted fields (verbatim quote and page): never used in a draft
    const code = r.exception.code;
    if (code === "wrong_client") { const f = fieldFor(x, "addressed_to"); return f && { label: "Addressed to", value: f.value_text || f.original_text, f, field: "addressed_to", kind: "text" }; }
    const f = fieldFor(x, "document_date");
    if (f) return { label: "Document date", value: f.value_date ? day(f.value_date) : (f.original_text || "not read"), f, field: "document_date", kind: "date" };
    const a = fieldFor(x, "period_start"), b = fieldFor(x, "period_end");
    if (a || b) return { label: "Statement period", value: (a && a.value_date ? dayShort(a.value_date) : "?") + " to " + (b && b.value_date ? dayShort(b.value_date) : "?"), f: a || b, field: "period_start", kind: "date" };
    return null;
  }

  // ---------------------------------------------------------------- queue (the default home)
  async function queue(keepSel) {
    setNav("queue");
    const m = main();
    let cancel = () => {};
    if (!S.q) { m.replaceChildren(h("h1", { text: "Review queue" })); cancel = later(m, () => h("p", { class: "muted loading", text: "Loading the queue…" })); }
    try { await loadQueue(!keepSel); } catch (e) { cancel(); m.replaceChildren(problem("Could not load the queue", e)); return; }
    cancel();
    const q = S.q, rows = visible();
    if (S.sel >= rows.length) S.sel = Math.max(0, rows.length - 1);
    const all = q.items.length, done = q.counts.complete, owners = [...new Map(q.items.map(r => [r.owner.id, r.owner])).values()];
    const fbtn = (key, text) => h("button", { type: "button", "aria-pressed": String(S.view === key && !S.lane), onclick: () => { S.view = key; S.lane = null; S.sel = 0; queue(true); } }, text);
    const ownerSel = h("select", { "aria-label": "Owner", onchange: (ev) => { S.owner = ev.target.value; S.sel = 0; queue(true); } },
      h("option", { value: "everyone", text: "Owner · Everyone" }), owners.map(o => h("option", { value: o.id, text: "Owner · " + (o.name ? o.name.replace(" (SYNTHETIC)", "") : "Unassigned"), selected: S.owner === o.id })));
    const search = h("input", { type: "search", id: "q-search", placeholder: "Search clients or jobs", "aria-label": "Search clients or jobs", value: S.search,
      oninput: (ev) => { S.search = ev.target.value; S.sel = 0; renderList(); },
      onsearch: (ev) => { S.search = ev.target.value; S.sel = 0; renderList(); } });      // Escape clears a search box without an input event
    const filters = h("div", { class: "filters", role: "group", "aria-label": "Filters" }, fbtn("all", "All · " + all), fbtn("review", "Needs review · " + (all - done)), fbtn("complete", "Complete · " + done), ownerSel, search);
    const lanes = h("div", { class: "lanes", role: "group", "aria-label": "Lanes" }, q.lanes.map((l, i) => h("button", { type: "button", "aria-pressed": String(S.lane === l), "data-lane": l,
      title: "Key " + (i + 1), onclick: () => { S.lane = S.lane === l ? null : l; S.view = "all"; S.sel = 0; queue(true); } },
      h("span", {}, h("span", { class: "dot " + LANE_TONE[l], "aria-hidden": "true" }), LANE_TEXT[l]), h("span", { class: "n", text: String(q.counts[l] || 0) }))),
      h("p", { class: "keys" }, "Being read · " + (q.counts.being_read || 0)), h("p", { class: "keys" }, "Complete · " + done));
    const listHead = h("div", { class: "list-head" }, h("span", { text: "Client / job" }), h("span", { class: "bulk" }));
    const ol = h("ol", { class: "rows", id: "rows", "aria-label": "Jobs" });
    const preview = h("section", { class: "preview", id: "preview", "aria-label": "Selected job" });
    m.replaceChildren(h("div", { class: "qhead" }, h("div", {}, h("h1", { text: "Review queue" }), h("p", { class: "muted", text: SAMPLE
        ? all + " sample cases of common document-checking scenarios, the one needing a person first. Each is built from one named test fixture; its period is the fixture's own, so no deadline is counted."
        : "Every job, the one needing a person first. The selected job opens beside the list." }), sampleLabel()),
      chip(all + " jobs", "neutral")), filters,
      doneForNow(q) || "",                                                             // replaceChildren would print a null
      h("div", { class: "queue" }, lanes, h("div", { class: "list" }, listHead, ol), preview),
      keysHint());
    renderList();
    say((rows.length === all ? all + (all === 1 ? " job" : " jobs") : rows.length + " of " + all + " jobs shown") + ". Worked out from each client's checklist when you open the queue; nothing here is stored." +
      (q.truncated ? " Only the " + q.max_jobs + " most recent jobs are listed; use the staff screen for older ones." : ""));
  }
  // UX P1.5: a queue that can end. When no job needs a person it says so, with what is waiting and the next deadline.
  function doneForNow(q) {
    const c = q.counts || {}, need = (c.not_delivered || 0) + (c.needs_decision || 0);
    if (!q.items.length) return h("div", { class: "donefornow", "data-done": "empty" }, h("p", { class: "dn-t", text: "No jobs yet." }),
      h("p", { class: "small muted", text: "A job appears here when a client's VAT period has a checklist." }));
    if (need) return null;
    const open = q.items.filter(r => r.group !== "complete" && r.due_date).sort((a, b) => a.due_date < b.due_date ? -1 : 1)[0];
    const parts = [[c.ready_to_send, "ready to send"], [c.waiting_on_client, "waiting on the client"], [c.being_read, "being read"]].filter(([n]) => n)
      .map(([n, t]) => n + " " + t).concat(open ? ["next deadline " + day(open.due_date) + " (" + open.client + ")"] : []);
    return h("div", { class: "donefornow", "data-done": "now", role: "status" }, h("p", { class: "dn-t", text: "Nothing needs a decision." }),
      parts.length ? h("p", { class: "small", text: parts.join(" · ") + "." }) : null);
  }
  function renderList() {
    const ol = document.getElementById("rows"); if (!ol) return;
    const rows = visible();
    if (S.sel >= rows.length) S.sel = Math.max(0, rows.length - 1);
    ol.replaceChildren(...(rows.length ? rows.map((r, i) => {
      const box = h("input", { type: "checkbox", "aria-label": "Select " + r.client, checked: S.picked.has(r.id), onchange: (ev) => { ev.target.checked ? S.picked.add(r.id) : S.picked.delete(r.id); renderBulk(); } });
      const left = r.due_date ? daysUntil(r.due_date) : null;
      const due = !r.due_date ? (SAMPLE ? null : "no due date") : overdue(r) ? h("span", { class: "overdue" }, "Overdue since " + dayShort(r.due_date))
        : r.group === "complete" ? "due " + dayShort(r.due_date) : left === 0 ? h("span", { class: "due-soon" }, "due today")
        : "due " + dayShort(r.due_date) + " (" + nDays(left) + ")";
      const age = ageShort(r) + (r.age_days ? " at this stage" : "");
      return h("li", { "data-selected": String(i === S.sel), "data-job": r.id }, h("label", { class: "pick" }, box),
        h("button", { type: "button", class: "rowbtn", "aria-current": i === S.sel ? "true" : null, onclick: () => select(i), ondblclick: () => go("#/job/" + r.id + "/review") },
          h("span", { class: "l1" }, h("span", { class: "name", text: r.client }), caseOf(r.id) && caseOf(r.id).known_limit ? h("span", { class: "chip limit", "data-known-limit": "", text: "Known limit" }) : null,
            chip(r.exception.chip, r.tone)), h("span", { class: "l2" }, jobName(r) + " · ", ...(due ? [due, " · "] : []), age + " · ", h("abbr", { title: r.owner.name ? r.owner.name.replace(" (SYNTHETIC)", "") : "Unassigned", text: r.owner.initials }))));
    }) : [h("li", { class: "empty" }, h("p", {}, "No job matches these filters."), (S.lane || S.search || S.view !== "all" || S.owner !== "everyone")
        ? h("button", { type: "button", "data-nav-only": true, onclick: () => { const was = filtersNow(); S.lane = null; S.view = "all"; S.owner = "everyone"; S.search = ""; S.sel = 0; queue(true);
          undoable("Filters cleared: every job is shown.", filtersBack(was)); } }, "Show every job") : null)]));
    renderBulk();
    renderPreview(rows[S.sel]);
    const cur = ol.querySelector('li[data-selected="true"]'); if (cur) cur.scrollIntoView({ block: "nearest" });
  }
  // UX P1.3: moving through the queue changes two rows and the detail, never the whole list; the neighbours' evidence loads while idle
  function select(i) {
    const ol = document.getElementById("rows"), rows = visible();
    if (!ol || !rows.length) return;
    i = Math.max(0, Math.min(rows.length - 1, i));
    const was = ol.querySelector('li[data-selected="true"]');
    if (was) { was.setAttribute("data-selected", "false"); const b = was.querySelector(".rowbtn"); if (b) b.removeAttribute("aria-current"); }
    S.sel = i;
    const li = ol.children[i];
    if (li) { li.setAttribute("data-selected", "true"); const b = li.querySelector(".rowbtn"); if (b) b.setAttribute("aria-current", "true"); li.scrollIntoView({ block: "nearest" }); }
    renderPreview(rows[i]);
    prefetch(rows, i);
  }
  function prefetch(rows, i) {
    const idle = window.requestIdleCallback || ((f) => setTimeout(f, 60));
    idle(() => { for (const r of [rows[i + 1], rows[i - 1]]) { if (!r) continue; if (r.exception.document) extraction(r.exception.document); if (r.latest_draft) chainFor(r.latest_draft.id); } });
  }
  function renderBulk() {
    const b = document.querySelector(".list-head .bulk"); if (!b) return;
    b.replaceChildren(S.picked.size ? h("button", { type: "button", "data-bulk": "export", onclick: exportPicked }, "Export selected (" + S.picked.size + ") as CSV") : h("span", { text: "State" }));
  }
  function exportPicked() {
    // the only bulk action: a CSV of what is on screen. No bulk decision and no bulk send exist.
    const cell = (v) => { let s = String(v === null || v === undefined ? "" : v); if (/^[=+\-@\t\r]/.test(s)) s = "'" + s; return '"' + s.replace(/"/g, '""') + '"'; };
    const rows = S.q.items.filter(r => S.picked.has(r.id));
    const lines = [["client", "job", "period", "lane", "exception", "due_date", "age_days", "in_state_since", "owner"].join(",")]
      .concat(rows.map(r => [r.client, r.title, r.period_text, r.lane ? LANE_TEXT[r.lane] : r.group, r.exception.chip, r.due_date, r.age_days, r.age_since ? r.age_since.slice(0, 10) : "", r.owner.initials].map(cell).join(",")));
    const a = h("a", { href: URL.createObjectURL(new Blob([lines.join("\r\n") + "\r\n"], { type: "text/csv" })), download: "review-queue.csv" });
    document.body.append(a); a.click(); a.remove(); say("Exported " + rows.length + " row(s). Nothing was changed or sent.");
  }
  async function renderPreview(r) {
    const p = document.getElementById("preview"); if (!p) return;
    if (!r) { p.replaceChildren(h("p", { class: "empty", text: "Select a job." })); return; }
    const rows = visible(), idx = rows.indexOf(r);
    const heading = r.group === "complete" ? "Nothing outstanding" : r.lane === "not_delivered" ? "The last chase was not delivered"
      : r.lane === "ready_to_send" ? "Approved and ready to send" : r.lane === "waiting_on_client" ? "Waiting on the client"
      : r.group === "being_read" ? "Documents are still being read" : r.exception.document ? "Evidence needs a decision" : "A decision is needed";
    const parts = [h("h2", { class: "serif", style: null }, h("span", { class: "serif", text: r.client })),
      h("p", { class: "muted", text: [jobName(r), r.owner.name ? r.owner.name.replace(" (SYNTHETIC)", "") : "Unassigned", r.due_date ? "due " + day(r.due_date) : SAMPLE ? null : "no due date"].filter(Boolean).join(" · ") }),
      caseOf(r.id) && caseOf(r.id).known_limit ? h("p", { class: "flag limit", "data-known-limit": "" }, h("strong", { text: "Known limit. " }), caseOf(r.id).known_limit) : null,
      r.due_date ? h("p", { class: "small muted", text: "VAT returns are due 1 month and 7 days after the quarter ends (standard quarterly VAT); check the client's own HMRC deadline." }) : null,
      r.age_since ? h("p", { class: "small muted", "data-age": String(r.age_days), text: ageLong(r) }) : null,
      dueLine(r),
      h("div", { class: "qhead" }, chip(r.exception.chip, r.tone), h("span", { class: "sel", text: (idx + 1) + " of " + rows.length })),
      h("hr"), h("h3", { text: heading })];
    if (r.exception.explanation) parts.push(h("p", { class: "muted", text: r.exception.explanation }));
    if (r.delivery && r.delivery.not_delivered) parts.push(h("p", { class: "flag", text: "⚠ " + r.delivery.text }));
    const box = h("div", { class: "box", id: "pv-box" });
    let stopLoading = () => {};
    if (r.exception.document) { parts.push(box); if (!(r.exception.document in S.docs)) stopLoading = later(box, () => h("p", { class: "muted small loading", text: "Reading the document's extracted values…" })); }
    parts.push(h("div", { class: "buttons" },
      h("button", { type: "button", class: "primary", onclick: () => go("#/job/" + r.id + "/review") }, "Review evidence"),
      h("a", { class: "btn", href: "#/clients/" + r.client_id }, "Open client file")));
    parts.push(h("hr"), h("h3", { text: "Chase readiness" }),
      h("p", { class: "muted", text: "Checklist " + (r.checklist_version ? short(r.checklist_version) : "—") + ": " + (r.missing.length ? r.missing.map(x => x.label.toLowerCase()).join("; ") + " outstanding." : "nothing outstanding.") }));
    const d = r.latest_draft;
    parts.push(h("div", { class: "buttons" }, chip(d ? DRAFT_TEXT[d.status] || d.status : "No draft yet", d ? DRAFT_TONE[d.status] : "neutral"), sentChip(d && d.handoff.outcome)));
    const line = chainLine(d, d ? S.chains[d.id] : null);
    parts.push(line);
    const approved = d && d.status === "approved";
    parts.push(h("p", { class: "small muted", id: "gmail-why", text: approved ? "This exact message is approved. Gmail opens it pre-filled; you press Send yourself." : "Exact message approval is required before Gmail opens." }));
    parts.push(h("div", { class: "buttons" }, h("button", { type: "button", class: approved ? "primary" : "", disabled: !approved || DEMO, "aria-disabled": String(!approved || DEMO), "data-gmail": "preview", "aria-describedby": "gmail-why",
      onclick: () => go("#/job/" + r.id + "/draft") }, "Open in Gmail"), h("button", { type: "button", onclick: () => go("#/job/" + r.id + "/draft") }, d ? "Chase draft" : "Make a chase draft")));
    p.replaceChildren(...parts.filter(Boolean));
    if (d && !(d.id in S.chains)) chainFor(d.id).then(ch => { if (ch && line.isConnected) line.replaceWith(chainLine(d, ch)); });
    if (r.exception.document) {
      const x = await extraction(r.exception.document); stopLoading(); const o = observed(r, x);
      if (document.getElementById("pv-box") !== box) return;
      box.replaceChildren(h("div", { class: "compare" },
        h("span", { class: "label", text: r.exception.code === "wrong_client" ? "Requested client" : "Requested" }), h("span", { class: "v r", text: r.exception.code === "wrong_client" ? r.client : (r.period_text || "") }),
        h("span", { class: "label", text: o ? o.label : "Document" }), h("span", { class: "v r", text: o ? o.value : "—" })),
        h("p", { class: "small muted", text: "Source: " + docName(r) + (o && o.f && o.f.page ? " · page " + o.f.page : "") }));
    }
  }
  const docName = (r) => r.exception.filename || "the uploaded document";     // the file whose values the card shows, never a guess from the text

  // ---------------------------------------------------------------- the proof chain, in one line, on every job (UX P1.2)
  const REPORTED = { sent_unchanged: "Reported sent", sent_changed: "Reported sent with changes", not_sent: "Reported not sent", not_delivered: "Reported not delivered" };
  const person = (by) => String(by || "").replace(" (SYNTHETIC)", "");
  S.chains = {};
  function chainLine(d, chain) {
    if (!d) return h("p", { class: "small muted", "data-chainline": "none" }, "No chase drafted yet. A draft is built from the checklist, and a person approves the exact message before Gmail can open.");
    const st = chain ? chain.steps : null, out = d.handoff && d.handoff.outcome;
    const by = (x) => x && x.at ? person(x.by) + ", " + when(x.at) : "";
    const steps = [["Drafted", true, st ? by(st[0]) : "version " + d.version],
      [d.status === "approval_stale" ? "Approval no longer valid" : "Approved", d.status === "approved", st && d.status === "approved" ? by(st[1]) : ""],
      ["Opened in Gmail", !!(d.handoff && d.handoff.opened_count), st && st[2].done ? by(st[2].first) : ""],
      [REPORTED[out] || "Reported sent", !!REPORTED[out], st && (st[3].reports || []).length ? by(st[3].reports[st[3].reports.length - 1]) : ""]];
    return h("ol", { class: "chainline", "data-chainline": d.id, "aria-label": "Proof chain of the latest draft" }, steps.map(([t, done, detail]) =>
      h("li", { class: done ? "done" : null }, h("span", { class: "mk", "aria-hidden": "true" }), h("span", { class: "t", text: t }),
        h("span", { class: "visually-hidden", text: done ? " (done)" : " (not yet)" }), detail ? h("span", { class: "d", text: detail }) : null)));
  }
  async function chainFor(did) {
    if (!(did in S.chains)) { try { S.chains[did] = await api("GET", "/drafts/" + did + "/proof-chain"); } catch (_) { S.chains[did] = null; } }
    return S.chains[did];
  }
  function statusSentence(d, chain) {
    const [dr, ap, op, rs] = chain.steps, last = (rs.reports || []).slice(-1)[0];
    const t = d.status === "awaiting_approval" ? "Drafted by " + person(dr.by) + " on " + whenLong(dr.at) + ". Not approved yet: Gmail stays locked until this exact message is approved."
      : d.status === "approval_stale" ? "The approval no longer matches the message or the checklist, so Gmail is locked again."
      : d.status === "approved" ? "Approved by " + person(ap.by) + " on " + whenLong(ap.at) + "." + (last ? " " + person(last.by) + " " + last.text + " on " + whenLong(last.at) + "."
          : op.done ? " Opened in Gmail by " + person(op.first.by) + " on " + whenLong(op.first.at) + "; not reported as sent yet." : " Not opened in Gmail yet.")
      : (DRAFT_TEXT[d.status] || d.status) + ".";
    return h("p", { class: "status-sentence", "data-status-sentence": "" }, t);
  }

  // ---------------------------------------------------------------- evidence review
  // UX P1.1: every finding says why in one sentence, with the numbers; the documents for the item are listed with a verdict each; the decision
  // verbs say their outcome, with the rare or risky ones in a quiet group apart from the primary (docs/milestones/UX_PLAN.md section 6)
  const DOC_KIND = { purchase_invoice: "invoice", sales_invoice: "sales invoice", bank_statement: "statement", receipt: "receipt" };
  const PROBLEM = { outside_period: "dated outside the period", possible_wrong_client: "addressed to a name that is not this client's",
                    awaiting_review: "passed every automatic check; waiting for a person" };
  const BIDI = /[\u202A-\u202E\u2066-\u2069]/g;                // a direction override in a file name could make it read as something else
  const fileName = (s) => String(s || "").replace(BIDI, "\uFFFD");
  const midTrim = (s, n) => s.length <= n ? s : s.slice(0, Math.ceil((n - 1) / 2)) + "…" + s.slice(s.length - Math.floor((n - 1) / 2));
  function why(r, c, cand, x, o, quarter) {
    const kind = "The " + ((x && DOC_KIND[x.doc_type]) || "document");
    if (cand.problems.includes("outside_period") && o && o.f && o.f.value_date) {
      const d = o.f.value_date.slice(0, 10), st = c.period.start, en = c.period.end;
      if (st && d < st) return kind + " is dated " + day(d) + ", " + nDays(daysBetween(d, st)) + " before the " + quarter + " starts (" + day(st) + ").";
      if (en && d > en) return kind + " is dated " + day(d) + ", " + nDays(daysBetween(en, d)) + " after the " + quarter + " ends (" + day(en) + ").";
    }
    if (cand.problems.includes("possible_wrong_client") && o && o.value) return kind + " is addressed to " + o.value + ", not " + (r ? r.client : "this client") + ".";
    if (!cand.problems.some(pr => pr !== "awaiting_review")) return "Nothing was flagged: every automatic check passed. The practice accepts a document only after a person has reviewed it.";
    return null;
  }
  function docList(item, cand) {
    const all = (item && item.candidates) || [];
    if (!all.length) return null;
    return h("div", { class: "doclist" }, h("p", { class: "label", text: all.length === 1 ? "The document for this item" : "Documents for this item (" + all.length + ")" }),
      h("ul", {}, all.map(cd => {
        const n = fileName(cd.filename), mine = cand && cd.document === cand.document;
        const verdict = cd.problems.filter(pr => pr !== "awaiting_review").map(pr => PROBLEM[pr] || pr.replace(/_/g, " ")).join("; ") || PROBLEM.awaiting_review;
        return h("li", { "data-doc": cd.document, "aria-current": mine ? "true" : null }, h("span", { class: "fname", title: n, text: midTrim(n, 44) }),
          h("span", { class: "verdict", text: verdict + (mine ? " · shown here" : "") }));
      })));
  }
  const actionBar = (quiet, main) => h("div", { class: "actionbar" }, h("div", { class: "quiet" }, quiet.filter(Boolean)), h("div", { class: "main" }, main.filter(Boolean)));
  async function review(jid) {
    setNav("queue");
    const m = main(); busy(true); const cancel = later(m, () => h("p", { class: "muted loading", text: "Loading the evidence…" }));
    let q, c, j;
    try { q = await loadQueue(); j = await api("GET", "/jobs/" + jid); c = await api("GET", "/jobs/" + jid + "/requirements"); }
    catch (e) { cancel(); busy(false); m.replaceChildren(problem("Could not open this job", e)); return; }
    cancel(); busy(false);
    const r = q.items.find(x => x.id === jid) || null;
    const exc = r ? r.exception : { code: "needs_review", item: null, document: null };
    const item = c.items.find(i => i.key === exc.item) || c.items.find(i => (i.candidates || []).length) || c.items.find(i => i.state === "missing" || i.state === "unclear") || c.items[0];
    const cand = item && (item.candidates || []).find(x => x.document === exc.document) || (item && (item.candidates || [])[0]) || null;
    const uid = cand ? cand.document : (exc.code === "unreadable_document" ? exc.document : null);
    const x = uid ? await extraction(uid) : null;
    const client = r ? r.client : "";
    const head = [h("a", { class: "crumb", href: "#/queue" }, "← Queue / Evidence review"), h("h1", { class: "serif", text: client || j.title }),
      h("p", { class: "muted", text: [r ? jobName(r) : j.title, r && r.owner.name ? r.owner.name.replace(" (SYNTHETIC)", "") : null, r && r.due_date ? "due " + day(r.due_date) : null].filter(Boolean).join(" · ") })];
    head.push(sampleLabel());
    const note = caseNote(jid); if (note) head.push(note);
    const left = h("section", { class: "docpane", "aria-label": "Document" });
    const right = h("div", { class: "findcol" }), rest = h("div", { class: "restcol" });
    m.replaceChildren(...head, h("div", { class: "review" }, right, left, rest));   // read in order: the finding, its document, then the chase facts;
                                                                                    // from 1024 px the document sits on the left of both
    // the document, with the evidence pinned as the document's own words (inserted as text)
    if (uid) {
      let up = null; try { up = await api("GET", "/uploads/" + uid); } catch (_) { /* shown below */ }
      const fname = up ? up.filename : (cand ? cand.filename : "document");
      const o = r ? observed(r, x) : null;
      left.append(h("div", { class: "dochead" }, h("strong", { text: fname }), h("span", { class: "muted", text: "Page 1 / " + ((up && up.pages) || 1) })));
      if (o && o.f && o.f.quote) left.append(h("div", { class: "pin" }, h("p", { class: "label", text: "Pinned evidence · page " + (o.f.page || 1) }), h("p", { class: "quote", text: o.f.quote }),
        h("p", { class: "small muted", text: "The document's own words. Their position on the page is not recorded." })));
      const img = h("div", { class: "page-img" }, h("p", { class: "muted small loading", text: "Loading page 1…" }));
      left.append(img, h("p", { class: "small muted", text: "Document text stays in this evidence view. It is never copied into a chase message." }));
      // a picture is asked for only when the upload says one was made (preview_status "ready"); otherwise there is nothing to fetch, so no request
      const noPreview = () => h("p", { class: "muted small", "data-no-preview": "", text: SAMPLE ? "No preview for this sample." : "No picture preview for this file." });
      if (!(up && up.preview_status === "ready")) img.replaceChildren(noPreview());
      else try {
        const pr = await api("GET", "/uploads/" + uid + "/previews/1", null, true);
        const blob = pr.ok ? await pr.blob() : null;
        img.replaceChildren(blob && blob.type === "image/png" ? h("img", { src: URL.createObjectURL(blob), alt: "Page 1 of " + fname }) : noPreview());
      } catch (_) { img.replaceChildren(noPreview()); }
    } else {
      left.append(h("div", { class: "dochead" }, h("strong", { text: item ? item.label : "Checklist" })),
        h("p", { text: item && item.explanation ? item.explanation : "No document has been received for this item." }));
      if (item && item.gaps && item.gaps.length) left.append(h("p", { class: "muted", text: "Days not covered: " + item.gaps.map(g => g.start === g.end ? dayShort(g.start) : dayShort(g.start) + " to " + dayShort(g.end)).join("; ") }));
    }
    const fc = findingCard(jid, c, r, item, cand, x);
    right.append(fc); rest.append(...[factsCard(c, item), draftLink(jid, r)].filter(Boolean));
    readOnly(fc);
  }
  function findingCard(jid, c, r, item, cand, x) {
    const card = h("section", { class: "card", "aria-label": "Finding" });
    const code = r ? r.exception.code : "needs_review";
    const v = c.checklist_version, period = c.period.text;
    const forms = h("div", {});
    const done = (msg) => async () => { S.q = null; S.docs = {}; S.flash = msg; go("#/queue"); };
    const waive = item && !item.decision && item.state !== "complete" ? [
      h("button", { type: "button", "data-verb": "waive", onclick: () => toggleForm(forms, () => reasonForm("Why waive “" + item.label + "”?", "Waive item",
        (why) => act(async () => { await api("POST", "/jobs/" + jid + "/requirements/decisions", { item_key: item.key, action: "waive", reason: why, checklist_version: c.checklist_version }); await done("Item waived with your reason.")(); }))) }, "Waive item…"),
      h("button", { type: "button", "data-verb": "not-applicable", onclick: () => toggleForm(forms, () => reasonForm("Why does “" + item.label + "” not apply?", "Not applicable",
        (why) => act(async () => { await api("POST", "/jobs/" + jid + "/requirements/decisions", { item_key: item.key, action: "not_applicable", reason: why, checklist_version: c.checklist_version }); await done("Item marked not applicable.")(); }))) }, "Not applicable…")] : [];
    if (cand) {
      const o = r ? observed(r, x) : null;
      const quarter = c.template.key && c.template.key.startsWith("vat") ? "quarter" : "period";
      const title = cand.problems.includes("outside_period") ? "Outside the requested " + quarter : cand.problems.includes("possible_wrong_client") ? "Addressed to a different name"
        : "A person needs to check this document";
      const reason = why(r, c, cand, x, o, quarter);
      card.append(h("div", { class: "card-head" }, h("div", {}, h("p", { class: "label", text: "Finding" }), h("h2", { text: title })), chip(r ? r.exception.chip : "Needs review", "amber")),
        reason ? h("p", { class: "why", "data-why": "" }, reason) : null,
        h("div", { class: "compare" }, h("span", { class: "label", text: "Expected" }), h("span", { class: "label r", text: "Observed" }),
          h("span", { class: "v", text: code === "wrong_client" ? (r ? r.client : "this client") : period }), h("span", { class: "v r", text: o ? o.value : "—" })),
        h("p", { class: "small muted", "data-provenance": "" }, o && o.f ? (o.f.page ? "Read from page " + o.f.page : "Read from the document") + (o.f.quote ? ", in the document's own words" : "")
          + (o.f.evidence_verified ? "; the words were checked against the document's text." : ".") : "No " + (o ? o.label.toLowerCase() : "value") + " could be read from this document."),
        docList(item, cand) || h("p", { class: "small muted", text: item.explanation }));
      const accept = !cand.problems.includes("outside_period");
      const flaggedProblems = cand.problems.filter(pr => pr !== "awaiting_review");
      const fix = o && x ? (o.field === "period_start" ? "Correct the start date…" : o.kind === "date" ? "Correct the date…" : "Correct the name…") : null;
      const linkAct = (action, why_, msg) => act(async () => { await api("POST", "/jobs/" + jid + "/requirements/links", { item_key: item.key, upload_id: cand.document, action, reason: why_, checklist_version: v }); await done(msg)(); });
      const edit = fix ? h("button", { type: "button", "data-verb": "edit", onclick: () => toggleForm(forms, () => editForm(jid, cand.document, o, x, done)) }, fix) : null;
      // nothing flagged: the document only waits for a person, so the verbs are about the document itself
      const bar = !flaggedProblems.length ? actionBar([
          h("button", { type: "button", "data-verb": "reject-document", onclick: () => toggleForm(forms, () => reasonForm("Why does " + cand.filename + " not count for “" + item.label + "”?", "Reject document",
            (why_) => linkAct("reject", why_, "Document rejected with your reason."))) }, "Reject document…"), ...waive],
        [edit, h("button", { type: "button", class: "primary", "data-verb": "accept-document", onclick: () => toggleForm(forms, () => reasonForm("Why does " + cand.filename + " count for “" + item.label + "”?", "Accept document",
          (why_) => linkAct("accept", why_, "Document accepted with your reason."), { primary: true })) }, "Accept document…")])
      : actionBar([
          h("button", { type: "button", "data-verb": "reject", onclick: () => toggleForm(forms, () => accept
            ? reasonForm("Why should " + cand.filename + " count for “" + item.label + "” after all?", "Accept anyway",
                (why_) => act(async () => { await api("POST", "/jobs/" + jid + "/requirements/links", { item_key: item.key, upload_id: cand.document, action: "accept", reason: why_, checklist_version: v }); await done("Finding rejected: the document was accepted with your reason.")(); }))
            : (o && x ? editForm(jid, cand.document, o, x, done, "A document dated outside the period is not accepted as it stands. If the date was misread, correct it here; the checklist then checks it again.")
                      : h("p", { class: "small", text: "A document dated outside the period cannot be accepted as it stands." }))) }, accept ? "Accept anyway…" : "Dispute the date…"), ...waive],
        [edit, h("button", { type: "button", class: "primary", "data-verb": "confirm", onclick: () => toggleForm(forms, () => reasonForm("Why does " + cand.filename + " not count for “" + item.label + "”?", "Confirm and exclude",
          (why_) => act(async () => { await api("POST", "/jobs/" + jid + "/requirements/links", { item_key: item.key, upload_id: cand.document, action: "reject", reason: why_, checklist_version: v }); await done("Finding confirmed: the document does not count for this item.")(); }), { primary: true })) }, "Confirm and exclude document")]);
      card.append(bar, h("p", { class: "small muted", text: "This decision does not approve an email." }), forms);
    } else if (item) {
      card.append(h("div", { class: "card-head" }, h("div", {}, h("p", { class: "label", text: "Finding" }), h("h2", { text: (ITEM_STATE[item.state] || item.state) + ": " + item.label })), chip(r ? r.exception.chip : ITEM_STATE[item.state], r ? r.tone : ITEM_TONE[item.state])),
        h("p", { text: item.explanation }));
      const q = item.question && (c.questions || []).find(x_ => x_.fact === item.question.fact);
      if (q) card.append(answerForm(jid, c.checklist_version, q, done));
      const unreadable = r && r.exception.code === "unreadable_document" && r.exception.document;
      card.append(actionBar(waive, unreadable ? [
          h("button", { type: "button", onclick: () => act(async () => { await api("POST", "/documents/" + r.exception.document + "/extraction/retry"); await done("Asked for the document to be read again.")(); }) }, "Retry reading"),
          DEMO ? null : h("a", { class: "btn", href: "/staff#/job/" + jid }, "Open in the staff screen")] : []),
        h("p", { class: "small muted", text: "This decision does not approve an email." }), forms);
    }
    return card;
  }
  function answerForm(jid, v, q, done) {
    // the same answer types as the staff screen: an answer is a checklist fact, recorded with the checklist version it was given against
    const id = "a-" + q.fact;
    let input;
    if (q.type === "boolean") input = h("select", { id }, h("option", { value: "", text: "Choose…" }), h("option", { value: "true", text: "Yes" }), h("option", { value: "false", text: "No" }));
    else if (q.type === "choice") input = h("select", { id }, h("option", { value: "", text: "Choose…" }), q.options.map(o => h("option", { value: o, text: o.replace(/_/g, " ") })));
    else input = h("input", { type: "text", id, placeholder: "Separate names with commas", autocomplete: "off" });
    return h("form", { class: "form", "data-question": q.fact, onsubmit: (ev) => { ev.preventDefault();
        const raw = input.value; if (!raw) { say("Choose an answer first.", true); input.focus(); return; }
        const value = q.type === "boolean" ? raw === "true" : q.type === "list" ? raw.split(",").map(t => t.trim()).filter(Boolean) : raw;
        act(async () => { await api("POST", "/jobs/" + jid + "/requirements/facts", { key: q.fact, value, checklist_version: v }); await done("Answer recorded; the checklist was worked out again.")(); }); } },
      h("label", { for: id, text: q.question }), input, h("div", { class: "row-actions" }, h("button", { type: "submit", class: "primary" }, "Record answer")));
  }
  function editForm(jid, uid, o, x, done, note) {
    const id = "e" + Math.random().toString(36).slice(2);
    const input = o.kind === "date" ? h("input", { type: "date", id, required: true, value: o.f && o.f.value_date ? o.f.value_date : "" })
                                    : h("input", { type: "text", id, required: true, maxlength: "200", value: o.f ? (o.f.value_text || o.f.original_text || "") : "" });
    return reasonForm("Why are you correcting it?", "Save correction", (why) => act(async () => {
      if (!input.value) throw new Error("Enter the corrected value.");
      const change = { field: o.field, action: "correct" }; if (o.kind === "date") change.date = input.value; else change.text = input.value;
      await api("POST", "/documents/" + uid + "/reviews", { version: x.version, changes: [change], reason: why });
      await done("Correction saved with your reason; the checklist checks the document again.")();
    }), { extra: h("div", {}, note ? h("p", { class: "small", text: note }) : null, h("label", { for: id, text: "Corrected " + o.label.toLowerCase() }), input) });
  }
  function factsCard(c, item) {
    if (!item) return null;
    return h("section", { class: "card", "aria-label": "Structured chase facts" }, h("div", { class: "card-head" }, h("h2", { text: "Structured chase facts" })),
      h("dl", { class: "kv" }, h("dt", { class: "label", text: "Checklist item" }), h("dd", { text: item.label }),
        h("dt", { class: "label", text: "Period" }), h("dd", { text: c.period.text }),
        h("dt", { class: "label", text: "Status" }), h("dd", {}, chip(ITEM_STATE[item.state] || item.state, ITEM_TONE[item.state])),
        h("dt", { class: "label", text: "Version" }), h("dd", { class: "mono", text: "checklist " + short(c.checklist_version) + " · item " + item.key })),
      h("hr", { class: "rule" }), h("p", {}, h("strong", { text: "Drafts use checklist facts only." })),
      h("p", { class: "small muted", text: "Document text stays in the evidence view. It is not copied into the chase message." }));
  }
  function draftLink(jid, r) {
    const approved = r && r.latest_draft && r.latest_draft.status === "approved";
    return h("div", {}, h("div", { class: "buttons" }, h("button", { type: "button", class: "primary", "data-nav-only": true, onclick: () => go("#/job/" + jid + "/draft") }, "Review chase draft"),
      h("button", { type: "button", disabled: !approved || DEMO, "aria-disabled": String(!approved || DEMO), "data-gmail": "review", onclick: () => go("#/job/" + jid + "/draft") }, "Open in Gmail")),
      h("p", { class: "small muted", text: "Gmail stays locked until this exact message is approved." }));
  }

  // ---------------------------------------------------------------- chase draft and its proof chain
  async function draft(jid) {
    setNav("drafts");
    const m = main(); busy(true); const cancel = later(m, () => h("p", { class: "muted loading", text: "Loading the draft…" }));
    let q, drafts, c, j;
    try { q = await loadQueue(); j = await api("GET", "/jobs/" + jid); drafts = (await api("GET", "/jobs/" + jid + "/drafts")).items; c = await api("GET", "/jobs/" + jid + "/requirements"); }
    catch (e) { cancel(); busy(false); m.replaceChildren(problem("Could not open this job", e)); return; }
    cancel(); busy(false);
    const r = q.items.find(x => x.id === jid);
    const d = drafts[0];
    const top = h("div", { class: "qhead" }, h("h1", { text: "Chase draft" }), j.delivery && j.delivery.not_delivered ? chip("Not delivered", "red") : sentChip(d && d.handoff && d.handoff.outcome));
    const head = [h("a", { class: "crumb", href: "#/queue" }, "← Queue / Chase draft"), top, h("h2", { class: "serif", style: null }, h("span", { class: "serif", text: r ? r.client : j.title })),
      h("p", { class: "muted", text: [r ? jobName(r) : j.title, r && r.owner.name ? r.owner.name.replace(" (SYNTHETIC)", "") : null, r && r.due_date ? "VAT due " + day(r.due_date) + " (derived)" : null].filter(Boolean).join(" / ") })];
    if (j.delivery && j.delivery.not_delivered) head.push(h("p", { class: "flag", text: "⚠ " + j.delivery.text }));
    head.push(sampleLabel());
    const note = caseNote(jid); if (note) head.push(note);
    const missing = c.items.filter(i => i.state === "missing");
    const make = () => act(async () => { await api("POST", "/jobs/" + jid + "/drafts", { checklist_version: c.checklist_version }); S.q = null; await draft(jid); }, "Draft made from the checklist. Nothing has been sent.");
    if (!d || ["rejected", "superseded"].includes(d.status) || (d.status === "approval_stale" && !d.is_latest)) {
      m.replaceChildren(...head, h("section", { class: "card" }, h("h2", { text: "No current draft" }),
        h("p", { text: missing.length ? missing.length + " item(s) are outstanding. A draft asks only for those, in words built from the checklist." : "Nothing is outstanding, so there is nothing to ask the client for." }),
        missing.length ? h("div", { class: "buttons" }, h("button", { type: "button", class: "primary", onclick: make }, "Make a draft from the checklist")) : null));
      readOnly(m.querySelector("section.card"));
      return;
    }
    let chain; try { chain = await api("GET", "/drafts/" + d.id + "/proof-chain"); S.chains[d.id] = chain; } catch (e) { say(e.message, true); return; }
    head.push(statusSentence(d, chain));
    const approved = d.status === "approved";
    const stale = d.status === "approval_stale";
    const card = h("section", { class: "card msg", "aria-label": approved ? "Approved message" : "Message to approve" },
      h("div", { class: "card-head" }, h("h2", { text: approved ? "Approved message" : stale ? "Approval no longer valid" : "Message to approve" }), chip(DRAFT_TEXT[d.status] || d.status, DRAFT_TONE[d.status])),
      h("dl", {}, h("dt", { text: "To" }), h("dd", { text: d.recipient }), h("dt", { text: "Subject" }), h("dd", { text: d.subject })),
      messageBody(d, c),
      h("p", { class: "small muted", text: "Built only from checklist " + short(d.checklist_version) + " · " + (d.items || []).map(i => i.key).join(", ") + ". No document text is ever quoted." }));
    if (d.stale_text && d.stale_text.length) card.append(h("ul", {}, d.stale_text.map(t => h("li", { text: t }))));
    if (d.four_eyes && d.status === "awaiting_approval") card.append(h("p", { class: "small", text: "This practice requires a second person to approve: the person who wrote this version cannot approve it." }));
    const forms = h("div", {});
    const edit = (label) => h("button", { type: "button", "data-verb": "edit-draft", onclick: () => toggleForm(forms, () => draftEditForm(jid, d)) }, label);
    const ready = h("div", { class: "ready", "aria-live": "polite" });
    if (d.status === "awaiting_approval" && d.is_latest) {
      card.append(h("div", { class: "decide" }, h("div", { class: "buttons" },        // secondary first, the primary last: right on a wide screen, bottom-most on a phone
        edit("Edit draft"),
        h("button", { type: "button", disabled: true, "aria-disabled": "true", "data-gmail": "draft" }, "Open in Gmail"),
        h("button", { type: "button", class: "primary", "data-verb": "approve", disabled: !d.checklist_is_current, "aria-describedby": "approve-why", onclick: () => act(async () => {
          await api("POST", "/drafts/" + d.id + "/approvals", { message_sha256: d.message_sha256, checklist_version: d.checklist_version }); S.q = null; await draft(jid);
        }, "Approved this exact message. Nothing has been sent.") }, "Approve this exact message")),
        h("p", { class: "small muted", id: "approve-why", text: d.checklist_is_current ? "Review recipient, subject and body together. Approval does not send." : "The checklist changed after this draft was made. Make a new draft before approving." })));
      if (!d.checklist_is_current) card.append(h("div", { class: "buttons" }, h("button", { type: "button", onclick: make }, "Make a new draft")));
    } else if (approved) {
      const ho = d.handoff || {};
      const opts = ho.options || {};
      const open = (kind) => act(async () => {
        const res = await api("POST", "/drafts/" + d.id + "/handoffs", { kind });
        if (kind === "text") {
          let copied = false; try { await navigator.clipboard.writeText(res.text); copied = true; } catch (_) { /* clipboard unavailable: show it */ }
          ready.replaceChildren(h("p", { text: copied ? "Copied. Paste it into a new message to " + d.recipient + "." : "Select the text below and copy it." }), h("pre", { class: "body", text: res.text }));
        } else {
          const a = h("a", { href: res.url, target: "_blank", rel: "noopener noreferrer", class: "go", "data-ready": kind, text: kind === "gmail" ? "Gmail is ready: open the message" : "Your mail app is ready: open the message" });
          ready.replaceChildren(...[a, res.warning ? h("p", { class: "flag", text: res.warning }) : null].filter(Boolean)); a.focus();
        }
        S.q = null; refreshChain(d.id);
      }, kind === "text" ? "Text ready. Nothing has been sent." : "Link ready. You send it from your own mailbox; the system sends nothing.");
      const gmailOk = !opts.gmail || opts.gmail.available;
      card.append(h("div", { class: "decide" }, h("div", { class: "buttons" },
        edit("Edit (requires reapproval)"),
        h("button", { type: "button", class: "primary", "data-gmail": "draft", disabled: !gmailOk, onclick: () => open("gmail") }, "Open in Gmail")),
        h("p", { class: "small muted", text: gmailOk ? "Opens a pre-filled draft. Nothing is sent automatically." : (opts.gmail && opts.gmail.text) || "Use Copy text." })),
        h("p", { class: "small" }, "Or: ", h("button", { type: "button", class: "link", "data-verb": "handoff", disabled: opts.mailto && !opts.mailto.available, onclick: () => open("mailto") }, "Open in mail app"), " · ",
          h("button", { type: "button", class: "link", "data-verb": "handoff", onclick: () => open("text") }, "Copy text")), ready);
      card.append(h("div", { id: "report" }));
    } else if (stale) {
      card.append(h("div", { class: "buttons" }, h("button", { type: "button", disabled: true, "aria-disabled": "true", "data-gmail": "draft" }, "Open in Gmail"),
        missing.length ? h("button", { type: "button", class: "primary", onclick: make }, "Make a new draft") : null),
        h("p", { class: "small muted", text: "Gmail is locked again because the approval no longer matches the message or the checklist." }));
    }
    card.append(forms);
    const chainCard = h("section", { class: "card", id: "chain", "aria-label": "Proof chain" });
    const source = h("section", { class: "card", "aria-label": "Checklist source" }, h("div", { class: "card-head" }, h("h2", { text: "Checklist source" }), sampleLabel(true)),
      h("dl", { class: "kv" }, ...(d.items || []).flatMap(it => { const ci = c.items.find(x => x.key === it.key); return [h("dt", { class: "label", text: "Checklist item" }), h("dd", { text: ci ? ci.label : it.key }),
        h("dt", { class: "label", text: "Status" }), h("dd", {}, ci ? chip(ITEM_STATE[ci.state] || ci.state, ITEM_TONE[ci.state]) : chip("Not on the checklist now", "amber"))]; }),
        h("dt", { class: "label", text: "Period" }), h("dd", { text: c.period.text }),
        h("dt", { class: "label", text: "Version" }), h("dd", { class: "mono", text: "checklist " + short(d.checklist_version) + " · draft v" + d.version })),
      h("hr", { class: "rule" }), h("p", { class: "small muted", text: "Any message edit invalidates the approval and locks Gmail again." }));
    m.replaceChildren(...head, h("div", { class: "draft" }, h("div", {}, card), h("div", {}, chainCard, source)));
    renderChain(chain);
    if (approved) renderReport(jid, d);
    readOnly(card);
  }
  // UX P2.5 (R7): a draft is built from checklist facts only (src/drafts/compose.py writes one line per missing item from its request), so each
  // of those lines can name its item. The text stays exactly the message: the labels are drawn beside it by CSS, so they are not part of its
  // text and are not copied with it. A line a person changed matches no item, and says so.
  function messageBody(d, c) {
    const cap = (t) => t ? t[0].toUpperCase() + t.slice(1) : "";
    const lines = d.body.split("\n"), el = h("div", { class: "body", "data-sourced": "" });
    lines.forEach((ln, i) => {
      let from = null, matched = false;
      if (ln.startsWith("- ")) {
        const it = (d.items || []).find(x => "- " + cap(x.request) === ln), ci = it && c.items.find(x => x.key === it.key);
        matched = !!it; from = it ? "From checklist item: " + (ci ? ci.label : it.label) : "Matches no checklist item: written or changed by a person";
      }
      el.append(from ? h("span", { class: "ln", "data-from": from, "data-matched": String(matched), text: ln }) : ln);
      if (i < lines.length - 1) el.append("\n");
    });
    return el;
  }
  async function refreshChain(did) { try { renderChain(await api("GET", "/drafts/" + did + "/proof-chain")); const d = await api("GET", "/drafts/" + did); renderReport(d.job_id, d); } catch (e) { say(e.message, true); } }
  function renderChain(chain) {
    const el = document.getElementById("chain"); if (!el) return;
    const [dr, ap, op, rs] = chain.steps;
    const step = (n, s, title, lines, cls) => h("li", { class: cls || (s.done ? "done" : "") }, h("span", { class: "n", "aria-hidden": "true", text: s.done && cls !== "stale" ? "✓" : String(n) }),
      h("div", {}, h("p", { class: "t", text: title + (s.done && cls !== "stale" ? " (done)" : "") }), lines));
    const reports = (rs.reports || []).map(x => h("p", { class: "small muted", text: x.by + " " + x.text + (x.note ? ": " + x.note : "") + " · " + when(x.at) }));
    el.replaceChildren(h("div", { class: "card-head" }, h("div", {}, h("h2", { text: "Proof chain" }), h("p", { class: "small muted", text: "State of this exact message" }))),
      h("ol", { class: "steps" },
        step(1, dr, "Draft", h("p", { class: "small muted", text: "Version " + dr.version + " by " + dr.by + " · " + when(dr.at) + " · built from checklist " + short(dr.checklist_version) + " (" + (dr.items || []).length + (dr.items && dr.items.length === 1 ? " item)" : " items)") })),
        step(2, ap, "Approved", ap.done ? [h("p", { class: "small muted", text: ap.by + " · " + when(ap.at) }),
            h("p", { class: "fp" }, h("span", { class: "small muted", text: "Fingerprint (SHA-256) of this exact message" }),
              h("code", { class: "mono", "data-sha256": ap.message_sha256, text: ap.message_sha256.replace(/(.{4})(?!$)/g, "$1 ") })),
            ap.valid ? null : h("p", { class: "small", text: "No longer valid: " + (ap.stale_text || []).join(" ") })]
          : h("p", { class: "small muted", text: ap.rejected ? "Rejected" : "Awaiting exact-message approval" }), ap.done && !ap.valid ? "stale" : null),
        step(3, op, "Opened in Gmail", h("p", { class: "small muted", text: op.done ? "Opened by " + op.first.by + " · " + when(op.first.at) + (op.count > 1 ? " · opened " + op.count + " times" : "") : "Not opened" })),
        step(4, rs, "Reported sent", reports.length ? reports : h("p", { class: "small muted", text: "Not reported" }))),
      h("hr", { class: "rule" }), h("p", { class: "notice" }, h("strong", { text: "Opening Gmail is not proof of sending." }), " Reported sent is an explicit user report, not a delivery receipt."));
  }
  function renderReport(jid, d) {
    const holder = document.getElementById("report"); if (!holder) return;
    const ho = d.handoff || {}; if (!ho.opened_count) { holder.replaceChildren(); return; }
    const outcomes = (ho.reports || []).filter(r => r.kind !== "not_delivered"), bounced = (ho.reports || []).some(r => r.kind === "not_delivered");
    const send = (kind, note) => act(async () => { await api("POST", "/drafts/" + d.id + "/send-report", note ? { kind, note } : { kind }); S.q = null; await draft(jid); }, "Recorded. The system still has not sent anything.");
    const forms = h("div", {});
    const parts = [h("hr", { class: "rule" }), h("h3", { text: "Did you send it?" })];
    if (outcomes.length === 0) parts.push(h("div", { class: "buttons" }, h("button", { type: "button", onclick: () => send("sent_unchanged") }, "Yes, I sent it unchanged"),
      h("button", { type: "button", onclick: () => send("not_sent") }, "Not sent"),
      h("button", { type: "button", onclick: () => toggleForm(forms, () => reasonForm("What did you change before sending?", "Record: sent with changes", (n) => send("sent_changed", n))) }, "I changed it before sending")));
    else if (outcomes.length === 1) parts.push(h("div", { class: "buttons" }, h("button", { type: "button", class: "link", onclick: () => toggleForm(forms, () => reasonForm("Correct the report to “sent unchanged”. Why?", "Correct (once)", (n) => send(outcomes[0].kind === "sent_unchanged" ? "not_sent" : "sent_unchanged", n))) }, "Correct this report (once)")));
    if (!bounced) parts.push(h("div", { class: "buttons" }, h("button", { type: "button", class: "link", onclick: () => toggleForm(forms, () => reasonForm("It bounced or was not delivered. What did the bounce say?", "Record: not delivered", (n) => send("not_delivered", n))) }, "It bounced / was not delivered")));
    parts.push(forms, h("p", { class: "small muted", text: "Not yet? Leave this; it stays as opened, not confirmed. The system cannot see what happens in your mailbox." }));
    holder.replaceChildren(...parts);
  }
  function draftEditForm(jid, d) {
    const sid = "s" + Math.random().toString(36).slice(2), bid = "b" + Math.random().toString(36).slice(2);
    const subj = h("input", { type: "text", id: sid, value: d.subject, maxlength: "200" }), body = h("textarea", { id: bid }); body.value = d.body;
    return h("form", { class: "form", onsubmit: (ev) => { ev.preventDefault(); act(async () => {
        await api("POST", "/drafts/" + d.id + "/versions", { version: d.version, subject: subj.value, body: body.value }); S.q = null; await draft(jid);
      }, "Saved as a new version. It needs approval before Gmail unlocks."); } },
      h("p", { class: "small", text: "Saving makes a new version. Any earlier approval stops counting and Gmail locks until the new version is approved." }),
      h("label", { for: sid, text: "Subject" }), subj, h("label", { for: bid, text: "Message" }), body,
      h("div", { class: "row-actions" }, h("button", { type: "submit", class: "primary" }, "Save as a new version"), h("button", { type: "button", onclick: (ev) => ev.target.closest("form").remove() }, "Cancel")));
  }

  // ---------------------------------------------------------------- drafts and history (lists over the same data)
  // ---------------------------------------------------------------- clients (in this shell; the M6 staff screen stays the fallback for aliases and links)
  async function clientsView(cid) {
    setNav("clients");
    const m = main(); m.replaceChildren(h("h1", { text: "Clients" }), h("p", { class: "muted loading", text: "Loading clients…" }));
    try { await loadQueue(true); S.clients = (await api("GET", "/clients?limit=200")).items; }
    catch (e) { m.replaceChildren(h("h1", { text: "Clients" }), h("p", { class: "flag", text: "Could not load clients: " + e.message })); return; }
    renderClients(cid);
  }
  function renderClients(cid) {
    const m = main(), list = S.clients;
    const jobsOf = (id) => S.q.items.filter(r => r.client_id === id);          // already sorted by severity, then due date
    const worst = (js) => js[0] || null;
    const s = S.clientSearch || "";
    const shown = list.filter(c => !s || (c.name + " " + (c.reference || "")).toLowerCase().includes(s.toLowerCase()))
      .sort((a, b) => { const wa = worst(jobsOf(a.id)), wb = worst(jobsOf(b.id));
        return (wa ? wa.exception.severity : 99) - (wb ? wb.exception.severity : 99) || a.name.toLowerCase().localeCompare(b.name.toLowerCase()); });
    const sel = shown.find(c => c.id === cid) || shown[0] || null;
    const search = h("input", { type: "search", id: "c-search", placeholder: "Search clients", "aria-label": "Search clients", value: s,
      oninput: (ev) => { S.clientSearch = ev.target.value; renderClients(cid); const x = document.getElementById("c-search"); if (x) { x.focus(); x.setSelectionRange(x.value.length, x.value.length); } } });
    const needs = list.filter(c => jobsOf(c.id).some(r => r.lane === "needs_decision" || r.lane === "not_delivered")).length;
    const ol = h("ol", { class: "rows", id: "client-rows", "aria-label": "Clients" }, shown.length ? shown.map(c => {
      const js = jobsOf(c.id), w = worst(js);
      return h("li", { class: "norow", "data-client": c.id, "data-selected": String(sel && c.id === sel.id) },
        h("a", { class: "rowbtn", href: "#/clients/" + c.id, "aria-current": sel && c.id === sel.id ? "true" : null },
          h("span", { class: "l1" }, h("span", { class: "name serif", text: c.name }), w ? chip(w.exception.chip, w.tone) : chip("No jobs", "neutral")),
          h("span", { class: "l2", text: [c.reference || "no reference", js.length + (js.length === 1 ? " job" : " jobs"), w && w.due_date ? (overdue(w) ? "overdue since " : "next due ") + dayShort(w.due_date) : null].filter(Boolean).join(" · ") })));
    }) : [h("li", { class: "empty" }, "No client matches this search.")]);
    const detail = h("section", { class: "preview", id: "client-detail", "aria-label": "Selected client" });
    if (sel) {
      const js = jobsOf(sel.id);
      detail.append(h("h2", { class: "serif", text: sel.name }),
        h("p", { class: "muted", text: [sel.reference ? "Reference " + sel.reference : null, sel.contact_email ? "Chases go to " + sel.contact_email : "No contact address yet: a chase cannot be drafted"].filter(Boolean).join(" · ") }),
        h("hr"), h("h3", { text: js.length ? "Jobs (" + js.length + ")" : "No jobs yet" }),
        js.length ? h("ol", { class: "jobs" }, js.map(r => h("li", { "data-job": r.id },
          h("div", { class: "l1" }, h("strong", { text: jobName(r) }), chip(r.exception.chip, r.tone)),
          overdue(r) ? h("p", { class: "small overdue", text: "Overdue since " + dayShort(r.due_date) }) : null,
          h("p", { class: "small muted", text: [r.period_text || (dayShort(r.period_start) + " to " + dayShort(r.period_end)), r.due_date ? "VAT due " + dayShort(r.due_date) + " (derived)" : "no due date", ageShort(r),
            r.latest_draft ? "draft " + (DRAFT_TEXT[r.latest_draft.status] || r.latest_draft.status).toLowerCase() : "no draft"].join(" · ") }),
          h("div", { class: "buttons" }, h("a", { class: "btn", href: "#/job/" + r.id + "/review" }, "Review evidence"), h("a", { class: "btn", href: "#/job/" + r.id + "/draft" }, "Chase draft"))))) : null,
        h("hr"), DEMO ? h("p", { class: "small muted", text: "In the real product, names the client trades under, upload links and templates are managed on the staff screen." })
          : h("p", { class: "small muted" }, "Names the client trades under, upload links and templates are kept on the ", h("a", { href: "/staff#/board" }, "staff screen"), "."));
    } else detail.append(h("p", { class: "empty", text: "No clients yet." }));
    m.replaceChildren(h("div", { class: "qhead" }, h("div", {}, h("h1", { text: "Clients" }), h("p", { class: "muted", text: "Every client of this practice, the one needing attention first." }), sampleLabel()),
        chip(list.length + (list.length === 1 ? " client" : " clients"), "neutral")),
      h("div", { class: "filters" }, search, h("span", { class: "small muted", text: needs + " with a job needing a decision" })),
      h("div", { class: "clients" }, h("div", { class: "list" }, h("div", { class: "list-head" }, h("span", { text: "Client" }), h("span", { text: "Most urgent" })), ol), detail));
    say(shown.length + " of " + list.length + " clients shown. Job states are computed now from the checklist; nothing in this view is stored.");
  }

  async function draftsList() {
    setNav("drafts");
    const m = main(); m.replaceChildren(h("p", { class: "muted loading", text: "Loading drafts…" }));
    try { await loadQueue(true); } catch (e) { m.replaceChildren(h("p", { class: "flag", text: e.message })); return; }
    const rows = S.q.items.filter(r => r.latest_draft);
    m.replaceChildren(h("h1", { text: "Chase drafts" }), h("p", { class: "muted", text: "The latest draft of each job. None of these has been sent by the system." }), sampleLabel(),
      rows.length ? h("table", { class: "simple" }, h("thead", {}, h("tr", {}, ["Client", "Job", "Draft", "Hand-off", ""].map(t => h("th", { scope: "col", text: t })))),
        h("tbody", {}, rows.map(r => h("tr", {}, h("td", { class: "serif", text: r.client }), h("td", { text: jobName(r) }),
          h("td", {}, chip((DRAFT_TEXT[r.latest_draft.status] || r.latest_draft.status) + " · v" + r.latest_draft.version, DRAFT_TONE[r.latest_draft.status])),
          h("td", { text: r.latest_draft.handoff.outcome ? r.latest_draft.handoff.outcome.replace(/_/g, " ") : "not opened" }),
          h("td", {}, h("a", { href: "#/job/" + r.id + "/draft", text: "Open" }))))))
        : h("p", { text: "No drafts yet." }));
    say(rows.length + " draft(s).");
  }
  async function historyView() {
    setNav("history");
    const m = main();
    try { await loadQueue(); } catch (e) { m.replaceChildren(h("p", { class: "flag", text: e.message })); return; }
    const r = visible()[S.sel] || S.q.items[0];
    if (!r) { m.replaceChildren(h("h1", { text: "History" }), sampleLabel(), h("p", { text: "No jobs yet." })); return; }
    const tl = await api("GET", "/jobs/" + r.id + "/timeline");
    m.replaceChildren(h("h1", { text: "History" }), sampleLabel(), h("h2", { class: "serif", style: null }, h("span", { class: "serif", text: r.client })), h("p", { class: "muted", text: jobName(r) + " · the selected job in the queue" }),
      tl.items.length ? h("table", { class: "simple" }, h("thead", {}, h("tr", {}, ["When", "Who", "What"].map(t => h("th", { scope: "col", text: t })))),
        h("tbody", {}, tl.items.slice().reverse().map(e => h("tr", {}, h("td", { text: when(e.at) }), h("td", { text: String(e.by).replace(" (SYNTHETIC)", "") }), h("td", { text: e.text })))))
        : h("p", { text: "Nothing has happened on this job yet." }));
  }

  // ---------------------------------------------------------------- keyboard (UX P1.4): Ctrl/⌘ K palette, ? sheet, an off switch for single keys
  // WCAG 2.1.4 (Level A): every shortcut made of one character key (letters, digits, / and ?) can be turned off here, and the choice is
  // remembered in this browser; Ctrl/⌘ K, Esc, Enter and the arrow keys are not character keys and stay on.
  const KEYS_PREF = "mda.single-key-shortcuts";
  S.single = (function () { try { return localStorage.getItem(KEYS_PREF) !== "off"; } catch (_) { return true; } })();
  const KEYMAP = [
    ["Anywhere", [["Ctrl K  or  ⌘ K", "Open the command palette (always on)"], ["?", "This list of keys"], ["/", "Search the queue"], ["G then Q, C, D or H", "Go to the queue, clients, drafts or history"], ["Esc", "Close, clear the search, or go back to the queue (always on)"]]],
    ["Queue", [["J  or  ↓", "Next job (↓ inside the list is always on)"], ["K  or  ↑", "Previous job (↑ inside the list is always on)"], ["Enter  or  R", "Review the evidence (Enter is always on)"], ["D", "Open the chase draft"], ["X", "Select the job for the CSV export"], ["1 to 4, then 0", "Show one lane, then all"]]],
    ["Chase draft", [["A", "Move to the Approve button. It never approves by itself: Enter does."], ["E", "Edit the draft"]]]];
  function setSingle(on) {
    S.single = on;
    try { localStorage.setItem(KEYS_PREF, on ? "on" : "off"); } catch (_) { /* no storage here: on or off for this visit only */ }
    document.querySelectorAll("[data-single-switch]").forEach(b => { b.setAttribute("aria-pressed", String(on)); b.textContent = on ? "Single-key shortcuts: on" : "Single-key shortcuts: off"; });
    const hint = document.getElementById("keys-hint"); if (hint) hint.replaceWith(keysHint());
    say(on ? "Single-key shortcuts are on." : "Single-key shortcuts are off. Ctrl K (⌘ K on a Mac) still opens the palette.");
  }
  // UX P2.4 (R8, C-4): undo for local actions only, such as a cleared search or cleared filters, as a toast for 10 seconds (held while the
  // pointer or focus is on it). A decision is never undone here: each is saved with its reason, and reversing one is a new, audited decision.
  const TOAST_MS = 10000;
  function toastRegion() {
    let t = document.getElementById("toast");
    if (!t) {                                                                 // present from the start, so screen readers hear what is put in it
      t = h("div", { id: "toast", class: "toast", role: "status", "aria-live": "polite" });
      const hold = () => { clearTimeout(S.toastTimer); S.toastTimer = 0; }, resume = () => { if (t.childElementCount && !t.matches(":hover, :focus-within")) arm(); };
      t.addEventListener("mouseenter", hold); t.addEventListener("focusin", hold); t.addEventListener("mouseleave", resume); t.addEventListener("focusout", () => setTimeout(resume, 0));
      document.body.append(t);
    }
    return t;
  }
  function arm() { clearTimeout(S.toastTimer); S.toastTimer = setTimeout(() => toast(null), TOAST_MS); }
  function toast(text, undo) {
    const t = toastRegion(); clearTimeout(S.toastTimer); S.undo = null;
    if (!text) { t.replaceChildren(); return; }
    S.undo = undo || null;
    t.replaceChildren(h("span", { text }), undo ? h("button", { type: "button", "data-undo": "", "data-nav-only": true, onclick: undoLast }, "Undo") : "");
    arm();
  }
  async function undoLast() { const u = S.undo; toast(null); if (u) { await u(); say("Undone."); } }
  function undoable(text, restore) { toast(text, restore); S.undoAt = location.hash; }
  const filtersNow = () => ({ lane: S.lane, view: S.view, owner: S.owner, search: S.search });
  const filtersBack = (f, focus) => async () => {                           // focus goes back where the cleared thing was, not to the page top
    Object.assign(S, f); S.sel = 0; await queue(true); const el = focus && document.querySelector(focus); (el || main()).focus({ preventScroll: !el }); };
  function keysHint() {
    const btn = h("button", { type: "button", class: "link", "data-nav-only": true, onclick: keySheet }, "All keys");
    return S.single ? h("p", { class: "keys", id: "keys-hint" }, h("kbd", {}, "J"), " / ", h("kbd", {}, "K"), " move · ", h("kbd", {}, "Enter"), " review evidence · ",
        h("kbd", {}, "D"), " chase draft · ", h("kbd", {}, "/"), " search · ", h("kbd", {}, "Ctrl K"), " palette · ", h("kbd", {}, "?"), " ", btn)
      : h("p", { class: "keys", id: "keys-hint" }, "Single-key shortcuts are off. ", h("kbd", {}, "Ctrl K"), " opens the palette · ", btn);
  }
  function dialog(id, label, build) {
    let d = document.getElementById(id);
    if (!d) {
      d = h("dialog", { id, class: "sheet", "aria-label": label });
      d.addEventListener("close", () => { const back = S.back; S.back = null; if (back && back.isConnected) back.focus(); });
      document.body.append(d);
    }
    if (!d.open) S.back = document.activeElement;
    d.replaceChildren(...build(d).filter(Boolean));
    if (!d.open) d.showModal();
    return d;
  }
  function keySheet() {
    dialog("keys", "Keyboard shortcuts", (d) => [
      h("div", { class: "sheet-head" }, h("h2", { text: "Keyboard shortcuts" }), h("button", { type: "button", "data-nav-only": true, onclick: () => d.close() }, "Close")),
      h("p", { class: "small muted", text: "Shortcuts never fire while you type in a box. Turn single-key shortcuts off if they get in the way, for example with speech input." }),
      h("button", { type: "button", "data-single-switch": "", "data-nav-only": true, "aria-pressed": String(S.single), onclick: () => setSingle(!S.single) }, S.single ? "Single-key shortcuts: on" : "Single-key shortcuts: off"),
      ...KEYMAP.map(([group, keys]) => h("section", { "aria-label": group }, h("h3", { text: group }),
        h("table", { class: "keys-table" }, h("tbody", {}, keys.map(([k, what]) => h("tr", {}, h("th", { scope: "row" }, h("kbd", { text: k })), h("td", { text: what })))))))]);
  }
  function paletteItems() {
    const to = (label, hash, key) => ({ label, key, run: () => go(hash) });
    const items = [to("Go to the queue", "#/queue", "G Q"), to("Go to clients", "#/clients", "G C"), to("Go to chase drafts", "#/drafts", "G D"), to("Go to history", "#/history", "G H"),
      { label: "Show all keyboard shortcuts", key: "?", run: keySheet },
      S.undo ? { label: "Undo: " + (document.querySelector("#toast span") || {}).textContent, key: "", run: undoLast } : null,
      { label: S.single ? "Turn single-key shortcuts off" : "Turn single-key shortcuts on", key: "", run: () => setSingle(!S.single) }];
    for (const r of (S.q ? S.q.items : [])) {
      items.push({ label: r.client + " · " + jobName(r) + " · " + r.exception.chip, key: "", run: () => go("#/job/" + r.id + "/review") });
      if (r.latest_draft) items.push({ label: r.client + " · chase draft", key: "", run: () => go("#/job/" + r.id + "/draft") });
    }
    return items.filter(Boolean);
  }
  function palette() {
    const lid = "palette-list", all = paletteItems();
    const input = h("input", { type: "text", id: "palette-input", role: "combobox", "aria-expanded": "true", "aria-controls": lid, "aria-autocomplete": "list", autocomplete: "off", spellcheck: "false" });
    const list = h("ul", { id: lid, role: "listbox", "aria-label": "Results" });
    const count = h("p", { class: "visually-hidden", role: "status" });
    let shown = [], active = 0, d = null;
    const mark = () => {
      list.querySelectorAll("li[role=option]").forEach((li, i) => li.setAttribute("aria-selected", String(i === active)));
      if (shown.length) input.setAttribute("aria-activedescendant", lid + "-" + active); else input.removeAttribute("aria-activedescendant");
      const cur = list.children[active]; if (cur) cur.scrollIntoView({ block: "nearest" });
    };
    const runAt = (i) => { const x = shown[i]; if (!x) return; d.close(); x.run(); };
    const draw = () => {
      const qv = input.value.trim().toLowerCase();
      shown = all.filter(x => !qv || x.label.toLowerCase().includes(qv)).slice(0, 40);
      active = Math.min(active, Math.max(0, shown.length - 1));
      list.replaceChildren(...(shown.length ? shown.map((x, i) => h("li", { id: lid + "-" + i, role: "option", "aria-selected": String(i === active), onclick: () => runAt(i) },
          h("span", { class: "pl", text: x.label }), x.key ? h("kbd", { text: x.key }) : null))
        : [h("li", { class: "empty", text: "Nothing matches. Try a client's name, a lane or an action." })]));
      mark(); count.textContent = shown.length === 1 ? "1 result" : shown.length + " results";
    };
    input.addEventListener("input", () => { active = 0; draw(); });
    input.addEventListener("keydown", (ev) => {
      if (ev.key === "ArrowDown") { active = Math.min(shown.length - 1, active + 1); mark(); ev.preventDefault(); }
      else if (ev.key === "ArrowUp") { active = Math.max(0, active - 1); mark(); ev.preventDefault(); }
      else if (ev.key === "Enter") { runAt(active); ev.preventDefault(); }
    });
    d = dialog("palette", "Command palette", () => [h("label", { class: "visually-hidden", for: "palette-input", text: "Search for a job, a client or an action" }), input, list, count,
      h("p", { class: "palette-foot small muted" }, h("kbd", {}, "↑"), " ", h("kbd", {}, "↓"), " move · ", h("kbd", {}, "Enter"), " open · ", h("kbd", {}, "Esc"), " close")]);
    draw(); input.focus();
  }

  // ---------------------------------------------------------------- routing and keys
  function go(hash) { if (location.hash === hash) route(); else location.hash = hash; }
  function setNav(k) { document.querySelectorAll(".rail a[data-nav]").forEach(a => a.toggleAttribute("aria-current", false)); const a = document.querySelector('.rail a[data-nav="' + k + '"]'); if (a) a.setAttribute("aria-current", "page"); }
  async function route() {
    if (location.hash && !location.hash.startsWith("#/")) return;          // an in-page anchor (the skip link)
    const p = (location.hash || "#/queue").slice(2).split("/");
    say("");
    if (S.undo && S.undoAt !== location.hash) toast(null);
    if (p[0] === "job" && p[1] && p[2] === "review") await review(p[1]);
    else if (p[0] === "job" && p[1] && p[2] === "draft") await draft(p[1]);
    else if (p[0] === "clients") await clientsView(p[1] || null);
    else if (p[0] === "drafts") await draftsList();
    else if (p[0] === "history") await historyView();
    else await queue(Boolean(S.q));
    if (S.flash) { say(S.flash + (SAMPLE && !/reset/.test(S.flash) ? " In this tab only: nothing was saved or sent." : "")); S.flash = null; }                         // what the last decision did, shown on the screen it returned to
    main().focus({ preventScroll: true });
  }
  function onKey(ev) {
    if ((ev.ctrlKey || ev.metaKey) && !ev.altKey && (ev.key === "k" || ev.key === "K")) { ev.preventDefault(); if (!document.querySelector("dialog[open]")) palette(); return; }
    if (ev.ctrlKey || ev.metaKey || ev.altKey || ev.isComposing) return;
    if (document.querySelector("dialog[open]")) return;                      // an open dialog has its own keys; Esc closes it
    const t = ev.target;
    if (t && t.id === "q-search" && ev.key === "Escape") {
      const was = filtersNow(); t.value = ""; S.search = ""; S.sel = 0; renderList(); t.blur(); ev.preventDefault();
      if (was.search) undoable("Search cleared.", filtersBack(was, "#q-search"));
      return;
    }
    if (t && t.closest && t.closest("input, textarea, select, [contenteditable]")) { if (ev.key === "Escape") t.blur(); return; }
    const onQueue = !location.hash || location.hash.startsWith("#/queue");
    const rows = visible(), cur = rows[S.sel];
    const k = ev.key;
    // not character keys: always on
    if (k === "Escape") { if (!onQueue) go("#/queue"); return; }
    if ((k === "ArrowDown" || k === "ArrowUp") && onQueue && t && t.closest && t.closest("#rows")) {
      select(S.sel + (k === "ArrowDown" ? 1 : -1)); const b = document.querySelector('#rows li[data-selected="true"] .rowbtn'); if (b) b.focus(); ev.preventDefault(); return;
    }
    if (k === "Enter" && onQueue && cur && !(t && t.closest && t.closest("button, a"))) { go("#/job/" + cur.id + "/review"); ev.preventDefault(); return; }
    // character keys: only while single-key shortcuts are on (WCAG 2.1.4)
    if (!S.single || k.length !== 1) return;
    const lk = k.toLowerCase();
    if (S.gAt && Date.now() - S.gAt < 1500) {
      S.gAt = 0; const dest = { q: "#/queue", c: "#/clients", d: "#/drafts", h: "#/history" }[lk];
      if (dest) { go(dest); ev.preventDefault(); return; }
    }
    if (lk === "g") { S.gAt = Date.now(); return; }
    if (k === "?") { keySheet(); ev.preventDefault(); return; }
    const dr = (location.hash || "").match(/^#\/job\/([^/]+)\/draft$/);
    if (dr && lk === "a") {                                                  // moves to Approve; never approves
      const b = document.querySelector("[data-verb='approve']:not(:disabled)") || document.querySelector("[data-gmail='draft']:not(:disabled)");
      if (b) { b.focus(); say(b.dataset.verb === "approve" ? "Approve is selected. Press Enter to approve this exact message." : "Open in Gmail is selected. Press Enter to open it."); }
      else say(DEMO ? DEMO_NOTE : "There is nothing to approve here.");
      ev.preventDefault(); return;
    }
    if (dr && lk === "e") { const b = document.querySelector("[data-verb='edit-draft']:not(:disabled)"); if (b) b.click(); else say(DEMO ? DEMO_NOTE : "This draft cannot be edited here."); ev.preventDefault(); return; }
    const rv = (location.hash || "").match(/^#\/job\/([^/]+)\/review$/);
    if (rv && lk === "d") { go("#/job/" + rv[1] + "/draft"); ev.preventDefault(); return; }
    if (!onQueue) return;
    if (lk === "j") { if (S.sel < rows.length - 1) select(S.sel + 1); ev.preventDefault(); }
    else if (lk === "k") { if (S.sel > 0) select(S.sel - 1); ev.preventDefault(); }
    else if (lk === "r" && cur && !(t && t.closest && t.closest("button, a"))) { go("#/job/" + cur.id + "/review"); ev.preventDefault(); }
    else if (lk === "d" && cur) { go("#/job/" + cur.id + "/draft"); ev.preventDefault(); }
    else if (lk === "x" && cur) { const box = document.querySelector('#rows li[data-selected="true"] input[type=checkbox]'); if (box) box.click(); ev.preventDefault(); }
    else if (k === "/") { const sb = document.getElementById("q-search"); if (sb) { sb.focus(); ev.preventDefault(); } }
    else if (k >= "1" && k <= "4" && S.q) { const l = S.q.lanes[Number(k) - 1]; S.lane = S.lane === l ? null : l; S.view = "all"; S.sel = 0; queue(true); }
    else if (k === "0") { const was = filtersNow(); S.lane = null; S.view = "all"; S.sel = 0; queue(true); if (was.lane) undoable("Every lane is shown.", filtersBack(was)); }
  }
  // the hands-on sample demo: what a visitor changes lives in this tab's memory only (S.sandbox), never in storage and never on the server;
  // Reset puts every sample case back. "Upload documents" accepts no file, whether clicked or dropped on, and says how to try your own.
  function refuseUpload() {
    const b = document.getElementById("demo-upload"), msg = document.getElementById("demo-upload-msg"); if (!b || !msg) return;
    const text = b.dataset.refusal || "", at = text.indexOf("contact us");
    msg.replaceChildren(...(at < 0 ? [text] : [text.slice(0, at), h("a", { href: "/pilot", text: "contact us" }), text.slice(at + "contact us".length)]));
  }
  function resetDemo() {
    S.sandbox = {}; S.q = null; S.docs = {}; S.picked.clear(); S.view = "all"; S.lane = null; S.owner = "everyone"; S.search = ""; S.sel = 0; S.flash = null;
    toast(null); document.querySelectorAll("dialog[open]").forEach(d => d.close());
    const msg = document.getElementById("demo-upload-msg"); if (msg) msg.replaceChildren();
    const done = () => say("The demo has been reset. Every sample case is back to how it started.");
    if (location.hash === "#/queue") route().then(done); else { S.flash = "The demo has been reset. Every sample case is back to how it started."; go("#/queue"); }
  }
  function wireDemo() {
    const up = document.getElementById("demo-upload"), reset = document.getElementById("demo-reset");
    if (up) up.addEventListener("click", refuseUpload);
    if (reset) reset.addEventListener("click", resetDemo);
    const files = (ev) => ev.dataTransfer && [...(ev.dataTransfer.types || [])].includes("Files");
    document.addEventListener("dragover", (ev) => { if (files(ev)) { ev.preventDefault(); ev.dataTransfer.dropEffect = "none"; } });
    document.addEventListener("drop", (ev) => { if (files(ev)) { ev.preventDefault(); refuseUpload(); } });   // a dropped file is never read
  }
  function takeToken() {
    const frag = new URLSearchParams((location.hash || "").slice(1));
    if (!frag.get("token")) return false;
    S.token = frag.get("token");
    try { sessionStorage.setItem("mda_token", S.token); } catch (_) { /* kept in memory only */ }
    window.history.replaceState(null, "", location.pathname + "#/queue");
    return true;
  }
  async function start() {
    if (!DEMO) takeToken();
    S.token = DEMO ? null : S.token || (function () { try { return sessionStorage.getItem("mda_token"); } catch (_) { return null; } })();
    if (!S.token && !DEMO) { main().replaceChildren(h("h1", { text: "Sign in" }), h("p", { text: "Open this screen from a sign-in link. Each link signs in one person." })); return; }
    const r = await slow(fetch("/v1/me", { headers: S.token ? { Authorization: "Bearer " + S.token } : {}, cache: "no-store", credentials: "omit" }));
    if (!r.ok) { main().replaceChildren(h("h1", { text: "Signed out" }), h("p", { text: "This sign-in has expired or was not accepted. Open a new sign-in link." })); return; }
    S.me = await r.json();
    const mb = S.me.memberships.find(x => !x.mfa_required) || S.me.memberships[0];
    if (!mb) { main().replaceChildren(h("h1", { text: "No practice" }), h("p", { text: "You are not a member of any practice." })); return; }
    S.tenant = mb.tenant_id; S.role = mb.role;
    const nm = (S.me.user.display_name || S.me.user.email || "").replace(" (SYNTHETIC)", "");
    const me = document.getElementById("me"); me.textContent = nm.split(/\s+/).map(w => w[0]).join("").slice(0, 2).toUpperCase(); me.title = nm + " · " + mb.tenant_name + " · " + mb.role.replace("_", "-");
    if (!S.wired) {
      S.wired = true;
      window.addEventListener("hashchange", () => { if (!DEMO && takeToken()) { start().catch(e => say(e.message, true)); return; } route(); });
      document.addEventListener("keydown", onKey);
      toastRegion();
      if (DEMO) wireDemo();
      window.addEventListener("offline", () => say("You are offline. Nothing is lost; this screen refreshes when you are back.", false, "offline"));
      window.addEventListener("online", () => { route().then(() => say("Back online. This screen has been refreshed.")); });
      document.querySelector(".skip").addEventListener("click", (ev) => { ev.preventDefault(); main().focus(); });
    }
    await route();
  }
  document.addEventListener("DOMContentLoaded", () => { start().catch(e => say("Something went wrong: " + e.message, true)); });
})();
