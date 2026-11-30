// The hosted version's home page: the visitor's key, checking it, and starting a run with it or with the stand-in.
// The key stays in this tab's sessionStorage (gone when the tab closes) and travels only in the X-Anthropic-Key header.
(function () {
  const KEY = "deep-research-key";
  const forget = () => { try { sessionStorage.removeItem(KEY); } catch { /* nothing kept */ } };
  // Ending the session deletes everything on the server; forget the key in this tab too.
  const end = document.getElementById("end-session");
  if (end) end.addEventListener("submit", forget);

  const form = document.getElementById("ask");
  if (!form) return;
  const field = (id) => document.getElementById(id);
  const keyInput = field("key");
  const error = field("ask-error");
  const result = field("key-result");
  const stored = () => { try { return sessionStorage.getItem(KEY) || ""; } catch { return ""; } };
  const keep = (k) => { try { sessionStorage.setItem(KEY, k); } catch { /* private mode: the field keeps it */ } };

  if (keyInput && stored()) keyInput.value = stored();

  const say = (el, text) => { el.textContent = text; el.hidden = !text; };
  const detail = async (res) => {
    const body = await res.json().catch(() => ({}));
    return typeof body.detail === "string" ? body.detail : "That did not work. Reload the page and try again.";
  };

  const example = field("use-example");
  if (example) example.addEventListener("click", () => { field("q").value = example.dataset.question; field("q").focus(); });

  const check = field("check-key");
  if (check) {
    check.addEventListener("click", async () => {
      const key = keyInput.value.trim();
      if (!key) { say(result, "Paste a key first."); return; }
      check.disabled = true;
      say(result, "Checking with Anthropic…");
      try {
        const res = await fetch("/api/key/check", { method: "POST", headers: { "X-Anthropic-Key": key } });
        if (!res.ok) { say(result, await detail(res)); return; }
        const body = await res.json();
        say(result, body.sentence);
        if (body.ok) keep(key);
      } catch {
        say(result, "Could not reach this server. Check your connection and try again.");
      } finally {
        check.disabled = false;
      }
    });
  }

  form.addEventListener("submit", async (e) => {
    e.preventDefault();
    const standin = e.submitter && e.submitter.id === "standin";
    const question = field("q").value.trim();
    const chosen = form.querySelector('input[name="model"]:checked');
    say(error, "");
    if (!question) { say(error, "Write a question first."); field("q").focus(); return; }
    const headers = { "Content-Type": "application/json" };
    if (!standin) {
      const key = keyInput.value.trim();
      if (!key) {
        say(error, "Paste your Anthropic API key, or choose “Try without a key” for the stand-in.");
        keyInput.focus();
        return;
      }
      keep(key);
      headers["X-Anthropic-Key"] = key;
    }
    const buttons = form.querySelectorAll(".ask-actions button");
    buttons.forEach((b) => { b.disabled = true; });
    if (e.submitter) e.submitter.textContent = standin ? "Starting the stand-in…" : "Checking the key and planning…";
    try {
      const res = await fetch("/api/runs", {
        method: "POST", headers, body: JSON.stringify({ question, model: chosen ? chosen.value : undefined, standin }),
      });
      if (res.ok) { location.href = (await res.json()).url; return; }
      say(error, await detail(res));
    } catch {
      say(error, "Could not reach this server. Check your connection and try again.");
    }
    buttons.forEach((b) => { b.disabled = false; });
    field("with-key").textContent = "Plan the research";
    field("standin").textContent = "Try without a key";
  });

})();
