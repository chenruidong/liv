// The one renderer: a resolved slide (docs/CONTRACT.md §1) becomes a <section class="slide"> whose elements sit at
// their boxes in pt.  The editor, the projector, the PDF print and the measurer all call renderSlide.
export const PAGE_W = 960, PAGE_H = 540;
const PT = 0.75;                                       // CSS px -> pt (96 px = 72 pt)

export const esc = (s) => String(s ?? "").replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;");
// numbers joined by a hyphen or a dash (09-15, 0.30-0.31, 2-3 s) never break across lines (the text is unchanged)
const keepNumbers = (html) => html.replace(/\d+(?:[.,]\d+)*(?:[-\u2013]\d+(?:[.,]\d+)*)+/g, (m) => `<span class="nb">${m}</span>`);
export function fileUrl(src, el = null, opts = {}) {
  const s = String(src ?? "");
  if (!s) return "";
  if (s.startsWith("data:")) return s;
  const assets = opts.assets || (typeof window !== "undefined" ? window.__LIV_ASSETS__ : null);
  const assetIndex = opts.assetIndex || (typeof window !== "undefined" ? window.__LIV_ASSET_INDEX__ : null);
  if (assets) {
    const key = (el && el.asset_id) || (s.startsWith("sha256:") ? s : assetIndex && assetIndex[s]);
    if (key && assets[key]) return assets[key];
  }
  if (s.startsWith("sha256:")) return "/files/" + encodeURIComponent(s);
  return "/files/" + s.split("/").map(encodeURIComponent).join("/");
}
const pt = (v) => `${Math.round(v * 100) / 100}pt`;
const VALIGN = { takeaway: "middle", agenda: "middle", aside: "middle", number: "middle", cite: "middle", label: "bottom", byline: "middle", subtitle: "middle" };

export function themeVars(theme) {
  const c = (theme && theme.colors) || {};
  return `--ink:${c.ink || "#111"};--paper:${c.paper || "#fff"};--muted:${c.muted || "#8a8a8a"};--accent:${c.accent || "#b42318"};--bar:${c.bar || "transparent"};--bar-ink:${c.bar_ink || c.ink || "#111"}`;
}

export function textStyle(st) {
  if (!st) return "";
  const family = st.font ? `'${st.font}', ` : "";
  const fallback = st.family === "serif" ? "'Liberation Serif', 'Times New Roman', serif"
    : st.family === "mono" ? "'Liberation Mono', 'Courier New', monospace" : "'Liberation Sans', Helvetica, Arial, sans-serif";
  const tracking = (st.tracking ? `;letter-spacing:${st.tracking}em` : "") + (st.nowrap ? ";white-space:pre" : "");
  const decoration = [st.underline && "underline", st.strike && "line-through"].filter(Boolean).join(" ");
  return `font-family:${family}${fallback};font-size:${pt(st.size)};font-weight:${st.weight || "normal"};font-style:${st.italic ? "italic" : "normal"};line-height:${st.leading || 1.3};color:${st.color || "inherit"};text-align:${st.align || "left"}${tracking};text-decoration:${decoration || "none"}${st.opacity != null ? ";opacity:" + Number(st.opacity) : ""}`;
}

export function isOn(el, step) {
  const from = el.step || 1, until = el.until;
  return step >= from && (until == null || step < until);
}

export function visibleAt(el, step) { return isOn(el, step); }

function boxStyle(box) {
  return box ? `left:${pt(box[0])};top:${pt(box[1])};width:${pt(box[2])};height:${pt(box[3])}` : "";
}

/** CSS of an element's decoration (extras: fill, outline, corners, shadow, rotation); `border` false leaves the outline out. */
function decoStyle(el, border = true) {
  const css = [];
  if (el.fill) css.push(`background:${el.fill}`);
  if (border && el.stroke) css.push(`border:${pt(el.width ?? 1)} ${el.dash || "solid"} ${el.stroke}`);
  if (el.radius) css.push(`border-radius:${[].concat(el.radius).map(pt).join(" ")}`);
  if (el.shadow) css.push(`box-shadow:${pt(el.shadow[0])} ${pt(el.shadow[1])} ${pt(el.shadow[2])} ${el.shadow[3]}`);
  if (el.rotate) css.push(`transform:rotate(${el.rotate}deg)`);
  return css.join(";");
}

