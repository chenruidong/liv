// The page half of `livedeck import FILE.html` (htmlrender.py runs it in a sandboxed headless Chrome, never in the editor).
// `__ld.scene()` reads what the stage shows right now into a flat list of items at their boxes in pt on the 960 x 540
// page: texts (one per run of inline content, with its line geometry), boxes (fill, outline, corners, shadow), images,
// inline SVG (serialised with its computed look), and the elements only a picture can carry (canvas, video, controls).
// Nothing here knows any one deck: a stage, what is visible and what it looks like.
(() => {
  'use strict';
  const L = window.__ld = {};
  const PAGE_W = 960, PAGE_H = 540;
  const round = (v, n = 2) => Math.round(v * 10 ** n) / 10 ** n;
  const probe = document.createElement('canvas').getContext('2d');
  const colors = new Map();
  /** A CSS colour as [r, g, b, a] (the canvas normalises any syntax the browser knows). */
  function rgba(css) {
    if (colors.has(css)) return colors.get(css);
    probe.fillStyle = '#000000'; probe.fillStyle = css;
    const n = probe.fillStyle;
    let out;
    if (n[0] === '#') out = [parseInt(n.slice(1, 3), 16), parseInt(n.slice(3, 5), 16), parseInt(n.slice(5, 7), 16), 1];
    else { const m = n.match(/rgba?\(([^)]+)\)/); const p = m ? m[1].split(',').map(Number) : [0, 0, 0, 1]; out = [p[0], p[1], p[2], p.length > 3 ? p[3] : 1]; }
    colors.set(css, out);
    return out;
  }
  const hex2 = (v) => Math.max(0, Math.min(255, Math.round(v))).toString(16).padStart(2, '0');
  /** The colour as #rrggbb, or rgba(...) when it is translucent after `alpha` (the opacity of the element and its parents). */
  function css(c, alpha = 1) {
    const a = c[3] * alpha;
    return a >= 0.995 ? `#${hex2(c[0])}${hex2(c[1])}${hex2(c[2])}` : `rgba(${Math.round(c[0])}, ${Math.round(c[1])}, ${Math.round(c[2])}, ${round(a, 3)})`;
  }
  const clear = (c, alpha = 1) => c[3] * alpha < 0.004;

  // ------------------------------------------------------------------------------------------------ assets ---
  const assets = [], assetIds = new Map();
  /** A big string (a picture's data URL, an SVG's markup) kept once; items carry its number. */
  function asset(kind, value) {
    const key = kind + ':' + value;
    if (!assetIds.has(key)) { assetIds.set(key, assets.length); assets.push({ kind, value }); }
    return assetIds.get(key);
  }
  L.asset = (i) => assets[i];

  // ------------------------------------------------------------------------------------------------- stage ---
  let stage = null;
  const RATIOS = [16 / 9, 4 / 3, 16 / 10, 3 / 2, 1];
  /** The stage: `selector` when given, else the largest visible box with a slide's proportions, outermost among equals;
   *  a box the size of the window is the page's own shell and counts only when nothing smaller is shaped like a slide. */
  L.findStage = (selector) => {
    if (selector) { stage = document.querySelector(selector); return !!stage; }
    const vw = innerWidth, vh = innerHeight;
    const found = [];
    for (const el of document.body.querySelectorAll('*')) {
      const r = el.getBoundingClientRect();
      if (r.width < 0.25 * vw || r.height < 0.25 * vh) continue;
      const cs = getComputedStyle(el);
      if (cs.display === 'none' || cs.visibility === 'hidden') continue;
      const ratio = r.width / r.height;
      if (!RATIOS.some((x) => Math.abs(ratio / x - 1) < 0.02)) continue;
      found.push({ el, area: r.width * r.height, shell: r.width >= 0.98 * vw && r.height >= 0.98 * vh });
    }
    const pool = found.some((f) => !f.shell) ? found.filter((f) => !f.shell) : found.slice().reverse();
    let best = null, area = 0;
    for (const f of pool) if (f.area > area * 1.001) { best = f.el; area = f.area; }
    stage = best;
    return !!stage;
  };
  L.stageInfo = () => {
    if (!stage) return null;
    const r = stage.getBoundingClientRect();
    return { tag: stage.tagName.toLowerCase(), id: stage.id, cls: String(stage.className || '').slice(0, 60), rect: [r.left, r.top, r.width, r.height] };
  };
  /** The stage's own background (or the nearest opaque one above it) as a CSS colour, for the page. */
  function stageBackground() {
    for (let el = stage; el; el = el.parentElement) {
      const cs = getComputedStyle(el);
      if (cs.backgroundImage !== 'none' && /gradient/.test(cs.backgroundImage)) return splitLayers(cs.backgroundImage).filter((l) => /gradient\(/.test(l)).join(', ');
      const c = rgba(cs.backgroundColor);
      if (c[3] > 0.99) return css(c);
    }
    return '#ffffff';
  }
  function splitLayers(value) {
    const out = [];
    let depth = 0, from = 0;
    for (let i = 0; i < value.length; i++) {
      if (value[i] === '(') depth++; else if (value[i] === ')') depth--;
      else if (value[i] === ',' && depth === 0) { out.push(value.slice(from, i).trim()); from = i + 1; }
    }
    out.push(value.slice(from).trim());
    return out.filter(Boolean);
  }
  function firstLayer(value) {
    let depth = 0;
    for (let i = 0; i < value.length; i++) {
      if (value[i] === '(') depth++; else if (value[i] === ')') depth--; else if (value[i] === ',' && depth === 0) return value.slice(0, i).trim();
    }
    return value.trim();
  }

  // ---------------------------------------------------------------------------------------------- geometry ---
  const SKIP = new Set(['SCRIPT', 'STYLE', 'NOSCRIPT', 'TEMPLATE', 'HEAD', 'META', 'LINK', 'TITLE', 'BR', 'WBR', 'DATALIST', 'MAP', 'AREA']);
  const RASTER = new Set(['CANVAS', 'VIDEO', 'IFRAME', 'INPUT', 'SELECT', 'TEXTAREA', 'OBJECT', 'EMBED', 'PROGRESS', 'METER']);
  const px = (v) => { const n = parseFloat(v); return Number.isFinite(n) ? n : 0; };

  /** One scene: every visible item of the stage in document order. */
  L.scene = () => {
    const R = stage.getBoundingClientRect();
    const k = Math.min(PAGE_W / R.width, PAGE_H / R.height);
    const ox = (PAGE_W - R.width * k) / 2, oy = (PAGE_H - R.height * k) / 2;
    const items = [], dropped = {};
    const note = (what) => { dropped[what] = (dropped[what] || 0) + 1; };
    const X = (v) => round(ox + (v - R.left) * k, 2), Y = (v) => round(oy + (v - R.top) * k, 2);
    const pt = (v, s) => round(v * s * k, 2);
    const boxOf = (r) => [X(r.left), Y(r.top), round(r.width * k, 2), round(r.height * k, 2)];
    const inStage = (r) => r.right > R.left + 1 && r.left < R.right - 1 && r.bottom > R.top + 1 && r.top < R.bottom - 1;

    function scaleOf(cs) {
      let s = 1, rot = 0;
      if (cs.transform && cs.transform !== 'none') { const m = new DOMMatrix(cs.transform); s *= Math.hypot(m.a, m.b) || 1; rot = Math.atan2(m.b, m.a) * 180 / Math.PI; }
      if (cs.scale && cs.scale !== 'none') s *= parseFloat(cs.scale) || 1;
      return { s, rot };
    }
    const pathOf = (el) => { const p = []; for (let n = el; n && n !== stage; n = n.parentNode) p.unshift(Array.prototype.indexOf.call(n.parentNode.childNodes, n)); return p; };
    const keyOf = (path, suffix) => path.join('.') + suffix;
    function push(item, path, suffix, sub = 0) { item.path = path.concat([sub]); item.key = keyOf(path, suffix); items.push(item); return item; }

    /** The look of a box (fill, outline, corners, shadow) in pt; `borders` are the sides that are not one even outline. */
    function decoration(el, cs, rect, ctx, host) {
      const out = {}, extra = [];
      const bg = rgba(cs.backgroundColor);
      const image = cs.backgroundImage;
      const layers = [];
      if (image && image !== 'none') {
        for (const layer of splitLayers(image)) {
          if (/gradient\(/.test(layer)) layers.push(layer.replace(/rgba?\([^)]*\)/g, (m) => css(rgba(m), ctx.alpha)).replace(/\s+/g, ' '));
          else note('background image');
        }
      }
      if (!clear(bg, ctx.alpha)) layers.push(css(bg, ctx.alpha));          // the colour is the last layer of a background
      if (layers.length) out.fill = layers.join(', ');
      const w = ['Top', 'Right', 'Bottom', 'Left'].map((s) => px(cs['border' + s + 'Width']));
      const st = ['Top', 'Right', 'Bottom', 'Left'].map((s) => cs['border' + s + 'Style']);
      const col = ['Top', 'Right', 'Bottom', 'Left'].map((s) => rgba(cs['border' + s + 'Color']));
      const on = w.map((v, i) => v > 0.05 && st[i] !== 'none' && st[i] !== 'hidden' && !clear(col[i], ctx.alpha));
      if (on.every(Boolean) && w.every((v) => Math.abs(v - w[0]) < 0.05) && st.every((v) => v === st[0]) && col.every((c) => c.join() === col[0].join())) {
        out.stroke = css(col[0], ctx.alpha); out.width = pt(w[0], ctx.s);
        if (st[0] === 'dashed' || st[0] === 'dotted') out.dash = st[0];
      } else if (on.some(Boolean)) {
        const [x, y, bw, bh] = boxOf(rect);
        const sides = [['t', 0], ['r', 1], ['b', 2], ['l', 3]];
        for (const [name, i] of sides) {
          if (!on[i]) continue;
          const t = round(w[i] * ctx.s * k, 2);
          const box = name === 't' ? [x, y, bw, t] : name === 'b' ? [x, round(y + bh - t, 2), bw, t] : name === 'l' ? [x, y, t, bh] : [round(x + bw - t, 2), y, t, bh];
          extra.push({ side: name, box, fill: css(col[i], ctx.alpha) });
        }
      }
      const radius = ['TopLeft', 'TopRight', 'BottomRight', 'BottomLeft'].map((c) => {
        const v = cs['border' + c + 'Radius'].split(' ')[0];
        if (v.endsWith('%')) return parseFloat(v) / 100 * Math.min(rect.width, rect.height);
        return px(v) * ctx.s;
      }).map((v) => Math.min(v, Math.min(rect.width, rect.height) / 2));
      if (radius.some((v) => v > 0.2)) { const r = radius.map((v) => round(v * k, 2)); out.radius = r.every((v) => v === r[0]) ? r[0] : r; }
      const shadow = cs.boxShadow && cs.boxShadow !== 'none' ? firstLayer(cs.boxShadow) : '';
      if (shadow && !/inset/.test(shadow)) {
        const colorMatch = shadow.match(/(rgba?\([^)]*\)|#[0-9a-f]+)/i);
        const nums = shadow.replace(/(rgba?\([^)]*\)|#[0-9a-f]+)/i, '').trim().split(/\s+/).map(px);
        const c = colorMatch ? rgba(colorMatch[1]) : [0, 0, 0, 0.3];
        if (nums.length >= 2 && !clear(c, ctx.alpha) && (nums[0] || nums[1] || nums[2])) out.shadow = [pt(nums[0], ctx.s), pt(nums[1], ctx.s), pt(nums[2] || 0, ctx.s), css(c, ctx.alpha)];
      }
      return { look: out, borders: extra };
    }
    const decorated = (look, borders) => !!(look.fill || look.stroke || look.shadow || borders.length);

    // --------------------------------------------------------------------------------------------- text ---
    function famKind(stack) {
      const first = (stack.split(',')[0] || '').replace(/["']/g, '').trim().toLowerCase();
      const all = stack.toLowerCase();
      if (/mono|menlo|consolas|courier|monaco|code/.test(first)) return { name: first, kind: 'mono' };
      if (/^(serif|georgia|times|cambria|garamond|palatino|book|ui-serif)/.test(first) || (/serif/.test(first) && !/sans/.test(first))) return { name: first, kind: 'serif' };
      if (!first && /monospace/.test(all)) return { name: 'monospace', kind: 'mono' };
      return { name: first, kind: 'sans' };
    }
    function transformText(t, cs) {
      switch (cs.textTransform) {
        case 'uppercase': return t.toUpperCase();
        case 'lowercase': return t.toLowerCase();
        case 'capitalize': return t.replace(/(^|\s)(\S)/g, (m, a, b) => a + b.toUpperCase());
        default: return t;
      }
    }
    /** The text nodes (and line breaks) of a run in order, each with the computed style of its parent. */
    function runParts(nodes) {
      const parts = [];
      const visit = (n) => {
        if (n.nodeType === 3) { parts.push({ node: n, el: n.parentElement }); return; }
        if (n.nodeType !== 1 || SKIP.has(n.tagName) && n.tagName !== 'BR') return;
        if (n.tagName === 'BR') { parts.push({ br: true, el: n }); return; }
        const cs = getComputedStyle(n);
        if (cs.display === 'none') return;
        n.childNodes.forEach(visit);
      };
      nodes.forEach(visit);
      return parts;
    }
    function lineRects(parts) {
      const rects = [];
      for (const p of parts) {
        if (!p.node || !p.text) continue;
        const range = document.createRange();
        range.selectNodeContents(p.node);
        for (const r of range.getClientRects()) if (r.width > 0.3 && r.height > 0.3) rects.push(r);
      }
      rects.sort((a, b) => a.top - b.top || a.left - b.left);
      const lines = [];
      for (const r of rects) {
        const line = lines.find((l) => Math.min(l.bottom, r.bottom) - Math.max(l.top, r.top) > 0.5 * Math.min(l.bottom - l.top, r.height));
        if (line) { line.top = Math.min(line.top, r.top); line.bottom = Math.max(line.bottom, r.bottom); line.left = Math.min(line.left, r.left); line.right = Math.max(line.right, r.right); }
        else lines.push({ top: r.top, bottom: r.bottom, left: r.left, right: r.right });
      }
      return lines.sort((a, b) => a.top - b.top);
    }
    const PRE = /^(pre|pre-wrap|pre-line|break-spaces)$/;
    /** One text item for a run of inline content inside `host`; null when it shows nothing. */
    function textItem(host, hcs, nodes, ctx, path, first, shape) {
      const parts = runParts(nodes);
      let text = '';
      for (const p of parts) {
        if (p.br) { text += '\n'; continue; }
        const cs = getComputedStyle(p.el);
        if (cs.visibility !== 'visible') { p.text = ''; continue; }
        let t = p.node.data;
        t = PRE.test(cs.whiteSpace) ? t : t.replace(/[ \t\r\n\f]+/g, ' ');
        t = transformText(t, cs);
        p.text = t;
        text += t;
      }
      text = text.replace(/ *\n */g, '\n').replace(/^[ \n]+|[ \n]+$/g, '');
      if (!text || !/\S/.test(text)) return null;
      const lines = lineRects(parts);
      if (!lines.length) return null;
      // the dominant style: the part with the most characters
      let top = null; const seen = new Set();
      for (const p of parts) {
        if (!p.text || !p.text.trim()) continue;
        if (!top || p.text.length > top.text.length) top = p;
        const cs = getComputedStyle(p.el);
        seen.add([cs.fontSize, cs.fontWeight, cs.fontStyle, cs.color, cs.fontFamily].join('|'));
      }
      const cs = getComputedStyle(top.el);
      const fs = px(cs.fontSize), S = ctx.s;
      const fv = fs * S;                                          // font size in visual px
      const nl = lines.length;
      const contentH = lines[0].bottom - lines[0].top;
      const lhCss = cs.lineHeight === 'normal' ? 0 : px(cs.lineHeight) * S;
      let pitch = 0;
      if (nl > 1) { const d = []; for (let i = 1; i < nl; i++) d.push(lines[i].top - lines[i - 1].top); d.sort((a, b) => a - b); pitch = d[Math.floor(d.length / 2)]; }
      const lh = nl > 1 ? pitch : (lhCss || contentH);
      const boxTop = lhCss || nl > 1 ? lines[0].top - (lh - contentH) / 2 : lines[0].top;
      const boxH = nl > 1 ? pitch * (nl - 1) + lh : lh;
      const hr = host.getBoundingClientRect();
      const pl = px(hcs.paddingLeft) * S, pr = px(hcs.paddingRight) * S, bl = px(hcs.borderLeftWidth) * S, br = px(hcs.borderRightWidth) * S;
      let cl = hr.left + bl + pl, cr = hr.right - br - pr;       // the host's content box
      const tl = Math.min(...lines.map((l) => l.left)), trr = Math.max(...lines.map((l) => l.right));
      let align = 'left', offsetX = 0;
      const ta = hcs.textAlign;
      const tol = Math.max(1.5, fv * 0.08);
      if (nl === 1) {
        if (Math.abs(tl - cl) <= tol) align = 'left';
        else if (Math.abs(trr - cr) <= tol) align = 'right';
        else if (Math.abs((tl - cl) - (cr - trr)) <= tol) align = 'center';
        else { align = 'left'; offsetX = tl - cl; cl = tl; cr = Math.max(trr, cr > tl ? Math.min(cr, trr + fv) : trr); }
      } else if (ta === 'center') align = 'center';
      else if (ta === 'right' || ta === 'end') align = 'right';
      else if (tl - cl > tol && ta !== 'center') { offsetX = tl - cl; cl = tl; cr = Math.max(trr, Math.min(cr, trr + fv)); }
      if (cr - cl < trr - tl) { cl = Math.min(cl, tl); cr = Math.max(cr, trr); }
      const maxLine = Math.max(...lines.map((l) => l.right - l.left));
      const soft = nl > text.split('\n').length;                   // some line break is the page's wrapping, not the text's own
      if (nl > 1 && !shape && soft && maxLine < 0.9 * (cr - cl)) {  // balanced or narrowed text: a box as wide as its widest line wraps it the same
        const w = Math.min(cr - cl, maxLine * 1.04 + 2);
        if (align === 'center') cl = (cl + cr) / 2 - w / 2; else if (align === 'right') cl = cr - w;
        cr = cl + w;
      }
      const style = {
        size: round(fs * S * k, 2), weight: parseInt(cs.fontWeight, 10) >= 600 || cs.fontWeight === 'bold' ? 'bold' : 'normal',
        italic: cs.fontStyle === 'italic' || cs.fontStyle === 'oblique', align,
        color: css(rgba(cs.color), ctx.alpha), leading: round(lh / fv, 4),
      };
      const ls = px(cs.letterSpacing);
      if (cs.letterSpacing !== 'normal' && Math.abs(ls) > 0.01) style.tracking = round(ls / fs, 4);
      const fam = famKind(cs.fontFamily);
      let valign = null, extraTop = 0;
      if (shape) {                                       // where the text block sits in its shape's height
        const padT = (px(hcs.paddingTop) + px(hcs.borderTopWidth)) * S, padB = (px(hcs.paddingBottom) + px(hcs.borderBottomWidth)) * S;
        const above = boxTop - (hr.top + padT), below = (hr.bottom - padB) - (boxTop + boxH);
        if (Math.abs(above) > 1.5) {
          if (Math.abs(above - below) <= 2.5) valign = 'middle';
          else if (Math.abs(below) <= 1.5) valign = 'bottom';
          else extraTop = above * k;
        }
      }
      const item = {
        kind: 'text', text, style, font: fam, lines: nl, mixed: seen.size > 1, valign, extraTop: round(extraTop, 2), offsetX: round(offsetX * k, 2),
        box: [X(cl), Y(boxTop), round((cr - cl) * k, 2), round(boxH * k, 2)],
        textWidth: round(maxLine * k, 2), soft, tag: host.tagName.toLowerCase(),
      };
      if (/^h[1-6]$/.test(item.tag) || host.getAttribute('role') === 'heading') item.heading = true;
      if (shape) item.shape = true;
      return item;
    }

    // ------------------------------------------------------------------------------------------ the walk ---
    function inlineLevel(el, cs) {
      if (SKIP.has(el.tagName) && el.tagName !== 'BR') return false;
      if (el.tagName === 'BR') return true;
      if (el.tagName === 'SVG' || el.tagName === 'svg' || el instanceof SVGElement) return false;
      if (el.tagName === 'IMG' || RASTER.has(el.tagName) || el.tagName === 'BUTTON') return false;
      if (cs.display !== 'inline') return false;
      if (cs.position === 'absolute' || cs.position === 'fixed' || cs.float !== 'none') return false;
      return true;
    }

    function walk(el, ctx) {
      if (SKIP.has(el.tagName)) return;
      const cs = getComputedStyle(el);
      if (cs.display === 'none' || cs.display === 'contents' && false) return;
      const alpha = ctx.alpha * (cs.opacity === '' ? 1 : parseFloat(cs.opacity));
      if (alpha < 0.01) return;
      const own = scaleOf(cs);
      const c = { alpha, s: ctx.s * own.s, rot: own.rot, clip: ctx.clip };
      const rect = el.getBoundingClientRect();
      const path = pathOf(el);
      const visible = cs.visibility === 'visible';
      // clipping ancestors: an element wholly outside one is not shown
      if (/(hidden|clip|auto|scroll)/.test(cs.overflowX + cs.overflowY) && el !== stage) {
        const cr = { left: Math.max(ctx.clip.left, rect.left), top: Math.max(ctx.clip.top, rect.top), right: Math.min(ctx.clip.right, rect.right), bottom: Math.min(ctx.clip.bottom, rect.bottom) };
        c.clip = cr;
      }
      const outside = (r) => r.right <= c.clip.left + 0.5 || r.left >= c.clip.right - 0.5 || r.bottom <= c.clip.top + 0.5 || r.top >= c.clip.bottom - 0.5 || !inStage(r);
      const tag = el.tagName.toUpperCase();

      if (el instanceof SVGSVGElement) { if (visible && rect.width > 0.5 && rect.height > 0.5 && !outside(rect)) svgItem(el, cs, rect, c, path); return; }
      if (el instanceof SVGElement) return;
      if (tag === 'IMG') { if (visible && !outside(rect)) imgItem(el, cs, rect, c, path); return; }
      if (RASTER.has(tag)) {
        if (visible && rect.width > 2 && rect.height > 2 && !outside(rect)) {
          const { look } = decoration(el, cs, rect, c, el);
          const item = push({ kind: 'raster', box: boxOf(rect), element: tag.toLowerCase(), look }, path, '#raster');
          note('picture of ' + (/^[aeiou]/i.test(tag) ? 'an ' : 'a ') + tag.toLowerCase());
          el.setAttribute('data-ld-key', item.key);
        }
        return;
      }

      // children: runs of inline content and block pieces, in order
      const runs = [], blocks = [];
      let cur = null;
      const flush = () => { if (cur) { runs.push(cur); cur = null; } };
      // an inline element inside a run does not end it: one run stays open across them
      (function gather() {
        const top = [];
        const walkInline = (parent) => {
          parent.childNodes.forEach((n, i) => {
            if (n.nodeType === 3) {
              if (!cur && !/\S/.test(n.data)) return;
              cur = cur || { nodes: [], first: pathOf(parent).concat([i]) };
              cur.nodes.push(n);
            } else if (n.nodeType === 1) {
              if (n.tagName === 'BR') { if (cur) cur.nodes.push(n); return; }
              if (SKIP.has(n.tagName)) return;
              const ncs = getComputedStyle(n);
              if (ncs.display === 'none') return;
              if (inlineLevel(n, ncs)) {
                const r = n.getBoundingClientRect();
                const nd = decoration(n, ncs, r, c, n);
                if (decorated(nd.look, nd.borders) && r.height > 0) { flush(); blocks.push(n); }
                else {
                  // a plain inline element: its text joins the run (as one node group), its replaced children are pieces
                  const inner = n.querySelectorAll('img, svg, canvas, video, input, button, select, textarea');
                  if (inner.length) { walkInline(n); }
                  else { cur = cur || { nodes: [], first: pathOf(parent).concat([i]) }; cur.nodes.push(n); }
                }
              } else { flush(); blocks.push(n); }
            }
          });
        };
        walkInline(el);
        flush();
      })();

      const { look, borders } = decoration(el, cs, rect, c, el);
      const isStage = el === stage;
      const deco = !isStage && visible && decorated(look, borders) && rect.width > 0.5 && rect.height > 0.5 && !outside(rect);
      const shapeRun = deco && runs.length === 1 && blocks.length === 0;

      if (isStage) {
        // the stage's own paint is the page's background (read separately); its pseudo-elements and children are walked
      } else if (deco && !shapeRun) {
        if (look.fill || look.stroke || look.shadow) {
          const item = push({ kind: 'rect', box: boxOf(rect), look, own: true }, path, '#box', -1);
          if (Math.abs(own.rot) > 0.5) { item.rotate = round(own.rot, 2); item.box = rotatedBox(el, rect, c); }
        }
        borders.forEach((b, i) => push({ kind: 'rect', box: b.box, look: { fill: b.fill }, side: b.side }, path, '#side-' + b.side, -1));
        // a tri-colour border triangle (a CSS arrow head) has no fill: a path
        triangle(el, cs, rect, c, path, '');
      } else if (!isStage && visible && !outside(rect)) {
        triangle(el, cs, rect, c, path, '');
      }
      pseudo(el, cs, rect, c, path, '::before');

      if (visible || runs.length) {
        for (const run of runs) {
          if (!visible) break;
          const item = textItem(el, cs, run.nodes, c, path, run.first, shapeRun);
          if (!item || (item.box[3] <= 0)) continue;
          if (outside({ left: R.left + (item.box[0] - ox) / k, right: R.left + (item.box[0] + item.box[2] - ox) / k, top: R.top + (item.box[1] - oy) / k, bottom: R.top + (item.box[1] + item.box[3] - oy) / k })) continue;
          if (shapeRun) {
            const [bx, by, bw, bh] = boxOf(rect);
            item.look = look; item.box = [bx, by, bw, bh];
            item.inset = [round(pt(px(cs.paddingLeft) + px(cs.borderLeftWidth), c.s) + item.offsetX, 2), round(pt(px(cs.paddingTop) + px(cs.borderTopWidth), c.s) + item.extraTop, 2),
              pt(px(cs.paddingRight) + px(cs.borderRightWidth), c.s), pt(px(cs.paddingBottom) + px(cs.borderBottomWidth), c.s)];
            item.shapeText = true;
            if (own.rot && Math.abs(own.rot) > 0.5) { item.rotate = round(own.rot, 2); item.box = rotatedBox(el, rect, c); }
          }
          push(item, run.first, '#text');
          if (shapeRun) borders.forEach((b) => push({ kind: 'rect', box: b.box, look: { fill: b.fill }, side: b.side }, path, '#side-' + b.side, -1));
        }
      }
      for (const child of blocks) walk(child, c);
      pseudo(el, cs, rect, c, path, '::after');
    }

    function rotatedBox(el, rect, c) {
      const w = el.offsetWidth * c.s, h = el.offsetHeight * c.s;
      const cx = rect.left + rect.width / 2, cy = rect.top + rect.height / 2;
      return [X(cx - w / 2), Y(cy - h / 2), round(w * k, 2), round(h * k, 2)];
    }

    /** A box with no content and one coloured border between two clear ones is how CSS draws an arrow head. */
    function triangle(el, cs, rect, c, path, which) {
      const w = ['Top', 'Right', 'Bottom', 'Left'].map((s) => px(cs['border' + s + 'Width']));
      const col = ['Top', 'Right', 'Bottom', 'Left'].map((s) => rgba(cs['border' + s + 'Color']));
      const solid = w.map((v, i) => v > 0.05 && !clear(col[i], c.alpha) && cs['border' + ['Top', 'Right', 'Bottom', 'Left'][i] + 'Style'] === 'solid');
      const cw = rect.width - (w[1] + w[3]) * c.s, ch = rect.height - (w[0] + w[2]) * c.s;
      if (solid.filter(Boolean).length !== 1 || cw > 0.6 || ch > 0.6) return false;
      const i = solid.indexOf(true);
      const W = rect.width / c.s, H = rect.height / c.s;
      const pts = [[[0, 0], [w[3], w[0]], [W - w[1], w[0]], [W, 0]],
        [[W, 0], [W - w[1], w[0]], [W - w[1], H - w[2]], [W, H]],
        [[0, H], [w[3], H - w[2]], [W - w[1], H - w[2]], [W, H]],
        [[0, 0], [w[3], w[0]], [w[3], H - w[2]], [0, H]]][i];
      const uniq = []; pts.forEach((p) => { if (!uniq.some((q) => Math.abs(q[0] - p[0]) < 0.1 && Math.abs(q[1] - p[1]) < 0.1)) uniq.push(p); });
      const d = uniq.map((p, n) => (n ? 'L' : 'M') + round(p[0], 2) + ' ' + round(p[1], 2)).join(' ') + ' Z';
      push({ kind: 'path', box: boxOf(rect), d, view: [round(W, 2), round(H, 2)], look: { fill: css(col[i], c.alpha) } }, path, '#tri' + which, -1);
      return true;
    }

    /** ::before / ::after that draw something (a decoration or a short text) at a place the computed style gives. */
    function pseudo(el, cs, rect, c, path, which) {
      const ps = getComputedStyle(el, which);
      if (!ps || ps.content === 'none' || ps.content === 'normal' || ps.display === 'none' || ps.visibility !== 'visible') return;
      if (ps.position !== 'absolute' && ps.position !== 'fixed') {
        const text = ps.content.replace(/^["']|["']$/g, '');
        if (text && ps.content !== '""' && ps.content[0] !== 'c' && ps.content[0] !== 'a') note('generated text');   // counters, attr(), url(): not read
        else if (ps.content === '""') { const nd = px(ps.width) * c.s > 0.5 || px(ps.height) * c.s > 0.5; if (nd) note('inline generated shape'); }
        return;
      }
      let cb = el;
      while (cb && getComputedStyle(cb).position === 'static') cb = cb.parentElement;
      const bb = cb ? cb.getBoundingClientRect() : R;
      const bcs = cb ? getComputedStyle(cb) : null;
      const bx = bb.left + (bcs ? px(bcs.borderLeftWidth) * c.s : 0), by = bb.top + (bcs ? px(bcs.borderTopWidth) * c.s : 0);
      const bw = bb.width - (bcs ? (px(bcs.borderLeftWidth) + px(bcs.borderRightWidth)) * c.s : 0), bh = bb.height - (bcs ? (px(bcs.borderTopWidth) + px(bcs.borderBottomWidth)) * c.s : 0);
      const wv = px(ps.width) * c.s + (px(ps.borderLeftWidth) + px(ps.borderRightWidth) + px(ps.paddingLeft) + px(ps.paddingRight)) * c.s * (ps.boxSizing === 'border-box' ? 0 : 1);
      const hv = px(ps.height) * c.s + (px(ps.borderTopWidth) + px(ps.borderBottomWidth) + px(ps.paddingTop) + px(ps.paddingBottom)) * c.s * (ps.boxSizing === 'border-box' ? 0 : 1);
      const x = ps.left !== 'auto' ? bx + px(ps.left) * c.s : ps.right !== 'auto' ? bx + bw - px(ps.right) * c.s - wv : rect.left;
      const y = ps.top !== 'auto' ? by + px(ps.top) * c.s : ps.bottom !== 'auto' ? by + bh - px(ps.bottom) * c.s - hv : rect.top;
      const pr = { left: x, top: y, right: x + wv, bottom: y + hv, width: wv, height: hv };
      if (wv < 0.2 && hv < 0.2 && !triangleSized(ps)) return;
      const pa = c.alpha * parseFloat(ps.opacity);
      const cc = { alpha: pa, s: c.s };
      if (triangle({}, ps, pr, cc, path, which)) return;
      const { look, borders } = decoration(null, ps, pr, cc, null);
      if (decorated(look, borders) && inStage(pr)) {
        if (look.fill || look.stroke || look.shadow) push({ kind: 'rect', box: boxOf(pr), look, own: true }, path, '#box' + which, which === '::before' ? -1 : 9999);
        borders.forEach((b) => push({ kind: 'rect', box: b.box, look: { fill: b.fill }, side: b.side }, path, '#side-' + b.side + which, which === '::before' ? -1 : 9999));
      }
    }
    const triangleSized = (ps) => px(ps.borderLeftWidth) + px(ps.borderRightWidth) + px(ps.borderTopWidth) + px(ps.borderBottomWidth) > 0;

    // ---------------------------------------------------------------------------------------- pictures ---
    function imgItem(el, cs, rect, c, path) {
      const src = el.currentSrc || el.src;
      if (!el.complete || !el.naturalWidth) { note('picture that did not load'); return; }
      const pad = [px(cs.paddingLeft), px(cs.paddingTop), px(cs.paddingRight), px(cs.paddingBottom)].map((v) => v * c.s);
      const bd = [px(cs.borderLeftWidth), px(cs.borderTopWidth), px(cs.borderRightWidth), px(cs.borderBottomWidth)].map((v) => v * c.s);
      const inner = { left: rect.left + pad[0] + bd[0], top: rect.top + pad[1] + bd[1], right: rect.right - pad[2] - bd[2], bottom: rect.bottom - pad[3] - bd[3] };
      const iw = inner.right - inner.left, ih = inner.bottom - inner.top;
      const nw = el.naturalWidth, nh = el.naturalHeight;
      const fit = cs.objectFit;
      let drawn = { left: inner.left, top: inner.top, width: iw, height: ih }, crop = null;
      // object-position: where the picture sits in the room it has left over (or, for cover, what it loses): a share or a length
      const op = (cs.objectPosition || '50% 50%').split(/\s+/);
      const place = (v, free) => (v === undefined ? 0.5 * free : /%$/.test(v) ? free * parseFloat(v) / 100 : px(v) * c.s);
      if (fit === 'contain' || fit === 'scale-down' || fit === 'none') {
        const s = fit === 'none' ? c.s : Math.min(iw / nw, ih / nh);
        const w = nw * s, h = nh * s;
        drawn = { left: inner.left + place(op[0], iw - w), top: inner.top + place(op[1], ih - h), width: w, height: h };
      } else if (fit === 'cover') {
        const s = Math.max(iw / nw, ih / nh);
        const w = nw * s, h = nh * s;
        const cx0 = Math.min(1, Math.max(0, -place(op[0], iw - w) / w)), cy0 = Math.min(1, Math.max(0, -place(op[1], ih - h) / h));
        const cx1 = cx0 + iw / w, cy1 = cy0 + ih / h;
        if (cx0 > 0.001 || cy0 > 0.001 || cx1 < 0.999 || cy1 < 0.999) crop = [round(cx0, 4), round(cy0, 4), round(Math.min(1, cx1), 4), round(Math.min(1, cy1), 4)];
      }
      const dec = decoration(el, cs, rect, c, el);
      const item = { kind: 'image', box: boxOf({ left: drawn.left, top: drawn.top, width: drawn.width, height: drawn.height }), natural: [nw, nh], alt: el.alt || '', look: {} };
      if (Math.abs(c.rot) > 0.5 && /^data:/.test(src)) { item.rotate = round(c.rot, 2); item.box = rotatedBox(el, rect, c); }
      if (crop) item.crop = crop;
      if (dec.look.radius) item.look.radius = dec.look.radius;
      if (dec.look.shadow) item.look.shadow = dec.look.shadow;
      if (alphaLess(c)) item.alpha = round(c.alpha, 3);
      if (dec.look.fill || dec.look.stroke) push({ kind: 'rect', box: boxOf(rect), look: { fill: dec.look.fill, stroke: dec.look.stroke, width: dec.look.width, radius: dec.look.radius } }, path, '#imgbox', -1);
      if (/^data:/.test(src)) item.asset = asset('data', src);
      else { item.raster = true; el.setAttribute('data-ld-key', keyOf(path, '#img')); note('picture drawn as seen'); }
      push(item, path, '#img');
    }
    const alphaLess = (c) => c.alpha < 0.995;

    const SVG_PROPS = ['fill', 'fill-opacity', 'fill-rule', 'stroke', 'stroke-width', 'stroke-opacity', 'stroke-linecap', 'stroke-linejoin',
      'stroke-dasharray', 'stroke-dashoffset', 'stroke-miterlimit', 'opacity', 'font-size', 'font-weight', 'font-style', 'letter-spacing',
      'text-anchor', 'dominant-baseline', 'text-decoration', 'visibility', 'display', 'paint-order', 'vector-effect', 'mix-blend-mode'];
    function svgItem(el, cs, rect, c, path) {
      if (el.querySelector('use, foreignObject, image, filter, mask, clipPath, linearGradient, radialGradient, pattern')) {
        // references to other parts of the page or paint servers: keep them only when every target is inside this svg
        const refs = Array.from(el.querySelectorAll('use')).map((u) => (u.getAttribute('href') || u.getAttribute('xlink:href') || '').replace('#', ''));
        if (refs.some((id) => id && !el.querySelector('#' + CSS.escape(id))) || el.querySelector('foreignObject')) { rasterSvg(el, rect, path, c); return; }
      }
      const clone = el.cloneNode(true);
      const origs = [el, ...el.querySelectorAll('*')], clones = [clone, ...clone.querySelectorAll('*')];
      for (let i = 0; i < origs.length; i++) {
        const o = origs[i], n = clones[i], ocs = getComputedStyle(o);
        if (ocs.display === 'none') { n.setAttribute('style', 'display:none'); continue; }
        const decl = [];
        for (const p of SVG_PROPS) { const v = ocs.getPropertyValue(p); if (v && !(i === 0 && (p === 'opacity' || p === 'display'))) decl.push(`${p}:${v}`); }
        if (/^(text|tspan)$/.test(o.tagName)) decl.push('font-family:' + ocs.fontFamily);
        if (o.tagName !== 'svg' && ocs.transform && ocs.transform !== 'none' && !o.hasAttribute('transform')) decl.push('transform:' + ocs.transform);
        n.setAttribute('style', decl.join(';'));
        n.removeAttribute('class'); n.removeAttribute('id');
      }
      const size = [el.clientWidth || rect.width / c.s, el.clientHeight || rect.height / c.s];
      clone.setAttribute('xmlns', 'http://www.w3.org/2000/svg');
      clone.setAttribute('xmlns:xlink', 'http://www.w3.org/1999/xlink');
      if (!clone.getAttribute('viewBox')) clone.setAttribute('viewBox', `0 0 ${round(size[0], 2)} ${round(size[1], 2)}`);
      clone.setAttribute('width', round(size[0], 2)); clone.setAttribute('height', round(size[1], 2));
      clone.setAttribute('style', 'overflow:' + (cs.overflow === 'hidden' ? 'hidden' : 'visible'));
      const item = { kind: 'svg', box: boxOf(rect), asset: asset('svg', new XMLSerializer().serializeToString(clone)), look: {} };
      if (alphaLess(c)) item.alpha = round(c.alpha, 3);
      const text = (el.textContent || '').replace(/\s+/g, ' ').trim();
      if (text) item.text = text.slice(0, 120);
      const label = el.getAttribute('aria-label'); if (label) item.alt = label;
      if (c.rot && Math.abs(c.rot) > 0.5) item.rotate = round(c.rot, 2);
      push(item, path, '#svg');
    }
    function rasterSvg(el, rect, path, c) {
      const item = push({ kind: 'raster', box: boxOf(rect), element: 'svg', look: {} }, path, '#raster');
      note('picture of an svg that uses other parts of the page');
      el.setAttribute('data-ld-key', item.key);
    }

    const sr = stage.getBoundingClientRect();
    const startCs = getComputedStyle(stage);
    const ctx0 = { alpha: 1, s: 1, clip: { left: sr.left, top: sr.top, right: sr.right, bottom: sr.bottom } };
    // the scale of the stage's ancestors (a CSS-scaled canvas)
    for (let n = stage; n; n = n.parentElement) { const own = scaleOf(getComputedStyle(n)); ctx0.s *= own.s; }
    walk(stage, Object.assign({}, ctx0, { s: ctx0.s / scaleOf(startCs).s }));
    // document order: by path, then by sub-order (a box before its text before its children, ::after last)
    items.sort((a, b) => { const n = Math.min(a.path.length, b.path.length); for (let i = 0; i < n; i++) if (a.path[i] !== b.path[i]) return a.path[i] - b.path[i]; return a.path.length - b.path.length; });
    return { page: [PAGE_W, PAGE_H], scale: round(k, 5), stage: [R.left, R.top, R.width, R.height], bg: stageBackground(), hash: location.pathname + location.search + location.hash, items, dropped };
  };

  /** Prepare one raster item for capture on its own: everything else on the page hidden, the element and what is in it shown. */
  L.isolate = (key) => {
    L.release();
    const el = document.querySelector(`[data-ld-key="${CSS.escape(key)}"]`);
    if (!el) return null;
    const style = document.createElement('style');
    style.id = '__ld_isolate';
    style.textContent = 'html,body{background:transparent!important}html *{visibility:hidden!important}[data-ld-iso],[data-ld-iso] *{visibility:visible!important}';
    document.head.appendChild(style);
    el.setAttribute('data-ld-iso', '1');
    const r = el.getBoundingClientRect();
    return [r.left, r.top, r.width, r.height];
  };
  L.release = () => {
    document.getElementById('__ld_isolate')?.remove();
    document.querySelectorAll('[data-ld-iso]').forEach((e) => e.removeAttribute('data-ld-iso'));
  };
  L.hash = () => location.hash;
})();
