// Tiny DOM builders. Everything goes in as text nodes, so nothing fetched is ever parsed as HTML here.
const SVG_NS = 'http://www.w3.org/2000/svg';
const PROPS = new Set(['checked', 'disabled', 'selected', 'open', 'hidden', 'required', 'readOnly', 'multiple', 'draggable']);

function isAttrs(x) {
  return x != null && typeof x === 'object' && !Array.isArray(x) && !(x instanceof Node);
}

function append(el, kids) {
  for (const kid of kids) {
    if (kid == null || kid === false || kid === true) continue;
    if (Array.isArray(kid)) append(el, kid);
    else el.append(kid instanceof Node ? kid : document.createTextNode(String(kid)));
  }
}

function apply(el, attrs, isSvg) {
  for (const [key, value] of Object.entries(attrs)) {
    if (value == null) continue;
    if (key.startsWith('on') && typeof value === 'function') el.addEventListener(key.slice(2).toLowerCase(), value);
    else if (key === 'dataset') for (const [k, v] of Object.entries(value)) { if (v != null) el.dataset[k] = String(v); }
    else if (!isSvg && PROPS.has(key)) el[key] = Boolean(value);
    else if (!isSvg && key === 'value') el.value = value;
    else if (value === false) continue;
    else if (value === true) el.setAttribute(key, '');
    else el.setAttribute(key, String(value));
  }
}

function build(el, args, isSvg) {
  let attrs = null;
  if (args.length && isAttrs(args[0])) { attrs = args[0]; args = args.slice(1); }
  append(el, args);                    // children first, so a <select value> finds its option
  if (attrs) apply(el, attrs, isSvg);
  return el;
}

/** h('a', {href, class, onclick}, 'text', child, [more]) */
export function h(tag, ...args) { return build(document.createElement(tag), args, false); }

/** Same for SVG elements. */
export function s(tag, ...args) { return build(document.createElementNS(SVG_NS, tag), args, true); }

export function clear(el) { el.replaceChildren(); return el; }

export function mount(el, ...kids) { clear(el); append(el, kids); return el; }

/** Join nodes or strings with a separator, skipping empties. */
export function join(items, sep = ', ') {
  const out = [];
  for (const item of items) {
    if (item == null || item === false || item === '') continue;
    if (out.length) out.push(sep);
    out.push(item);
  }
  return out;
}
