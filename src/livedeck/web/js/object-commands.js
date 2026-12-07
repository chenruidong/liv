import { arrange, editableObject, isLine } from "./canvas.js";

export const layerMoves = {"send-back":"back", "send-backward":"backward", "bring-forward":"forward", "bring-front":"front"};
const boxLook = ["fill","stroke","width","dash","radius","shadow","opacity","inset","rotate"];
const pictureLook = ["radius","shadow","opacity","rotate"];
const lineLook = ["stroke","width","dash","shadow","opacity"];
const lookKeys = el => isLine(el) ? lineLook : el.kind === "image" ? pictureLook : boxLook;
export function objectCommands({current, picks, selectMany, selectAfter, groupable, op, duplicateSlides, remove}) {
  let clipboard = [], style = null;
  const at = el => current().id+"/"+el.id;
  const deco = (el, values) => ({op:"set_deco", at:at(el), deco:values,
    expect:Object.fromEntries(Object.keys(values).map(k => [k, el.original?.[k] ?? null]))});
  function paste(items, dx=16, dy=16) {
    const slide = current(), groups = new Map(), ids = [], ops = [];
    const taken = new Set(slide.elements.map(el => el.id));
    for (const el of items) {
      if (!editableObject(el) && !(el.kind === "text" && el.box)) continue;
      const figure = el.role === "figure";
      const obj = structuredClone(el.original || {type:"text", text:el.text, style:el.style});
      let id = el.id+"-copy", n = 2;
      while (taken.has(id)) id = el.id+"-copy-"+n++;
      taken.add(id); ids.push(id); obj.id = id;
      if (obj.group) {
        if (!groups.has(obj.group)) groups.set(obj.group, "group-"+crypto.randomUUID());
        obj.group = groups.get(obj.group);
      }
      if (isLine(el)) {
        obj.from = [el.start[0]+dx, el.start[1]+dy]; obj.to = [el.end[0]+dx, el.end[1]+dy];
      } else obj.box = [el.box[0]+dx, el.box[1]+dy, ...el.box.slice(2)];
      ops.push(figure ? {...obj, op:"add_figure", slide:slide.id} : {op:"add_element", slide:slide.id, element:obj});
    }
    if (ops.length) return op(ops).then(r => { if (r.ok) selectAfter(slide.id,ids); });
  }
  function run(act) {
    const slide = current(); if (!slide) return;
    const elements = picks(), el = elements[0], objects = elements.filter(editableObject);
    const unlocked = elements.filter(e => !e.locked);
    if (act === "select-all") return selectMany(slide.elements.filter(groupable).map(e => e.id));
    if (act === "duplicate-selection") return elements.length ? paste(elements) : duplicateSlides();
    if (act === "copy" || act === "cut") {
      clipboard = structuredClone(elements.filter(e => editableObject(e) || e.kind === "text" && e.box));
      if (act === "cut" && clipboard.length === elements.length && unlocked.length === elements.length) return remove();
      return;
    }
    if (act === "paste") return paste(clipboard);
    if (act === "copy-style" && el) {
      style = {text:el.kind === "text" ? {...el.style} : null,
        look:Object.fromEntries(lookKeys(el).map(k => [k,el[k] ?? null]))}; return;
    }
    let ops = [];
    if (act === "paste-style" && style) {
      for (const e of unlocked) {
        if (e.kind === "text" && style.text) ops.push({op:"set_style",at:at(e),style:style.text});
        if (editableObject(e)) ops.push(deco(e,Object.fromEntries(lookKeys(e).filter(k => k in style.look).map(k => [k,style.look[k]]))));
      }
    } else if (act === "toggle-lock") {
      const locked = objects.some(e => !e.locked);
      const prev = objects.map(e => [e, e.locked]);
      ops = objects.map(e => deco(e, { locked: locked || null }));
      // Apply optimistically so an immediate pointer drag before SSE arrives respects the lock
      for (const e of objects) e.locked = locked;
      return op(ops).then(r => { if (!r?.ok) { for (const [e, was] of prev) e.locked = was; } return r; });
    } else if (act === "group" || act === "ungroup") {
      if (objects.length !== unlocked.length || objects.length !== elements.length || act === "group" && objects.length < 2) return;
      const group = act === "group" ? "group-"+crypto.randomUUID() : null;
      const prev = objects.map(e => [e, e.group]);
      ops = objects.map(e => deco(e,{group}));
      for (const e of objects) { if (group) e.group = group; else delete e.group; }
      return op(ops).then(r => { if (!r?.ok) { for (const [e, was] of prev) { if (was) e.group = was; else delete e.group; } } return r; });
    } else if (act in layerMoves) {
      const direction = layerMoves[act], ordered = objects.filter(e => !e.locked);
      if (direction === "back" || direction === "forward") ordered.reverse();
      ops = ordered.map(e => ({op:"reorder_element", at:at(e), to:direction}));
    } else if (act.startsWith("align-") || act.startsWith("dist-")) {
      ops = arrange(slide, unlocked.filter(groupable), act.replace("align-",""));
    } else if (["bold","italic","underline","strike"].includes(act)) {
      ops = unlocked.filter(e => e.kind === "text").map(e => ({op:"set_style",at:at(e),
        style:act === "bold" ? {weight:e.style.weight === "bold" ? "normal":"bold"} : {[act]:!e.style[act]}}));
    }
    if (ops.length) return op(ops);
  }
  return {run,paste,deco};
}
