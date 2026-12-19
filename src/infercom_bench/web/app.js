/* Infercom benchmark - the whole page. No framework, no build step.
   Value colours: orange = measured by aiperf on the client, white = reported by the
   server in each API response, green = calculated from measured values. */
"use strict";

const REPO_URL = "https://github.com/InfercomAI/benchmark";
const app = document.getElementById("app");
document.getElementById("source-link").href = REPO_URL;

let META = null;
let MODELS = null;
const MAX_PROMPTS = 20;
const MAX_PROMPT_CHARS = 60000;
// Own prompts: one box per request. A file only fills the boxes, so the visitor sees what is sent.
const setup = { scenario: "quick-check", model: null, items: [""], ownNote: "", cmdOut: null, error: "", note: "", focus: "", busy: false };

function filledPrompts() {
  return setup.items.filter((t) => t.trim());
}
let pollTimer = null;
// The visitor's key stays in this browser tab (sessionStorage: gone when the tab closes),
// so a second test needs no new paste. Our server holds it only while a run uses it.
const KEY_STORE = "infercom-bench:key";
const storedKey = () => { try { return sessionStorage.getItem(KEY_STORE) || ""; } catch { return ""; } };
const forgetKey = () => { try { sessionStorage.removeItem(KEY_STORE); } catch { /* storage off */ } };

// -- formatting -------------------------------------------------------------

