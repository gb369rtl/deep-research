// The run page: edit the plan, follow the search live, and read passages in the margin.
(function () {
  const root = document.getElementById("run");
  if (!root) return;
  const runId = root.dataset.run;
  const status = root.dataset.status;
  const base = root.dataset.base || "/";  // the site's top: "/" in the app, a relative path in the replay
  const replay = "replay" in root.dataset;  // a static replay: nothing here talks to a server
  // The hosted version: "key" for a run on the visitor's own key, "standin" for the stand-in.
  const hosted = root.dataset.hosted || "";
  const KEY = "deep-research-key";  // sessionStorage only: gone when the tab closes, never sent but in a header
  const storedKey = () => { try { return sessionStorage.getItem(KEY) || ""; } catch { return ""; } };
  const keepKey = (k) => { try { sessionStorage.setItem(KEY, k); } catch { /* private mode: the field keeps it */ } };
  // A session that ended (idle, ended, or a restart) answers 410 with a sentence; say it where the visitor is looking.
  const sessionGone = async (res, where) => {
    if (res.status !== 410) return false;
    const detail = (await res.json().catch(() => ({}))).detail;
    if (where) { where.textContent = detail || "Your session has ended and its data was deleted."; where.hidden = false; }
    return true;
  };

  // ---- plan editor -------------------------------------------------------
  const plan = document.getElementById("plan");
  if (plan && !replay) {
    // The estimate follows the plan's size: one searcher per line, and one more when looking for evidence against.
    const estimate = document.getElementById("estimate");
    const dollars = (v) => (v > 0 && v < 0.01 ? "<$0.01" : `$${v.toFixed(2)}`);
    const updateEstimate = () => {
      if (!estimate || estimate.dataset.standIn) return;
      const d = estimate.dataset;
      const against = document.getElementById("contested");
      const n = plan.querySelectorAll("li").length + (against && against.checked ? 1 : 0);
      const typical = Number(d.spent) + Number(d.fixed) + n * Number(d.per);
      const full = Math.max(Number(d.spent) + Number(d.fixedFull) + (n + Number(d.followUps)) * Number(d.perFull), typical);
      estimate.querySelector("[data-typical]").textContent = dollars(typical);
      estimate.querySelector("[data-full]").textContent = dollars(full);
    };
    const renumber = () => {
      plan.querySelectorAll("li").forEach((li, i) => {
        li.querySelector(".num").textContent = `1.${i + 1}`;
        li.querySelector(".text").setAttribute("aria-label", `Sub-question ${i + 1}`);
      });
      updateEstimate();
    };
    plan.addEventListener("click", (e) => {
      const btn = e.target.closest("button[data-move]");
      if (!btn) return;
      const li = btn.closest("li");
      if (btn.dataset.move === "up" && li.previousElementSibling) li.parentNode.insertBefore(li, li.previousElementSibling);
      if (btn.dataset.move === "down" && li.nextElementSibling) li.parentNode.insertBefore(li.nextElementSibling, li);
      if (btn.dataset.move === "remove" && plan.children.length > 1) li.remove();
      renumber();
    });
    document.getElementById("add").addEventListener("click", () => {
      if (plan.children.length >= 9) return;
      const li = plan.lastElementChild.cloneNode(true);
      li.querySelector(".text").textContent = "";
      plan.appendChild(li);
      renumber();
      li.querySelector(".text").focus();
    });
    // Sources: the web (with site lists) or only the pages the person lists.
    const field = (id) => document.getElementById(id);
    const split = (id, sep) => (field(id) ? field(id).value.split(sep).map((s) => s.trim()).filter(Boolean) : []);
    const showMode = () => {
      const chosen = document.querySelector('input[name="mode"]:checked');
      document.querySelectorAll(".sub[data-mode]").forEach((d) => { d.hidden = !chosen || d.dataset.mode !== chosen.value; });
    };
    document.querySelectorAll('input[name="mode"]').forEach((r) => r.addEventListener("change", showMode));
    const examples = field("use-examples");
    if (examples) examples.addEventListener("click", () => { field("urls").value = examples.dataset.urls.split(" ").join("\n"); });

    const contested = field("contested");
    if (contested) contested.addEventListener("change", () => { field("against-line").hidden = !contested.checked; updateEstimate(); });

    const error = field("plan-error");
    const keyAgain = field("key-again");
    if (hosted === "key" && keyAgain && !storedKey()) keyAgain.hidden = false;
    field("start").addEventListener("click", async (e) => {
      const items = [...plan.querySelectorAll(".text")].map((t) => t.textContent.trim()).filter(Boolean);
      const mode = document.querySelector('input[name="mode"]:checked');
      const typed = (value) => [...document.querySelectorAll('#types input[type="radio"]:checked')]
        .filter((r) => r.value === value).map((r) => r.name.replace("type-", ""));
      const body = {
        plan: items,
        sources: { mode: mode ? mode.value : null, urls: split("urls", /\n/), allow: split("allow", /[\n,]/), deny: split("deny", /[\n,]/) },
        prefer: typed("prefer"),
        avoid: typed("avoid"),
        contested: contested ? contested.checked : null,
        against: field("against") ? field("against").value.trim() : "",
        spend_cap_usd: field("cap") && field("cap").value.trim() ? Number(field("cap").value) : null,
        constraints: field("constraints") ? field("constraints").value.split("\n").map((s) => s.trim()).filter(Boolean) : null,
        published_after: field("published-after") && !(mode && mode.value === "files") ? field("published-after").value : "",
      };
      const headers = { "Content-Type": "application/json" };
      if (hosted === "key") {
        const typed = field("key") ? field("key").value.trim() : "";
        const key = typed || storedKey();
        if (!key) {
          if (keyAgain) keyAgain.hidden = false;
          error.textContent = "Paste your Anthropic API key to start the search: this server does not keep it between steps.";
          error.hidden = false;
          if (field("key")) field("key").focus();
          return;
        }
        if (typed) keepKey(typed);
        headers["X-Anthropic-Key"] = key;
      }
      e.target.disabled = true;
      error.hidden = true;
      if (body.sources.mode === "files") {
        // Your files are uploaded and stored first; the plan then names them by the numbers the upload gave back.
        const chosen = field("files") ? [...field("files").files] : [];
        if (!chosen.length) { error.textContent = "Choose at least one file to research only your files."; error.hidden = false; e.target.disabled = false; return; }
        const form = new FormData();
        chosen.forEach((f) => form.append("files", f));
        const up = await fetch(`${base}api/files`, { method: "POST", body: form });
        if (await sessionGone(up, error)) return;
        const got = await up.json().catch(() => ({}));
        if (!up.ok) { error.textContent = typeof got.detail === "string" ? got.detail : "The files could not be uploaded."; error.hidden = false; e.target.disabled = false; return; }
        const note = field("files-result");
        const bad = (got.files || []).filter((f) => f.status !== "ok");
        if (note) { note.textContent = bad.map((f) => `${f.name}: ${f.why || f.status}`).join(" "); note.hidden = !bad.length; }
        body.sources.files = (got.files || []).filter((f) => f.status === "ok").map((f) => f.id);
        if (!body.sources.files.length) { error.textContent = "None of the files could be read as text."; error.hidden = false; e.target.disabled = false; return; }
      }
      const res = await fetch(`${base}api/runs/${runId}/plan`, { method: "POST", headers, body: JSON.stringify(body) });
      if (res.ok) { await res.json().catch(() => ({})); location.reload(); return; }
      if (await sessionGone(res, error)) return;
      const detail = (await res.json().catch(() => ({}))).detail;
      error.textContent = typeof detail === "string" ? detail : "The search could not start. Reload the page and try again.";
      error.hidden = false;
      e.target.disabled = false;
    });
  }

  // ---- export --------------------------------------------------------------
  document.querySelectorAll("[data-print]").forEach((b) => {
    b.hidden = false;
    b.addEventListener("click", () => window.print());
  });

  // ---- stopping ------------------------------------------------------------
  const stopForm = document.getElementById("stop");
  if (stopForm && !replay) {
    stopForm.addEventListener("submit", async (e) => {
      e.preventDefault();
      const button = stopForm.querySelector("button");
      button.disabled = true;
      button.textContent = "Stopping…";
      const res = await fetch(`${base}api/runs/${runId}/stop`, { method: "POST" });
      if (await sessionGone(res, document.getElementById("status"))) return;
      const body = await res.json().catch(() => ({}));
      const line = document.getElementById("status");
      if (res.ok && body.status === "stopping" && line) {
        // The stream reloads the page once the steps under way have returned.
        line.textContent = "Stopping: waiting for the calls already under way to return.";
        return;
      }
      location.reload();
    });
  }

  // ---- live progress -----------------------------------------------------
  if (!replay && ["planning", "searching", "writing", "checking"].includes(status)) {
    const body = document.querySelector("#register tbody");
    const line = document.getElementById("status");
    const source = new EventSource(`${base}api/runs/${runId}/stream?after=${root.dataset.last || 0}`);
    const add = (cells) => {
      if (!body) return;
      const tr = document.createElement("tr");
      tr.className = "new";
      for (const [text, cls] of cells) {
        const td = document.createElement("td");
        if (cls) td.className = cls;
        td.textContent = text;
        tr.appendChild(td);
      }
      body.appendChild(tr);
    };
    const time = (iso) => new Date(iso).toLocaleTimeString([], { hour12: false });
    source.addEventListener("search", (e) => {
      const d = JSON.parse(e.data);
      add([[time(d.at), "num"], [d.searcher], [`searched “${d.query}”`, "addr"], [`${d.results} results`]]);
    });
    source.addEventListener("fetch", (e) => {
      const d = JSON.parse(e.data);
      add([[time(d.at), "num"], [d.searcher], [d.url, "addr"], [d.status.replace(/_/g, " ")]]);
    });
    for (const kind of ["plan", "gap_check", "draft", "check"]) {
      source.addEventListener(kind, (e) => {
        const d = JSON.parse(e.data);
        if (!line) return;
        if (kind === "draft") line.textContent = `Writing done: ${d.facts} cited facts. Checking each one against its passage.`;
        if (kind === "check") line.textContent = `Check round ${d.round}: ${d.checked} checked, ${d.failed} sent back.`;
        if (kind === "gap_check") line.textContent = d.follow_ups.length ? `Coverage check: ${d.follow_ups.length} follow-up searches.` : "Coverage check: enough found. Writing.";
      });
    }
    source.addEventListener("stop_requested", () => {
      if (line) line.textContent = "Stopping: waiting for the calls already under way to return.";
      const button = document.querySelector("#stop button");
      if (button) { button.disabled = true; button.textContent = "Stopping…"; }
    });
    // What the run has spent so far, as tokens and dollars (on the visitor's key in the hosted version).
    const spend = document.getElementById("spend");
    source.addEventListener("cost", (e) => {
      const d = JSON.parse(e.data);
      if (!spend || d.usd == null) return;
      const usd = spend.querySelector("[data-usd]");
      const tokens = spend.querySelector("[data-tokens]");
      if (usd) usd.textContent = d.usd > 0 && d.usd < 0.01 ? `$${d.usd.toFixed(4)}` : `$${d.usd.toFixed(2)}`;
      const n = (v) => Number(v || 0).toLocaleString("en-US");
      if (tokens) tokens.textContent = `${n(d.input_tokens + d.cache_read_tokens + d.cache_write_tokens)} tokens in, ${n(d.output_tokens)} out`;
    });
    source.addEventListener("status", () => { source.close(); location.reload(); });
  }

  // ---- the apparatus -----------------------------------------------------
  const margin = document.getElementById("margin");
  if (!margin) return;
  const marks = [...document.querySelectorAll(".text button[data-passage]")];
  let current = -1;

  function highlight(text, start, end) {
    const frag = document.createDocumentFragment();
    if (start == null || end == null || start < 0 || end > text.length) {
      frag.appendChild(document.createTextNode(text));
      return frag;
    }
    const mark = document.createElement("mark");
    mark.textContent = text.slice(start, end);
    frag.append(text.slice(0, start), mark, text.slice(end));
    return frag;
  }

  // The replay carries its passages in the page; the app serves each one.
  const embedded = document.getElementById("passages");
  const stored = embedded ? JSON.parse(embedded.textContent) : null;
  async function passage(pid) {
    if (stored) return stored[pid] || null;
    const res = await fetch(`${base}api/passages/${pid}`);
    if (res.status === 410) {
      const note = document.createElement("p");
      note.className = "hint";
      await sessionGone(res, note);
      margin.replaceChildren(note);
      margin.classList.add("open");
      return null;
    }
    return res.ok ? res.json() : null;
  }

  async function show(button) {
    const pid = Number(button.dataset.passage);
    const p = await passage(pid);
    if (!p) return;
    document.querySelectorAll(".s.active").forEach((s) => s.classList.remove("active"));
    document.querySelectorAll('.sigla button[aria-pressed="true"]').forEach((b) => b.setAttribute("aria-pressed", "false"));
    button.setAttribute("aria-pressed", "true");
    const sentence = button.dataset.sentence ? document.getElementById(`s-${button.dataset.sentence}`) : null;
    let start = null, end = null, verdict = null;
    if (sentence) {
      sentence.classList.add("active");
      const [qp, qs, qe] = sentence.dataset.quote.split(":");
      if (Number(qp) === pid) { start = Number(qs); end = Number(qe); }
      verdict = sentence.dataset.verdict;
    }
    const box = document.createElement("div");
    box.className = "passage";
    const src = document.createElement("p");
    src.className = "src";
    const a = document.createElement(p.url.startsWith("upload://") ? "span" : "a");  // a file you uploaded is not a link
    if (a.tagName === "A") { a.href = p.url; a.rel = "noopener noreferrer"; }
    a.textContent = p.title || p.domain;
    src.appendChild(a);
    const meta = document.createElement("p");
    meta.className = "meta";
    const fetched = p.fetched_at ? new Date(p.fetched_at).toISOString().slice(0, 16).replace("T", " ") : "";
    meta.textContent = [p.domain, fetched && `fetched ${fetched} UTC`, p.published && `published ${p.published}`].filter(Boolean).join(" · ");
    const type = document.createElement("p");
    type.className = "type";
    const name = document.createElement("span");
    name.className = "kind-name";
    name.textContent = p.source_type_name;
    type.append(name, `: ${p.source_reason}`);
    const quote = document.createElement("blockquote");
    quote.appendChild(highlight(p.text, start, end));
    box.append(src, meta, type, quote);
    if (p.sha256) {
      const hash = document.createElement("p");
      hash.className = "type hash";
      const code = document.createElement("code");
      code.textContent = p.sha256;
      hash.append("Text SHA-256 ", code);
      box.appendChild(hash);
    }
    if (p.licence) {
      // Quoted text under a licence that asks for credit (Wikipedia's CC BY-SA 4.0).
      const credit = document.createElement("p");
      credit.className = "type licence";
      const who = document.createElement("a");
      who.href = p.licence.authors_url;
      who.rel = "noopener noreferrer";
      who.textContent = p.licence.authors;
      const terms = document.createElement("a");
      terms.href = p.licence.url;
      terms.rel = "license noopener noreferrer";
      terms.textContent = p.licence.name;
      credit.append("Text by ", who, ", under ", terms, ".");
      box.appendChild(credit);
    }
    if (verdict) {
      const v = document.createElement("p");
      v.className = "verdict" + (verdict === "supported" ? "" : " sent-back");
      v.textContent = verdict === "supported" ? "Checked: supported ✓" : `Checked: ${verdict} ✕`;
      box.appendChild(v);
    }
    margin.replaceChildren(box);
    margin.classList.add("open");
    const markEl = quote.querySelector("mark");
    if (markEl) markEl.scrollIntoView({ block: "nearest" });
  }

  document.addEventListener("click", (e) => {
    const btn = e.target.closest("button[data-passage]");
    if (!btn) return;
    current = marks.indexOf(btn);
    show(btn);
  });
  document.addEventListener("keydown", (e) => {
    if (e.target.isContentEditable || ["INPUT", "TEXTAREA"].includes(e.target.tagName)) return;
    if (e.key !== "[" && e.key !== "]") return;
    if (!marks.length) return;
    current = e.key === "]" ? Math.min(marks.length - 1, current + 1) : Math.max(0, current - 1);
    marks[current].focus();
    show(marks[current]);
  });
})();
