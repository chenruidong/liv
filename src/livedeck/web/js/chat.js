// Built-in Agent Chat panel for the Livedeck editor.
// Talks to /api/agent/{state,send,cancel,reset} and receives live updates over SSE (`event: agent`).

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
    config_path: "~/.config/livedeck/agent.json",
    config_error: null,
    agents: [],
    messages: [],
  };
  let chosenAgent = null;
  let selectionText = "nothing selected";
  let loaded = false;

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
    const nextKey = JSON.stringify(agents.map(a => [a.name, a.label, a.available, a.model]));
    if (prevKey !== nextKey) {
      select.dataset.key = nextKey;
      select.innerHTML = "";
      for (const a of agents) {
        const opt = document.createElement("option");
        opt.value = a.name;
        const suffix = a.available ? (a.model ? ` · ${a.model}` : "") : " (not found)";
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
      select.title = `Agent CLI (configure in ${state.config_path || "~/.config/livedeck/agent.json"})`;
    }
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
          `<p class="agent-hint">CLI config: <code>${esc(state.config_path || "~/.config/livedeck/agent.json")}</code></p>` +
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
        `<div class="msg-meta"><b>${esc(m.agent || state.active_agent || "agent")}</b>${metaRight}</div>` +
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
      if (!loaded) fetchState();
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
  if (select) select.onchange = () => { chosenAgent = select.value; };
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
