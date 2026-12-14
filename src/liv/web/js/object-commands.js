import { arrange, editableObject, isLine } from "./canvas.js";
import { isOn } from "./render.js";

export const layerMoves = {"send-back":"back", "send-backward":"backward", "bring-forward":"forward", "bring-front":"front"};
const boxLook = ["fill","stroke","width","dash","radius","shadow","opacity","inset","rotate"];
const pictureLook = ["radius","shadow","opacity","rotate"];
const lineLook = ["stroke","width","dash","shadow","opacity"];
const lookKeys = el => isLine(el) ? lineLook : el.kind === "image" ? pictureLook : boxLook;
const VALIGN = { takeaway: "middle", agenda: "middle", aside: "middle", number: "middle", cite: "middle", label: "bottom", byline: "middle", subtitle: "middle" };
const FIGURE_TEMPLATES = new Set(["figure", "free", "last-week", "this-week", "overview", "point", "summary"]);
const IMAGE_KEYS = ["crop", "radius", "shadow", "opacity", "rotate", "group", "step", "until"];
const RESERVED_PREFIX = /^(?:items|label|body|asides|points)\./;
const copyBaseId = rawId => RESERVED_PREFIX.test(rawId) ? rawId.replaceAll(".", "-") : rawId;

export function objectCommands({current, picks, selectMany, selectAfter, groupable, op, duplicateSlides, remove, step = () => 1, boxOf = el => el.box, theme = () => ({}), deckKey = () => "", agenda = () => [], onCopy = null, onCut = null, onPaste = null}) {
  let clipboard = { items: [], sourceSlideId: null, wasCut: false }, style = null;
  const consumedCuts = new Set();
  const at = el => current().id+"/"+el.id;
  const deco = (el, values) => ({op:"set_deco", at:at(el), deco:values,
    expect:Object.fromEntries(Object.keys(values).map(k => [k, el.original?.[k] ?? null]))});
  const copyable = e => !e.hint && !e.computed && (editableObject(e) || ((e.kind === "text" || e.kind === "image") && !!(e.box || boxOf(e))));

  function snapshotElements(elements) {
    return (elements || []).filter(copyable).map(e => {
      const snap = structuredClone(e);
      if (!isLine(e) && !snap.box) snap.box = boxOf(e)?.slice() || null;
      return snap;
    });
  }
  function collectElementAssets(items) {
    const refs = new Set();
    const shaRe = /sha256:[0-9a-f]{64}/g;
    for (const el of items || []) {
      if (!el || typeof el !== "object") continue;
      if (typeof el.src === "string" && el.src && !el.src.startsWith("data:")) refs.add(el.src);
      const orig = el.original && typeof el.original === "object" ? el.original : null;
      if (orig) {
        if (typeof orig.src === "string" && orig.src && !orig.src.startsWith("data:")) refs.add(orig.src);
        if (typeof orig.poster === "string" && orig.poster && !orig.poster.startsWith("data:")) refs.add(orig.poster);
        for (const f of ["html", "css", "js"]) {
          if (typeof orig[f] === "string") for (const m of orig[f].match(shaRe) || []) refs.add(m);
        }
      }
    }
    return [...refs];
  }
  function applyAssetMap(items, assetMap) {
    if (!assetMap || !Object.keys(assetMap).length) return items;
    return (items || []).map(el => {
      const copy = structuredClone(el);
      if (typeof copy.src === "string" && assetMap[copy.src]) copy.src = assetMap[copy.src];
      if (copy.original && typeof copy.original === "object") {
        if (typeof copy.original.src === "string" && assetMap[copy.original.src]) copy.original.src = assetMap[copy.original.src];
        if (typeof copy.original.poster === "string" && assetMap[copy.original.poster]) copy.original.poster = assetMap[copy.original.poster];
        for (const f of ["html", "css", "js"]) {
          if (typeof copy.original[f] === "string") {
            let v = copy.original[f];
            for (const [oldRef, newRef] of Object.entries(assetMap)) {
              if (oldRef && oldRef !== newRef && v.includes(oldRef)) v = v.replaceAll(oldRef, newRef);
            }
            copy.original[f] = v;
          }
        }
      }
      return copy;
    });
  }
  function pasteElements(items, { sourceDeckKey = null, sourceSlideId = null, wasCut = false, clipId = null, assetMap = null } = {}) {
    const slide = current();
    if (!slide || !items || !items.length) return;
    const sameDeck = !sourceDeckKey || sourceDeckKey === deckKey();
    const cutPending = wasCut && (!clipId || !consumedCuts.has(clipId));
    const sameSlide = sameDeck && sourceSlideId === slide.id && !cutPending;
    const offset = sameSlide ? 16 : 0;
    const crossSlide = !sameDeck || sourceSlideId !== slide.id;
    if (sameDeck && wasCut && !crossSlide && clipId) consumedCuts.add(clipId);
    const mapped = sameDeck ? items : applyAssetMap(items, assetMap);
    return paste(mapped, offset, offset, { crossSlide });
  }

  function paste(items, dx=16, dy=16, { crossSlide = false } = {}) {
    const slide = current(), groups = new Map(), ids = [], ops = [];
    const taken = new Set(slide.elements.map(el => el.id));
    const nextAgenda = (agenda() || []).map(a => ({ id: String(a.id), text: String(a.text ?? "") }));
    const takenAgenda = new Set(nextAgenda.map(a => a.id));
    let agendaChanged = false;
    const prepare = (obj, el, id) => {
      obj.id = id;
      if (obj.group) {
        if (!groups.has(obj.group)) groups.set(obj.group, "group-"+crypto.randomUUID());
        obj.group = groups.get(obj.group);
      }
      delete obj.locked;
      delete obj.z;
      if (crossSlide) {
        delete obj.until;
        const curStep = step();
        if (curStep > 1) obj.step = curStep;
        else delete obj.step;
      } else if (!el.original) {
        if ((el.step || 1) > 1) obj.step = el.step;
        if (el.until != null) obj.until = el.until;
      }
    };
    for (const el of items) {
      if (!copyable(el)) continue;
      if (slide.template === "agenda" && el.role === "agenda" && !el.extra) {
        const srcAid = String(el.id || "item").replace(/^items\./, "") || "item";
        let aid = srcAid + "-copy", n = 2;
        while (takenAgenda.has(aid) || taken.has("items." + aid)) aid = srcAid + "-copy-" + n++;
        takenAgenda.add(aid);
        const eid = "items." + aid;
        taken.add(eid); ids.push(eid);
        const entry = { id: aid, text: String(el.text ?? "") };
        const srcIdx = nextAgenda.findIndex(a => a.id === srcAid);
        if (srcIdx >= 0) {
          let insertAt = srcIdx + 1;
          while (insertAt < nextAgenda.length && (nextAgenda[insertAt].id === srcAid + "-copy" || nextAgenda[insertAt].id.startsWith(srcAid + "-copy-"))) {
            insertAt++;
          }
          nextAgenda.splice(insertAt, 0, entry);
        } else {
          nextAgenda.push(entry);
        }
        agendaChanged = true;
        continue;
      }
      const line = isLine(el);
      const box = line ? null : (el.box || boxOf(el));
      if (!line && !box) continue;
      const base = copyBaseId(String(el.id || "item"));
      let id = base+"-copy", n = 2;
      while (taken.has(id)) id = base+"-copy-"+n++;
      taken.add(id); ids.push(id);
      if (el.role === "figure") {
        const obj = structuredClone(el.original || {src:el.src});
        obj.src = el.src;
        prepare(obj, el, id);
        obj.box = [box[0]+dx, box[1]+dy, box[2], box[3]];
        if (FIGURE_TEMPLATES.has(slide.template)) {
          ops.push({...obj, op:"add_figure", slide:slide.id});
        } else {
          const img = {id:obj.id, type:"image", src:el.src, box:obj.box};
          for (const k of IMAGE_KEYS) if (obj[k] != null) img[k] = obj[k];
          ops.push({op:"add_element", slide:slide.id, element:img});
        }
      } else if (el.kind === "image" && !el.extra) {
        const obj = {id, type:"image", src:el.src, box:[box[0]+dx, box[1]+dy, box[2], box[3]]};
        for (const k of ["crop", "radius", "shadow", "opacity", "rotate", "group"]) {
          if (el[k] != null) obj[k] = structuredClone(el[k]);
        }
        prepare(obj, el, id);
        ops.push({op:"add_element", slide:slide.id, element:obj});
      } else if (el.kind === "text") {
        const obj = structuredClone(el.original || {type:"text", text:el.text});
        obj.type = "text";
        obj.text = el.text;
        if (!el.original && el.lines) obj.lines = structuredClone(el.lines);
        prepare(obj, el, id);
        const st = {};
        for (const [k, v] of Object.entries(el.style || {})) {
          if (v != null) st[k] = structuredClone(v);
        }
        if (!st.valign && VALIGN[el.role]) st.valign = VALIGN[el.role];
        if (el.role === "takeaway") {
          const effFill = st.fill != null ? st.fill : theme()?.colors?.bar;
          if (effFill && effFill !== "none" && effFill !== "transparent") obj.fill = effFill;
          if (st.stroke && st.stroke !== "none" && st.stroke !== "transparent") obj.stroke = st.stroke;
          if (obj.stroke && st.width != null) obj.width = st.width;
          if (obj.stroke && st.dash != null && st.dash !== "none") obj.dash = st.dash;
          if (st.radius != null && st.radius !== 0) obj.radius = st.radius;
          if (st.shadow != null) obj.shadow = st.shadow;
          for (const k of ["bar", "fill", "stroke", "width", "dash", "radius", "shadow"]) delete st[k];
          if (obj.fill || obj.stroke) obj.inset = obj.inset || [20, 5, 20, 5];
        }
        obj.style = st;
        if (el.role === "annotation" || el.original?.style === "annotation") obj.role = "annotation";
        obj.box = [box[0]+dx, box[1]+dy, box[2], box[3]];
        ops.push({op:"add_element", slide:slide.id, element:obj});
      } else if (line) {
        const obj = structuredClone(el.original || {type:el.kind});
        obj.type = el.kind;
        prepare(obj, el, id);
        obj.from = [el.start[0]+dx, el.start[1]+dy];
        obj.to = [el.end[0]+dx, el.end[1]+dy];
        ops.push({op:"add_element", slide:slide.id, element:obj});
      } else {
        const obj = structuredClone(el.original || {type:el.kind});
        prepare(obj, el, id);
        obj.box = [box[0]+dx, box[1]+dy, box[2], box[3]];
        ops.push({op:"add_element", slide:slide.id, element:obj});
      }
    }
    if (agendaChanged) ops.unshift({ op: "set_agenda", agenda: nextAgenda });
    if (ops.length) return op(ops).then(r => { if (r.ok) selectAfter(slide.id,ids); });
  }
  function run(act) {
    const slide = current(); if (!slide) return;
    const elements = picks(), el = elements[0], objects = elements.filter(editableObject);
    const unlocked = elements.filter(e => !e.locked);
    if (act === "select-all") return selectMany(slide.elements.filter(e => groupable(e) && isOn(e, step())).map(e => e.id));
    if (act === "duplicate-selection") return elements.length ? paste(elements) : duplicateSlides();
    if (act === "copy" || act === "cut") {
      if (act === "copy" && onCopy) return onCopy();
      if (act === "cut" && onCut) return onCut();
      const copied = snapshotElements(elements);
      clipboard = { items: copied, sourceSlideId: slide.id, wasCut: act === "cut" };
      if (act === "cut" && copied.length === elements.length && unlocked.length === elements.length) return remove();
      return;
    }
    if (act === "paste") {
      if (onPaste) return onPaste();
      const sameSlide = clipboard.sourceSlideId === slide.id && !clipboard.wasCut;
      const offset = sameSlide ? 16 : 0;
      const crossSlide = clipboard.sourceSlideId !== slide.id;
      if (clipboard.wasCut && !crossSlide) clipboard.wasCut = false;
      return paste(clipboard.items, offset, offset, { crossSlide });
    }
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
  return {run,paste,deco,snapshotElements,collectElementAssets,pasteElements};
}
