// Check my draft: send the draft, follow the check, and read each verdict with the source's words in the margin.
// The results page carries everything it shows (#check-data), so the same script works in the single-file export, offline.
(function () {
  const KEY = "deep-research-key";  // sessionStorage only, as on the run pages; sent only in the X-Anthropic-Key header
  const $ = (id) => document.getElementById(id);
  const say = (el, text) => { if (el) { el.textContent = text; el.hidden = !text; } };

  // ---- the form -------------------------------------------------------------------------
  const form = $("check-form");
  if (form) {
    const keyInput = $("key");
    const error = $("check-error");
    try { if (keyInput && sessionStorage.getItem(KEY)) keyInput.value = sessionStorage.getItem(KEY); } catch { /* no storage */ }
    const example = $("use-example-draft");
    if (example) example.addEventListener("click", () => { $("draft").value = example.dataset.draft; $("draft").focus(); });
    form.addEventListener("submit", async (e) => {
      e.preventDefault();
      say(error, "");
      const text = $("draft").value;
      const file = $("file").files[0];
      const max = Number(form.dataset.maxBytes || 0);
      if (!text.trim() && !file) { say(error, "Paste a draft, or choose a file."); $("draft").focus(); return; }
      if (file && max && file.size > max) { say(error, `That file is ${(file.size / 1e6).toFixed(1)} MB; the most this server reads is ${(max / 1e6).toFixed(1)} MB.`); return; }
      const headers = {};
      const key = keyInput ? keyInput.value.trim() : "";
      if (key) { headers["X-Anthropic-Key"] = key; try { sessionStorage.setItem(KEY, key); } catch { /* the field keeps it */ } }
      const body = new FormData();
      if (file) body.append("file", file); else body.append("text", text);
      const button = $("check-start");
      button.disabled = true;
      button.textContent = key ? "Checking the key and reading the draft…" : "Reading the draft…";
      try {
        const res = await fetch(`${form.getAttribute("action").replace(/checks$/, "api/checks")}`, { method: "POST", headers, body });
        const data = await res.json().catch(() => ({}));
        if (res.ok) { location.href = data.url; return; }
        say(error, typeof data.detail === "string" ? data.detail : "The check could not start. Reload the page and try again.");
      } catch {
        say(error, "Could not reach this server. Check your connection and try again.");
      }
      button.disabled = false;
      button.textContent = "Check the citations";
    });
  }

  const root = $("check");
  if (!root) return;
  const base = root.dataset.base || "/";
  const id = root.dataset.check;

  // ---- following a check that works ------------------------------------------------------
  const status = root.dataset.status;
  if (!("standalone" in root.dataset) && !["done", "stopped", "failed"].includes(status)) {
    const line = $("status");
    const body = document.querySelector("#read tbody");
    const stages = { reading: "Reading the sources", judging: "Reading each claim against its source" };
    let shown = body ? body.children.length : 0;
    const poll = async () => {
      let res;
      try { res = await fetch(`${base}api/checks/${id}`); } catch { setTimeout(poll, 2000); return; }
      if (res.status === 410 || res.status === 404) {
        const d = await res.json().catch(() => ({}));
        if (line) line.textContent = d.detail || "This check is gone.";
        return;
      }
      const rec = await res.json().catch(() => null);
      if (!rec) { setTimeout(poll, 2000); return; }
      if (["done", "stopped", "failed"].includes(rec.status)) { location.reload(); return; }
      const p = (rec.data && rec.data.progress) || {};
      if (line) line.textContent = `${stages[p.stage] || "Starting"}${p.total ? `: ${p.done} of ${p.total}` : ""}.`;
      const read = (rec.data && rec.data.read) || [];
      for (; body && shown < read.length; shown++) {
        const tr = document.createElement("tr");
        tr.className = "new";
        const a = document.createElement("td"); a.className = "addr"; a.textContent = read[shown].url;
        const b = document.createElement("td"); b.textContent = (read[shown].status || "").replace(/_/g, " ");
        tr.append(a, b);
        body.appendChild(tr);
      }
      setTimeout(poll, 1000);
    };
    setTimeout(poll, 800);
    const stop = $("stop");
    if (stop) stop.addEventListener("submit", async (e) => {
      e.preventDefault();
      const button = stop.querySelector("button");
      button.disabled = true;
      button.textContent = "Stopping…";
      await fetch(`${base}api/checks/${id}/stop`, { method: "POST" }).catch(() => null);
    });
    return;
  }

  // ---- reading the verdicts ----------------------------------------------------------------
  const holder = $("check-data");
  const margin = $("margin");
  if (!holder || !margin) return;
  const data = JSON.parse(holder.textContent);
  const marks = [...document.querySelectorAll("#draft button[data-cite]")];
  let current = -1;
  const CONTEXT = 600;  // characters shown either side of the highlighted words

  const el = (tag, cls, text) => {
    const n = document.createElement(tag);
    if (cls) n.className = cls;
    if (text != null) n.textContent = text;
    return n;
  };

  function show(button) {
    const key = button.dataset.cite;
    const c = data.cites[key];
    if (!c) return;
    document.querySelectorAll(".s.active").forEach((s) => s.classList.remove("active"));
    document.querySelectorAll('button[data-cite][aria-pressed="true"]').forEach((b) => b.setAttribute("aria-pressed", "false"));
    const mark = document.querySelector(`#draft button[data-cite="${key}"]`);
    if (mark) mark.setAttribute("aria-pressed", "true");
    const sentence = $(`s-${key.split(".")[0]}`);
    if (sentence) sentence.classList.add("active");

    const box = el("div", "passage");
    const verdict = el("p", `verdict v-${c.verdict}`);
    verdict.append(el("strong", null, c.name));
    box.append(verdict, el("p", "why", c.why));
    if (c.model_verdict && c.method !== "model") box.append(el("p", "meta", `The model said: ${c.model_verdict}. ${c.model_reason || ""}`));
    const src = c.source != null ? data.sources[String(c.source)] : null;
    if (src) {
      const p = el("p", "src");
      const a = el("a", null, src.title || src.url);
      a.href = src.url;
      a.rel = "noopener noreferrer";
      p.append(`[${c.source}] `, a);
      box.appendChild(p);
      const bits = [];
      if (src.status === "ok" && src.fetched_at) bits.push(`read ${src.fetched_at.slice(0, 16).replace("T", " ")} UTC`);
      if (src.published) bits.push(`published ${src.published}`);
      if (bits.length) box.appendChild(el("p", "meta", bits.join(" · ")));
      if (src.type_name) {
        const t = el("p", "type");
        t.append(el("span", "kind-name", src.type_name), `: ${src.type_rule || ""}`);
        box.appendChild(t);
      }
    } else if (c.url) {
      box.appendChild(el("p", "meta", c.url));
    }
    const passage = c.passage_id != null ? data.passages[String(c.passage_id)] : null;
    if (passage) {
      // Words that support the claim, or (a word match that is only partly there, or a failure) the closest words.
      const found = c.verdict === "supported" || (c.verdict === "partial" && c.method === "model");
      box.appendChild(el("p", "label", found ? "The source's words" : "The closest words in the source"));
      const quote = el("blockquote");
      const t = passage.text;
      if (c.start != null && c.end != null && c.start >= 0 && c.end <= t.length) {
        // A long passage (a table, say) is shown around its highlighted words, so the verdict above stays in view.
        const from = Math.max(0, c.start - CONTEXT), to = Math.min(t.length, c.end + CONTEXT);
        quote.append(from > 0 ? "… " : "", t.slice(from, c.start), el("mark", null, t.slice(c.start, c.end)), t.slice(c.end, to), to < t.length ? " …" : "");
      } else {
        quote.textContent = t;
      }
      box.appendChild(quote);
    }
    if (src && src.hash) {
      const h = el("p", "type hash");
      h.append("Text SHA-256 ", el("code", null, src.hash));
      box.appendChild(h);
    }
    margin.replaceChildren(box);
    margin.classList.add("open");
    margin.scrollTop = 0;
  }

  document.addEventListener("click", (e) => {
    const b = e.target.closest("button[data-cite]");
    if (!b) return;
    current = marks.indexOf(document.querySelector(`#draft button[data-cite="${b.dataset.cite}"]`));
    show(b);
  });
  document.addEventListener("keydown", (e) => {
    if (["INPUT", "TEXTAREA"].includes(e.target.tagName) || (e.key !== "[" && e.key !== "]") || !marks.length) return;
    current = e.key === "]" ? Math.min(marks.length - 1, current + 1) : Math.max(0, current - 1);
    marks[current].focus();
    show(marks[current]);
  });
})();
