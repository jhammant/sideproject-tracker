// #/patterns  The shared-patterns grid: projects down the side, patterns across the top.
import { h, clear } from '../dom.js';
import { num, ago, time, plural, titleCase, safeUrl } from '../format.js';
import { md } from '../md.js';
import { api } from '../api.js';
import { pageHead, select, labelled, empty, button, openDialog, toast, notice, stateMark, stateGlyph, stateWord, PATTERN_STATES, extLink } from '../ui.js';
import { KINDS, STATUSES } from '../forms.js';

const prefs = { q: '', kind: 'all', status: 'active', group: 'all' };

function cellLabel(project, pattern, cell) {
  return `${project.name}, ${pattern.label}: ${stateWord(cell.state)}${cell.manual_state ? ' (set by hand)' : ''}`;
}

function paintCell(btn, project, pattern, cell) {
  btn.textContent = stateGlyph(cell.state);
  btn.className = `cell-btn s-${cell.state}${cell.manual_state ? ' is-manual' : ''}`;
  btn.setAttribute('aria-label', cellLabel(project, pattern, cell));
  btn.title = `${pattern.label}: ${stateWord(cell.state)}${cell.evidence ? `\n${cell.evidence}` : ''}`;
}

/** Why and how for one pattern (opened from a column heading). */
function patternInfo(pattern, total) {
  openDialog({
    title: pattern.label,
    body: h('div', { class: 'pattern-body' },
      h('p', { class: 'meta' }, `${pattern.group}. ${pattern.auto ? 'Filled in by the daily audit.' : 'Set by hand.'} Applies to: ${(pattern.applies_to || []).map(titleCase).join(', ') || 'every kind'}.`),
      total ? h('p', null, h('strong', `${num(total.yes)} of ${num(total.applicable)}`), ` of the projects shown have it${total.doing ? `, ${num(total.doing)} in progress` : ''}.`) : null,
      pattern.why ? [h('p', { class: 'mini-label' }, 'Why it matters'), md(pattern.why)] : null,
      pattern.how ? [h('p', { class: 'mini-label' }, 'How to do it'), md(pattern.how)] : null),
  });
}

/** See the evidence for one cell and change it. Calls onSaved(cell) with the server's answer. */
function cellDialog(project, pattern, cell, onSaved) {
  let manual = cell.manual_state || '';
  const evidence = h('input', { type: 'text', id: 'cell-evidence', value: cell.evidence || '', placeholder: 'What was seen, or a URL' });
  const note = h('textarea', { id: 'cell-note', rows: 3, placeholder: 'Markdown' });
  note.value = cell.note || '';
  const problem = h('p', { class: 'form-error', role: 'alert' });
  const seg = h('div', { class: 'segmented', role: 'group', 'aria-label': 'State' });
  const choices = [['yes', 'Yes'], ['no', 'No'], ['doing', 'Doing'], ['na', 'n/a'], ['', pattern.auto ? 'Use the audit' : 'Not set']];
  const paintSeg = () => clear(seg).append(...choices.map(([value, label]) => h('button', {
    type: 'button', class: 'seg', 'aria-pressed': String(manual === value), onclick: () => { manual = value; paintSeg(); },
  }, label)));
  paintSeg();
  const link = safeUrl(cell.evidence);
  const save = h('button', { type: 'submit', class: 'btn btn-primary' }, 'Save changes');
  const form = h('form', { class: 'form' },
    h('p', { class: 'cell-now' }, 'Now: ', stateMark(cell.state),
      h('span', { class: 'meta' }, cell.manual_state ? ' set by hand' : (pattern.auto ? ` from the audit${cell.checked_at ? `, checked ${ago(cell.checked_at)}` : ' (not run yet)'}` : ' nobody has set it'))),
    pattern.auto && cell.manual_state ? h('p', { class: 'meta' }, `The audit says: ${stateWord(cell.auto_state)}.`) : null,
    link ? h('p', null, extLink(link, 'Open the evidence')) : null,
    cell.note ? md(cell.note) : null,
    h('div', { class: 'fields' },
      h('div', { class: 'field field-wide' }, h('span', { class: 'field-label' }, 'Set it to'), seg),
      h('div', { class: 'field field-wide' }, h('label', { for: 'cell-evidence' }, 'Evidence'), evidence),
      h('div', { class: 'field field-wide' }, h('label', { for: 'cell-note' }, 'Note'), note)),
    problem,
    h('div', { class: 'form-actions' }, h('button', { type: 'button', class: 'btn', onclick: () => dlg.close() }, 'Cancel'), save),
    h('details', { class: 'card-detail' }, h('summary', 'Why it matters and how to do it'),
      pattern.why ? md(pattern.why) : null, pattern.how ? md(pattern.how) : null,
      !pattern.why && !pattern.how ? h('p', { class: 'muted' }, 'The catalogue has no notes for this pattern.') : null),
    h('p', { class: 'meta' }, h('a', { href: `#/p/${encodeURIComponent(project.slug)}/patterns`, onclick: () => dlg.close() }, `All patterns for ${project.name}`),
      cell.updated_at ? `  Last changed ${time(cell.updated_at)}.` : ''));
  const dlg = openDialog({ title: `${pattern.label}: ${project.name}`, body: form });
  form.addEventListener('submit', async (event) => {
    event.preventDefault();
    const body = {};
    if (manual !== (cell.manual_state || '')) body.manual_state = manual;
    if (evidence.value.trim() !== (cell.evidence || '')) body.evidence = evidence.value.trim();
    if (note.value !== (cell.note || '')) body.note = note.value;
    if (!Object.keys(body).length) { toast('Nothing changed'); dlg.close(); return; }
    save.disabled = true;
    problem.textContent = '';
    try {
      const saved = await api.patchPattern(project.slug, pattern.key, body);
      toast(`${pattern.label} for ${project.name}: ${stateWord(saved.state)}`);
      onSaved(saved);
      dlg.close();
    } catch (error) {
      problem.textContent = error.message;
    } finally { save.disabled = false; }
  });
}

