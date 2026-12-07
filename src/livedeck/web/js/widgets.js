// Runtime host for first-class `type: html` interactive widgets across editor, /present, standalone HTML, and /print.
import { fileUrl } from "/web/js/render.js";

const PRIMARY_MODES = new Set(["edit", "present", "print"]);
const FORBIDDEN_HOST_SELECTORS = "#thumbs, #slide-grid, #back-row, #pres-next, #overview-cards";
const stageRegistry = new WeakMap();

function stageKeyFor(stageEl) {
  if (!stageEl) return "stage";
  if (!stageEl.__livedeckStageKey) {
    stageEl.__livedeckStageKey = stageEl.id || ("st-" + Math.random().toString(36).slice(2, 8));
  }
  return stageEl.__livedeckStageKey;
}

function escapeAttrVal(value) {
  return String(value ?? "").replace(/\\/g, "\\\\").replace(/"/g, '\\"');
}

function scopeWidgetCss(sid, eid, css) {
  const raw = String(css || "").trim();
  if (!raw) return "";
  const safeSid = escapeAttrVal(sid);
  const safeEid = escapeAttrVal(eid);
  const scoped = raw
    .replace(/(?<![/.#A-Za-z0-9_-])(?::root|html|body)(?![A-Za-z0-9_-])/gi, ":scope")
    .replace(/<\/style/gi, "\\3c /style");
  return `@scope ([data-slide="${safeSid}"] [data-el="${safeEid}"] > .widget-root) {\n${scoped}\n}`;
}

function standaloneHasScopedCss(sid, eid) {
  const bundleStyle = document.getElementById("livedeck-widget-css");
  if (!bundleStyle) return false;
  const needle = `[data-slide="${escapeAttrVal(sid)}"] [data-el="${escapeAttrVal(eid)}"]`;
  return (bundleStyle.textContent || "").includes(needle);
}

function findWidgetStyle(key) {
  for (const node of document.querySelectorAll("style[data-widget-css]")) {
    if (node.getAttribute("data-widget-css") === key) return node;
  }
  return null;
}

function removeWidgetStyle(rec) {
  if (rec && rec.styleEl && rec.styleEl.parentNode) {
    rec.styleEl.remove();
  }
  if (rec) rec.styleEl = null;
}

function syncWidgetStyle(rec, sid, eid, css, trusted) {
  const key = `${sid}/${eid}`;
  if (!trusted || !String(css || "").trim() || standaloneHasScopedCss(sid, eid)) {
    const stale = rec.styleEl || findWidgetStyle(key);
    if (stale && stale.parentNode) stale.remove();
    rec.styleEl = null;
    return;
  }
  const scoped = scopeWidgetCss(sid, eid, css);
  let styleEl = rec.styleEl || findWidgetStyle(key);
  if (!styleEl) {
    styleEl = document.createElement("style");
    styleEl.setAttribute("data-widget-css", key);
    document.head.appendChild(styleEl);
  }
  if (styleEl.textContent !== scoped) styleEl.textContent = scoped;
  rec.styleEl = styleEl;
}

function cleanupRecord(rec) {
  if (!rec) return;
  rec.cancelled = true;
  for (const off of rec.unsubscribers || []) {
    try { off(); } catch {}
  }
  rec.unsubscribers = [];
  if (rec.handle && typeof rec.handle.destroy === "function") {
    try { rec.handle.destroy(); } catch (err) {
      console.error("Widget destroy error", err);
    }
  }
  rec.handle = null;
  removeWidgetStyle(rec);
}

function renderUntrusted(root, el, opts) {
  root.replaceChildren();
  if (el.poster) {
    const img = document.createElement("img");
    img.className = "widget-poster";
    img.alt = "";
    img.draggable = false;
    img.src = fileUrl(el.poster, el.poster_asset_id ? { asset_id: el.poster_asset_id } : null, opts);
    root.appendChild(img);
    return;
  }
  const box = document.createElement("div");
  box.className = "widget-untrusted";
  box.textContent = "Widget scripts disabled until trusted";
  root.appendChild(box);
}

function recordWidgetError(el, node, err, opts) {
  const msg = err && err.message ? `${err.name || "Error"}: ${err.message}` : String(err || "Widget script error");
  el._widgetError = msg;
  if (node) node.dataset.widgetError = msg;
  console.error(`Widget error (${el.id}):`, err);
  opts.onError?.(el, msg);
}

function clearWidgetError(el, node) {
  delete el._widgetError;
  if (node && node.dataset) delete node.dataset.widgetError;
}

export function unmountSlideWidgets(stageEl) {
  if (!stageEl) return;
  const reg = stageRegistry.get(stageEl);
  if (!reg) return;
  for (const rec of reg.values()) cleanupRecord(rec);
  reg.clear();
}

export async function mountSlideWidgets(stageEl, slide, step = 1, opts = {}) {
  if (!stageEl || !slide || opts.thumb || !PRIMARY_MODES.has(opts.mode)) return [];
  if (stageEl.closest && stageEl.closest(FORBIDDEN_HOST_SELECTORS)) return [];

  const trusted = opts.trusted !== false;
  const stageKey = stageKeyFor(stageEl);
  let reg = stageRegistry.get(stageEl);
  if (!reg) {
    reg = new Map();
    stageRegistry.set(stageEl, reg);
  }

  const sid = String(slide.id || "");
  const widgets = (slide.elements || []).filter(el => el && el.kind === "html");
  const wantKeys = new Set(widgets.map(el => `${stageKey}:${sid}/${el.id}`));

  for (const [k, rec] of reg.entries()) {
    if (!wantKeys.has(k)) {
      cleanupRecord(rec);
      reg.delete(k);
    }
  }

  const section = stageEl.querySelector(`.slide[data-slide="${CSS.escape(sid)}"]`);
  if (!section) return [];

  const tasks = [];
  for (const el of widgets) {
    const key = `${stageKey}:${sid}/${el.id}`;
    const node = section.querySelector(`.el[data-el="${CSS.escape(el.id)}"]`);
    const root = node ? node.querySelector(":scope > .widget-root") : null;
    if (!node || !root) continue;

    const sig = JSON.stringify([
      el.html || "",
      el.css || "",
      el.js || "",
      el.poster || "",
      el.poster_asset_id || "",
      trusted,
      opts.mode,
    ]);

    const prev = reg.get(key);
    if (prev && !prev.cancelled && prev.root === root && document.contains(root) && prev.sig === sig) {
      prev.el = el;
      if (trusted && prev.handle && typeof prev.handle.onStep === "function") {
        try {
          prev.handle.onStep(step);
        } catch (err) {
          recordWidgetError(el, node, err, opts);
        }
      }
      continue;
    }

    if (prev) {
      cleanupRecord(prev);
      reg.delete(key);
    }

    const rec = {
      key,
      slideId: sid,
      el,
      node,
      root,
      sig,
      handle: null,
      controls: el.controls || null,
      styleEl: null,
      unsubscribers: [],
      cancelled: false,
    };
    reg.set(key, rec);

    clearWidgetError(el, node);
    syncWidgetStyle(rec, sid, el.id, el.css, trusted);

    if (!trusted) {
      renderUntrusted(root, el, opts);
      rec.handle = { onStep() {}, onAction() {}, destroy() {} };
      continue;
    }

    if (el.html) {
      root.innerHTML = el.html;
    } else if (!el.js && el.poster) {
      root.replaceChildren();
      const img = document.createElement("img");
      img.className = "widget-poster";
      img.alt = "";
      img.draggable = false;
      img.src = fileUrl(el.poster, el.poster_asset_id ? { asset_id: el.poster_asset_id } : null, opts);
      root.appendChild(img);
    } else {
      root.innerHTML = "";
    }

    const jsCode = String(el.js || "").trim();
    if (!jsCode) {
      rec.handle = { onStep() {}, onAction() {}, destroy() {} };
      continue;
    }

    const ctx = {
      step,
      slide: {
        id: slide.id,
        index: slide.index,
        number: slide.number,
        title: slide.title,
        steps: slide.steps || 1,
      },
      mode: opts.mode,
      asset: (src) => fileUrl(src, null, opts),
      setControls: (spec) => {
        if (rec.cancelled) return;
        rec.controls = spec || null;
        opts.onControls?.(el.id, rec.controls);
        opts.remote?.sync?.();
      },
      audience: {
        getSession: () => opts.remote?.getAudienceSession?.() ?? null,
        reportPhones: (n) => opts.remote?.reportAudiencePhones?.(n),
        onSession: (fn) => {
          if (typeof fn !== "function") return () => {};
          const handler = (ev) => {
            if (!rec.cancelled) fn(ev?.detail ?? null);
          };
          window.addEventListener("slides-remote:audience", handler);
          const off = () => window.removeEventListener("slides-remote:audience", handler);
          rec.unsubscribers.push(off);
          return off;
        },
        renderQRSvg: (url, qrOpts) => window.SlideRemote?.renderQRSvg?.(url, qrOpts) || "",
      },
      sync: () => opts.remote?.sync?.(),
    };

    const task = (async () => {
      const blob = new Blob([el.js], { type: "application/javascript" });
      const blobUrl = URL.createObjectURL(blob);
      try {
        const mod = await import(blobUrl);
        if (rec.cancelled) return;
        const mountFn = typeof mod.mount === "function" ? mod.mount
          : typeof mod.default === "function" ? mod.default : null;
        if (!mountFn) {
          throw new Error("Widget module must export mount(root, ctx) or default function");
        }
        const rawHandle = await mountFn(root, ctx);
        if (rec.cancelled) {
          if (rawHandle && typeof rawHandle.destroy === "function") {
            try { rawHandle.destroy(); } catch {}
          }
          return;
        }
        rec.handle = (rawHandle && typeof rawHandle === "object") ? rawHandle : {};
      } catch (err) {
        if (!rec.cancelled) {
          recordWidgetError(el, node, err, opts);
        }
      } finally {
        URL.revokeObjectURL(blobUrl);
      }
    })();

    tasks.push(task);
  }

  return Promise.all(tasks);
}

export function dispatchWidgetAction(stageEl, action, payload) {
  if (!stageEl) return;
  const reg = stageRegistry.get(stageEl);
  if (!reg) return;
  for (const rec of reg.values()) {
    if (rec.cancelled || !rec.handle || typeof rec.handle.onAction !== "function") continue;
    if (rec.node && rec.node.classList.contains("off")) continue;
    try {
      rec.handle.onAction(action, payload);
    } catch (err) {
      recordWidgetError(rec.el, rec.node, err, {});
    }
  }
}

export function activeSlideControls(stageEl, slide) {
  if (!slide) return null;
  const stageKey = stageEl ? stageKeyFor(stageEl) : null;
  const reg = stageEl ? stageRegistry.get(stageEl) : null;
  const sid = String(slide.id || "");
  const section = stageEl?.querySelector?.(`.slide[data-slide="${CSS.escape(sid)}"]`);
  const collected = [];

  for (const el of slide.elements || []) {
    if (!el || el.kind !== "html") continue;
    const node = section?.querySelector?.(`.el[data-el="${CSS.escape(el.id)}"]`);
    if (node && node.classList.contains("off")) continue;
    const rec = reg?.get(`${stageKey}:${sid}/${el.id}`);
    const ctrl = rec ? rec.controls : (el.controls || null);
    if (ctrl && Array.isArray(ctrl.items) && ctrl.items.length > 0) {
      collected.push(ctrl);
    }
  }

  if (!collected.length) return null;
  if (collected.length === 1) return collected[0];
  return {
    title: collected.find(c => c.title)?.title || "Live Controls",
    items: collected.flatMap(c => c.items),
  };
}