function esc(value) {
  return String(value ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
}
const isNum = (v) => typeof v === "number" && isFinite(v);
const secs = (ms, digits = 2) => (isNum(ms) ? (ms / 1000).toFixed(digits) + " s" : "not reported");
const int = (v) => (isNum(v) ? Math.round(v).toLocaleString("en-US") : "not reported");
const tps = (v) => (isNum(v) ? Math.round(v).toLocaleString("en-US") + " tok/s" : "not reported");
const dash = (s) => (s === "not reported" ? "-" : s);

function ctxLabel(n) {
  if (!isNum(n)) return "";
  return n >= 1e6 ? Math.round(n / 1e5) / 10 + "M ctx" : Math.round(n / 1024) + "k ctx";
}

function duration(seconds) {
  if (seconds < 60) return `${Math.max(5, Math.round(seconds / 5) * 5)} seconds`;
  const m = Math.round(seconds / 60);
  return m === 1 ? "1 minute" : `${m} minutes`;
}

function when(iso) {
  const d = new Date(iso);
  if (isNaN(d)) return "";
  const parts = (tz, name) =>
    Object.fromEntries(
      new Intl.DateTimeFormat("en-GB", {
        timeZone: tz, year: "numeric", month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit",
        hourCycle: "h23", timeZoneName: name ? "short" : undefined,
      }).formatToParts(d).map((p) => [p.type, p.value])
    );
  const b = parts("Europe/Berlin", true);
  const u = parts("UTC", false);
  return `${b.year}-${b.month}-${b.day} ${b.hour}:${b.minute} ${b.timeZoneName} (${u.hour}:${u.minute} UTC)`;
}

function chip(eu) {
  if (eu === true) return '<span class="chip eu n-chip">EU sovereign</span>';
  if (eu === false) return '<span class="chip n-chip">Processed outside the EU</span>';
  return "";
}

const resultLink = (id) => `${location.host}/r/${id}`;

// -- data -------------------------------------------------------------------

async function api(path, options) {
  const res = await fetch(path, options);
  let body = null;
  try { body = await res.json(); } catch { body = null; }
  if (!res.ok) {
    const detail = body && body.detail;
    const err = new Error(typeof detail === "string" ? detail : (detail && detail.message) || `Request failed (HTTP ${res.status}).`);
    err.status = res.status;
    err.detail = detail;
    throw err;
  }
  return body;
}

async function loadMeta() {
  if (!META) META = await api("/api/meta");
  return META;
}

// -- routing ----------------------------------------------------------------

function route() {
  clearTimeout(pollTimer);
  stopTicker();
  const match = location.pathname.match(/^\/r\/([A-Za-z0-9_-]+)$/);
  if (match) showRun(match[1]);
  else showSetup();
}
window.addEventListener("popstate", route);

function go(path) {
  history.pushState(null, "", path);
  window.scrollTo(0, 0);
  route();
}

document.addEventListener("click", (e) => {
  const a = e.target.closest("a[data-nav]");
  if (a && !e.metaKey && !e.ctrlKey && !e.shiftKey) {
    e.preventDefault();
    go(a.getAttribute("href"));
  }
});

// -- setup ------------------------------------------------------------------

async function showSetup() {
  document.title = "Infercom benchmark";
  try {
    await loadMeta();
    if (!MODELS) MODELS = (await api("/api/models")).models;
  } catch (err) {
    app.innerHTML = `<section class="hero"><h1>The benchmark is <span class="accent">not available</span></h1><p class="lead">${esc(err.message)}</p></section>`;
    return;
  }
  if (!setup.model || !MODELS.some((m) => m.id === setup.model)) setup.model = MODELS.length ? MODELS[0].id : null;
  renderSetup();
}

function scenarioOf(key) {
  return META.scenarios.find((s) => s.key === key) || META.scenarios[0];
}

function renderSetup() {
  const sc = scenarioOf(setup.scenario);
  const own = sc.needs_file;
  const estimate = own ? ownSeconds() : sc.est_seconds;
  // Prompt caching runs only on models that offer it: on the others it would use the
  // visitor's tokens for a result we already know. The live price list says which ones.
  const cachingOnly = sc.key === "prompt-caching";
  const usable = MODELS.filter((m) => !cachingOnly || m.caching);
  const current = MODELS.find((m) => m.id === setup.model);
  if (cachingOnly && current && !current.caching && usable.length) {
    setup.note = `${current.id} offers no prompt caching today, so we selected ${usable[0].id}.`;
    setup.model = usable[0].id;
  }
  const blocked = cachingOnly && !usable.length;
  app.innerHTML = `
    <section class="hero">
      <p class="kicker">Infercom benchmark</p>
      <h1>How fast is Infercom for <span class="accent">your workload?</span></h1>
      <p class="lead">Pick a scenario and a model, then run it with your own API key. Every test runs NVIDIA's open-source aiperf against ${esc(new URL(META.base_url).host)}. The same command runs on your own machine.</p>
    </section>
    <div class="ruler" aria-hidden="true"></div>
    <div class="setup">
      <form id="setup-form" novalidate>
        <fieldset>
          <legend>1. Scenario</legend>
          <div class="scenarios">
            ${META.scenarios.map((s) => `
              <button type="button" class="scenario n-val" data-scenario="${esc(s.key)}" aria-pressed="${s.key === sc.key}">
                <span class="t">${esc(s.name)}</span>
                <span class="q">${esc(s.question)}</span>
                <span class="m">${esc(s.meta)}</span>
              </button>`).join("")}
          </div>
          ${own ? `
            <div class="own">
              <div class="own-head"><span>Your prompts</span><span class="mono muted" id="own-count">${filledPrompts().length} of ${MAX_PROMPTS}</span></div>
              <ol class="prompts">
                ${setup.items.map((t, i) => `
                <li class="${setup.items.length > 1 ? "removable" : ""}">
                  <textarea data-i="${i}" rows="3" maxlength="${MAX_PROMPT_CHARS}" spellcheck="false" aria-label="Prompt ${i + 1}" placeholder="${i === 0 ? "Type a prompt as your application would send it, for example: Summarise this contract in five bullet points: ..." : `Prompt ${i + 1}`}">${esc(t)}</textarea>
                  ${setup.items.length > 1 ? `<button type="button" class="rm" data-rm="${i}" aria-label="Remove prompt ${i + 1}">Remove</button>` : ""}
                </li>`).join("")}
              </ol>
              <div class="own-actions">
                <button type="button" class="btn ghost small n-btn" id="add-prompt" ${setup.items.length >= MAX_PROMPTS ? "disabled" : ""}>Add a prompt</button>
                <button type="button" class="btn ghost small n-btn" id="load-file" ${setup.items.length >= MAX_PROMPTS && filledPrompts().length >= MAX_PROMPTS ? "disabled" : ""}>Load from a file</button>
                <input id="file" type="file" hidden>
              </div>
              ${setup.ownNote ? `<p class="help" role="status">${esc(setup.ownNote)}</p>` : ""}
              <p class="hint">Each box is one request, sent as one user message, one after the other. Up to ${MAX_PROMPTS} prompts. A file adds its prompts to the boxes: plain text with a line of only <span class="mono">---</span> between prompts, or JSONL with one <span class="mono">{"prompt": "..."}</span> per line. Your prompts are used for this run only and are not stored.</p>
            </div>` : ""}
        </fieldset>
        <fieldset>
          <legend>2. Model</legend>
          <div class="models">
            ${MODELS.map((m) => {
              const off = cachingOnly && !m.caching;
              return `
              <label class="model${off ? " off" : ""}">
                <input type="radio" name="model" value="${esc(m.id)}" ${m.id === setup.model && !off ? "checked" : ""} ${off ? "disabled" : ""}>
                <span class="id">${esc(m.id)}${off ? '<span class="why">No prompt caching on this model today</span>' : ""}</span>
                ${cachingOnly && m.caching ? '<span class="chip n-chip">Prompt caching</span>' : ""}
                ${chip(m.eu)}
                <span class="ctx">${esc(ctxLabel(m.context_length))}</span>
              </label>`;
            }).join("")}
          </div>
          ${cachingOnly ? `<p class="help">Only models with prompt caching can run this test. On the others it would send about <span class="input-tokens">240,000</span> input tokens on your account and show no cache hits. Which models cache comes from the live price list: they have a price for cached input.</p>` : ""}
          ${setup.note && cachingOnly ? `<p class="help" role="status">${esc(setup.note)}</p>` : ""}
          ${blocked ? '<p class="error" role="alert">No model offers prompt caching today, so this test cannot run.</p>' : ""}
          <p class="small-note">Read live from ${esc(new URL(META.base_url).host)}/v1/models. Chat models only.</p>
        </fieldset>
        <div>
          <label for="key" class="label-big">3. Your API key</label>
          <input id="key" class="keyinput" type="password" autocomplete="off" spellcheck="false" placeholder="Paste your Infercom API key">
          <p class="help">Our server uses it for your runs only and never stores or logs it. Your browser keeps it in this tab until you close the tab, so the next test needs no new paste.${storedKey() ? ' <a href="#" id="forget-key">Forget my key</a>.' : ""} No key yet? <a href="https://cloud.infercom.ai">Create one in the Infercom Cloud portal</a>.</p>
        </div>
        ${setup.error ? `<p class="error" role="alert">${setup.error}</p>` : ""}
        <div class="go">
          <button type="submit" class="btn primary big n-btn" ${setup.busy || blocked ? "disabled" : ""}>${setup.busy ? "Starting..." : `Run ${esc(sc.name.toLowerCase())}`}</button>
          <span class="muted">About <span id="est">${duration(estimate)}</span>. The result gets a permanent link.</span>
        </div>
        <p class="usage" id="usage"><span id="usage-line">On your account: <span class="mono" id="req-count">...</span> <span id="req-word">requests</span>, about <span class="mono" id="in-tokens">...</span> input tokens and up to <span class="mono" id="out-tokens">...</span> output tokens (reasoning counts as output).</span><span id="usage-empty" hidden>Type a prompt to see how many requests and tokens the run uses on your account.</span> <a href="https://cloud.infercom.ai/plans/pricing">Prices per token</a>.</p>
      </form>
      <aside>
        <h2 class="section" style="margin:0">Run it yourself</h2>
        <p class="help" style="margin:0">This site runs the same scenarios as the public repository. From your machine, the network time is yours.</p>
        <pre class="code n-code">${esc(cliText(sc.key, setup.model))}</pre>
        <p class="small-note" style="margin-top:8px">Underneath, this is aiperf:</p>
        <pre class="code dim n-code" id="aiperf-cmd">...</pre>
      </aside>
    </div>
    <section aria-labelledby="how" style="padding:56px 0 0">
      <h2 id="how" class="big">How we <span class="accent">measure</span></h2>
      <div class="how">
        <div><h3>A neutral engine</h3><p>Requests and timings come from aiperf, NVIDIA's open-source benchmark tool (Apache-2.0). We write the scenarios, not the measuring code.</p></div>
        <div><h3>Client and server</h3><p><span class="client">Orange numbers</span> are measured by the tool: the whole way to the model and back. Numbers in white are reported by the model server in each API response.</p></div>
        <div><h3>Repeatable</h3><p>Every result has a permanent link, its date and the exact command that produced it.</p></div>
      </div>
    </section>`;

  app.querySelectorAll("[data-scenario]").forEach((b) =>
    b.addEventListener("click", () => { setup.scenario = b.dataset.scenario; setup.error = ""; setup.note = ""; renderSetupKeepKey(); }));
  app.querySelectorAll('input[name="model"]').forEach((r) =>
    r.addEventListener("change", () => { setup.model = r.value; setup.note = ""; renderSetupKeepKey(); }));
  if (own) bindPrompts();
  // An error disappears as soon as the visitor fixes the field it names.
  app.querySelector("#setup-form").addEventListener("input", () => {
    if (!setup.error) return;
    setup.error = "";
    const err = app.querySelector("#setup-form > .error");
    if (err) err.remove();
  });
  if (setup.focus) {
    const target = setup.focus === "key" ? document.getElementById("key") : app.querySelector(".prompts textarea");
    setup.focus = "";
    if (target) { target.scrollIntoView({ block: "center" }); target.focus({ preventScroll: true }); }
  }
  if (setup.cmdKey !== sc.key + "|" + setup.model) setup.cmdOut = null;
  updateUsage();
  document.getElementById("setup-form").addEventListener("submit", submitRun);
  const keyField = document.getElementById("key");
  if (!keyField.value) keyField.value = storedKey();
  const forget = document.getElementById("forget-key");
  if (forget) forget.addEventListener("click", (e) => { e.preventDefault(); forgetKey(); keyField.value = ""; renderSetup(); });
  loadCommands(sc.key, setup.model);
}

// Re-rendering must not lose a key the visitor already pasted.
function renderSetupKeepKey() {
  const key = document.getElementById("key");
  const value = key ? key.value : "";
  renderSetup();
  if (!value) return;
  document.getElementById("key").value = value;
}

function cliText(scenario, model) {
  const version = META ? META.version : "1.0.2";
  const file = scenario === "own-prompts" ? " \\\n  --file my-prompts.jsonl" : "";
  return `pip install "git+${REPO_URL}@v${version}"\nexport INFERCOM_API_KEY=...\ninfercom-bench run ${scenario} \\\n  --model ${model}${file}`;
}

async function loadCommands(scenario, model) {
  const target = document.getElementById("aiperf-cmd");
  try {
    const out = await api(`/api/commands?scenario=${encodeURIComponent(scenario)}&model=${encodeURIComponent(model)}`);
    if (setup.scenario !== scenario || setup.model !== model) return;
    target.textContent = out.commands.map(wrapCommand).join("\n\n");
    setup.cmdOut = out;
    setup.cmdKey = scenario + "|" + model;
    updateUsage();
    app.querySelectorAll(".input-tokens").forEach((el) => { if (out.input_tokens) el.textContent = roundTokens(out.input_tokens); });
  } catch {
    target.textContent = "Not available right now.";
  }
}

function ownSeconds() {
  return 10 + 4 * Math.max(1, filledPrompts().length);
}

// The usage line and counters change while the visitor types, without a redraw
// (a redraw would take the cursor out of the box).
function updateUsage() {
  const out = setup.cmdOut;
  const own = setup.scenario === "own-prompts";
  const set = (id, text) => { const el = document.getElementById(id); if (el) el.textContent = text; };
  const requests = (n) => { set("req-count", n.toLocaleString("en-US")); set("req-word", n === 1 ? "request" : "requests"); };
  const line = document.getElementById("usage-line");
  const empty = document.getElementById("usage-empty");
  if (own) {
    const filled = filledPrompts();
    const n = Math.max(1, filled.length);
    set("own-count", `${filled.length} of ${MAX_PROMPTS}`);
    set("est", duration(ownSeconds()));
    if (line) line.hidden = !filled.length;
    if (empty) empty.hidden = !!filled.length;
    requests(n);
    // The command on the right shows one request per prompt.
    const cmd = document.getElementById("aiperf-cmd");
    if (cmd && out) cmd.textContent = cmd.textContent.replace(/--request-count \d+/, `--request-count ${n}`);
    // About 4 characters per token, plus the chat template. MiniMax-M3.1-Flash added
    // about 190 tokens per request (2026-12-19), so we count 200: better high than low.
    const chars = filled.reduce((sum, t) => sum + t.length, 0);
    set("in-tokens", filled.length ? roundTokens(Math.round(chars / 4) + 200 * filled.length) : "-");
    if (out) set("out-tokens", roundTokens(out.output_tokens * n));
    return;
  }
  if (line) line.hidden = false;
  if (empty) empty.hidden = true;
  if (!out) return;
  requests(out.requests);
  set("in-tokens", out.input_tokens ? roundTokens(out.input_tokens) : "-");
  set("out-tokens", roundTokens(out.output_tokens));
}

function bindPrompts() {
  app.querySelectorAll(".prompts textarea").forEach((ta) =>
    ta.addEventListener("input", () => { setup.items[Number(ta.dataset.i)] = ta.value; updateUsage(); }));
  app.querySelectorAll("[data-rm]").forEach((b) =>
    b.addEventListener("click", () => {
      setup.items.splice(Number(b.dataset.rm), 1);
      if (!setup.items.length) setup.items = [""];
      setup.ownNote = "";
      renderSetupKeepKey();
    }));
  document.getElementById("add-prompt").addEventListener("click", () => {
    if (setup.items.length >= MAX_PROMPTS) return;
    setup.items.push("");
    setup.ownNote = "";
    renderSetupKeepKey();
    const boxes = app.querySelectorAll(".prompts textarea");
    boxes[boxes.length - 1].focus();
  });
  const file = document.getElementById("file");
  document.getElementById("load-file").addEventListener("click", () => file.click());
  file.addEventListener("change", readPrompts);
}

// A file is either JSONL (every line a JSON object with "prompt" or "text") or plain
// text with a line of only --- between prompts.
function parsePromptFile(text) {
  const lines = text.split(/\r?\n/).filter((l) => l.trim());
  if (lines.length && lines[0].trim().startsWith("{")) {
    return lines.map((line, i) => {
      let obj;
      try { obj = JSON.parse(line); } catch { throw new Error(`Line ${i + 1} of the file is not valid JSON.`); }
      const value = obj && typeof obj === "object" ? (obj.prompt ?? obj.text) : null;
      if (typeof value !== "string" || !value.trim()) throw new Error(`Line ${i + 1} of the file needs a "prompt" field with text.`);
      return value;
    });
  }
  return text.split(/^\s*---\s*$/m).map((t) => t.trim()).filter(Boolean);
}

function roundTokens(n) {
  // Two significant digits: 1,500 stays 1,500, 241,150 becomes 240,000.
  if (n < 100) return String(Math.max(10, Math.round(n / 10) * 10));
  const step = 10 ** (Math.floor(Math.log10(n)) - 1);
  return (Math.round(n / step) * step).toLocaleString("en-US");
}

function wrapCommand(cmd) {
  return cmd.replace(/ (--[a-z])/g, (m, flag) => " \\\n  " + flag).replace("aiperf profile \\\n  ", "aiperf profile ");
}

async function readPrompts(e) {
  const f = e.target.files[0];
  setup.error = "";
  setup.ownNote = "";
  if (!f) return;
  try {
    if (f.size > 1_300_000) throw new Error("The file is larger than 1.3 MB.");
    const found = parsePromptFile(await f.text());
    if (!found.length) throw new Error("The file holds no prompts.");
    const long = found.findIndex((t) => t.length > MAX_PROMPT_CHARS);
    if (long >= 0) throw new Error(`Prompt ${long + 1} in the file is longer than ${MAX_PROMPT_CHARS.toLocaleString("en-US")} characters.`);
    const kept = filledPrompts();
    const room = MAX_PROMPTS - kept.length;
    setup.items = kept.concat(found.slice(0, room));
    setup.ownNote = found.length > room
      ? `${f.name} holds ${found.length} prompts. We added the first ${room}, because a run takes up to ${MAX_PROMPTS}.`
      : `Added ${found.length} prompt${found.length === 1 ? "" : "s"} from ${f.name}. Check them below; you can still change them.`;
  } catch (err) {
    setup.error = esc(err.message);
  }
  e.target.value = "";
  renderSetupKeepKey();
}

async function submitRun(e) {
  e.preventDefault();
  const keyInput = document.getElementById("key");
  const apiKey = keyInput.value.trim();
  const sc = scenarioOf(setup.scenario);
  setup.error = "";
  if (!apiKey) { setup.error = "Enter your Infercom API key."; setup.focus = "key"; }
  else if (sc.needs_file && !filledPrompts().length) { setup.error = "Type at least one prompt, or load them from a file."; setup.focus = "prompt"; }
  if (setup.error) { renderSetupKeepKey(); return; }

  setup.busy = true;
  renderSetupKeepKey();
  try {
    const job = await api("/api/runs", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ scenario: sc.key, model: setup.model, api_key: apiKey, prompts: sc.needs_file ? filledPrompts().map((t) => JSON.stringify({ prompt: t })).join("\n") : null }),
    });
    sessionStorage.setItem("ctl:" + job.id, job.control);
    try { sessionStorage.setItem(KEY_STORE, apiKey); } catch { /* storage off: paste again next time */ }
    setup.busy = false;
    setup.items = [""]; setup.ownNote = "";
    go("/r/" + job.id);
  } catch (err) {
    setup.busy = false;
    setup.error = esc(err.message);
    if (err.status === 409 && err.detail && err.detail.id) {
      setup.error += ` <a href="/r/${esc(err.detail.id)}" data-nav>Open your run</a>.`;
    }
    renderSetupKeepKey();
  }
}

