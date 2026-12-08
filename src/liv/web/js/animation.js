// Animation pane: displays build steps (1..N) for the current slide and lets the user
// inspect, select, reorder, merge, and drag elements across steps.

export function canStep(el) {
  if (!el || el.hint || el.computed || el.deck_level) return false;
  return !!(el.extra || el.role === "figure" || el.id === "takeaway" || /^(body|asides)\.\d+$/.test(el.id));
}

function stepPatch(slide, el, curStep, curUntil, newStep, newUntil) {
  if (newUntil != null && newUntil <= newStep) newUntil = null;
  if (newStep === curStep && newUntil === curUntil) return null;
  const patch = { op: "set_step", at: `${slide.id}/${el.id}` };
  if (newStep !== curStep) patch.step = newStep;
  if (newUntil !== curUntil) patch.until = newUntil;
  return patch;
}

export function removeStepOps(slide, k) {
  const maxStep = slide?.steps || 1;
  if (!slide || k < 2 || k > maxStep) return [];
  const ops = [];
  for (const el of (slide.elements || []).filter(canStep)) {
    const curStep = el.step || 1, curUntil = el.until ?? null;
    let newStep = curStep, newUntil = curUntil;
    if (curStep === k) {
      newStep = k - 1;
      if (curUntil != null) newUntil = curUntil > k ? curUntil - 1 : null;
    } else if (curStep > k) {
      newStep = curStep - 1;
      if (curUntil != null) newUntil = curUntil > k ? curUntil - 1 : null;
    } else if (curUntil != null) {
      if (curUntil > k) newUntil = curUntil - 1;
      else if (curUntil === k) newUntil = k < maxStep ? k : null;
    }
    const patch = stepPatch(slide, el, curStep, curUntil, newStep, newUntil);
    if (patch) ops.push(patch);
  }
  return ops;
}

export function swapStepOps(slide, stepA, stepB) {
  if (!slide || stepA < 2 || stepB !== stepA + 1) return [];
  const maxStep = slide.steps || 1;
  const ops = [];
  for (const el of (slide.elements || []).filter(canStep)) {
    const curStep = el.step || 1, curUntil = el.until ?? null;
    let newStep = curStep, newUntil = curUntil;
    if (curStep === stepA) {
      newStep = stepB;
      newUntil = curUntil === stepB ? (stepB < maxStep ? stepB + 1 : null) : (curUntil != null && curUntil <= stepB ? null : curUntil);
    } else if (curStep === stepB) {
      newStep = stepA;
      newUntil = curUntil === stepB + 1 ? stepB : curUntil;
    }
    const patch = stepPatch(slide, el, curStep, curUntil, newStep, newUntil);
    if (patch) ops.push(patch);
  }
  return ops;
}

export function moveElementStepOp(slide, el, targetStep) {
  if (!slide || !el) return null;
  const step = Math.max(1, Math.min(9, targetStep));
  const curStep = el.step || 1, curUntil = el.until ?? null;
  if (step === curStep) return null;
  const patch = { op: "set_step", at: `${slide.id}/${el.id}`, step };
  if (curUntil != null && curUntil <= step) patch.until = null;
  return patch;
}

function makeButton(cls, text, title, onClick) {
  const b = document.createElement("button");
  b.type = "button";
  b.className = cls;
  b.textContent = text;
  if (title) b.title = title;
  if (onClick) b.onclick = onClick;
  return b;
}

function toggleStageHover(id, on) {
  document.querySelector(`#stage .el[data-el="${CSS.escape(id)}"]`)?.classList.toggle("layer-hover", on);
}