/** A text's paragraphs, one block each when the element has `lines` (bullets, hanging indents, spacing, per-line type);
 *  the newline stays in the text so what an editor reads back is the deck's own text. */
function paragraphsHTML(el) {
  const parts = String(el.text ?? "").split("\n");
  return parts.map((line, i) => {
    const L = (el.lines && el.lines[i]) || {};
    const css = [];
    if (L.margin) css.push(`padding-left:${pt(L.margin)}`);
    if (L.indent) css.push(`text-indent:${pt(L.indent)}`);
    if (L.before) css.push(`margin-top:${pt(L.before)}`);
    if (L.after) css.push(`margin-bottom:${pt(L.after)}`);
    if (L.size) css.push(`font-size:${pt(L.size)}`);
    if (L.leading) css.push(`line-height:${L.leading}`);
    if (L.weight) css.push(`font-weight:${L.weight}`);
    if (L.italic != null) css.push(`font-style:${L.italic ? "italic" : "normal"}`);
    if (L.color) css.push(`color:${L.color}`);
    if (L.family) css.push(`font-family:'${L.family}', 'Liberation Sans', sans-serif`);
    if (L.align) css.push(`text-align:${L.align}`);
    const bu = L.bullet ? ` data-bu="${esc(L.bullet)}"` : "";
    if (L.bullet) css.push(`--bw:${pt(Math.max(0, -(L.indent || 0)))}`);
    return `<span class="para"${bu} style="${css.join(";")}">${keepNumbers(esc(line))}${i < parts.length - 1 ? "\n" : ""}</span>`;
  }).join("");
}

/** The rectangle an image draws inside its box after object-fit: contain, in pt relative to the page. */
export function drawnRect(el) {
  const [x, y, w, h] = el.box;
  const nat = el.natural;
  if (!nat) return [x, y, w, h];
  let [iw, ih] = nat;
  const crop = el.crop && el.crop.length === 4 ? el.crop : [0, 0, 1, 1];
  const cw = iw * (crop[2] - crop[0]), ch = ih * (crop[3] - crop[1]);
  if (!(cw > 0 && ch > 0)) return [x, y, w, h];
  const s = Math.min(w / cw, h / ch);
  const dw = cw * s, dh = ch * s;
  return [x + (w - dw) / 2, y + (h - dh) / 2, dw, dh];
}

function imageHTML(el, opts = {}) {
  const raw = el.src ? fileUrl(el.src, el, opts) : "";
  const src = raw ? (raw.startsWith("data:") ? raw : raw + (el.version ? `?v=${el.version}` : "")) : "";
  if (!el.natural || !src) return src ? `<img class="contain" src="${esc(src)}" alt="">` : `<div class="missing" style="width:100%;height:100%;background:#f1f3f5"></div>`;
  const [x, y, w, h] = el.box;
  const [dx, dy, dw, dh] = drawnRect(el);
  const crop = el.crop && el.crop.length === 4 ? el.crop : [0, 0, 1, 1];
  const fw = dw / (crop[2] - crop[0]), fh = dh / (crop[3] - crop[1]);
  return `<div class="clip" style="left:${pt(dx - x)};top:${pt(dy - y)};width:${pt(dw)};height:${pt(dh)}">`
    + `<img src="${esc(src)}" alt="" style="left:${pt(-crop[0] * fw)};top:${pt(-crop[1] * fh)};width:${pt(fw)};height:${pt(fh)}" draggable="false"></div>`;
}

function lineHTML(el) {
  const [x1, y1] = el.start, [x2, y2] = el.end;
  const pad = 12, minx = Math.min(x1, x2) - pad, miny = Math.min(y1, y2) - pad;
  const w = Math.abs(x2 - x1) + 2 * pad, h = Math.abs(y2 - y1) + 2 * pad;
  const stroke = el.stroke || "var(--ink)", sw = el.width ?? 3;
  const id = `ah-${Math.random().toString(36).slice(2, 8)}`;
  const marker = el.kind === "arrow" ? `<defs><marker id="${id}" markerWidth="4" markerHeight="4" refX="3.2" refY="2" orient="auto" markerUnits="strokeWidth"><path d="M0,0 L4,2 L0,4 z" fill="${stroke}"/></marker></defs>` : "";
  return { style: `left:${pt(minx)};top:${pt(miny)};width:${pt(w)};height:${pt(h)}`,
    inner: `${marker}<line x1="${x1 - minx}" y1="${y1 - miny}" x2="${x2 - minx}" y2="${y2 - miny}" stroke="${stroke}" stroke-width="${sw}" stroke-linecap="${el.dash ? "butt" : "round"}"${el.dash ? ` stroke-dasharray="${el.dash === "dotted" ? `${sw} ${sw}` : `${sw * 4} ${sw * 3}`}"` : ""}${el.kind === "arrow" ? ` marker-end="url(#${id})"` : ""}/>`,
    viewBox: `0 0 ${w} ${h}` };
}