// -- a run ------------------------------------------------------------------

async function showRun(id) {
  let view;
  try {
    view = await api("/api/runs/" + encodeURIComponent(id));
  } catch (err) {
    if (err.status === 404) {
      app.innerHTML = `<section class="hero"><h1>Result <span class="accent">not found</span></h1>
        <p class="lead">${esc(err.message)}</p>
        <div class="actions"><a class="btn primary n-btn" href="/" data-nav>Run a test</a></div></section>`;
      return;
    }
    // A network hiccup: try again.
    pollTimer = setTimeout(() => showRun(id), 3000);
    return;
  }
  await loadMeta().catch(() => null);
  document.title = `${view.scenario_name}: ${view.model} - Infercom benchmark`;
  if (view.state !== "running") stopTicker();
  if (view.state === "queued") renderQueued(view);
  else if (view.state === "running") renderRunning(view);
  else if (view.state === "done" && view.result && view.result.status === "done") renderResult(view.result);
  else renderEnded(view);
  // A rejected key will not work next time either.
  if (view.error === "The API key was not accepted (HTTP 401)." || (view.result && view.result.error === "The API key was not accepted (HTTP 401).")) forgetKey();
  if (view.state === "queued" || view.state === "running") {
    pollTimer = setTimeout(() => showRun(id), view.state === "queued" ? 2000 : 1500);
  }
}

