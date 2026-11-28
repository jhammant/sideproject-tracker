// Shared interface pieces: toasts, dialogs, forms, chips, the health meter, empty states.
import { h, clear } from './dom.js';
import { num, titleCase } from './format.js';

// ---------- feedback ----------

/** Every write ends here: a short confirmation, or the server's own words when it refused. */
export function toast(message, kind = 'ok') {
  const host = document.getElementById('toasts');
  if (!host) return;
  const el = h('div', { class: `toast toast-${kind}` },
    h('span', { class: 'toast-mark', 'aria-hidden': 'true' }, kind === 'error' ? '!' : '✓'),
    h('span', { class: 'toast-text' }, kind === 'error' ? `Not saved: ${message}` : message),
    h('button', { type: 'button', class: 'toast-close', 'aria-label': 'Dismiss', onclick: () => el.remove() }, '×'));
  if (kind === 'error') el.dataset.kind = 'error';
  host.append(el);
  while (host.children.length > 4) host.firstElementChild.remove();
  setTimeout(() => el.remove(), kind === 'error' ? 9000 : 3500);
}

/** Like toast('error') but for things that are not writes (a failed load, a failed copy). */
export function notice(message) {
  const host = document.getElementById('toasts');
  if (!host) return;
  const el = h('div', { class: 'toast toast-error' },
    h('span', { class: 'toast-mark', 'aria-hidden': 'true' }, '!'),
    h('span', { class: 'toast-text' }, message),
    h('button', { type: 'button', class: 'toast-close', 'aria-label': 'Dismiss', onclick: () => el.remove() }, '×'));
  host.append(el);
  setTimeout(() => el.remove(), 9000);
}

/** Run a write. Resolves to its result (or true), or null after showing the server's message. */
export async function attempt(fn, okMessage) {
  try {
    const result = await fn();
    if (okMessage) toast(typeof okMessage === 'function' ? okMessage(result) : okMessage);
    return result ?? true;
  } catch (error) {
    toast(error && error.message ? error.message : String(error), 'error');
    return null;
  }
}

/**
 * Hold a button while its action runs, so a slow request cannot be sent twice. It is marked aria-disabled rather
 * than disabled: a disabled button cannot take focus back when the dialog it opened closes.
 */
export async function busy(button, fn) {
  if (!button || button.disabled || button.dataset.busy) return null;
  button.dataset.busy = '1';
  button.setAttribute('aria-busy', 'true');
  button.setAttribute('aria-disabled', 'true');
  try {
    return await fn();
  } finally {
    delete button.dataset.busy;
    button.removeAttribute('aria-busy');
    button.removeAttribute('aria-disabled');
  }
}

// ---------- small pieces ----------

export function button(label, onclick, opts = {}) {
  const el = h('button', {
    type: opts.type || 'button',
    class: ['btn', opts.kind ? `btn-${opts.kind}` : '', opts.small ? 'btn-small' : ''].filter(Boolean).join(' '),
    title: opts.title, 'aria-label': opts.ariaLabel, disabled: opts.disabled, dataset: opts.fk ? { fk: opts.fk } : null,
  }, label);
  if (onclick) el.addEventListener('click', (event) => busy(el, () => onclick(event, el)));
  return el;
}

export function chip(text, tone = 'plain', title) {
  return h('span', { class: `chip chip-${tone}`, title }, text);
}

const STATUS_TONE = { live: 'plain', building: 'accent', idea: 'faint', paused: 'faint', retired: 'faint' };
export function statusChip(status) { return chip(status === 'retired' ? 'archived' : status, STATUS_TONE[status] || 'plain'); }

const GRADE_WORD = { good: 'good', watch: 'watch', poor: 'poor', unknown: 'not judged' };

/** The health meter: five rising bars, filled by score, coloured by grade, always with the number beside it. */
export function meter(health, { showScore = true } = {}) {
  const grade = (health && health.grade) || 'unknown';
  const score = health ? health.score : null;
  const filled = score == null ? 0 : Math.max(1, Math.min(5, Math.round(score / 20)));
  const label = score == null ? 'Health not judged yet' : `Health ${score} of 100, ${GRADE_WORD[grade] || grade}`;
  const reasons = health && health.reasons && health.reasons.length ? `\n${health.reasons.join('\n')}` : '';
  const bars = h('span', { class: 'meter-bars', 'aria-hidden': 'true' });
  for (let i = 1; i <= 5; i += 1) bars.append(h('i', { class: i <= filled ? 'on' : '' }));
  return h('span', { class: `meter grade-${grade}`, role: 'img', 'aria-label': label, title: label + reasons },
    bars, showScore ? h('span', { class: 'meter-score num' }, score == null ? '–' : String(score)) : null);
}