export async function render(ctx) {
  ctx.title('Patterns');
  const data = await api.patterns();
  const byKey = new Map(data.patterns.map((p) => [p.key, p]));
  const tableHost = h('div', { class: 'grid-wrap', tabindex: -1 });
  const countEl = h('p', { class: 'table-count', role: 'status' });
  let totals = {};
  let totalCells = new Map();

  const columns = () => data.patterns.filter((p) => prefs.group === 'all' || p.group === prefs.group);
  const rows = () => {
    const q = prefs.q.trim().toLowerCase();
    return data.projects.filter((p) => {
      if (prefs.kind !== 'all' && p.kind !== prefs.kind) return false;
      if (prefs.status === 'active' ? !(p.status === 'live' || p.status === 'building') : prefs.status !== 'all' && p.status !== prefs.status) return false;
      return !q || p.name.toLowerCase().includes(q) || p.slug.includes(q);
    });
  };

  const countColumn = (projects, key) => {
    const t = { yes: 0, no: 0, doing: 0, unknown: 0, na: 0, applicable: 0 };
    for (const p of projects) {
      const state = (p.cells[key] || {}).state || 'unknown';
      t[state] = (t[state] || 0) + 1;
      if (state !== 'na') t.applicable += 1;
    }
    return t;
  };

  const paintTotal = (key) => {
    const td = totalCells.get(key); const t = totals[key]; const pattern = byKey.get(key);
    if (!td || !t) return;
    td.textContent = t.applicable ? `${t.yes}/${t.applicable}` : '–';
    const sentence = t.applicable ? `${num(t.yes)} of ${num(t.applicable)} have ${pattern.label}` : `${pattern.label} applies to none of these`;
    td.title = sentence;
    td.setAttribute('aria-label', sentence);
    td.className = `num total${t.applicable && t.yes === t.applicable ? ' total-full' : ''}`;
  };

  const paint = () => {
    const cols = columns();
    const shown = rows();
    countEl.textContent = `${num(shown.length)} of ${plural(data.projects.length, 'project')}, ${plural(cols.length, 'pattern')}`;
    clear(tableHost);
    if (!shown.length || !cols.length) {
      tableHost.append(data.projects.length
        ? empty('No project matches these filters', 'Loosen a filter or clear the search.')
        : empty('No projects to check yet', 'Add a project and it gets a row here, with a cell for every pattern that applies to its kind.', h('a', { class: 'btn', href: '#/' }, 'Open the overview')));
      return;
    }
    totals = {}; totalCells = new Map();
    const groups = [];
    for (const c of cols) {
      const last = groups[groups.length - 1];
      if (last && last.name === c.group) last.span += 1; else groups.push({ name: c.group, span: 1 });
    }
    const groupStart = new Set();
    let seen = null;
    cols.forEach((c) => { if (c.group !== seen) { groupStart.add(c.key); seen = c.group; } });
    const edge = (key) => (groupStart.has(key) ? ' group-start' : '');

    const totalRow = h('tr', { class: 'totals-row' }, h('th', { scope: 'row', class: 'corner' }, 'Have it'));
    for (const c of cols) {
      totals[c.key] = countColumn(shown, c.key);
      const td = h('td');
      totalCells.set(c.key, td);
      totalRow.append(td);
      paintTotal(c.key);
      td.className += edge(c.key);
    }

    const tbody = h('tbody');
    shown.forEach((p, r) => {
      const tr = h('tr', null, h('th', { scope: 'row', class: 'grid-name' },
        h('a', { href: `#/p/${encodeURIComponent(p.slug)}/patterns`, title: `${p.name} (${p.kind}, ${p.status})` }, p.name)));
      cols.forEach((c, i) => {
        const cell = p.cells[c.key] || { state: 'unknown', manual_state: '' };
        const btn = h('button', { type: 'button', tabindex: -1, dataset: { r, c: i } });
        paintCell(btn, p, c, cell);
        tr.append(h('td', { class: `cell${edge(c.key)}` }, btn));
      });
      tbody.append(tr);
    });

    const table = h('table', { class: 'grid' },
      h('thead',
        h('tr', { class: 'group-row' }, h('th', { class: 'corner' }), groups.map((g) => h('th', { scope: 'colgroup', colspan: g.span, class: 'group-start' }, g.name))),
        h('tr', { class: 'label-row' }, h('th', { class: 'corner', scope: 'col' }, 'Project'), cols.map((c) => h('th', { scope: 'col', class: `col-head${edge(c.key)}` },
          h('button', { type: 'button', class: 'col-btn', title: `${c.label}: why and how`, onclick: () => patternInfo(c, totals[c.key]) }, h('span', c.label))))),
        totalRow),
      tbody);
    tableHost.append(table);

    // One tab stop for the whole grid; arrow keys move between cells.
    const at = (r, c) => tbody.querySelector(`button[data-r="${r}"][data-c="${c}"]`);
    let active = at(0, 0);
    if (active) active.tabIndex = 0;
    const activate = (btn, focus) => {
      if (!btn) return;
      if (active) active.tabIndex = -1;
      active = btn; btn.tabIndex = 0;
      if (focus) btn.focus();
    };
    tbody.addEventListener('focusin', (event) => { if (event.target.matches('.cell-btn')) activate(event.target, false); });
    tbody.addEventListener('keydown', (event) => {
      const btn = event.target.closest('.cell-btn');
      if (!btn) return;
      const r = Number(btn.dataset.r); const c = Number(btn.dataset.c);
      const moves = { ArrowUp: [r - 1, c], ArrowDown: [r + 1, c], ArrowLeft: [r, c - 1], ArrowRight: [r, c + 1], Home: [r, 0], End: [r, cols.length - 1], PageUp: [Math.max(0, r - 10), c], PageDown: [Math.min(shown.length - 1, r + 10), c] };
      const to = moves[event.key];
      if (!to) return;
      event.preventDefault();
      activate(at(to[0], to[1]), true);
    });
    tbody.addEventListener('click', (event) => {
      const btn = event.target.closest('.cell-btn');
      if (!btn) return;
      const project = shown[Number(btn.dataset.r)]; const pattern = cols[Number(btn.dataset.c)];
      const cell = project.cells[pattern.key] || { state: 'unknown', manual_state: '', auto_state: 'unknown', evidence: '', note: '' };
      cellDialog(project, pattern, cell, (saved) => {
        const next = { state: saved.state, auto_state: saved.auto_state, manual_state: saved.manual_state, evidence: saved.evidence, note: saved.note, checked_at: saved.checked_at, updated_at: saved.updated_at };
        project.cells[pattern.key] = next;
        paintCell(btn, project, pattern, next);
        totals[pattern.key] = countColumn(shown, pattern.key);
        paintTotal(pattern.key);
        if (groupStart.has(pattern.key)) totalCells.get(pattern.key).className += ' group-start';
      });
    });
  };

  const on = (key) => (event) => { prefs[key] = event.target.value; paint(); };
  const filters = h('div', { class: 'filters' },
    labelled('Search', h('input', { type: 'search', placeholder: 'Project name', value: prefs.q, oninput: on('q') })),
    labelled('Status', select([['active', 'Live and building'], ['all', 'Any status'], ...STATUSES.filter((s) => s !== 'retired').map((s) => [s, titleCase(s)])], prefs.status, { onchange: on('status') })),
    labelled('Kind', select([['all', 'Any kind'], ...KINDS.map((k) => [k, titleCase(k)])], prefs.kind, { onchange: on('kind') })),
    labelled('Group', select([['all', 'Every group'], ...data.groups.map((g) => [g, g])], prefs.group, { onchange: on('group') })),
    countEl);
  const legend = h('ul', { class: 'legend', 'aria-label': 'What the marks mean' },
    PATTERN_STATES.map((st) => h('li', null, stateMark(st))),
    h('li', { class: 'meta' }, 'A ring means it was set by hand.'));
  paint();

  return h('div', { class: 'page page-patterns' },
    pageHead('Patterns', 'The things every project should have. Select a cell to see the evidence and change it, or a column heading for why and how.', [
      button('Run the audit now', async () => {
        try {
          const run = await api.collect('audit');
          if (run.ok === false) notice(`The audit failed: ${run.error || 'no reason given'}`); else { toast(`Audit finished: ${run.summary || 'done'}`); ctx.reload(); }
        } catch (error) { notice(`The audit could not be run: ${error.message}`); }
      }),
    ]),
    filters, legend, tableHost);
}