function runTags(view) {
  return `<div class="tags"><span>${esc(view.scenario_name)}</span><span class="mono">${esc(view.model)}</span>${chip(view.eu)}</div>`;
}

function stopButton(view, label, text) {
  const control = sessionStorage.getItem("ctl:" + view.id);
  if (!control) return "";
  return `<div class="actions"><button type="button" class="btn ghost n-btn" id="stop">${label}</button><span>${text}</span></div>`;
}

function bindStop(view) {
  const button = document.getElementById("stop");
  if (!button) return;
  button.addEventListener("click", async () => {
    button.disabled = true;
    button.textContent = "Stopping...";
    try {
      await api(`/api/runs/${encodeURIComponent(view.id)}/stop`, {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ control: sessionStorage.getItem("ctl:" + view.id) }),
      });
    } catch { /* the next poll shows the state */ }
    clearTimeout(pollTimer);
    showRun(view.id);
  });
}

function renderQueued(view) {
  const ahead = view.ahead || 0;
  const line = ahead === 0
    ? "Your run starts in a moment."
    : `${ahead} run${ahead === 1 ? " is" : "s are"} ahead of you. Your run starts in about ${duration(view.starts_in_s || 5)}.`;
  app.innerHTML = `
    <section class="hero tight">
      ${runTags(view)}
      <h1>Waiting <span class="accent">in line</span></h1>
      <p class="lead">${esc(line)} We run one test at a time per slot, so that runs do not slow each other down.</p>
    </section>
    <div class="ruler" aria-hidden="true"></div>
    <div class="wait">
      <div><p class="kicker" style="margin-bottom:14px">Runs ahead of you</p><p class="mono" style="margin:0;font-size:clamp(38px,4.2vw,60px);font-weight:500;letter-spacing:-.05em;line-height:1">${ahead}</p></div>
      <div><p class="kicker" style="margin-bottom:14px">Expected start</p><p class="mono" style="margin:0;font-size:clamp(38px,4.2vw,60px);font-weight:500;letter-spacing:-.05em;line-height:1">${ahead === 0 ? "now" : "~" + duration(view.starts_in_s || 5).replace(" seconds", " s").replace(" minutes", " min").replace(" minute", " min")}</p></div>
    </div>
    <p class="note">Keep this page open until your run starts. After that you can leave: the run continues on our server, and the result stays at <a href="/r/${esc(view.id)}" class="mono">${esc(resultLink(view.id))}</a>.</p>
    ${stopButton(view, "Leave the line", "Your run is removed from the line. Nothing is sent on your account.")}`;
  bindStop(view);
}

function allRows(view) {
  const rows = [];
  for (const step of view.done_steps || []) for (const r of step.requests) rows.push({ ...r, step: step.label });
  for (const r of view.rows || []) rows.push({ ...r, step: view.step });
  return rows;
}

// The running view is drawn once and then updated in place: a full redraw on every
// poll would restart the busy animation and lose the visitor's scroll position.
let tickTimer = null;
let runStarted = 0;

function clockText(ms) {
  const s = Math.max(0, Math.floor(ms / 1000));
  return s < 60 ? `${s} s` : `${Math.floor(s / 60)} min ${String(s % 60).padStart(2, "0")} s`;
}