export function gradeWord(grade) { return GRADE_WORD[grade] || grade; }

const STATE_GLYPH = { yes: '✓', no: '✕', doing: '◐', na: '–', unknown: '?' };
const STATE_WORD = { yes: 'Yes', no: 'No', doing: 'Doing', na: 'n/a', unknown: 'Unknown' };
export const PATTERN_STATES = ['yes', 'no', 'doing', 'na', 'unknown'];
export function stateGlyph(state) { return STATE_GLYPH[state] || '?'; }
export function stateWord(state) { return STATE_WORD[state] || state; }

/** A pattern state as glyph + word (never colour alone). */
export function stateMark(state) {
  return h('span', { class: `state state-${state}` },
    h('span', { class: 'state-glyph', 'aria-hidden': 'true' }, stateGlyph(state)), stateWord(state));
}

/** A bar from 0 to 1 with its label; value null draws an empty track. */
export function progress(value, label) {
  const v = value == null ? 0 : Math.max(0, Math.min(1, value));
  return h('span', {
    class: 'progress', role: 'progressbar', 'aria-valuemin': 0, 'aria-valuemax': 100,
    'aria-valuenow': Math.round(v * 100), 'aria-label': label || 'Progress',
  }, h('span', { class: 'progress-fill', style: `width:${(v * 100).toFixed(1)}%` }));
}

export function empty(title, hint, action) {
  return h('div', { class: 'empty' }, h('p', { class: 'empty-title' }, title), hint ? h('p', { class: 'empty-hint' }, hint) : null, action || null);
}

export function pageHead(title, sub, actions) {
  return h('header', { class: 'page-head' },
    h('div', { class: 'page-title' }, h('h1', title), sub ? h('p', { class: 'page-sub' }, sub) : null),
    actions && actions.length ? h('div', { class: 'page-actions' }, actions) : null);
}

/** A titled block of the page. `opts`: {count, actions, id, note}. */
export function block(title, opts, ...body) {
  const o = opts || {};
  return h('section', { class: `block${o.class ? ` ${o.class}` : ''}`, id: o.id },
    h('header', { class: 'block-head' },
      h('h2', title, o.count != null ? h('span', { class: 'count num' }, num(o.count)) : null),
      o.note ? h('p', { class: 'block-note' }, o.note) : null,
      o.actions ? h('div', { class: 'block-actions' }, o.actions) : null),
    body);
}

/** options: ['a', 'b'] or [['value', 'Label'], ...] */
export function select(options, value, attrs = {}) {
  const el = h('select', attrs, options.map((o) => {
    const [v, label] = Array.isArray(o) ? o : [o, o === '' ? 'None' : titleCase(o)];
    return h('option', { value: String(v) }, label);
  }));
  el.value = value == null ? '' : String(value);
  return el;
}

export function labelled(label, control, className = 'filter') {
  return h('label', { class: className }, h('span', { class: 'filter-label' }, label), control);
}

export function projectLink(slug, name, tab) {
  if (!slug) return h('span', { class: 'muted' }, 'Portfolio');
  return h('a', { href: `#/p/${encodeURIComponent(slug)}${tab ? `/${tab}` : ''}`, class: 'project-link' }, name || slug);
}

