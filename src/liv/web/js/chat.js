// Built-in Agent Chat panel for the Liv editor.
// Talks to /api/agent/{state,models,choose,send,cancel,reset,warm} and receives live updates over SSE (`event: agent`).
// The model and effort the panel picks are stored by the server (one choice per agent, shared by every tab).

function esc(s) {
  return String(s ?? "").replace(/[&<>"]/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));
}

function formatText(text) {
  // Minimal safe formatting: escape HTML, style `inline code`, preserve newlines via CSS white-space: pre-wrap
  return esc(text || "").replace(/`([^`\n]+)`/g, "<code>$1</code>");
}

export function initAgentChat({ post, onToggle, toast }) {
  const $ = (id) => document.getElementById(id);
  const panel = $("agent-panel");
  const btn = $("agent-btn");
  const dot = $("agent-dot");
  const select = $("agent-select");
  const optsRow = $("agent-opts");
  const modelSel = $("agent-model");
  const effortSel = $("agent-effort");
  const selChip = $("agent-sel");
  const cfgNote = $("agent-cfg-note");
  const list = $("agent-messages");
  const input = $("agent-input");
  const sendBtn = $("agent-send");
  const stopBtn = $("agent-stop");
  const newBtn = $("agent-new");
  const closeBtn = $("agent-close");

  if (!panel || !btn) {
    return { update() {}, toggle() {}, setSelection() {}, isOpen: () => false };
  }

  let state = {
    running: false,
    active_agent: "agy",
    default_agent: "agy",
    config_path: "~/.config/liv/agent.json",
    config_error: null,
    agents: [],
    messages: [],
  };
  let chosenAgent = null;
  let selectionText = "nothing selected";
  let loaded = false;
  let pending = null;                 // {agent, model, effort} sent to /api/agent/choose and not yet echoed back
  let choosing = Promise.resolve();   // that request: a send waits for it, then the stored choice applies
  const asked = new Set();            // agents whose CLI this page asked for its models

  function entryFor(name) {
    return (state.agents || []).find(a => a.name === name) || null;
  }

  function currentChoice(entry) {
    if (pending && entry && pending.agent === entry.name) return { model: pending.model, effort: pending.effort };
    const ch = (entry && entry.choice) || {};
    return { model: ch.model || "", effort: ch.effort || "" };
  }

  function effortsFor(entry, modelId) {
    if (!entry) return [];
    if (!modelId) return entry.default_efforts || [];
    const m = (entry.models || []).find(x => x.id === modelId);
    return m ? (m.efforts || []) : [];
  }

  function askModels(name) {
    if (!name || asked.has(name)) return;
    asked.add(name);
    fetch(`/api/agent/models?agent=${encodeURIComponent(name)}`, { cache: "no-store" })
      .then(r => (r.ok ? r.json() : null))
      .then(info => {
        if (!info) return;
        state.agents = (state.agents || []).map(a => (a.name === info.agent ? { ...a, ...info, name: a.name } : a));
        renderChoice();
      })
      .catch(() => asked.delete(name));
  }

  function option(value, text, title) {
    const opt = document.createElement("option");
    opt.value = value;
    opt.textContent = text;
    if (title) opt.title = title;
    return opt;
  }

  function renderChoice() {
    if (!optsRow || !modelSel || !effortSel) return;
    const entry = entryFor(chosenAgent);
    if (!entry || !entry.supports_selection) {
      optsRow.hidden = true;
      return;
    }
    optsRow.hidden = false;
    const ch = currentChoice(entry);
    const models = entry.models || [];
    const defName = entry.default_model_name || entry.default_model_label;
    const mKey = JSON.stringify([entry.name, defName, models.map(m => [m.id, m.label])]);
    if (modelSel.dataset.key !== mKey) {
      modelSel.dataset.key = mKey;
      modelSel.innerHTML = "";
      modelSel.appendChild(option("", `Default · ${defName || "CLI setting"}`,
        entry.default_model_label ? `Default: the profile's model, ${entry.default_model_label}` : "Default: no model passed, the CLI's own setting"));
      for (const m of models) modelSel.appendChild(option(m.id, m.label || m.id, m.id));
      if (ch.model && !models.some(m => m.id === ch.model)) modelSel.appendChild(option(ch.model, ch.model, ch.model));
    }
    if (modelSel.value !== ch.model) modelSel.value = ch.model;
    const efforts = effortsFor(entry, ch.model);
    const defEffort = ch.model ? "" : (entry.default_effort_label || "");
    const eKey = JSON.stringify([entry.name, ch.model, defEffort, efforts]);
    if (effortSel.dataset.key !== eKey) {
      effortSel.dataset.key = eKey;
      effortSel.innerHTML = "";
      effortSel.appendChild(option("", defEffort ? `Default · ${defEffort}` : "Default",
        defEffort ? `Default: the profile's level, ${defEffort}` : "Default: no level passed, the model's own"));
      for (const e of efforts) effortSel.appendChild(option(e, e));
    }
    effortSel.disabled = !!state.running || !efforts.length;
    modelSel.disabled = !!state.running;
    if (effortSel.value !== ch.effort) effortSel.value = efforts.includes(ch.effort) ? ch.effort : "";
    const src = entry.models_source ? ` · models from ${entry.models_source}` : "";
    const picked = (sel) => (sel.selectedOptions[0] && (sel.selectedOptions[0].title || sel.selectedOptions[0].textContent)) || "";
    modelSel.title = `Model: ${picked(modelSel)}${src}${entry.models_error ? ` (${entry.models_error})` : ""}`;
    effortSel.title = efforts.length ? `Effort: ${picked(effortSel) || "Default"}` : "Effort: this model takes no level";
  }

  function choose(model, effort) {
    const agent = chosenAgent;
    pending = { agent, model, effort };
    renderChoice();
    choosing = (async () => {
      const r = await post("/api/agent/choose", { agent, model: model || null, effort: effort || null });
      pending = null;
      if (!r.ok && toast) toast(r.error || "Could not set the model", "error");
      await fetchState();
    })();
    return choosing;
  }

  async function fetchState() {
    try {
      const r = await fetch("/api/agent/state", { cache: "no-store" });
      if (!r.ok) return;
      const data = await r.json();
      loaded = true;
      update(data);
    } catch {
      // ignore transient startup network error
    }
  }

  function renderAgents() {
    if (!select) return;
    const agents = state.agents || [];
    const currentVal = chosenAgent && agents.some(a => a.name === chosenAgent)
      ? chosenAgent
      : (state.active_agent || state.default_agent || "agy");
    chosenAgent = currentVal;
    const prevKey = select.dataset.key || "";
    const nextKey = JSON.stringify(agents.map(a => [a.name, a.label, a.available]));
    if (prevKey !== nextKey) {
      select.dataset.key = nextKey;
      select.innerHTML = "";
      for (const a of agents) {
        const opt = document.createElement("option");
        opt.value = a.name;
        const suffix = a.available ? "" : " (not found)";
        opt.textContent = `${a.label || a.name}${suffix}`;
        if (!a.available) opt.disabled = true;
        select.appendChild(opt);
      }
    }
    if (select.value !== currentVal) select.value = currentVal;
    if (cfgNote) {
      if (state.config_error) {
        cfgNote.textContent = `Config error: ${state.config_error}`;
        cfgNote.className = "agent-cfg is-err";
        cfgNote.hidden = false;
      } else {
        cfgNote.textContent = "";
        cfgNote.hidden = true;
      }
      select.title = `Agent CLI (configure in ${state.config_path || "~/.config/liv/agent.json"})`;
    }
    renderChoice();
  }

  function modelChip(m) {
    const model = m.cli_model || m.args_model || m.model || "";
    if (!model && !m.effort) return "";
    let text = model || "default model";
    const effort = m.args_effort || m.effort || "";
    if (effort && !text.endsWith(`-${effort}`)) text += ` · ${effort}`;
    const title = [
      `asked: model ${m.model || "Default"}, effort ${m.effort || "Default"}`,
      `passed: ${m.args_model ? `model ${m.args_model}` : "no model"}${m.args_effort ? `, effort ${m.args_effort}` : ""}`,
      m.cli_model ? `the CLI reported ${m.cli_model}` : "the CLI did not report its model",
      m.first_output_s != null ? `first output after ${m.first_output_s} s` : "",
    ].filter(Boolean).join(" · ");
    return `<span class="msg-model" title="${esc(title)}">${esc(text)}</span>`;
  }

  function renderMessages() {
    if (!list) return;
    const msgs = state.messages || [];
    const wasNearBottom = (list.scrollHeight - list.scrollTop - list.clientHeight) < 48;

    if (!msgs.length) {
      list.innerHTML =
        `<div class="agent-empty">` +
          `<p>Ask the agent to edit slides, styles, notes, or code-backed figures directly in this live editor. Changes are undoable with ⌘Z.</p>` +
          `<div class="agent-examples">` +
            `<button type="button" class="agent-ex" data-ex="Switch all captions on this slide to sans-serif">“Switch all captions on this slide to sans-serif”</button>` +
            `<button type="button" class="agent-ex" data-ex="Tighten this slide's title and check lint">“Tighten this slide's title and check lint”</button>` +
          `</div>` +
          `<p class="agent-hint">CLI config: <code>${esc(state.config_path || "~/.config/liv/agent.json")}</code></p>` +
        `</div>`;
      list.querySelectorAll(".agent-ex").forEach(b => {
        b.onclick = () => { if (input) { input.value = b.dataset.ex || ""; input.focus(); } };
      });
      return;
    }

    const html = msgs.map(m => {
      if (m.role === "user") {
        const sel = m.selection ? `<span class="msg-sel">${esc(m.selection)}</span>` : "";
        return `<div class="msg msg-user"><div class="msg-meta"><b>You</b>${sel}</div><div class="msg-body">${formatText(m.text)}</div></div>`;
      }
      const isRun = m.status === "running";
      const isErr = m.status === "error";
      const isStop = m.status === "cancelled";
      const act = isRun && m.activity ? `<div class="msg-activity"><span class="spin-dot"></span>${esc(m.activity)}</div>` : "";
      const body = m.text ? `<div class="msg-body">${formatText(m.text)}</div>` : (isRun ? "" : `<div class="msg-body muted">${isStop ? "Stopped." : "(no text output)"}</div>`);
      const err = isErr && m.error ? `<div class="msg-err">${esc(m.error)}</div>` : "";
      const metaRight = isRun
        ? `<span class="msg-tag is-run">running</span>`
        : isStop
          ? `<span class="msg-tag">stopped</span>`
          : isErr
            ? `<span class="msg-tag is-err">error</span>`
            : (m.duration_s != null ? `<span class="msg-tag">${esc(m.duration_s)} s</span>` : "");
      return `<div class="msg msg-asst${isRun ? " is-running" : ""}${isErr ? " is-error" : ""}">` +
        `<div class="msg-meta"><b>${esc(m.agent || state.active_agent || "agent")}</b>${modelChip(m)}${metaRight}</div>` +
        `${act}${body}${err}</div>`;
    }).join("");

    list.innerHTML = html;
    if (wasNearBottom) list.scrollTop = list.scrollHeight;
  }

  function renderControls() {
    const running = !!state.running;
    if (dot) {
      dot.classList.toggle("is-busy", running);
      dot.classList.toggle("is-on", !panel.hidden && !running);
    }
    btn.classList.toggle("is-active", !panel.hidden);
    if (sendBtn) sendBtn.hidden = running;
    if (stopBtn) stopBtn.hidden = !running;
    if (input) input.disabled = running;
    if (select) select.disabled = running;
    renderChoice();
  }

  function update(next) {
    if (!next || typeof next !== "object") return;
    state = { ...state, ...next };
    renderAgents();
    renderMessages();
    renderControls();
  }

  function setSelection(label) {
    selectionText = label || "nothing selected";
    if (selChip) {
      selChip.textContent = `Sees: ${selectionText}`;
      selChip.title = `Sent with your next prompt: ${selectionText}`;
    }
  }

  function toggle(force) {
    const open = typeof force === "boolean" ? force : panel.hidden;
    panel.hidden = !open;
    renderControls();
    if (open) {
      if (!loaded) fetchState().then(() => askModels(chosenAgent));
      else askModels(chosenAgent);
      post("/api/agent/warm", { agent: chosenAgent || state.active_agent || state.default_agent }).catch(() => {});
      if (input && !input.disabled) setTimeout(() => input.focus(), 20);
    }
    if (onToggle) onToggle(open);
  }

  async function send() {
    if (!input) return;
    const prompt = input.value.trim();
    if (!prompt || state.running) return;
    const agent = (select && select.value) || chosenAgent || state.active_agent || state.default_agent || "agy";
    chosenAgent = agent;
    input.value = "";
    await choosing;                   // a model / effort just picked is stored first; the send uses the stored choice
    const r = await post("/api/agent/send", { prompt, agent });
    if (!r.ok) {
      input.value = prompt;
      if (toast) toast(r.error || "Could not start agent", "error");
      return;
    }
    await fetchState();
  }

  async function stop() {
    const r = await post("/api/agent/cancel", {});
    if (!r.ok && toast) toast(r.error || "Could not stop agent", "error");
  }

  async function reset() {
    const r = await post("/api/agent/reset", {});
    if (!r.ok && toast) toast(r.error || "Could not reset chat", "error");
    else await fetchState();
  }

  btn.onclick = () => toggle();
  if (closeBtn) closeBtn.onclick = () => toggle(false);
  if (sendBtn) sendBtn.onclick = () => send();
  if (stopBtn) stopBtn.onclick = () => stop();
  if (newBtn) newBtn.onclick = () => reset();
  if (select) select.onchange = () => {
    chosenAgent = select.value;
    renderChoice();
    askModels(chosenAgent);
    post("/api/agent/choose", { agent: chosenAgent }).then(r => { if (!r.ok && toast) toast(r.error || "Could not switch agent", "error"); });
  };
  if (modelSel) modelSel.onchange = () => {
    const entry = entryFor(chosenAgent);
    const model = modelSel.value;
    const effort = effortSel && effortsFor(entry, model).includes(effortSel.value) ? effortSel.value : "";
    choose(model, effort);
  };
  if (effortSel) effortSel.onchange = () => choose(modelSel ? modelSel.value : "", effortSel.value);
  if (input) {
    input.addEventListener("keydown", (e) => {
      if (e.key === "Enter" && !e.shiftKey && !e.isComposing) {
        e.preventDefault();
        send();
      }
    });
  }

  fetchState();

  return {
    update,
    toggle,
    setSelection,
    isOpen: () => !panel.hidden,
  };
}