function renderRunning(view) {
  const total = view.total || 0;
  const done = Math.min(view.done || 0, total);
  const rows = allRows(view);
  const multi = (view.done_steps || []).length > 0 || view.scenario === "long-context";
  const pct = total ? (100 * done) / total : 0;
  // aiperf needs about 10 s to start, for every step: nothing visible happens then.
  const starting = !(view.rows || []).length && done < (total || 1);
  const status = starting
    ? ((view.done_steps || []).length
        ? "Starting the next input length: aiperf restarts for each one, about 10 seconds."
        : "Starting aiperf, the measuring engine. This takes about 10 seconds.")
    : done < total ? `Request ${rows.length + 1} of ${total} is running.` : "Finishing the run.";
  const hint = view.scenario === "quick-check" ? "2 warm-up, then 8 measured" : esc(view.step || "");

  if (!document.getElementById("run-" + view.id)) {
    app.innerHTML = `
    <div id="run-${esc(view.id)}">
    <section class="hero tight">
      ${runTags(view)}
      <h1>Running <span class="accent">${esc(view.scenario_name.toLowerCase())}</span></h1>
      <p class="lead">You can leave this page. The run continues on our server, and the result stays at <a href="/r/${esc(view.id)}" class="mono">${esc(resultLink(view.id))}</a></p>
    </section>
    <div class="progress" id="rv-bar" role="progressbar" aria-label="Requests completed" aria-valuemin="0">
      <div class="row"><span class="count" id="rv-count"></span><span class="muted" style="font-size:15px" id="rv-hint"></span></div>
      <div class="bar"><div class="ruler" aria-hidden="true"></div><div class="fill" id="rv-fill" aria-hidden="true"></div><div class="busy" id="rv-busy" aria-hidden="true"></div></div>
      <div class="row status"><span id="rv-status" role="status"></span><span class="mono muted" id="rv-clock"></span></div>
    </div>
    <div class="tablewrap" style="margin-top:40px">
      <table class="t" style="min-width:640px">
        <thead id="rv-head"></thead>
        <tbody id="rv-body"></tbody>
      </table>
    </div>
    ${stopButton(view, "Stop the run", "Stop sends no new requests. A request already sent finishes on the server and counts on your account.")}
    </div>`;
    bindStop(view);
  }
  const bar = document.getElementById("rv-bar");
  bar.setAttribute("aria-valuemax", String(total));
  bar.setAttribute("aria-valuenow", String(done));
  document.getElementById("rv-count").innerHTML = `${done} <span class="muted">of ${total || "..."} requests</span>`;
  document.getElementById("rv-hint").innerHTML = hint;
  document.getElementById("rv-fill").style.width = pct + "%";
  document.getElementById("rv-busy").classList.toggle("on", starting);
  const statusEl = document.getElementById("rv-status");
  if (statusEl.textContent !== status) statusEl.textContent = status;
  document.getElementById("rv-head").innerHTML = `<tr><th scope="col">Request</th>${multi ? '<th scope="col">Input</th>' : ""}<th scope="col">Phase</th><th scope="col">TTFT, client</th><th scope="col">TTFT, server</th><th scope="col">Tokens/s</th><th scope="col">Status</th></tr>`;
  document.getElementById("rv-body").innerHTML = rows.map((r, i) => progressRow(r, i + 1, multi)).join("")
    + (done < total ? `<tr class="dim"><th scope="row" class="num">${rows.length + 1}</th>${multi ? `<td>${esc(view.step || "")}</td>` : ""}<td>-</td><td>-</td><td>-</td><td>-</td><td>${starting ? "Starting" : "Running"}</td></tr>` : "");

  // A clock that moves every second, between the polls.
  const started = Date.now() - (view.elapsed_s || 0) * 1000;
  if (!runStarted || Math.abs(started - runStarted) > 2500) runStarted = started;
  const clock = document.getElementById("rv-clock");
  const tick = () => { clock.textContent = "Running for " + clockText(Date.now() - runStarted); };
  tick();
  if (!tickTimer) tickTimer = setInterval(() => { if (document.getElementById("rv-clock")) tick(); else stopTicker(); }, 1000);
}

function stopTicker() {
  clearInterval(tickTimer);
  tickTimer = null;
  runStarted = 0;
}

// A value cell: measured values in orange, a missing value as a grey dash.
function valueCell(text, measuredValue) {
  if (text === "-") return '<td class="num muted">-</td>';
  return `<td class="num${measuredValue ? " client" : ""}">${text}</td>`;
}

// ended: the run is over, so server values that did not come will not come.
function progressRow(r, n, multi, ended = false) {
  const warm = r.phase === "warmup";
  const cls = warm ? ' class="dim"' : "";
  const server = r.error ? "-" : r.server.reported ? dash(secs(r.server.ttft_ms)) : ended ? "-" : null;
  return `<tr${cls}><th scope="row" class="num">${n}</th>${multi ? `<td>${esc(r.step || "")}</td>` : ""}
    <td>${warm ? "Warm-up" : "Measured"}</td>
    ${valueCell(r.error ? "-" : dash(secs(r.ttft_ms)), !warm)}
    ${server === null ? '<td class="num"><span class="muted">at the end</span></td>' : valueCell(server, false)}
    ${valueCell(r.error ? "-" : dash(int(r.tps)), !warm)}
    <td>${r.error ? esc(r.error) : warm ? "Not counted" : "Done"}</td></tr>`;
}

function renderEnded(view) {
  const stopped = view.state === "stopped";
  const result = view.result;
  const why = view.error || (result && result.error) || "";
  if (why.startsWith("The API key was not accepted")) {
    app.innerHTML = `
    <section class="hero tight">
      ${runTags(view)}
      <h1>Your API key was <span class="accent">not accepted</span></h1>
      <p class="lead">The API answered HTTP 401 to the first request, so we stopped the run at once. A rejected request uses no tokens. Check the key in the Infercom Cloud portal, then paste it again.</p>
      <div class="actions"><a class="btn primary n-btn" href="/" data-nav data-focus="key">Enter your key again</a><a class="btn ghost n-btn" href="https://cloud.infercom.ai">Open the Infercom Cloud portal</a></div>
    </section>`;
    app.querySelector("[data-focus]").addEventListener("click", () => { setup.focus = "key"; });
    return;
  }
  if (why.startsWith("Your account reached a rate limit")) {
    app.innerHTML = `
    <section class="hero tight">
      ${runTags(view)}
      <h1>Your account reached a <span class="accent">rate limit</span></h1>
      <p class="lead">The API answered HTTP 429: this test needs more requests than your account's tier allows on this model, per minute or per day. We stopped the run. Rejected requests use no tokens.</p>
      <p class="lead">Higher tiers have higher limits and are served first on shared capacity. Or choose a model with more room for your tier, or try again later.</p>
      <div class="actions"><a class="btn primary n-btn" href="https://cloud.infercom.ai/plans/pricing" target="_blank" rel="noopener">Compare the plans</a><a class="btn ghost n-btn" href="/" data-nav>Choose another model</a></div>
    </section>`;
    return;
  }
  const rows = result ? result.steps.flatMap((s) => s.requests.map((r) => ({ ...r, step: s.label }))) : [];
  const multi = result && result.steps.length > 1;
  app.innerHTML = `
    <section class="hero tight">
      ${runTags(view)}
      <h1>${stopped ? 'Run <span class="accent">stopped</span>' : 'The run <span class="accent">failed</span>'}</h1>
      <p class="lead">${esc(view.error || (result && result.error) || "The run ended without a result.")}</p>
    </section>
    ${rows.length ? `
    <div class="tablewrap">
      <table class="t" style="min-width:640px">
        <thead><tr><th scope="col">Request</th>${multi ? '<th scope="col">Input</th>' : ""}<th scope="col">Phase</th><th scope="col">TTFT, client</th><th scope="col">TTFT, server</th><th scope="col">Tokens/s</th><th scope="col">Status</th></tr></thead>
        <tbody>${rows.map((r, i) => progressRow(r, i + 1, multi, true)).join("")}</tbody>
      </table>
    </div>` : ""}
    <p class="note">This result is not saved. Only completed runs get a permanent link.</p>
    <div class="closing"><p></p><a class="btn primary n-btn" href="/" data-nav>Run another test</a></div>`;
}

// -- results ----------------------------------------------------------------

function renderResult(r) {
  const head = resultHead(r);
  let body = "";
  if (r.scenario === "long-context") body = longContextBody(r);
  else if (r.scenario === "prompt-caching") body = cachingBody(r);
  else body = basicBody(r);
  app.innerHTML = head + body + methodAndCommand(r) + `
    <div class="closing">
      <p>Indicative only, subject to change with model and platform updates.</p>
      <a class="btn primary n-btn" href="/" data-nav>Run another test</a>
    </div>`;
  const copy = document.getElementById("copy-link");
  copy.addEventListener("click", async () => {
    try {
      await navigator.clipboard.writeText(`${location.origin}/r/${r.id}`);
      copy.textContent = "Link copied";
    } catch {
      copy.textContent = "Copy the address above";
    }
  });
  app.querySelectorAll(".plot").forEach(bindChart);
}