export function elementHTML(el, slide, theme, step, opts = {}) {
  const on = isOn(el, step) ? "" : " off";
  const common = `${el.opacity != null ? `data-opacity="${Number(el.opacity)}"` : ""} data-el="${esc(el.id)}" data-step="${el.step || 1}"${el.until ? ` data-until="${el.until}"` : ""} data-kind="${el.kind}" data-role="${esc(el.role)}"`;
  const opacity = el.opacity != null ? `;opacity:${Number(el.opacity)}` : "";
  const pinned = el.pinned ? " pinned" : "";
  if (el.kind === "image") {
    const deco = [el.radius ? `border-radius:${[].concat(el.radius).map(pt).join(" ")};overflow:hidden` : "", el.rotate ? `transform:rotate(${el.rotate}deg)` : "",
      el.shadow ? `filter:drop-shadow(${pt(el.shadow[0])} ${pt(el.shadow[1])} ${pt(el.shadow[2] / 2)} ${el.shadow[3]})` : ""].filter(Boolean).join(";");
    return `<div class="el el-image role-${esc(el.role)}${on}${pinned}" ${common} style="${boxStyle(el.box)}${opacity}${deco ? ";" + deco : ""}">${imageHTML(el, opts)}</div>`;
  }
  if (el.kind === "rect") {
    return `<div class="el el-rect role-${esc(el.role)}${on}${pinned}" ${common} style="${boxStyle(el.box)}${opacity};${decoStyle(el)}${el.stroke ? "" : ";border:0"}"></div>`;
  }
  if (el.kind === "progress") {
    const pct = Math.max(0, Math.min(100, (Number(el.progress) || 0) * 100));
    const fillColor = esc(el.color || (el.style && el.style.color) || (theme && theme.colors && theme.colors.accent) || "#0b7285");
    const trackColor = esc(el.track || "rgba(0,0,0,0.12)");
    const rad = el.radius != null ? `border-radius:${pt(el.radius)}` : "";
    if (el.variant === "dots") {
      const total = Math.max(1, Math.min(60, Number(el.total) || 1));
      const cur = Math.max(1, Number(el.number) || 1);
      const align = (el.style && el.style.align) || "center";
      const just = align === "left" ? "flex-start" : align === "right" ? "flex-end" : "center";
      const dotH = Math.max(4, Math.min(12, Math.round(((el.box && el.box[3]) || 12) * 0.55)));
      let dots = "";
      for (let i = 1; i <= total; i++) {
        const active = i === cur;
        const bg = active ? fillColor : (i < cur ? fillColor : trackColor);
        const op = active ? "1" : (i < cur ? "0.45" : "1");
        const w = active ? dotH * 2.2 : dotH;
        dots += `<span class="progress-dot${active ? " is-active" : ""}" style="width:${pt(w)};height:${pt(dotH)};background:${bg};opacity:${op}"></span>`;
      }
      return `<div class="el el-progress is-dots role-${esc(el.role)}${on}${pinned}" ${common} style="${boxStyle(el.box)}${opacity};justify-content:${just}">${dots}</div>`;
    }
    return `<div class="el el-progress is-bar role-${esc(el.role)}${on}${pinned}" ${common} style="${boxStyle(el.box)}${opacity};background:${trackColor};${rad}"><div class="progress-fill" style="width:${pct.toFixed(3)}%;background:${fillColor};${rad}"></div></div>`;
  }
  if (el.kind === "html") {
    const deco = decoStyle(el);
    let inner = '<div class="widget-root"></div>';
    if (opts.thumb) {
      const psrc = el.poster ? fileUrl(el.poster, el.poster_asset_id ? { asset_id: el.poster_asset_id } : null, opts) : "";
      inner = `<div class="widget-root">${psrc ? `<img class="widget-poster" src="${esc(psrc)}" alt="" draggable="false">` : '<div class="widget-thumb-placeholder">HTML Widget</div>'}</div>`;
    }
    const shieldHTML = opts.editor ? '<div class="widget-shield" title="Double-click or click Interact to operate widget"></div>' : "";
    return `<div class="el el-html role-${esc(el.role || "widget")}${on}${pinned}" ${common} style="${boxStyle(el.box)}${opacity}${deco ? ";" + deco : ""}${el.stroke ? "" : ";border:0"}">${inner}${shieldHTML}</div>`;
  }
  if (el.kind === "path") {
    const [vw, vh] = el.view || [el.box[2], el.box[3]];
    const extra = [el.rotate ? `transform:rotate(${el.rotate}deg)` : "", el.shadow ? `filter:drop-shadow(${pt(el.shadow[0])} ${pt(el.shadow[1])} ${pt(el.shadow[2] / 2)} ${el.shadow[3]})` : ""].filter(Boolean).join(";");
    return `<svg class="el el-path${on}${pinned}" ${common} style="${boxStyle(el.box)}${opacity}${extra ? ";" + extra : ""}" viewBox="0 0 ${vw} ${vh}" preserveAspectRatio="none" xmlns="http://www.w3.org/2000/svg">`
      + `<path d="${esc(el.d)}" fill="${el.fill || "none"}" stroke="${el.stroke || "none"}" stroke-width="${el.stroke ? el.width ?? 1 : 0}" vector-effect="non-scaling-stroke"/></svg>`;
  }
  if (el.kind === "line" || el.kind === "arrow") {
    const L = lineHTML(el);
    const sh = el.shadow ? `;filter:drop-shadow(${pt(el.shadow[0])} ${pt(el.shadow[1])} ${pt(el.shadow[2] / 2)} ${el.shadow[3]})` : "";
    return `<svg class="el el-${el.kind}${on}" ${common} style="${L.style}${sh}${opacity}" viewBox="${L.viewBox}" xmlns="http://www.w3.org/2000/svg">${L.inner}</svg>`;
  }
  if (el.kind === "group") {
    const children = (slide.elements || []).filter(c => c.parent === el.id).map(c => elementHTML(c, slide, theme, step, opts)).join("");
    const anchored = el.anchor ? " anchored" : "";
    const gap = el.gap != null ? `;gap:${pt(el.gap)}` : "";
    return `<div class="el el-group role-${esc(el.role)}${anchored}${on}${pinned}" ${common} style="${boxStyle(el.box)}${opacity}${gap}">${children}</div>`;
  }
  // the template's guidance on an empty weekly slide: in the editor only, never printed or presented
  if (el.hint) return opts.editor ? `<div class="el el-text hint role-hint" ${common} style="${boxStyle(el.box)}${opacity}"><div class="txt" style="${textStyle(el.style)}">${esc(el.text)}</div></div>` : "";
  // text
  const valign = (el.style && el.style.valign) ? ` v-${el.style.valign}` : VALIGN[el.role] ? ` v-${VALIGN[el.role]}` : "";
  const dim = el.dim ? " dim" : "";
  const tag = el.tag ? ` tag-${esc(el.tag)}` : "";
  const shaped = !!(el.fill || el.stroke || el.d || el.shadow || el.rotate || el.radius);
  const bw = el.stroke && !el.d ? (el.width ?? 1) : 0;
  const inset = el.inset ? `;margin:${[1, 2, 3, 0].map(k => pt(el.inset[k] - bw)).join(" ")};width:auto;align-self:stretch` : "";
  const txt = `<div class="txt" style="${textStyle(el.style)}${inset}">${el.lines ? paragraphsHTML(el) : keepNumbers(esc(el.text))}</div>`;
  const shapeSvg = el.d ? `<svg class="shape-bg" viewBox="0 0 ${(el.view || [el.box[2], el.box[3]]).join(" ")}" preserveAspectRatio="none" xmlns="http://www.w3.org/2000/svg"><path d="${esc(el.d)}" fill="${el.fill || "none"}" stroke="${el.stroke || "none"}" stroke-width="${el.stroke ? el.width ?? 1 : 0}" vector-effect="non-scaling-stroke"/></svg>` : "";
  if (el.role === "takeaway") {
    const st = el.style || {};
    const barMode = st.bar || (theme && theme.takeaway_bar) || "hug";
    const mode = barMode === "full" ? " bar-full" : "";
    const rawFill = st.fill != null ? st.fill : ((theme && theme.colors && theme.colors.bar) || "transparent");
    const effBg = rawFill === "none" ? "transparent" : rawFill;
    const hasStroke = !!(st.stroke && st.stroke !== "none" && st.stroke !== "transparent");
    const hasBox = !!(effBg && effBg !== "transparent") || hasStroke;
    const plainCls = hasBox ? "" : " bar-plain";
    const hAlign = st.align === "left" ? ";align-items:flex-start" : st.align === "right" ? ";align-items:flex-end" : "";
    const barCss = [];
    if (st.fill != null) barCss.push(`background:${st.fill === "none" ? "transparent" : st.fill}`);
    if (st.color) barCss.push(`color:${st.color}`);
    if (hasStroke) barCss.push(`border:${pt(st.width ?? 1)} ${st.dash || "solid"} ${st.stroke}`);
    if (st.radius) barCss.push(`border-radius:${[].concat(st.radius).map(pt).join(" ")}`);
    if (st.shadow) barCss.push(`box-shadow:${pt(st.shadow[0])} ${pt(st.shadow[1])} ${pt(st.shadow[2])} ${st.shadow[3]}`);
    return `<div class="el el-text role-takeaway${valign}${tag}${mode}${plainCls}${on}${pinned}" ${common} style="${boxStyle(el.box)}${opacity}${hAlign}">`
      + `<div class="bar"${barCss.length ? ` style="${esc(barCss.join(";"))}"` : ""}>${txt}</div></div>`;
  }
  let style = el.parent ? "" : boxStyle(el.box) + opacity;
  if (shaped) style += `${style ? ";" : ""}${decoStyle(el, !el.d)}`;
  let bullet = "";
  if (el.bullet) {
    bullet = ` bullet lvl-${el.level || 1}${el.deck_level ? " deck-level" : ""}`;
    style += `${style ? ";" : ""}${bulletStyle(el.style, el.margin, el.indent)}`;
  }
  return `<div class="el el-text${shaped ? " shaped" : ""} role-${esc(el.role)}${valign}${dim}${tag}${bullet}${on}${pinned}" ${common} style="${style}">${shapeSvg}${txt}</div>`;
}

