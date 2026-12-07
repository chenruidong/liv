// Slide-space geometry. A gesture previews locally and submits its final transforms together.
import { drawnRect, elementHTML, PAGE_W, PAGE_H } from "./render.js";

export const isLine = el => el.kind === "line" || el.kind === "arrow";
export const editableObject = el => el?.extra || el?.role === "figure";

// Keynote-style equal-spacing guides: compare neighbor gaps across objects in the same row or column.
export function equalSpacing(box, others, tolerance) {
  const bars = [];
  for (const axis of [0, 1]) {
    const cross = 1 - axis, start = box[axis], end = start + box[axis + 2];
    const peers = others.filter(o => o[cross] < box[cross] + box[cross + 2] && o[cross] + o[cross + 2] > box[cross]);
    const lo = peers.filter(o => o[axis] + o[axis + 2] <= start).sort((a, b) => (b[axis] + b[axis + 2]) - (a[axis] + a[axis + 2]))[0];
    const hi = peers.filter(o => o[axis] >= end).sort((a, b) => a[axis] - b[axis])[0];
    if (!lo || !hi) continue;
    const left = lo[axis] + lo[axis + 2], right = hi[axis], delta = ((right - end) - (start - left)) / 2;
    if (Math.abs(delta) > tolerance) continue;
    box[axis] += delta;
    for (const [a, b] of [[left, start + delta], [end + delta, right]]) bars.push({ axis, a, b, c: box[cross] + box[cross + 2] / 2 });
  }
  return bars;
}
export const bounds = el => el.box || [
  Math.min(el.start[0], el.end[0]), Math.min(el.start[1], el.end[1]),
  Math.abs(el.end[0] - el.start[0]), Math.abs(el.end[1] - el.start[1]),
];
export function union(boxes) {
  const x = Math.min(...boxes.map(b => b[0])), y = Math.min(...boxes.map(b => b[1]));
  return [x, y, Math.max(...boxes.map(b => b[0] + b[2])) - x, Math.max(...boxes.map(b => b[1] + b[3])) - y];
}
function transform(el, origin, target) {
  const scale = [origin[2] ? target[2] / origin[2] : 1, origin[3] ? target[3] / origin[3] : 1];
  const point = p => p.map((v, i) => target[i] + (v - origin[i]) * scale[i]);
  if (isLine(el)) return { start: point(el.start), end: point(el.end) };
  return { box: [...point(el.box.slice(0, 2)), el.box[2] * scale[0], el.box[3] * scale[1]] };
}
function geometryOp(slide, el, geometry) {
  const at = slide.id + "/" + el.id;
  if (isLine(el)) return { op: "set_points", at, from: geometry.start, to: geometry.end, expect: [el.start, el.end] };
  return { op: "set_box", at, box: geometry.box, expect: el.extra || el.pinned ? el.box : null };
}
export function arrange(slide, elements, command) {
  const boxes = elements.map(bounds);
  if (!boxes.length) return [];
  const frame = boxes.length === 1 ? [0, 0, PAGE_W, PAGE_H] : union(boxes);
  const distribute = command.startsWith("dist-");
  const axis = ["top", "middle", "bottom", "dist-v"].includes(command) ? 1 : 0;
  let cursor = frame[axis];
  const gap = (frame[axis + 2] - boxes.reduce((sum, b) => sum + b[axis + 2], 0)) / (boxes.length - 1);
  if (distribute && boxes.length < 3) return [];
  const share = ["center", "middle"].includes(command) ? 0.5 : ["right", "bottom"].includes(command) ? 1 : 0;
  return elements.slice().sort((a,b) => bounds(a)[axis] - bounds(b)[axis]).map(el => {
    const box = bounds(el), target = box.slice();
    target[axis] = distribute ? cursor : frame[axis] + share * (frame[axis + 2] - box[axis + 2]);
    cursor += box[axis + 2] + gap;
    return geometryOp(slide, el, transform(el, box, target));
  });
}
export function hud(event, message) {
  let n = document.querySelector(".drag-hud");
  if (!n) { n = document.createElement("output"); n.className = "drag-hud"; document.body.append(n); }
  n.textContent = message;
  n.style.left = Math.min(innerWidth - 100, event.clientX + 14) + "px";
  n.style.top = Math.min(innerHeight - 30, event.clientY + 14) + "px";
}
export const hideHud = () => document.querySelector(".drag-hud")?.remove();
const display = ns => ns.map(n => Math.round(n)).join(", ");
const pt = v => `${Math.round(v * 100) / 100}pt`;
function patchHtmlNodeStyle(node, item) {
  if (item.box) {
    node.style.left = pt(item.box[0]);
    node.style.top = pt(item.box[1]);
    node.style.width = pt(item.box[2]);
    node.style.height = pt(item.box[3]);
  }
  node.style.transform = item.rotate ? `rotate(${item.rotate}deg)` : "";
  node.style.opacity = item.opacity != null ? String(Number(item.opacity)) : "";
}