function measured(r, stepIndex = 0) {
  return (r.steps[stepIndex] ? r.steps[stepIndex].requests : []).filter((x) => x.phase !== "warmup" && !x.error);
}

function conditions(r) {
  const s = r.summary;
  const client = `client: ${r.client || "benchmark server"}`;
  const at = when(r.created_at);
  if (r.scenario === "quick-check") {
    const warm = r.steps[0].requests.filter((x) => x.phase === "warmup").length;
    return `${at} - ${s.requests} measured requests after ${warm} warm-up - 1,000 in / 500 out tokens - one user at a time - ${client}`;
  }
  if (r.scenario === "long-context") {
    const skipped = r.steps.length < 3 ? " - longer inputs skipped: they do not fit the model's context" : "";
    return `${at} - 2 requests per input length - 200 out tokens - one user at a time${skipped} - ${client}`;
  }
  if (r.scenario === "prompt-caching") {
    return `${at} - ${s.requests} requests, one at a time - the same long start, then a different short question - ${int(s.input_tokens)} input tokens per request - start unique to this run - ${client}`;
  }
  return `${at} - ${s.requests} of your prompts, one at a time - up to 500 out tokens - ${client}`;
}

function resultHead(r) {
  return `
    <section class="hero tight top-row">
      <div>
        <div class="tags"><span>${esc(r.scenario_name)} result</span>${chip(r.eu)}</div>
        <h1>${esc(r.scenario_name)}: <span class="accent">${esc(r.model)}</span></h1>
        <p class="conditions">${esc(conditions(r))}</p>
      </div>
      <div class="linkbox">
        <button type="button" class="btn ghost n-btn" id="copy-link">Copy link</button>
        <span class="mono">${esc(resultLink(r.id))}</span>
      </div>
    </section>
    <div class="ruler" aria-hidden="true"></div>`;
}

function tile(label, value, sub, server, cls = "client") {
  const word = value === "not reported" || value === "none";
  return `<div>
    <p class="k">${esc(label)}</p>
    <p class="v ${word ? "word" : cls}">${esc(value)}</p>
    <p class="sub">${esc(sub)}</p>
    ${server !== undefined ? `<p class="srv">${esc(server)} <span>reported by the server</span></p>` : ""}
  </div>`;
}

const LEGEND_NOTE = `<p class="note"><span class="client">Orange</span>: measured by aiperf on the client, network included. White: reported by the server in each API response. The difference is the time between our client and the model server: Infercom\'s API gateway, the forwarding to the processing region for models outside the EU, and any wait before the model starts. Network transfer is a small part.</p>`;

const median = (values) => {
  const v = values.filter(isNum).sort((a, b) => a - b);
  if (!v.length) return null;
  const m = Math.floor(v.length / 2);
  return v.length % 2 ? v[m] : (v[m - 1] + v[m]) / 2;
};

// Start times sometimes fall into two clear groups (for example 0.2 s and 1.1 s).
// A single median then lies between them, at a time no request had, so the page
// shows both groups. A split counts when each group holds at least 2 requests and
// a quarter of them, and the slow group starts at least 0.3 s and twice as late.
function ttftGroups(rows) {
  const v = rows.filter((x) => isNum(x.ttft_ms)).sort((a, b) => a.ttft_ms - b.ttft_ms);
  const minSize = Math.max(2, Math.ceil(v.length / 4));
  let best = null;
  for (let i = minSize; i <= v.length - minSize; i++) {
    const lo = v[i - 1].ttft_ms, hi = v[i].ttft_ms;
    if (hi - lo >= 300 && hi >= 2 * lo && (!best || hi - lo > best.gap)) best = { i, gap: hi - lo };
  }
  if (!best) return null;
  // The total time per request follows the same split: the slow start adds to it.
  const group = (part) => ({
    n: part.length,
    client: median(part.map((x) => x.ttft_ms)),
    server: median(part.map((x) => x.server.ttft_ms)),
    total: median(part.map((x) => x.latency_ms)),
    serverTotal: median(part.map((x) => x.server.latency_ms)),
  });
  return { total: v.length, fast: group(v.slice(0, best.i)), slow: group(v.slice(best.i)) };
}

function groupsTile(g, label, client, server, sub) {
  const srv = isNum(g.fast[server]) && isNum(g.slow[server]) ? `${secs(g.fast[server])} and ${secs(g.slow[server])}` : "not reported";
  return `<div>
    <p class="k">${esc(label)}</p>
    <p class="v client split"><span>${secs(g.fast[client])}<small>${g.fast.n} of ${g.total}</small></span><span>${secs(g.slow[client])}<small>${g.slow.n} of ${g.total}</small></span></p>
    <p class="sub">${esc(sub)}</p>
    <p class="srv">${esc(srv)} <span>reported by the server</span></p>
  </div>`;
}

function groupsNote(g) {
  const reported = isNum(g.fast.server) && isNum(g.slow.server);
  const serverNote = !reported ? ""
    : g.slow.server >= 2 * g.fast.server ? " The server counted this wait in its own value as well."
    : " The server values did not split: the wait came before the server started its clock.";
  return `<p class="note">The start times fall into two groups: ${g.fast.n} of ${g.total} requests started after about ${secs(g.fast.client)}, ${g.slow.n} of ${g.total} after about ${secs(g.slow.client)}. We show both groups, because one median would lie between them, at a time no request had. The slower requests waited until the chips were free. On shared capacity this depends on what other users run at that moment, and on the priority of your account's tier: higher tiers are served first (<a href="https://cloud.infercom.ai/plans/pricing" target="_blank" rel="noopener">compare the plans</a>).${serverNote}</p>`;
}

function basicBody(r) {
  const s = r.summary;
  const rows = measured(r);
  const groups = ttftGroups(rows);
  return `
    <section aria-label="Headline numbers" class="headline">
      ${groups ? groupsTile(groups, "Time to first token, two groups", "client", "server", "median of each group - client, network included") : tile("Time to first token, median", secs(s.ttft_ms), `p90 ${secs(s.ttft_p90_ms)} - client, network included`, secs(s.server_ttft_ms))}
      ${tile("Output speed for one user, median", tps(s.tps), "after the first token - client", tps(s.server_tps))}
      ${groups ? groupsTile(groups, "Total time per request, same groups", "total", "serverTotal", `up to ${int(s.output_tokens)} output tokens - client`) : tile("Total time per request, median", secs(s.latency_ms), `${int(s.output_tokens)} output tokens - client`, secs(s.server_latency_ms))}
    </section>
    ${groups ? groupsNote(groups) : ""}
    ${LEGEND_NOTE}
    ${chart("Time to first token, per request", rows.map((x) => ({
      label: String(x.n), client: x.ttft_ms, server: x.server.ttft_ms,
      tip: `Request ${x.n} - client ${secs(x.ttft_ms)} - server ${secs(x.server.ttft_ms)} - ${int(x.output_tokens)} output tokens`,
    })), true)}
    <section aria-labelledby="every" style="margin-top:56px">
      <h2 id="every" class="section">Every request</h2>
      <div class="tablewrap"><table class="t" style="min-width:720px">
        <thead><tr><th scope="col">Request</th><th scope="col">TTFT, client</th><th scope="col">TTFT, server</th><th scope="col">Tokens/s, client</th><th scope="col">Tokens/s, server</th><th scope="col">Total, client</th><th scope="col">In / out tokens</th></tr></thead>
        <tbody>${r.steps[0].requests.map(requestRow).join("")}</tbody>
      </table></div>
    </section>`;
}