export function initAnimationPane({ current, step, setStep, picks, select, selectMany, groupable, op }) {
  const panel = document.getElementById("animation-panel");
  const count = document.getElementById("animation-count");
  const list = document.getElementById("animation-list");
  if (!panel || !count || !list) return { render() {}, open() {} };

  let draggingId = null;

  function open() {
    panel.open = true;
    panel.scrollIntoView?.({ block: "nearest" });
  }

  function selectStep(slide, s) {
    const els = (slide.elements || []).filter(e => canStep(e) && (e.step || 1) === s);
    setStep(s);
    if (!els.length) return;
    const grp = els.filter(groupable).map(e => e.id);
    if (grp.length >= 2) selectMany(grp);
    else select(grp[0] || els[0].id);
  }

  function renderItem(slide, el, s, pickedIds) {
    const item = document.createElement("div");
    item.className = "anim-item" + (pickedIds.has(el.id) ? " is-selected" : "");
    item.dataset.el = el.id;
    item.draggable = true;

    item.ondragstart = (e) => {
      draggingId = el.id;
      item.classList.add("is-dragging");
      if (e.dataTransfer) {
        e.dataTransfer.effectAllowed = "move";
        e.dataTransfer.setData("text/plain", el.id);
      }
    };
    item.ondragend = () => {
      draggingId = null;
      item.classList.remove("is-dragging");
      list.querySelectorAll(".anim-step.is-drop").forEach(n => n.classList.remove("is-drop"));
    };
    item.onmouseenter = () => toggleStageHover(el.id, true);
    item.onmouseleave = () => toggleStageHover(el.id, false);

    const label = el.text?.split("\n")[0] || el.id;
    const nameBtn = makeButton("anim-name", label, `${el.kind || "element"} · ${el.id}`, (e) => {
      setStep(s);
      if (e.shiftKey && groupable(el)) {
        const ids = picks().filter(groupable).map(x => x.id);
        const idx = ids.indexOf(el.id);
        if (idx >= 0) ids.splice(idx, 1);
        else ids.push(el.id);
        if (ids.length >= 2) selectMany(ids);
        else select(ids[0] || null);
      } else {
        select(el.id);
      }
    });
    item.append(nameBtn);

    if (el.until != null) {
      item.append(makeButton(
        "anim-until",
        `until ${el.until} ×`,
        `Hidden from step ${el.until} (click to stay visible)`,
        () => op({ op: "set_step", at: `${slide.id}/${el.id}`, until: null }),
      ));
    }

    const upBtn = makeButton("btn small anim-el-up", "↑", `Move to step ${s - 1}`, () => {
      const p = moveElementStepOp(slide, el, s - 1);
      if (p) op(p);
    });
    upBtn.disabled = s <= 1;

    const dnBtn = makeButton("btn small anim-el-down", "↓", `Move to step ${s + 1}`, () => {
      const p = moveElementStepOp(slide, el, s + 1);
      if (p) op(p);
    });
    dnBtn.disabled = s >= 9;

    item.append(upBtn, dnBtn);
    return item;
  }

  function renderExits(hiding, s) {
    const row = document.createElement("div");
    row.className = "anim-exits muted";
    row.append("Hides: ");
    for (const hel of hiding) {
      const chip = makeButton(
        "anim-exit-chip",
        hel.text?.split("\n")[0] || hel.id,
        `Enters on step ${hel.step || 1}; hides on step ${s}`,
        () => { setStep(hel.step || 1); select(hel.id); },
      );
      row.append(chip);
    }
    return row;
  }

  function renderStep(slide, s, n, activeStep, steppable, pickedIds) {
    const entering = steppable.filter(e => (e.step || 1) === s);
    const hiding = steppable.filter(e => e.until === s);

    const sec = document.createElement("section");
    sec.className = "anim-step" + (s === activeStep ? " is-active" : "");
    sec.dataset.step = String(s);

    const head = document.createElement("div");
    head.className = "anim-step-head";

    const go = document.createElement("button");
    go.type = "button";
    go.className = "anim-step-go";
    const meta = document.createElement("span");
    meta.className = "muted";
    meta.textContent = `${s === 1 ? "base · " : ""}${entering.length}`;
    go.append(`Step ${s} `, meta);
    go.onclick = () => setStep(s);
    head.append(go);

    const selBtn = makeButton("btn small anim-sel-step", "Select", "Select all elements entering on this step", () => selectStep(slide, s));
    selBtn.dataset.act = "select-step";
    selBtn.disabled = entering.length === 0;
    head.append(selBtn);

    if (s >= 2) {
      if (s > 2) {
        head.append(makeButton("btn small anim-step-up", "↑", "Move step earlier", () => {
          const ops = swapStepOps(slide, s - 1, s);
          if (ops.length) op(ops);
          setStep(s - 1);
        }));
      }
      if (s < n) {
        head.append(makeButton("btn small anim-step-down", "↓", "Move step later", () => {
          const ops = swapStepOps(slide, s, s + 1);
          if (ops.length) op(ops);
          setStep(s + 1);
        }));
      }
      head.append(makeButton(
        "btn small danger anim-step-rm",
        "Remove",
        `Remove step ${s}: merge into step ${s - 1}`,
        () => {
          const ops = removeStepOps(slide, s);
          if (step() >= s) setStep(Math.max(1, s - 1));
          if (ops.length) op(ops);
        },
      ));
    }

    const items = document.createElement("div");
    items.className = "anim-items";
    if (!entering.length) {
      const empty = document.createElement("div");
      empty.className = "anim-empty muted";
      empty.textContent = "No elements enter on this step";
      items.append(empty);
    } else {
      for (const el of entering) items.append(renderItem(slide, el, s, pickedIds));
    }

    const onDragOver = (e) => {
      e.preventDefault();
      if (e.dataTransfer) e.dataTransfer.dropEffect = "move";
      sec.classList.add("is-drop");
    };
    const onDragLeave = (e) => {
      if (!sec.contains(e.relatedTarget)) sec.classList.remove("is-drop");
    };
    const onDrop = (e) => {
      e.preventDefault();
      sec.classList.remove("is-drop");
      const id = e.dataTransfer?.getData("text/plain") || draggingId;
      draggingId = null;
      if (!id) return;
      const dragged = (slide.elements || []).find(x => x.id === id && canStep(x));
      if (!dragged) return;
      const patch = moveElementStepOp(slide, dragged, s);
      if (patch) {
        op(patch);
        setStep(s);
      }
    };
    sec.ondragover = onDragOver;
    sec.ondragleave = onDragLeave;
    sec.ondrop = onDrop;

    sec.append(head, items);
    if (hiding.length) sec.append(renderExits(hiding, s));
    return sec;
  }

  function render() {
    const slide = current();
    if (!slide) {
      list.replaceChildren();
      count.textContent = "";
      return;
    }
    const n = slide.steps || 1;
    count.textContent = n > 1 ? `${n} steps` : "1 step";
    const activeStep = step();
    const pickedIds = new Set(picks().map(e => e.id));
    const steppable = (slide.elements || []).filter(canStep);

    list.replaceChildren();
    for (let s = 1; s <= n; s++) {
      list.append(renderStep(slide, s, n, activeStep, steppable, pickedIds));
    }

    const selBuild = picks().filter(canStep);
    if (selBuild.length > 0 && n < 9) {
      const foot = document.createElement("div");
      foot.className = "anim-foot";
      foot.append(makeButton(
        "btn small anim-new-step",
        `+ New step (${n + 1}) from selection`,
        `Move selected elements to new step ${n + 1}`,
        () => {
          const target = n + 1;
          const ops = selBuild.map(el => moveElementStepOp(slide, el, target)).filter(Boolean);
          if (ops.length) op(ops);
          setStep(target);
        },
      ));
      list.append(foot);
    }
  }

  return { render, open };
}