/** A weekly bullet's indent and dot: a dot hanging in the indent, sized and placed as the template's (an 11 pt dot for
 * 24 pt text, 2 pt in from the glyph origin, centred 0.66 pt below the middle of the first line). */
export function bulletStyle(st, margin, indent) {
  st = st || {};
  const size = st.size || 24, lh = size * (st.leading || 1.0717), dot = size * 0.458;
  return `margin-left:${pt(margin || 0)};--indent:${pt(indent || 24)};--dot:${pt(dot)};`
    + `--dot-left:${pt(size * 0.083)};--dot-top:${pt(lh / 2 - dot / 2 + size * 0.0275)}`;
}

/** The slide at one step as an HTML string. */
export function slideHTML(slide, theme, step = 1, opts = {}) {
  const inner = (slide.elements || []).filter(e => !e.parent).map(e => elementHTML(e, slide, theme, step, opts)).join("");
  const bg = slide.background || {};
  const bgUrl = bg.image ? fileUrl(bg.image, bg.asset_id ? { asset_id: bg.asset_id } : null, opts) : "";
  const paper = (bg.color ? (/gradient\(/.test(bg.color) ? `;background:${bg.color}` : `;background-color:${bg.color}`) : "")
    + (bgUrl ? `;background-image:url('${bgUrl.replace(/'/g, "%27")}');background-size:${bg.fit || "cover"};background-position:center;background-repeat:no-repeat` : "");
  return `<section class="slide tpl-${esc(slide.template)}" data-slide="${esc(slide.id)}" data-step="${step}" data-steps="${slide.steps || 1}" style="${themeVars(theme)}${paper}">${inner}</section>`;
}

/** The slide as a DOM element. */
export function renderSlide(slide, theme, step = 1, opts = {}) {
  const tpl = document.createElement("template");
  tpl.innerHTML = slideHTML(slide, theme, step, opts);
  return tpl.content.firstElementChild;
}

/** Show/hide elements of an already rendered slide for another step. */
export function applyStep(section, step) {
  section.dataset.step = String(step);
  section.querySelectorAll(".el[data-step]").forEach(node => {
    const from = +node.dataset.step || 1, until = node.dataset.until ? +node.dataset.until : null;
    node.classList.toggle("off", !(step >= from && (until == null || step < until)));
    node.toggleAttribute("data-past", until != null && step >= until);          // gone again (the editor labels it)
  });
}

/** Measured page model of one rendered slide (docs/CONTRACT.md §4): text heights, line counts, overflow, drawn images. */
export function measureSlide(section, slide) {
  const out = {};
  const byId = Object.fromEntries((slide.elements || []).map(e => [e.id, e]));
  section.querySelectorAll(".el").forEach(node => {
    const id = node.dataset.el, el = byId[id];
    if (!el || el.hint) return;                         // the editor's guidance is not part of the page
    const rec = { box: el.box ? el.box.slice() : null };
    if (el.kind === "text" || el.kind === "group") {
      const txt = el.kind === "group" ? node : node.classList.contains("role-takeaway") ? node.querySelector(".bar") : node.querySelector(":scope > .txt");
      if (txt) {
        const pad = el.kind === "group" ? (parseFloat(node.style.paddingTop) || 0) * (node.style.paddingTop.endsWith("pt") ? 1 : PT) : 0;
        // a text's own height is the sum of its line boxes (offsetHeight); scrollHeight would add the part of the last
        // line's glyph box that sticks out below a tight line height (a 1.05 title reads 4 pt too tall)
        const inset = el.kind === "text" && el.inset ? (el.inset[1] || 0) + (el.inset[3] || 0) : 0;
        const h = (el.kind === "group" ? node.scrollHeight * PT - pad : txt.offsetHeight * PT + inset);
        rec.content_h = Math.round(h * 100) / 100;
        rec.font_pt = el.style ? el.style.size : null;
        if (el.kind === "text" && el.style) rec.lines = Math.max(1, Math.round(h / (el.style.size * (el.style.leading || 1.3))));
        const boxH = el.box ? el.box[3] : (el.parent ? null : 0);
        rec.overflow = boxH != null ? h > boxH + 0.75 : false;
        if (el.kind === "text" && !el.parent) {
          const w = txt.scrollWidth * PT;
          rec.content_w = Math.round(w * 100) / 100;
          if (el.box && w > el.box[2] + 0.75) rec.overflow = true;
        }
        node.classList.toggle("overflow", !!rec.overflow);
      }
    } else if (el.kind === "image") {
      rec.drawn = drawnRect(el).map(v => Math.round(v * 100) / 100);
    } else if (el.kind === "html") {
      const err = node.dataset.widgetError || el._widgetError;
      if (err) rec.widget_error = String(err);
    }
    out[id] = rec;
  });
  return out;
}

/** After the slide is in the DOM: place measured blocks (an agenda's asides centre on the focused item). Call again
 *  after fonts load; harmless when nothing needs settling. */
export function settle(section, slide) {
  for (const el of slide.elements || []) {
    if (el.kind !== "group" || !el.anchor || !el.box) continue;
    const node = section.querySelector(`.el[data-el="${CSS.escape(el.id)}"]`);
    if (!node) continue;
    node.style.paddingTop = "0px";
    const kids = [...node.children];
    if (!kids.length) continue;
    // content height from the children's rectangles (scrollHeight is never smaller than the box), in pt whatever
    // the ancestor scale: the node's own rectangle is el.box[3] pt tall
    const own = node.getBoundingClientRect();
    const pxPerPt = own.height / el.box[3];
    if (!(pxPerPt > 0)) continue;
    const h = (kids[kids.length - 1].getBoundingClientRect().bottom - kids[0].getBoundingClientRect().top) / pxPerPt;
    const want = el.anchor[0] - el.box[1] - h / 2;
    const pad = Math.max(0, Math.min(want, el.box[3] - h));
    node.style.paddingTop = `${Math.round(pad * 100) / 100}pt`;
  }
}

/** Elements of a slide as a map by id. */
export function elementMap(slide) {
  return Object.fromEntries((slide.elements || []).map(e => [e.id, e]));
}