function requestRow(x) {
  const warm = x.phase === "warmup";
  if (x.error) return `<tr class="dim"><th scope="row" class="num">${x.n}</th><td colspan="6">${esc(x.error)}</td></tr>`;
  return `<tr${warm ? ' class="dim"' : ""}><th scope="row" class="num">${x.n}${warm ? " <span class=\"muted\">warm-up</span>" : ""}</th>
    ${valueCell(dash(secs(x.ttft_ms)), !warm)}${valueCell(dash(secs(x.server.ttft_ms)), false)}
    ${valueCell(dash(int(x.tps)), !warm)}${valueCell(dash(int(x.server.tps)), false)}
    ${valueCell(dash(secs(x.latency_ms)), !warm)}<td class="num">${int(x.input_tokens)} / ${int(x.output_tokens)}</td></tr>`;
}

function longContextBody(r) {
  const steps = r.summary.steps || [];
  return `
    <section aria-label="Headline numbers" class="headline">
      ${steps.map((s) => `<div>
        <p class="k">${esc(s.label)}</p>
        <p class="v ${isNum(s.ttft_ms) ? "client" : "word"}">${esc(secs(s.ttft_ms))}</p>
        <p class="sub">time to first token, median - client</p>
        <p class="srv">${esc(secs(s.server_ttft_ms))} <span>reported by the server</span></p>
        <p class="sub" style="margin-top:14px"><span class="calc">${esc(int(s.prefill_tps))}</span> input tokens/s before the first token - calculated, client${isNum(s.server_prefill_tps) ? ` - ${esc(int(s.server_prefill_tps))} from the server values` : ""}</p>
      </div>`).join("")}
    </section>
    <p class="note"><span class="client">Orange</span>: measured by aiperf on the client, network included. White: reported by the server. <span class="calc">Green</span>: calculated from the measured values (input tokens / time to first token). The difference is the time between our client and the model server: Infercom\'s API gateway, the forwarding to the processing region for models outside the EU, and any wait before the model starts. Network transfer is a small part.</p>
    ${chart("Time to first token, by input length", steps.map((s) => ({
      label: s.isl >= 1000 ? Math.round(s.isl / 1000) + "k" : String(s.isl), client: s.ttft_ms, server: s.server_ttft_ms,
      tip: `${s.label} - client ${secs(s.ttft_ms)} - server ${secs(s.server_ttft_ms)} - ${int(s.input_tokens)} input tokens counted by the server`,
    })), true)}
    <section aria-labelledby="every" style="margin-top:56px">
      <h2 id="every" class="section">Every request</h2>
      <div class="tablewrap"><table class="t" style="min-width:720px">
        <thead><tr><th scope="col">Input</th><th scope="col">TTFT, client</th><th scope="col">TTFT, server</th><th scope="col">Tokens/s, client</th><th scope="col">Total, client</th><th scope="col">In / out tokens</th></tr></thead>
        <tbody>${r.steps.flatMap((st) => st.requests.map((x) => x.error
          ? `<tr class="dim"><th scope="row">${esc(st.label)}</th><td colspan="5">${esc(x.error)}</td></tr>`
          : `<tr><th scope="row">${esc(st.label)}</th><td class="num client">${dash(secs(x.ttft_ms))}</td><td class="num">${dash(secs(x.server.ttft_ms))}</td><td class="num client">${dash(int(x.tps))}</td><td class="num client">${dash(secs(x.latency_ms))}</td><td class="num">${int(x.input_tokens)} / ${int(x.output_tokens)}</td></tr>`)).join("")}</tbody>
      </table></div>
    </section>`;
}

function cacheState(x, i) {
  const cached = x.server.cached_tokens;
  if (i === 0) return "cold";
  if (cached === null || cached === undefined) return "-";
  return cached > 0 ? "hit" : "miss";
}

function cachingBody(r) {
  const s = r.summary;
  const rows = measured(r);
  const active = s.status === "active";
  const statusChip = active ? "Prompt caching active"
    : s.status === "inactive" ? "Prompt caching not active on this model today" : "Prompt caching not reported by this model";
  const share = active || s.status === "inactive" ? (isNum(s.cached_share) ? Math.round(s.cached_share * 100) + "%" : "0%") : "not reported";
  const shareSub = active ? `of all input tokens - hits on ${s.hits} of ${s.requests}, first at request ${s.first_hit}`
    : s.status === "inactive" ? "the model reports cached tokens, all 0" : "the model returns no cached_tokens field";
  const gain = isNum(s.gain) ? s.gain.toFixed(1) + "x" : "none";
  const note = active
    ? ["Why early requests can miss", "Each serving instance keeps its own cache. A new prompt start is computed once on every instance that receives it. After that, the instance reads it from the cache. A longer run, or an application that sends the same start often, sees more hits. The cache works in blocks of 4,096 tokens."]
    : ["What this result means", "This model does not cache prompts today, so every request computes its full prompt. We show the result as it is. When the model gets prompt caching, the next run of this test shows it."];
  return `
    <section aria-label="Headline numbers" class="headline">
      ${tile("First request (cold)", secs(s.cold_ttft_ms), "time to first token - client", secs(s.cold_server_ttft_ms))}
      ${tile(s.warm_basis === "hits" ? "Requests read from cache" : "Repeated requests", secs(s.warm_ttft_ms), "median time to first token - client", secs(s.warm_server_ttft_ms))}
      ${tile("Faster start", gain, `calculated: cold / cached, client${isNum(s.server_gain) ? ` - ${s.server_gain.toFixed(1)}x from the server values` : ""}`, undefined, "calc")}
      <div>
        <p class="k">Input read from cache</p>
        <p class="v ${share === "not reported" ? "word" : ""}">${esc(share)}</p>
        <p class="sub">${esc(shareSub)}</p>
      </div>
    </section>
    <p class="note"><span class="client">Orange</span>: measured by aiperf on the client. <span class="calc">Green</span>: calculated from the measured values. White: reported by the server (cached_tokens in each API response). <span class="chip n-chip" style="margin-left:4px">${esc(statusChip)}</span></p>
    ${chart("Time to first token, per request", rows.map((x, i) => ({
      label: String(x.n), sub: cacheState(x, i), hit: cacheState(x, i) === "hit", client: x.ttft_ms, server: x.server.ttft_ms,
      tip: `Request ${x.n} - client ${secs(x.ttft_ms)} - server ${secs(x.server.ttft_ms)} - ${
        cacheState(x, i) === "hit" ? int(x.server.cached_tokens) + " tokens read from cache"
        : cacheState(x, i) === "cold" ? "first request" : cacheState(x, i) === "miss" ? "cache miss on this serving instance" : "cached tokens not reported"}`,
    })), true)}
    <section class="block n-block"><h2>${esc(note[0])}</h2><p>${esc(note[1])}</p></section>
    <section aria-labelledby="every" style="margin-top:56px">
      <h2 id="every" class="section">Every request</h2>
      <div class="tablewrap"><table class="t" style="min-width:680px">
        <thead><tr><th scope="col">Request</th><th scope="col">TTFT, client</th><th scope="col">TTFT, server</th><th scope="col">Cached tokens, server</th><th scope="col">Input tokens, server</th><th scope="col">Cache</th></tr></thead>
        <tbody>${rows.map((x, i) => `<tr><th scope="row" class="num">${x.n}</th><td class="num client">${dash(secs(x.ttft_ms))}</td><td class="num">${dash(secs(x.server.ttft_ms))}</td><td class="num">${x.server.cached_tokens === null || x.server.cached_tokens === undefined ? "-" : int(x.server.cached_tokens)}</td><td class="num">${int(x.server.prompt_tokens)}</td><td>${cacheState(x, i)}</td></tr>`).join("")}</tbody>
      </table></div>
    </section>`;
}