export function extLink(url, text) {
  return h('a', { href: url, target: '_blank', rel: 'noopener noreferrer', class: 'ext' }, text || url.replace(/^https?:\/\//i, '').replace(/\/$/, ''));
}

export function copyButton(text, label = 'Copy') {
  const el = h('button', { type: 'button', class: 'btn btn-small' }, label);
  el.addEventListener('click', async () => {
    try {
      await navigator.clipboard.writeText(text);
      el.textContent = 'Copied';
      toast('Copied to the clipboard');
    } catch (error) {
      notice('Could not copy. Select the text and copy it by hand.');
    }
    setTimeout(() => { el.textContent = label; }, 1800);
  });
  return el;
}

/** A <details> whose body is built only when first opened (for long lists). */
export function lazyDetails(summary, build, attrs = {}) {
  const body = h('div', { class: 'details-body' });
  const el = h('details', attrs, h('summary', summary), body);
  let built = false;
  el.addEventListener('toggle', () => {
    if (el.open && !built) { built = true; body.append(build()); }
  });
  return el;
}

// ---------- forms ----------

let fieldSeq = 0;

function control(field, value) {
  const id = `f${fieldSeq += 1}`;
  const common = { id, name: field.name, required: field.required, placeholder: field.placeholder, 'aria-describedby': `${id}-help` };
  let el;
  switch (field.type) {
    case 'textarea':
      el = h('textarea', { ...common, rows: field.rows || 4 });
      el.value = value ?? '';
      break;
    case 'select':
    case 'project':
      el = select(field.options || [], value ?? '', common);
      break;
    case 'checkbox':
      el = h('input', { ...common, type: 'checkbox', checked: Boolean(value) });
      break;
    case 'number':
    case 'int':
      el = h('input', { ...common, type: 'number', inputmode: field.type === 'int' ? 'numeric' : 'decimal', step: field.step || (field.type === 'int' ? 1 : 'any'), min: field.min, max: field.max });
      el.value = value ?? '';
      break;
    case 'date':
      el = h('input', { ...common, type: 'date' });
      el.value = value ?? '';
      break;
    case 'tags':
      el = h('input', { ...common, type: 'text', autocomplete: 'off' });
      el.value = Array.isArray(value) ? value.join(', ') : (value ?? '');
      break;
    default:
      el = h('input', { ...common, type: field.type === 'url' ? 'url' : 'text', autocomplete: 'off', list: field.list, maxlength: field.maxlength });
      el.value = value ?? '';
  }
  return { el, id };
}

function readControl(field, el) {
  switch (field.type) {
    case 'checkbox': return el.checked;
    case 'number': return el.value.trim() === '' ? null : Number(el.value);
    case 'int': return el.value.trim() === '' ? null : Math.round(Number(el.value));
    case 'date': return el.value || null;
    case 'tags': return el.value.split(',').map((t) => t.trim()).filter(Boolean);
    case 'project': return el.value || null;
    case 'select': return field.numeric ? Number(el.value) : el.value;
    case 'textarea': return el.value;
    default: return el.value.trim();
  }
}

/**
 * Build the controls for a list of field specs.
 * field: {name, label, type, options, required, help, placeholder, wide, numeric, min, max, rows, list}
 * Returns {el, read(), changed(), showErrors(error), clearErrors()}.
 */
export function fieldset(fields, values = {}) {
  const el = h('div', { class: 'fields' });
  const controls = new Map();
  for (const field of fields) {
    const { el: input, id } = control(field, values[field.name]);
    const error = h('span', { class: 'field-error', id: `${id}-err` });
    const help = h('span', { class: 'field-help', id: `${id}-help` }, field.help || '');
    const wide = field.wide || field.type === 'textarea';
    const row = field.type === 'checkbox'
      ? h('div', { class: `field field-check${wide ? ' field-wide' : ''}` }, h('label', { for: id }, input, ' ', field.label), help, error)
      : h('div', { class: `field${wide ? ' field-wide' : ''}` }, h('label', { for: id }, field.label, field.required ? h('span', { class: 'req', title: 'Required' }, ' *') : null), input, help, error);
    controls.set(field.name, { field, input, error, row });
    el.append(row);
  }
  const read = () => {
    const out = {};
    for (const [name, c] of controls) out[name] = readControl(c.field, c.input);
    return out;
  };
  const initial = read();
  const clearErrors = () => {
    for (const c of controls.values()) { c.error.textContent = ''; c.row.classList.remove('has-error'); c.input.removeAttribute('aria-invalid'); }
  };
  return {
    el,
    read,
    /** Only the fields whose value differs from what the form opened with. */
    changed() {
      const now = read(); const out = {};
      for (const key of Object.keys(now)) if (JSON.stringify(now[key]) !== JSON.stringify(initial[key])) out[key] = now[key];
      return out;
    },
    clearErrors,
    /** Put a 422's per-field messages next to their fields. Returns true when at least one was placed. */
    showErrors(error) {
      clearErrors();
      let placed = false;
      for (const problem of (error && error.errors) || []) {
        const name = String(problem.field || '').split('.').pop();
        const c = controls.get(name) || controls.get(String(problem.field || '').split('.')[0]);
        if (!c) continue;
        c.error.textContent = problem.message;
        c.row.classList.add('has-error');
        c.input.setAttribute('aria-invalid', 'true');
        placed = true;
      }
      return placed;
    },
    focusFirst() {
      const first = controls.values().next().value;
      if (first) first.input.focus();
    },
  };
}

/** A modal built on <dialog>: Esc closes, focus is trapped by the browser and returns to the opener. */
export function openDialog({ title, body, footer, wide, onClose }) {
  const opener = document.activeElement;
  const dlg = h('dialog', { class: `dialog${wide ? ' dialog-wide' : ''}`, 'aria-label': title },
    h('header', { class: 'dialog-head' }, h('h2', title),
      h('button', { type: 'button', class: 'icon-btn', 'aria-label': 'Close', onclick: () => dlg.close() }, '×')),
    h('div', { class: 'dialog-body' }, body),
    footer ? h('footer', { class: 'dialog-foot' }, footer) : null);
  dlg.addEventListener('close', () => {
    dlg.remove();
    if (onClose) onClose();
    if (opener && typeof opener.focus === 'function' && document.contains(opener)) opener.focus();
  });
  // A press AND release on the backdrop closes it; a text selection that ends outside the box does not.
  let pressedOutside = false;
  dlg.addEventListener('pointerdown', (event) => { pressedOutside = event.target === dlg; });
  dlg.addEventListener('click', (event) => { if (event.target === dlg && pressedOutside) dlg.close(); });
  document.body.append(dlg);
  if (typeof dlg.showModal === 'function') dlg.showModal(); else dlg.setAttribute('open', '');
  return dlg;
}

/**
 * A form in a dialog. `onSubmit(values, changed)` does the write and may throw: the server's message is then
 * shown inside the dialog, which stays open. Resolves to what onSubmit returned, or null when cancelled.
 */
export function formDialog({ title, intro, fields, values, submitLabel = 'Save changes', onSubmit, wide, extra }) {
  return new Promise((resolve) => {
    let result = null;
    const set = fieldset(fields, values || {});
    const problem = h('p', { class: 'form-error', role: 'alert' });
    const submit = h('button', { type: 'submit', class: 'btn btn-primary' }, submitLabel);
    const form = h('form', { class: 'form', novalidate: false },
      intro ? h('p', { class: 'form-intro' }, intro) : null, set.el, extra || null, problem,
      h('div', { class: 'form-actions' },
        h('button', { type: 'button', class: 'btn', onclick: () => dlg.close() }, 'Cancel'), submit));
    const dlg = openDialog({ title, body: form, wide, onClose: () => resolve(result) });
    form.addEventListener('submit', async (event) => {
      event.preventDefault();
      if (submit.disabled) return;
      problem.textContent = '';
      set.clearErrors();
      submit.disabled = true;
      try {
        const out = await onSubmit(set.read(), set.changed());
        result = out ?? true;
        dlg.close();
      } catch (error) {
        set.showErrors(error);
        problem.textContent = error && error.message ? error.message : String(error);
      } finally {
        submit.disabled = false;
      }
    });
    set.focusFirst();
  });
}

export function confirmDialog({ title, message, confirmLabel = 'Delete', danger = true }) {
  return new Promise((resolve) => {
    let answer = false;
    const yes = h('button', { type: 'button', class: `btn ${danger ? 'btn-danger' : 'btn-primary'}`, onclick: () => { answer = true; dlg.close(); } }, confirmLabel);
    const no = h('button', { type: 'button', class: 'btn', onclick: () => dlg.close() }, 'Cancel');
    const dlg = openDialog({ title, body: h('p', { class: 'confirm-text' }, message), footer: [no, yes], onClose: () => resolve(answer) });
    no.focus();
  });
}

/** Replace a region's content with a loading line, then with what `build` resolves to (or the error). */
export async function loadInto(el, build) {
  clear(el).append(h('p', { class: 'loading' }, 'Loading'));
  try {
    const node = await build();
    clear(el).append(node);
  } catch (error) {
    clear(el).append(empty('Could not load this', error && error.message ? error.message : String(error)));
  }
}
