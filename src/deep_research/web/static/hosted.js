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
  const said = (body) => (typeof body.detail === "string" ? body.detail : "That did not work. Reload the page and try again.");
  const detail = async (res) => said(await res.json().catch(() => ({})));

  // The stand-in answers one question only. A question in the box that is not that one starts nothing: the sample
  // takes the box until the visitor chooses "Try without a key" again, with their own words one click away. The page
  // knows the sample; the server holds the same rule for anyone who gets past it, and names the sample in its refusal.
  const question = field("q");
  const note = field("standin-note");
  let mine = "";
  const squash = (t) => t.split(/\s+/).filter(Boolean).join(" ").toLowerCase();
  const setQuestion = (text) => { question.value = text; note.hidden = true; question.focus(); };
  const useSample = (sample) => {
    mine = question.value;
    question.value = sample;
    const back = document.createElement("button");
    back.type = "button";
    back.className = "linkish";
    back.textContent = "Put my question back";
    back.addEventListener("click", () => setQuestion(mine));
    note.replaceChildren(
      "Without a key the stand-in answers only its own sample question, so that question is in the box now instead of yours. "
      + "Choose “Try without a key” again to run it, or paste your key to research your own question. ",
      back,
    );
    note.hidden = false;
  };
  question.addEventListener("input", () => { note.hidden = true; });

  const example = field("use-example");
  if (example) example.addEventListener("click", () => setQuestion(example.dataset.question));
  const sample = field("use-sample");
  if (sample) sample.addEventListener("click", () => setQuestion(sample.dataset.question));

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
    const asked = question.value.trim();
    const chosen = form.querySelector('input[name="model"]:checked');
    say(error, "");
    note.hidden = true;
    if (!asked) { say(error, "Write a question first."); question.focus(); return; }
    const headers = { "Content-Type": "application/json" };
    if (standin && sample && squash(asked) !== squash(sample.dataset.question)) {
      useSample(sample.dataset.question);
      field("standin").focus();
      return;
    }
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
    let swapped = false;
    try {
      const res = await fetch("/api/runs", {
        method: "POST", headers, body: JSON.stringify({ question: asked, model: chosen ? chosen.value : undefined, standin }),
      });
      if (res.ok) { location.href = (await res.json()).url; return; }
      const body = await res.json().catch(() => ({}));
      if (standin && typeof body.sample_question === "string") { useSample(body.sample_question); swapped = true; }
      else say(error, said(body));
    } catch {
      say(error, "Could not reach this server. Check your connection and try again.");
    }
    buttons.forEach((b) => { b.disabled = false; });
    field("with-key").textContent = "Plan the research";
    field("standin").textContent = "Try without a key";
    if (swapped) field("standin").focus();  // the next step is choosing it again
  });

})();