function methodAndCommand(r) {
  const prompts = {
    "quick-check": "Synthetic text, unique per request, so no cache helps",
    "long-context": "Synthetic text, unique per request, so no cache helps",
    "prompt-caching": "A long start unique to this run, sent again in every request, then a different short question",
    "own-prompts": "The visitor's own prompts. They were not stored",
  }[r.scenario];
  const host = (() => { try { return new URL(r.base_url).host; } catch { return r.base_url; } })();
  const file = r.scenario === "own-prompts" ? " \\\n  --file my-prompts.jsonl" : "";
  return `
    <div class="cols">
      <section aria-labelledby="yourself">
        <h2 id="yourself" class="section" style="margin:0">Run it yourself</h2>
        <p class="help" style="margin:0">The exact command behind this result. Your key stays on your machine.</p>
        <pre class="code n-code">${esc(`pip install "git+${REPO_URL}@v${r.bench_version}"\nexport INFERCOM_API_KEY=...\ninfercom-bench run ${r.scenario} \\\n  --model ${r.model}${file}`)}</pre>
        <p class="small-note" style="margin-top:8px">Underneath, this is aiperf:</p>
        <pre class="code dim n-code">${esc((r.commands || []).map(wrapCommand).join("\n\n"))}</pre>
      </section>
      <section aria-labelledby="method">
        <h2 id="method" class="section" style="margin:0">Method and conditions</h2>
        <dl class="method">
          <dt>Engine</dt><dd class="mono">aiperf ${esc(r.aiperf_version)}</dd>
          <dt>Scenario</dt><dd class="mono">${esc(r.scenario)}, infercom-bench ${esc(r.bench_version)}</dd>
          <dt>Endpoint</dt><dd class="mono">${esc(host)}/v1/chat/completions</dd>
          <dt>Prompts</dt><dd>${esc(prompts)}</dd>
          <dt>Token counts</dt><dd>From the server's usage fields</dd>
          <dt>Reasoning</dt><dd>Model default. Reasoning tokens count as output</dd>
          <dt>Run time</dt><dd class="mono">${esc(r.duration_s)} s</dd>
        </dl>
      </section>
    </div>`;
}

// -- chart --------------------------------------------------------------------

// The lowest round top above the highest value, with 3 or 4 grid steps:
// 3.08 s gets a 4 s top (4 x 1 s), not 6 s.
function niceTop(max) {
  if (!isNum(max) || max <= 0) return { top: 1, step: 1 / 3, steps: 3 };
  let best = null;
  for (const steps of [3, 4]) {
    const raw = max / steps;
    const mag = Math.pow(10, Math.floor(Math.log10(raw)));
    const step = [1, 2, 2.5, 5, 10].map((m) => m * mag).find((v) => v >= raw);
    if (!best || step * steps < best.top) best = { top: step * steps, step, steps };
  }
  return best;
}

function chart(title, bars, withServer) {
  const values = bars.flatMap((b) => [b.client, b.server]).filter(isNum).map((v) => v / 1000);
  const { top, step, steps } = niceTop(Math.max(...values, 0));
  const digits = step < 0.1 ? 2 : step < 1 ? (Number.isInteger(step * 10) ? 1 : 2) : Number.isInteger(step) ? 0 : 1;
  const grid = Array.from({ length: steps + 1 }, (_, i) => steps - i).map((k) =>
    `<div class="grid${k === 0 ? " base" : ""}" style="bottom:${(k / steps) * 100}%" aria-hidden="true"><span>${(k * step).toFixed(k === 0 ? 0 : digits)} s</span></div>`).join("");
  const pct = (ms) => (isNum(ms) ? Math.min(100, (ms / 1000 / top) * 100) : 0);
  const defaultTip = "Point at a bar to see its values.";
  return `
    <figure class="chart">
      <figcaption>
        <span class="title">${esc(title)}</span>
        <span class="legend"><span><span class="sw-client" aria-hidden="true"></span>Client, measured</span>${withServer ? '<span><span class="sw-server" aria-hidden="true"></span>Server, reported</span>' : ""}</span>
      </figcaption>
      <div class="plot" data-default="${esc(defaultTip)}">
        ${grid}
        <div class="float" aria-hidden="true" hidden></div>
        <div class="bars">
          ${bars.map((b, i) => `<button type="button" data-i="${i}" data-h="${pct(b.client).toFixed(1)}" data-tip="${esc(b.tip)}" aria-label="${esc(b.tip)}">
            <span class="b" style="height:${pct(b.client).toFixed(1)}%"></span>
            ${withServer && isNum(b.server) ? `<span class="s" style="bottom:${pct(b.server).toFixed(1)}%"></span>` : ""}
          </button>`).join("")}
        </div>
      </div>
      <div class="axis">
        <div class="ruler" aria-hidden="true"></div>
        <div class="ticks">${bars.map((b) => `<span><span>${esc(b.label)}</span>${b.sub !== undefined ? `<span class="${b.hit ? "hit" : ""}">${esc(b.sub)}</span>` : ""}</span>`).join("")}</div>
        ${bars.some((b) => b.sub !== undefined) ? '<p class="subkey"><span class="mark hit" aria-hidden="true"></span>read from cache <span class="mark" aria-hidden="true"></span>computed</p>' : ""}
        <p class="tip">${esc(defaultTip)}</p>
      </div>
    </figure>`;
}

// The values show in a box just above the bar, where the visitor looks.
function bindChart(plot) {
  const float = plot.querySelector(".float");
  const reset = () => { float.hidden = true; };
  plot.querySelectorAll("button[data-tip]").forEach((b) => {
    const show = () => {
      float.textContent = b.dataset.tip;
      float.hidden = false;
      const center = b.offsetLeft + b.offsetWidth / 2;
      // Keep the box inside the plot at both ends.
      const half = float.offsetWidth / 2;
      const left = Math.max(half, Math.min(plot.clientWidth - half, center));
      float.style.left = left + "px";
      float.style.bottom = `calc(${b.dataset.h}% + 10px)`;
    };
    b.addEventListener("mouseenter", show);
    b.addEventListener("focus", show);
    b.addEventListener("mouseleave", reset);
    b.addEventListener("blur", reset);
  });
}

route();