export function objectHandles({overlay, slide, theme, step, scale, elements, op, redraw, snap, cropping = false}) {
  const many = elements.length > 1, el = elements[0], box = union(elements.map(bounds));
  const k = scale / 0.75;
  const point = ev => {
    const rect = overlay.getBoundingClientRect();
    return [(ev.clientX - rect.left) / k, (ev.clientY - rect.top) / k];
  };
  function add(name, x, y, drag, extraCls = "") {
    const h = document.createElement("div");
    h.className = (many ? "group-handle" : "handle") + (name === "rotate" ? " rot-handle" : "") + (extraCls ? " " + extraCls : "");
    h.dataset.h = name;
    Object.assign(h.style, {left: x*k+"px", top: y*k+"px", cursor: name === "rotate" || isLine(el) ? "crosshair" : name+"-resize"});
    overlay.append(h);
    h.onpointerdown = ev => {
      if (ev.button !== 0) return;
      ev.preventDefault(); ev.stopPropagation();
      const start = point(ev);
      let ops = [];
      function preview(e) {
        const result = drag(point(e), start, e);
        ops = result.ops;
        result.elements.forEach(item => {
          const node = document.querySelector('#stage .el[data-el="' + CSS.escape(item.id) + '"]');
          if (!node) return;
          if (item.kind === "html") patchHtmlNodeStyle(node, item);
          else node.outerHTML = elementHTML(item, slide, theme, step, {editor:true});
        });
        if (result.frame) {
          const r = result.frame, frame = overlay.querySelector(".sel-group");
          if (frame) Object.assign(frame.style, {left:r[0]*k+"px",top:r[1]*k+"px",width:r[2]*k+"px",height:r[3]*k+"px"});
        }
        h.style.left = point(e)[0]*k+"px"; h.style.top = point(e)[1]*k+"px";
        hud(e, result.label);
      }
      function end(e) {
        window.removeEventListener("pointermove", preview);
        window.removeEventListener("pointerup", end); window.removeEventListener("pointercancel", end);
        hideHud(); redraw(true);
        if (ops.length && e.type !== "pointercancel") op(ops);
      }
      window.addEventListener("pointermove", preview); window.addEventListener("pointerup", end); window.addEventListener("pointercancel", end);
    };
  }
  if (!many && cropping && el.kind === "image" && el.box) {
    const [ix, iy, iw, ih] = drawnRect(el), edges = el.crop || [0, 0, 1, 1];
    const mask = document.createElement("div"); mask.className = "crop-mask";
    Object.assign(mask.style, { left: ix * k + "px", top: iy * k + "px", width: iw * k + "px", height: ih * k + "px" });
    overlay.append(mask);
    const sides = [["w", 0, 0, 0.5], ["n", 1, 0.5, 0], ["e", 2, 1, 0.5], ["s", 3, 0.5, 1]];
    for (const [name, i, ax, ay] of sides) {
      const axis = i % 2, size = axis ? ih : iw;
      add(name, ix + ax * iw, iy + ay * ih, (p, start) => {
        const c = edges.slice(), delta = (p[axis] - start[axis]) / Math.max(1, size) * (edges[axis + 2] - edges[axis]);
        c[i] = Math.round(Math.max(i < 2 ? 0 : edges[axis] + 0.01, Math.min(i < 2 ? edges[axis + 2] - 0.01 : 1, edges[i] + delta)) * 1000) / 1000;
        return { elements: [{ ...el, crop: c }], ops: [{ op: "set_deco", at: slide.id + "/" + el.id, deco: { crop: c }, expect: { crop: el.original?.crop ?? null } }], label: Math.round(c[i] * 100) + "%" };
      }, "crop-handle");
    }
    return;
  }
  if (!many && isLine(el)) {
    for (const side of ["start", "end"]) {
      add(side, ...el[side], (p, start, ev) => {
        const fixed = side === "start" ? el.end : el.start;
        if (ev.shiftKey) {
          const dx = p[0]-fixed[0], dy = p[1]-fixed[1], a = Math.round(Math.atan2(dy,dx)/(Math.PI/4))*Math.PI/4;
          p = [fixed[0]+Math.hypot(dx,dy)*Math.cos(a), fixed[1]+Math.hypot(dx,dy)*Math.sin(a)];
        }
        const changed = {...el, [side]:p};
        return {elements:[changed], ops:[geometryOp(slide, el, changed)], label:display(p)};
      });
    }
  } else if (!many) {
    const cx = box[0]+box[2]/2, cy = box[1]+box[3]/2;
    add("rotate", cx, box[1]-18/k, (p, start, ev) => {
      const angle = q => Math.atan2(q[1]-cy,q[0]-cx)*180/Math.PI;
      const unit = ev.shiftKey ? 15 : 0.1;
      const rotate = Math.round(((el.rotate || 0)+angle(p)-angle(start))/unit)*unit;
      return {elements:[{...el, rotate}], ops:[{op:"set_deco", at:slide.id+"/"+el.id, deco:{rotate}, expect:{rotate:el.rotate ?? null}}], label:Math.round(rotate)+"°"};
    });
  } else {
    const otherBoxes = slide.elements.filter(e => !elements.includes(e) && e.box && !e.parent).map(e => e.box);
    for (const side of ["nw","n","ne","e","se","s","sw","w"]) {
      const x = side.includes("w") ? 0 : side.includes("e") ? 1 : 0.5;
      const y = side.includes("n") ? 0 : side.includes("s") ? 1 : 0.5;
      add(side, box[0]+x*box[2], box[1]+y*box[3], (p,start,e) => {
        const target = box.slice();
        for (const [axis, edge] of [x,y].entries()) {
          if (edge === 0.5) continue;
          const size = Math.max(1, box[axis+2]+(edge ? 1 : -1)*(p[axis]-start[axis]));
          if (!edge) target[axis] += box[axis+2]-size;
          target[axis+2] = size;
        }
        const frame = snap(target, otherBoxes, false, side).box;
        const changes = elements.map(el => transform(el, box, frame));
        return {frame, elements:elements.map((el,i) => ({...el,...changes[i]})),
          ops:elements.map((el,i) => geometryOp(slide,el,changes[i])), label:frame.slice(2).map(Math.round).join(" × ")};
      });
    }
  }
}
