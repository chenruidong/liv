// Built-in Agent Chat panel for the Liv editor.
// Supports multiple concurrent agent tasks collapsed to tabs, a top-bar running-jobs status symbol,
// and a dedicated Jobs view to inspect, wait out, or stop individual tasks without unintentionally stopping work.
// Talks to /api/agent/{state,models,choose,send,cancel,reset,warm,task/new,task/select,task/close}
// and receives live updates over SSE (`event: agent`).

function esc(s) {
  return String(s ?? "").replace(/[&<>"]/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));
}

function formatText(text) {
  // Minimal safe formatting: escape HTML, style `inline code`, preserve newlines via CSS white-space: pre-wrap
  return esc(text || "").replace(/`([^`\n]+)`/g, "<code>$1</code>");
}

function fmtElapsed(startedAt) {
  if (!startedAt) return "";
  const secs = Math.max(0, Math.floor(Date.now() / 1000 - Number(startedAt)));
  if (secs < 60) return `${secs}s`;
  const mins = Math.floor(secs / 60);
  const rem = secs % 60;
  return `${mins}m ${String(rem).padStart(2, "0")}s`;
}

export function initAgentChat({ post, onToggle, toast, flushState }) {
  const $ = (id) => document.getElementById(id);
  const panel = $("agent-panel");
  const btn = $("agent-btn");
  const dot = $("agent-dot");
  const jobsBtn = $("agent-jobs-btn");
  const jobsIcon = $("agent-jobs-icon");
  const jobsLabel = $("agent-jobs-label");
  const jobsToggle = $("agent-jobs-toggle");
  const jobsToggleDot = $("agent-jobs-toggle-dot");
  const jobsToggleLabel = $("agent-jobs-toggle-label");
  const tabsBar = $("agent-tabs");
  const jobsView = $("agent-jobs-view");
  const taskView = $("agent-task-view");
  const select = $("agent-select");
  const phoneOptsBtn = $("phone-opts-btn");
  const optsRow = $("agent-opts");
  const modelSel = $("agent-model");
  const effortSel = $("agent-effort");
  const selChip = $("agent-sel");
  const cfgNote = $("agent-cfg-note");
  const list = $("agent-messages");
  const runningBar = $("agent-running-bar");
  const runningText = $("agent-running-text");
  const detachBtn = $("agent-detach");
  const input = $("agent-input");
  const sendBtn = $("agent-send");
  const stopBtn = $("agent-stop");
  const newBtn = $("agent-new");
  const closeBtn = $("agent-close");

  if (!panel || !btn) {
    return { update() {}, refresh() {}, toggle() {}, setSelection() {}, handleSlideSwitch() {}, newTask() {}, sendPrompt: async () => false, isOpen: () => false };
  }

  let state = {
    running: false,
    any_running: false,
    running_count: 0,
    unread_count: 0,
    active_task_id: null,
    active_agent: "agy",
    default_agent: "agy",
    config_path: "~/.config/liv/agent.json",
    config_error: null,
    agents: [],
    messages: [],
    tasks: [],
  };
  let chosenAgent = null;
  let activeTaskId = null;
  let jobsViewOpen = false;
  let selectionText = "nothing selected";
  let loaded = false;
  let pending = null;                 // {agent, model, effort} sent to /api/agent/choose and not yet echoed back
  let choosing = Promise.resolve();   // that request: a send waits for it, then the stored choice applies
  const asked = new Set();            // agents whose CLI this page asked for its models
  const drafts = new Map();           // taskId -> unsent prompt draft
  const prevStatuses = new Map();     // taskId -> last known status (for background completion toasts)
  let clockTimer = null;
  let lastTabsHtml = "";
  let lastJobsHtml = "";
  let lastMsgsKey = "";
  let lastMsgsTaskId = "";

  function getTasks() {
    if (Array.isArray(state.tasks) && state.tasks.length) return state.tasks;
    return [{
      id: state.active_task_id || "default",
      title: "New task",
      status: state.running ? "running" : "idle",
      running: !!state.running,
      activity: "",
      error: null,
      agent: state.active_agent || state.default_agent || "agy",
      selection: "",
      started_at: null,
      unread: false,
      message_count: (state.messages || []).length,
      messages: state.messages || [],
      sessions: state.sessions || {},
    }];
  }

  function currentTask() {
    const tasks = getTasks();
    if (activeTaskId) {
      const hit = tasks.find(t => t.id === activeTaskId);
      if (hit) return hit;
    }
    const serverActive = state.active_task_id && tasks.find(t => t.id === state.active_task_id);
    const chosen = serverActive || tasks[0];
    activeTaskId = chosen ? chosen.id : null;
    return chosen;
  }

  function saveDraft() {
    if (input && activeTaskId) drafts.set(activeTaskId, input.value);
  }

  function autoSizeInput() {
    if (!input) return;
    if (!document.body.classList.contains("phone")) {
      input.style.height = "";
      input.rows = 2;
      return;
    }
    input.rows = 1;
    input.style.height = "42px";
    if (input.value) {
      input.style.height = `${Math.min(108, Math.max(42, input.scrollHeight))}px`;
    }
  }

  function restoreDraft(taskId) {
    if (!input) return;
    const saved = drafts.get(taskId);
    input.value = typeof saved === "string" ? saved : "";
    autoSizeInput();
  }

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
      if (phoneOptsBtn) {
        phoneOptsBtn.hidden = true;
        phoneOptsBtn.classList.remove("is-active");
        phoneOptsBtn.setAttribute("aria-pressed", "false");
      }
      panel.classList.remove("show-opts");
      return;
    }
    optsRow.hidden = false;
    if (phoneOptsBtn) phoneOptsBtn.hidden = false;
    const task = currentTask();
    const taskRunning = !!(task && task.running);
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
    effortSel.disabled = taskRunning || !efforts.length;
    modelSel.disabled = taskRunning;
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
      update(data);
      loaded = true;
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

  function dotClassForTask(t) {
    if (t.running) return "is-running";
    if (t.status === "error") return "is-error";
    if (t.unread) return "is-unread";
    if (t.status === "done") return "is-done";
    if (t.status === "cancelled") return "is-cancelled";
    return "";
  }

  function renderTabs() {
    if (!tabsBar) return;
    const tasks = getTasks();
    const active = currentTask();
    const showTabs = tasks.length > 1 || tasks.some(t => t.running || t.message_count > 0);
    tabsBar.hidden = !showTabs;
    if (!showTabs) {
      lastTabsHtml = "";
      return;
    }
    const html = tasks.map(t => {
      const isActive = !jobsViewOpen && active && t.id === active.id;
      const dotCls = dotClassForTask(t);
      const tipParts = [t.title || "New task"];
      if (t.selection) tipParts.push(t.selection);
      if (t.running) tipParts.push(t.activity || "Running (click to open tab; will not stop)");
      else if (t.status && t.status !== "idle") tipParts.push(t.status);
      // Running tabs intentionally omit a close button so work is never stopped accidentally.
      const closeMarkup = !t.running
        ? `<span class="tab-close" role="button" tabindex="0" data-close-task="${esc(t.id)}" aria-label="Close tab ${esc(t.title || "task")}" title="Close tab">×</span>`
        : "";
      return `<button type="button" role="tab" aria-selected="${isActive ? "true" : "false"}" ` +
        `class="agent-tab${isActive ? " is-active" : ""}${t.running ? " is-running" : ""}" ` +
        `data-task-tab="${esc(t.id)}" title="${esc(tipParts.join(" · "))}">` +
        `<span class="tab-dot${dotCls ? " " + dotCls : ""}" aria-hidden="true"></span>` +
        `<span class="tab-title">${esc(t.title || "New task")}</span>` +
        `${closeMarkup}</button>`;
    }).join("") +
      `<button type="button" class="agent-tab-add" data-new-task="1" aria-label="New task tab" title="Start a new task tab (running jobs keep running)">+</button>`;
    if (html !== lastTabsHtml) {
      lastTabsHtml = html;
      tabsBar.innerHTML = html;
    }
  }

  function renderJobsView() {
    if (!jobsView || !taskView) return;
    jobsView.hidden = !jobsViewOpen;
    taskView.hidden = jobsViewOpen;
    if (!jobsViewOpen) {
      lastJobsHtml = "";
      return;
    }
    const tasks = getTasks();
    const running = tasks.filter(t => t.running);
    const finished = tasks.filter(t => !t.running && t.message_count > 0).slice().reverse();

    const summary = running.length
      ? `${running.length} running`
      : (finished.length ? `${finished.length} recent` : "Idle");

    const parts = [
      `<div class="jobs-head">` +
        `<h4>Agent jobs</h4>` +
        `<span class="msg-tag${running.length ? " is-run" : ""}">${esc(summary)}</span>` +
        `<span class="grow"></span>` +
        `<button type="button" class="btn small primary" data-jobs-new="1">+ New task</button>` +
      `</div>`,
    ];

    if (running.length) {
      parts.push(`<div class="jobs-section-label">Running (${running.length})</div>`);
      for (const t of running) {
        const elapsed = fmtElapsed(t.started_at);
        const modelLabel = t.last_model || t.agent || "agent";
        const selMarkup = t.selection ? `<span class="job-chip is-sel">${esc(t.selection)}</span>` : "";
        const actLine = t.activity || "Working…";
        parts.push(
          `<div class="job-card is-running" data-job-id="${esc(t.id)}">` +
            `<div class="job-card-head">` +
              `<span class="job-spinner" aria-hidden="true"></span>` +
              `<span class="job-title" title="${esc(t.last_prompt || t.title)}">${esc(t.title || "Running task")}</span>` +
              `<span class="job-elapsed" data-started="${esc(t.started_at || "")}">${esc(elapsed)}</span>` +
            `</div>` +
            `<div class="job-meta">` +
              `<span class="job-chip">${esc(modelLabel)}</span>${selMarkup}` +
            `</div>` +
            `<div class="job-activity">${esc(actLine)}</div>` +
            `<div class="job-actions">` +
              `<button type="button" class="btn small" data-job-open="${esc(t.id)}" title="Open this job's tab to watch and wait it out">Open tab</button>` +
              `<span class="grow"></span>` +
              `<button type="button" class="btn small danger" data-job-stop="${esc(t.id)}" title="Stop only this running job">Stop</button>` +
            `</div>` +
          `</div>`
        );
      }
      parts.push(`<p class="jobs-note">Running jobs stay active while you edit slides, switch tabs, or close the panel. Open a tab to wait one out, or Stop to cancel it.</p>`);
    }

    if (finished.length) {
      parts.push(`<div class="jobs-section-label">Recent (${finished.length})</div>`);
      for (const t of finished) {
        const dotCls = dotClassForTask(t);
        const isErr = t.status === "error";
        const isStop = t.status === "cancelled";
        const badgeText = isErr
          ? "error"
          : isStop
            ? "stopped"
            : (t.last_duration_s != null ? `done · ${t.last_duration_s} s` : "done");
        const badgeCls = isErr ? " is-err" : "";
        const unreadTag = t.unread ? `<span class="msg-tag is-run">new</span>` : "";
        const selMarkup = t.selection ? `<span class="job-chip is-sel">${esc(t.selection)}</span>` : "";
        const modelLabel = t.last_model || t.agent || "agent";
        const preview = t.last_preview ? `<div class="job-preview">${esc(t.last_preview)}</div>` : "";
        parts.push(
          `<div class="job-card${t.unread ? " is-unread" : ""}${isErr ? " is-error" : ""}" data-job-id="${esc(t.id)}">` +
            `<div class="job-card-head">` +
              `<span class="job-dot${dotCls ? " " + dotCls : ""}" aria-hidden="true"></span>` +
              `<span class="job-title" title="${esc(t.last_prompt || t.title)}">${esc(t.title || "Task")}</span>` +
              `${unreadTag}` +
              `<span class="msg-tag${badgeCls}">${esc(badgeText)}</span>` +
            `</div>` +
            `<div class="job-meta">` +
              `<span class="job-chip">${esc(modelLabel)}</span>${selMarkup}` +
            `</div>` +
            `${preview}` +
            `<div class="job-actions">` +
              `<button type="button" class="btn small" data-job-open="${esc(t.id)}">Open tab</button>` +
              `<span class="grow"></span>` +
              `<button type="button" class="btn small ghost" data-job-dismiss="${esc(t.id)}">Dismiss</button>` +
            `</div>` +
          `</div>`
        );
      }
    }

    if (!running.length && !finished.length) {
      parts.push(
        `<div class="jobs-empty">` +
          `<p>No running or recent jobs yet. Start a task to edit slides in the background while you keep working.</p>` +
          `<div><button type="button" class="btn small primary" data-jobs-new="1">Back to chat</button></div>` +
        `</div>`
      );
    }

    const html = parts.join("");
    if (html !== lastJobsHtml) {
      lastJobsHtml = html;
      jobsView.innerHTML = html;
    }
  }

  function renderMessages() {
    if (!list) return;
    const task = currentTask();
    const taskId = task ? task.id : "";
    const msgs = (task && task.messages) || [];
    const isPhone = document.body.classList.contains("phone");
    const key = JSON.stringify([taskId, state.config_path, isPhone, msgs]);
    if (key === lastMsgsKey) return;
    const switchedTask = taskId !== lastMsgsTaskId;
    lastMsgsKey = key;
    lastMsgsTaskId = taskId;

    const wasNearBottom = switchedTask || (list.scrollHeight - list.scrollTop - list.clientHeight) < 48;

    if (!msgs.length) {
      const emptyCopy = isPhone
        ? "Swipe slides above, tap elements to select, and type or dictate a request below. Moving slides starts a fresh request automatically."
        : "Ask the agent to edit slides, styles, notes, or code-backed figures directly in this live editor. Changes are undoable with ⌘Z.";
      list.innerHTML =
        `<div class="agent-empty">` +
          `<p>${emptyCopy}</p>` +
          `<p class="agent-hint">Long tasks keep running in a tab when you click <b>+ New</b> or edit other slides.</p>` +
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

  function renderTopBarStatus() {
    const tasks = getTasks();
    const runningTasks = tasks.filter(t => t.running);
    const unreadTasks = tasks.filter(t => t.unread && !t.running);
    const unreadErrors = unreadTasks.filter(t => t.status === "error");
    const anyRunning = runningTasks.length > 0;

    if (dot) {
      dot.classList.toggle("is-busy", anyRunning);
      dot.classList.toggle("is-on", !panel.hidden && !anyRunning);
    }
    btn.classList.toggle("is-active", !panel.hidden);

    if (jobsBtn && jobsIcon && jobsLabel) {
      if (anyRunning) {
        jobsBtn.hidden = false;
        jobsBtn.className = `pill agent-jobs-pill${!panel.hidden && jobsViewOpen ? " is-open" : ""}`;
        jobsIcon.className = "agent-jobs-icon is-running";
        jobsLabel.textContent = runningTasks.length === 1 ? "1 running" : `${runningTasks.length} running`;
        const summaryLines = runningTasks.map(t => `• ${t.title}${t.activity ? ` (${t.activity})` : ""}`).join("\n");
        jobsBtn.title = `Running agent jobs (click to view, open, or stop):\n${summaryLines}`;
      } else if (unreadErrors.length > 0) {
        jobsBtn.hidden = false;
        jobsBtn.className = `pill agent-jobs-pill is-error${!panel.hidden && jobsViewOpen ? " is-open" : ""}`;
        jobsIcon.className = "agent-jobs-icon is-error";
        jobsLabel.textContent = unreadErrors.length === 1 ? "1 failed" : `${unreadErrors.length} failed`;
        jobsBtn.title = "A background agent job failed — click to view jobs";
      } else if (unreadTasks.length > 0) {
        jobsBtn.hidden = false;
        jobsBtn.className = `pill agent-jobs-pill is-done${!panel.hidden && jobsViewOpen ? " is-open" : ""}`;
        jobsIcon.className = "agent-jobs-icon";
        jobsLabel.textContent = unreadTasks.length === 1 ? "1 done" : `${unreadTasks.length} done`;
        jobsBtn.title = "Background agent job finished — click to view jobs";
      } else {
        jobsBtn.hidden = true;
      }
      jobsBtn.setAttribute("aria-expanded", String(!panel.hidden && jobsViewOpen));
    }

    if (jobsToggle && jobsToggleDot && jobsToggleLabel) {
      jobsToggle.classList.toggle("is-active", jobsViewOpen);
      jobsToggle.classList.toggle("has-running", anyRunning);
      jobsToggle.setAttribute("aria-pressed", String(jobsViewOpen));
      jobsToggleDot.className = "agent-jobs-toggle-dot" + (
        anyRunning ? " is-running" : (unreadErrors.length ? " is-error" : (unreadTasks.length ? " is-unread" : ""))
      );
      jobsToggleLabel.textContent = anyRunning
        ? `Jobs (${runningTasks.length})`
        : (unreadTasks.length ? `Jobs · ${unreadTasks.length}` : "Jobs");
    }
  }

  function updateElapsedDisplays() {
    const task = currentTask();
    if (runningText && task && task.running) {
      const el = fmtElapsed(task.started_at);
      runningText.textContent = el ? `Running · ${el}` : "Running…";
    }
    if (jobsView && !jobsView.hidden) {
      jobsView.querySelectorAll(".job-elapsed[data-started]").forEach(node => {
        const started = Number(node.dataset.started);
        if (started) node.textContent = fmtElapsed(started);
      });
    }
  }

  function syncClock() {
    const anyRunning = getTasks().some(t => t.running);
    if (anyRunning && !clockTimer) {
      clockTimer = setInterval(updateElapsedDisplays, 1000);
    } else if (!anyRunning && clockTimer) {
      clearInterval(clockTimer);
      clockTimer = null;
    }
  }

  function renderControls() {
    const task = currentTask();
    const taskRunning = !!(task && task.running);
    renderTopBarStatus();
    if (runningBar) runningBar.hidden = !taskRunning;
    if (sendBtn) sendBtn.hidden = taskRunning;
    if (stopBtn) stopBtn.hidden = !taskRunning;
    if (input) {
      input.disabled = taskRunning;
      const isPhone = document.body.classList.contains("phone");
      input.placeholder = taskRunning
        ? (isPhone ? "Running… tap + New to queue another request" : "This task is running — click New task (or +) to run another command while it finishes")
        : (isPhone ? "Ask the agent to edit this slide…" : "Ask the agent to edit this slide or deck… (Enter to send, ⇧Enter newline)");
      if (isPhone) input.setAttribute("enterkeyhint", "send");
      else input.removeAttribute("enterkeyhint");
    }
    if (select) select.disabled = taskRunning;
    renderChoice();
    updateElapsedDisplays();
    syncClock();
  }

  function checkBackgroundCompletions(tasks) {
    const active = currentTask();
    const visibleTaskId = (!panel.hidden && !jobsViewOpen && active) ? active.id : null;
    const nextIds = new Set();
    for (const t of tasks) {
      nextIds.add(t.id);
      const prev = prevStatuses.get(t.id);
      if (loaded && prev === "running" && !t.running && t.id !== visibleTaskId) {
        if (t.status === "done" && toast) toast(`Agent finished: ${t.title || "task"}`, "info");
        else if (t.status === "error" && toast) toast(`Agent failed: ${t.title || "task"}`, "error");
      }
      prevStatuses.set(t.id, t.status);
    }
    for (const id of [...prevStatuses.keys()]) {
      if (!nextIds.has(id)) {
        prevStatuses.delete(id);
        drafts.delete(id);
      }
    }
  }

  function update(next) {
    if (!next || typeof next !== "object") return;
    const prevTaskId = activeTaskId;
    state = { ...state, ...next };
    const tasks = getTasks();
    if (!activeTaskId || !tasks.some(t => t.id === activeTaskId)) {
      activeTaskId = (state.active_task_id && tasks.some(t => t.id === state.active_task_id))
        ? state.active_task_id
        : (tasks[0] ? tasks[0].id : null);
      if (prevTaskId !== activeTaskId) restoreDraft(activeTaskId);
    }
    checkBackgroundCompletions(tasks);
    renderAgents();
    renderTabs();
    renderJobsView();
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

  function setJobsView(open) {
    saveDraft();
    jobsViewOpen = !!open;
    renderTabs();
    renderJobsView();
    renderControls();
    if (!jobsViewOpen && input && !input.disabled) setTimeout(() => input.focus(), 20);
  }

  function toggle(force, opts = {}) {
    const open = typeof force === "boolean" ? force : panel.hidden;
    panel.hidden = !open;
    if (open && typeof opts.jobs === "boolean") {
      jobsViewOpen = opts.jobs;
    }
    renderTabs();
    renderJobsView();
    renderControls();
    if (open) {
      if (!loaded) fetchState().then(() => askModels(chosenAgent));
      else askModels(chosenAgent);
      post("/api/agent/warm", { agent: chosenAgent || state.active_agent || state.default_agent }).catch(() => {});
      const shouldFocus = opts.focus !== undefined ? !!opts.focus : !document.body.classList.contains("phone");
      if (shouldFocus && !jobsViewOpen && input && !input.disabled) setTimeout(() => input.focus(), 20);
    }
    if (onToggle) onToggle(open);
  }

  async function openTask(taskId, opts = {}) {
    if (!taskId) return;
    const shouldFocus = opts.focus !== undefined ? !!opts.focus : true;
    saveDraft();
    activeTaskId = taskId;
    jobsViewOpen = false;
    restoreDraft(taskId);
    // Clear unread optimistically so badges respond instantly
    if (Array.isArray(state.tasks)) {
      state.tasks = state.tasks.map(t => (t.id === taskId ? { ...t, unread: false } : t));
    }
    renderTabs();
    renderJobsView();
    renderMessages();
    renderControls();
    if (panel.hidden) toggle(true, { jobs: false, focus: shouldFocus });
    else if (shouldFocus && input && !input.disabled) setTimeout(() => input.focus(), 20);
    const r = await post("/api/agent/task/select", { task_id: taskId });
    if (!r.ok && toast) toast(r.error || "Could not switch task", "error");
  }

  async function newTask(opts = {}) {
    const shouldFocus = opts.focus !== undefined ? !!opts.focus : true;
    saveDraft();
    const tasks = getTasks();
    const emptyIdle = tasks.find(t => !t.running && !t.message_count && !(drafts.get(t.id) || "").trim());
    if (emptyIdle) {
      await openTask(emptyIdle.id, { focus: shouldFocus });
      return;
    }
    const r = await post("/api/agent/task/new", {});
    if (!r.ok) {
      if (toast) toast(r.error || "Could not create task", "error");
      return;
    }
    if (r.task_id) {
      activeTaskId = r.task_id;
      restoreDraft(r.task_id);
    }
    jobsViewOpen = false;
    await fetchState();
    if (panel.hidden) toggle(true, { jobs: false, focus: shouldFocus });
    if (shouldFocus && input && !input.disabled) setTimeout(() => input.focus(), 20);
  }

  async function handleSlideSwitch() {
    if (panel.hidden) return;
    const task = currentTask();
    const hasDraft = !!(input && input.value.trim());
    const needsFresh = jobsViewOpen || !task || task.running || task.message_count > 0 || hasDraft;
    if (!needsFresh) return;
    await newTask({ focus: false });
  }

  async function closeTask(taskId) {
    const t = getTasks().find(x => x.id === taskId);
    if (!t || t.running) return; // Never stop a running task on tab close
    const r = await post("/api/agent/task/close", { task_id: taskId });
    if (!r.ok) {
      if (toast) toast(r.error || "Could not close task", "error");
      return;
    }
    drafts.delete(taskId);
    if (activeTaskId === taskId && r.active_task_id) {
      activeTaskId = r.active_task_id;
      restoreDraft(activeTaskId);
    }
    await fetchState();
  }

  async function send() {
    if (!input) return false;
    const task = currentTask();
    const prompt = input.value.trim();
    if (!prompt || (task && task.running)) return false;
    const agent = (select && select.value) || chosenAgent || state.active_agent || state.default_agent || "agy";
    chosenAgent = agent;
    input.value = "";
    autoSizeInput();
    if (task) drafts.delete(task.id);
    await choosing;                   // a model / effort just picked is stored first; the send uses the stored choice
    if (flushState) await flushState();
    const body = { prompt, agent };
    if (task && task.id) body.task_id = task.id;
    const r = await post("/api/agent/send", body);
    if (!r.ok) {
      input.value = prompt;
      if (toast) toast(r.error || "Could not start agent", "error");
      return false;
    }
    if (r.task_id) activeTaskId = r.task_id;
    await fetchState();
    return true;
  }

  async function sendPrompt(text, { newTask: startNew = false } = {}) {
    const promptText = String(text || "").trim();
    if (!promptText || !input) return false;
    toggle(true, { jobs: false, focus: false });
    if (!loaded) await fetchState();
    const task = currentTask();
    if (startNew || (task && task.running)) {
      await newTask({ focus: false });
    }
    input.value = promptText;
    saveDraft();
    autoSizeInput();
    return await send();
  }

  async function stopTask(taskId) {
    const targetId = taskId || (currentTask() && currentTask().id);
    const r = await post("/api/agent/cancel", targetId ? { task_id: targetId } : {});
    if (!r.ok && toast) toast(r.error || "Could not stop agent", "error");
  }

  // Event wiring
  btn.onclick = () => toggle(undefined, { jobs: false });
  if (jobsBtn) {
    jobsBtn.onclick = () => {
      if (panel.hidden) toggle(true, { jobs: true });
      else setJobsView(!jobsViewOpen);
    };
  }
  if (jobsToggle) jobsToggle.onclick = () => setJobsView(!jobsViewOpen);
  if (phoneOptsBtn) {
    phoneOptsBtn.onclick = () => {
      const open = panel.classList.toggle("show-opts");
      phoneOptsBtn.classList.toggle("is-active", open);
      phoneOptsBtn.setAttribute("aria-pressed", String(open));
    };
  }
  if (closeBtn) closeBtn.onclick = () => toggle(false);
  if (sendBtn) sendBtn.onclick = () => send();
  if (stopBtn) stopBtn.onclick = () => stopTask();
  if (detachBtn) detachBtn.onclick = () => newTask();
  if (newBtn) newBtn.onclick = () => newTask();

  if (tabsBar) {
    tabsBar.addEventListener("click", (e) => {
      const closeEl = e.target.closest("[data-close-task]");
      if (closeEl) {
        e.stopPropagation();
        closeTask(closeEl.dataset.closeTask);
        return;
      }
      const addEl = e.target.closest("[data-new-task]");
      if (addEl) {
        newTask();
        return;
      }
      const tabEl = e.target.closest("[data-task-tab]");
      if (tabEl) {
        openTask(tabEl.dataset.taskTab);
      }
    });
    tabsBar.addEventListener("keydown", (e) => {
      const closeEl = e.target.closest("[data-close-task]");
      if (closeEl && (e.key === "Enter" || e.key === " ")) {
        e.preventDefault();
        e.stopPropagation();
        closeTask(closeEl.dataset.closeTask);
      }
    });
  }

  if (jobsView) {
    jobsView.addEventListener("click", (e) => {
      const newEl = e.target.closest("[data-jobs-new]");
      if (newEl) { newTask(); return; }
      const openEl = e.target.closest("[data-job-open]");
      if (openEl) { openTask(openEl.dataset.jobOpen); return; }
      const stopEl = e.target.closest("[data-job-stop]");
      if (stopEl) { stopTask(stopEl.dataset.jobStop); return; }
      const dismissEl = e.target.closest("[data-job-dismiss]");
      if (dismissEl) { closeTask(dismissEl.dataset.jobDismiss); return; }
    });
  }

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
    input.addEventListener("input", () => { saveDraft(); autoSizeInput(); });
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
    refresh: fetchState,
    toggle,
    openJobs: () => toggle(true, { jobs: true }),
    setSelection,
    handleSlideSwitch,
    newTask,
    sendPrompt,
    syncControls: () => { renderMessages(); renderControls(); autoSizeInput(); },
    isOpen: () => !panel.hidden,
  };
}
