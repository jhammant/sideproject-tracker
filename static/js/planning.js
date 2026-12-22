// Pieces shared by the project page and the cross-project pages: the task board, goals, notes,
// experiments, costs and agent actions. Each takes rows from the API and an onChange() that reloads the page.
import { ownerName, ownerInSentence } from './identity.js';
import { h } from './dom.js';
import { num, num2, money, day, ago, due, titleCase, safeUrl, NONE } from './format.js';
import { md } from './md.js';
import { api } from './api.js';
import { button, chip, empty, progress, select, attempt, projectLink, extLink, formDialog, toast } from './ui.js';
import { taskDialog, goalDialog, noteDialog, experimentDialog, costDialog, actionDialog, removeRow, LANES, LANE_LABEL } from './forms.js';
import { openInClaude } from './sessions.js';

const DONE_SHOWN = 12;

// ---------- tasks ----------

function taskCard(task, opts) {
  const { lock, showProject, onChange, today } = opts;
  const d = task.lane === 'done' ? null : due(task.due, today);
  const move = (lane) => attempt(() => api.update('tasks', task.id, { lane }), `Moved to ${LANE_LABEL[lane]}`).then((ok) => ok && onChange());
  const card = h('li', { class: `card task${d && d.overdue ? ' is-overdue' : ''}`, draggable: true, dataset: { id: task.id, lane: task.lane } },
    h('div', { class: 'card-main' },
      h('button', {
        type: 'button', class: 'card-title', title: 'Edit this task', dataset: { fk: `task-${task.id}` },
        onclick: async () => { if (await taskDialog({ row: task, lock })) onChange(); },
      }, task.title),
      h('div', { class: 'card-meta' },
        showProject ? projectLink(task.project, task.project_name, 'plan') : null,
        chip(task.kind),
        task.owner === 'agent' ? chip('Gaffer', 'accent', 'Gaffer owns this') : null,
        task.priority !== 3 ? h('span', { class: 'meta num', title: 'Priority, 1 is top' }, `P${task.priority}`) : null,
        d ? h('span', { class: d.overdue ? 'meta tone-poor' : 'meta' }, d.text) : null,
        task.lane === 'done' && task.done_at ? h('span', { class: 'meta' }, `done ${ago(task.done_at)}`) : null),
      task.detail ? h('details', { class: 'card-detail' }, h('summary', 'Detail'), md(task.detail)) : null,
      task.open_in_claude ? h('div', { class: 'card-open' }, openInClaude(task, 'task')) : null),
    h('div', { class: 'card-actions', role: 'group', 'aria-label': `Move "${task.title}"` },
      LANES.filter((lane) => lane !== task.lane).map((lane) => h('button', {
        type: 'button', class: 'btn btn-small', dataset: { fk: `task-${task.id}-${lane}` },
        title: `Move to ${LANE_LABEL[lane]}`, onclick: () => move(lane),
      }, LANE_LABEL[lane])),
      h('button', {
        type: 'button', class: 'btn btn-small btn-quiet', 'aria-label': `Delete "${task.title}"`,
        onclick: async () => { if (await removeRow('tasks', task, 'task')) onChange(); },
      }, 'Delete')));
  card.addEventListener('dragstart', (event) => {
    event.dataTransfer.setData('text/plain', String(task.id));
    event.dataTransfer.effectAllowed = 'move';
    card.classList.add('dragging');
  });
  card.addEventListener('dragend', () => card.classList.remove('dragging'));
  return card;
}

/**
 * Now / Next / Later / Done. Cards move with their buttons or by dragging.
 * opts: {lock: slug (fixed project), project: slug for quick-add on the cross-project board, showProject, onChange,
 *        today, limit: cards shown per open lane before "Show all", expanded: Set of lanes shown in full, onExpand(lane)}
 */
export function taskBoard(tasks, opts) {
  const { lock, onChange } = opts;
  const addTo = lock || opts.project || null;
  const lanes = LANES.map((lane) => {
    let rows = tasks.filter((t) => t.lane === lane);
    let hidden = 0;
    if (lane === 'done') rows = [...rows].sort((a, b) => String(b.done_at || '').localeCompare(String(a.done_at || '')));
    const cap = lane === 'done' ? DONE_SHOWN : (opts.limit || Infinity);
    if (!(opts.expanded && opts.expanded.has(lane)) && rows.length > cap) { hidden = rows.length - cap; rows = rows.slice(0, cap); }
    const input = h('input', { type: 'text', class: 'quick-input', placeholder: `Add to ${LANE_LABEL[lane]}`, 'aria-label': `New task in ${LANE_LABEL[lane]}`, maxlength: 300, dataset: { fk: `quick-${lane}` } });
    const quick = h('form', { class: 'quick-add' }, input, h('button', { type: 'submit', class: 'btn btn-small' }, 'Add'));
    quick.addEventListener('submit', async (event) => {
      event.preventDefault();
      const title = input.value.trim();
      if (!title) { input.focus(); return; }
      const made = await attempt(() => api.create('tasks', { title, lane, project: addTo }), 'Added the task');
      if (made) onChange();
    });
    const list = h('ul', { class: 'lane-list' }, rows.map((t) => taskCard(t, opts)),
      rows.length ? null : h('li', { class: 'lane-empty' }, lane === 'done' ? 'Nothing finished yet.' : 'Empty. Add a task above or move one here.'));
    const el = h('section', { class: `lane lane-${lane}`, 'aria-label': LANE_LABEL[lane] },
      h('header', { class: 'lane-head' }, h('h3', LANE_LABEL[lane], h('span', { class: 'count num' }, num(rows.length + hidden)))),
      lane === 'done' ? null : quick, list,
      hidden ? h('button', { type: 'button', class: 'btn btn-small lane-more', dataset: { fk: `more-${lane}` }, onclick: () => opts.onExpand && opts.onExpand(lane) },
        lane === 'done' ? `Show ${num(hidden)} older` : `Show ${num(hidden)} more`) : null);
    el.addEventListener('dragover', (event) => { event.preventDefault(); event.dataTransfer.dropEffect = 'move'; el.classList.add('drop'); });
    el.addEventListener('dragleave', (event) => { if (!el.contains(event.relatedTarget)) el.classList.remove('drop'); });
    el.addEventListener('drop', async (event) => {
      event.preventDefault();
      el.classList.remove('drop');
      const id = Number(event.dataTransfer.getData('text/plain'));
      const task = tasks.find((t) => t.id === id);
      if (!task || task.lane === lane) return;
      if (await attempt(() => api.update('tasks', id, { lane }), `Moved to ${LANE_LABEL[lane]}`)) onChange();
    });
    return el;
  });
  return h('div', { class: 'board' }, lanes);
}

// ---------- goals ----------

export function goalValue(v) { return v == null ? NONE : (Number.isInteger(v) ? num(v) : num2(v)); }

export function goalList(goals, opts) {
  const { lock, showProject, onChange, today } = opts;
  if (!goals.length) {
    return empty('No goals yet', 'A goal names a metric and a target, so progress can be drawn. Example: "30k visitors a month", metric visitors_30d, target 30000.');
  }
  return h('ul', { class: 'goal-list' }, goals.map((g) => {
    const d = g.status === 'open' ? due(g.due, today) : null;
    const status = select(['open', 'hit', 'missed', 'dropped'], g.status, {
      'aria-label': `Status of "${g.title}"`, class: 'select-small', dataset: { fk: `goal-${g.id}-status` },
      onchange: async (event) => { await attempt(() => api.update('goals', g.id, { status: event.target.value }), 'Saved the goal'); onChange(); },
    });
    return h('li', { class: `goal goal-${g.status}` },
      h('div', { class: 'goal-main' },
        h('span', { class: 'goal-title' }, g.title),
        h('span', { class: 'card-meta' },
          showProject ? projectLink(g.project, g.project_name, 'plan') : null,
          g.metric ? h('span', { class: 'meta mono' }, g.metric) : null,
          d ? h('span', { class: d.overdue ? 'meta tone-poor' : 'meta' }, d.text) : (g.due ? h('span', { class: 'meta' }, day(g.due)) : null))),
      h('div', { class: 'goal-progress' },
        progress(g.progress, `Progress on "${g.title}"`),
        h('span', { class: 'num goal-numbers' }, g.target == null
          ? (g.current == null ? 'No target set' : `${goalValue(g.current)} now`)
          : `${goalValue(g.current)} of ${goalValue(g.target)}${g.progress == null ? '' : `  (${Math.round(g.progress * 100)}%)`}`),
        g.current == null && g.metric ? h('span', { class: 'meta', title: 'The metric does not name a number we hold yet' }, 'not measured') : null),
      h('div', { class: 'row-actions' }, status,
        g.recordable && g.status === 'open' ? button(g.current == null ? 'Record the number' : 'Update the number', async () => {
          const saved = await formDialog({
            title: `${g.metric}: the current value`, submitLabel: 'Save the number',
            intro: `Kept as a hand-typed metric of ${g.project_name || 'the project'}, so this goal shows progress and the project gets a chart.`,
            fields: [{ name: 'value', label: g.metric, type: 'number', required: true }, { name: 'day', label: 'As of', type: 'date' }],
            values: { value: g.current },
            onSubmit: (values) => api.recordGoal(g.id, { value: Number(values.value), ...(values.day ? { day: values.day } : {}) }),
          });
          if (saved) { toast('Saved the number'); onChange(); }
        }, { small: true, ariaLabel: `Record the current value of "${g.title}"` }) : null,
        button('Edit', async () => { if (await goalDialog({ row: g, lock })) onChange(); }, { small: true, ariaLabel: `Edit goal "${g.title}"` }),
        button('Delete', async () => { if (await removeRow('goals', g, 'goal')) onChange(); }, { small: true, kind: 'quiet', ariaLabel: `Delete goal "${g.title}"` })));
  }));
}

// ---------- notes ----------

export function noteList(notes, opts) {
  const { lock, showProject, onChange, emptyHint } = opts;
  if (!notes.length) return empty('Nothing written down yet', emptyHint || 'Record a decision while the reasons are fresh, or keep a note.');
  return h('div', { class: 'note-list' }, notes.map((n) => h('article', { class: `note note-${n.kind}` },
    h('header', { class: 'note-head' },
      chip(n.kind, n.kind === 'decision' ? 'accent' : 'plain'),
      h('h3', n.title || titleCase(n.kind)),
      h('span', { class: 'card-meta' },
        showProject ? projectLink(n.project, n.project_name, 'plan') : null,
        h('span', { class: 'meta' }, `${n.author === 'agent' ? 'Gaffer' : ownerName}, ${day(n.created_at)}`)),
      h('div', { class: 'row-actions' },
        button('Edit', async () => { if (await noteDialog({ row: n, lock })) onChange(); }, { small: true, ariaLabel: `Edit "${n.title || n.kind}"` }),
        button('Delete', async () => { if (await removeRow('notes', n, 'note')) onChange(); }, { small: true, kind: 'quiet', ariaLabel: `Delete "${n.title || n.kind}"` }))),
    n.body ? md(n.body) : null)));
}

// ---------- experiments ----------

function finishDialog(row) {
  return formDialog({
    title: 'Finish the experiment', submitLabel: 'Finish',
    intro: `"${row.title}" ${row.metric ? `was measured on ${row.metric}` : 'has no metric'}${row.target != null ? `, aiming for ${goalValue(row.target)}` : ''}.`,
    fields: [
      { name: 'result', label: 'Result', type: 'number' },
      { name: 'verdict', label: 'Verdict', type: 'select', options: [['', 'No verdict'], 'win', 'loss', 'inconclusive'] },
      { name: 'learnings', label: 'What was learned', type: 'textarea', rows: 4, help: 'Markdown' },
    ],
    values: { result: row.result, verdict: row.verdict || '', learnings: row.learnings || '' },
    onSubmit: async (read) => {
      const saved = await api.update('experiments', row.id, { status: 'done', ...read });
      toast('Finished the experiment');
      return saved;
    },
  });
}

// Starting an experiment needs what it is read on, the fewest events worth reading and the day to read it (the server
// refuses a start without them, by every route), and a project runs one at a time.
function startDialog(row) {
  const inTwoWeeks = new Date(Date.now() + 14 * 86400000).toISOString().slice(0, 10);
  return formDialog({
    title: 'Start the experiment', submitLabel: 'Start',
    intro: `"${row.title}" is read on the day you choose, not before (unless it is stopped because it did harm). One experiment runs at a time per project.`,
    fields: [
      { name: 'metric', label: 'Metric', required: true, list: 'metric-names', help: 'What it is read on' },
      { name: 'min_count', label: 'Fewest events worth reading', type: 'int', min: 1, required: true },
      { name: 'read_on', label: 'Read on', type: 'date', required: true, help: 'After today' },
      { name: 'pages', label: 'Pages', type: 'tags', help: 'The page group it changes, comma separated (optional)' },
    ],
    values: { metric: row.metric || '', min_count: row.min_count, read_on: row.read_on || inTwoWeeks, pages: row.pages || [] },
    onSubmit: async (read) => {
      const saved = await api.post(`/api/experiments/${encodeURIComponent(row.id)}/start`, read);
      toast('Started the experiment');
      return saved;
    },
  });
}

const VERDICT_TONE = { win: 'good', loss: 'poor', inconclusive: 'unknown' };

function experimentRow(x, opts) {
  const { lock, showProject, onChange } = opts;
  const set = (body, message) => attempt(() => api.update('experiments', x.id, body), message).then((ok) => ok && onChange());
  const actions = [];
  if (x.status === 'idea') actions.push(button('Start', async () => { if (await startDialog(x)) onChange(); }, { small: true, kind: 'primary', ariaLabel: `Start "${x.title}"` }));
  if (x.status === 'running') actions.push(button('Finish', async () => { if (await finishDialog(x)) onChange(); }, { small: true, kind: 'primary', ariaLabel: `Finish "${x.title}"` }));
  actions.push(button('Edit', async () => { if (await experimentDialog({ row: x, lock })) onChange(); }, { small: true, ariaLabel: `Edit "${x.title}"` }));
  if (x.status === 'idea' || x.status === 'running') actions.push(button('Drop', () => set({ status: 'dropped' }, 'Dropped it'), { small: true, kind: 'quiet', ariaLabel: `Drop "${x.title}"` }));
  actions.push(button('Delete', async () => { if (await removeRow('experiments', x, 'experiment')) onChange(); }, { small: true, kind: 'quiet', ariaLabel: `Delete "${x.title}"` }));
  const more = x.hypothesis || x.change || x.learnings;
  return h('tr', null,
    h('td', { class: 'num c-score', dataset: { label: 'Score' } }, h('span', { class: 'score', title: `Impact ${x.impact} x confidence ${x.confidence} x ease ${x.ease}` }, num(x.score))),
    h('th', { scope: 'row', class: 'c-name' },
      h('span', { class: 'row-title' }, x.title),
      h('span', { class: 'row-sub' },
        showProject ? projectLink(x.project, x.project_name, 'growth') : null,
        x.channel ? chip(titleCase(x.channel)) : null,
        x.author === 'agent' ? chip('Gaffer', 'accent') : null,
        x.verdict ? chip(x.verdict, VERDICT_TONE[x.verdict] || 'plain') : null,
        x.status === 'dropped' ? chip('dropped', 'faint') : null),
      more ? h('details', { class: 'card-detail' }, h('summary', 'Hypothesis and change'),
        x.hypothesis ? [h('p', { class: 'mini-label' }, 'Hypothesis'), md(x.hypothesis)] : null,
        x.change ? [h('p', { class: 'mini-label' }, 'Change'), md(x.change)] : null,
        x.learnings ? [h('p', { class: 'mini-label' }, 'Learned'), md(x.learnings)] : null) : null),
    h('td', { class: 'num', dataset: { label: 'Impact, confidence, ease' } }, `${x.impact} × ${x.confidence} × ${x.ease}`),
    h('td', { dataset: { label: 'Metric' } }, x.metric
      ? [h('span', { class: 'mono' }, x.metric), (x.baseline != null || x.target != null || x.result != null)
        ? h('span', { class: 'row-sub num' }, `${goalValue(x.baseline)} to ${goalValue(x.target)}${x.result != null ? `, got ${goalValue(x.result)}` : ''}`) : null]
      : h('span', { class: 'muted' }, NONE)),
    h('td', { dataset: { label: 'When' } }, x.status === 'running' ? `since ${day(x.started)}` : x.ended ? `ended ${day(x.ended)}` : h('span', { class: 'muted' }, `added ${day(x.created_at)}`)),
    h('td', { class: 'c-actions', dataset: { label: 'Actions' } }, h('div', { class: 'row-actions' }, actions)));
}

/** A table of experiments or ideas. `emptyText`: [title, hint]. */
export function experimentTable(rows, opts) {
  if (!rows.length) return empty(...(opts.emptyText || ['Nothing here yet', '']));
  return h('div', { class: 'scroll-x' }, h('table', { class: 'table table-stack' },
    h('thead', h('tr', h('th', { class: 'num', scope: 'col' }, 'Score'), h('th', { scope: 'col' }, opts.noun || 'Experiment'),
      h('th', { class: 'num', scope: 'col', title: 'Impact x confidence x ease, each 1 to 10' }, 'I × C × E'), h('th', { scope: 'col' }, 'Metric'), h('th', { scope: 'col' }, 'When'), h('th', { scope: 'col' }, h('span', { class: 'sr' }, 'Actions')))),
    h('tbody', rows.map((x) => experimentRow(x, opts)))));
}

// ---------- costs ----------

export function costTable(costs, opts) {
  const { lock, showProject, onChange, today } = opts;
  if (!costs.length) return empty('No costs recorded', 'Add domains, hosting and subscriptions. A renewal date puts a reminder in the attention list 30 days before.');
  const total = costs.reduce((sum, c) => sum + (c.monthly_gbp || 0), 0);
  return h('div', { class: 'scroll-x' }, h('table', { class: 'table table-stack' },
    h('thead', h('tr', h('th', { scope: 'col' }, 'Item'), showProject ? h('th', { scope: 'col' }, 'Project') : null, h('th', { class: 'num', scope: 'col' }, 'Amount'),
      h('th', { scope: 'col' }, 'Charged'), h('th', { class: 'num', scope: 'col' }, 'A month'), h('th', { scope: 'col' }, 'Renews'), h('th', { scope: 'col' }, h('span', { class: 'sr' }, 'Actions')))),
    h('tbody', costs.map((c) => {
      const d = due(c.renews_on, today);
      return h('tr', null,
        h('th', { scope: 'row', class: 'c-name' }, h('span', { class: 'row-title' }, c.item), c.note ? h('span', { class: 'row-sub' }, c.note) : null),
        showProject ? h('td', { dataset: { label: 'Project' } }, c.project ? projectLink(c.project, c.project_name, 'settings') : h('span', { class: 'muted' }, 'Shared')) : null,
        h('td', { class: 'num', dataset: { label: 'Amount' } }, money(c.amount_gbp)),
        h('td', { dataset: { label: 'Charged' } }, { month: 'monthly', year: 'yearly', once: 'once' }[c.period] || c.period),
        h('td', { class: 'num', dataset: { label: 'A month' } }, money(c.monthly_gbp)),
        h('td', { dataset: { label: 'Renews' } }, c.renews_on ? h('span', { class: d && d.overdue ? 'tone-poor' : null }, d && d.overdue ? `${day(c.renews_on)}, ${d.text}` : day(c.renews_on)) : h('span', { class: 'muted' }, NONE)),
        h('td', { class: 'c-actions', dataset: { label: 'Actions' } }, h('div', { class: 'row-actions' },
          button('Edit', async () => { if (await costDialog({ row: c, lock })) onChange(); }, { small: true, ariaLabel: `Edit "${c.item}"` }),
          button('Delete', async () => { if (await removeRow('costs', c, 'cost')) onChange(); }, { small: true, kind: 'quiet', ariaLabel: `Delete "${c.item}"` }))));
    })),
    h('tfoot', h('tr', h('th', { scope: 'row', colspan: showProject ? 4 : 3 }, 'Total a month'), h('td', { class: 'num' }, money(total)), h('td', { colspan: 2 })))));
}

// ---------- agent actions ----------

const ACTION_TONE = { proposed: 'watch', approved: 'accent', running: 'accent', done: 'good', failed: 'poor', rejected: 'faint' };

export function actionStatusChip(a) {
  const waiting = a.status === 'proposed' && a.risk === 'approval';
  return chip(waiting ? 'needs approval' : a.status, waiting ? 'watch' : (a.status === 'proposed' ? 'plain' : ACTION_TONE[a.status] || 'plain'));
}

async function decide(action, verb, noteInput, onChange) {
  const note = noteInput ? noteInput.value.trim() : '';
  const ok = await attempt(() => (verb === 'approve' ? api.approve(action.id, note) : api.reject(action.id, note)), verb === 'approve' ? 'Approved' : 'Rejected');
  if (ok) onChange();
}

/** One action waiting for a decision, with the full draft on show. */
export function approvalCard(a, opts) {
  const { showProject, onChange } = opts;
  const note = h('input', { type: 'text', class: 'approval-note', placeholder: 'Note for Gaffer (optional)', 'aria-label': `Note for "${a.title}"`, maxlength: 2000 });
  return h('article', { class: 'approval' },
    h('header', { class: 'approval-head' },
      h('h3', a.title),
      h('span', { class: 'card-meta' },
        showProject ? projectLink(a.project, a.project_name, 'agent') : null, chip(a.kind),
        h('span', { class: 'meta' }, `proposed ${ago(a.created_at)} by ${a.author === 'agent' ? (a.project_name ? `Gaffer · ${a.project_name}` : 'Gaffer') : ownerInSentence}`))),
    a.detail ? h('div', { class: 'approval-draft' }, md(a.detail)) : h('p', { class: 'muted' }, 'Gaffer gave no detail for this action. Ask for the draft before approving.'),
    h('div', { class: 'approval-actions' }, note,
      button('Approve', () => decide(a, 'approve', note, onChange), { kind: 'primary', ariaLabel: `Approve "${a.title}"` }),
      button('Reject', () => decide(a, 'reject', note, onChange), { kind: 'danger', ariaLabel: `Reject "${a.title}"` }),
      openInClaude(a, 'action')));
}

/** The activity log: newest first, each row opening to its detail and result. */
export function actionLog(actions, opts) {
  const { lock, showProject, onChange } = opts;
  if (!actions.length) return empty(...(opts.emptyText || ['Gaffer has not logged anything yet', 'When it runs, each thing it does or wants to do appears here.']));
  return h('ul', { class: 'log' }, actions.map((a) => {
    const link = safeUrl(a.evidence_url);
    const when = a.done_at || a.decided_at || a.created_at;
    const canDecide = a.status === 'proposed' && a.risk === 'approval';
    return h('li', { class: `log-item log-${a.status}` },
      h('div', { class: 'log-line' },
        actionStatusChip(a),
        h('span', { class: 'log-title' }, a.title),
        h('span', { class: 'card-meta' },
          showProject ? projectLink(a.project, a.project_name, 'agent') : null, chip(a.kind),
          a.author === 'owner' ? h('span', { class: 'meta' }, `by ${ownerInSentence}`) : null,
          a.run_id ? h('span', { class: 'meta num' }, `run ${a.run_id}`) : null,
          h('span', { class: 'meta', title: day(when) }, ago(when)),
          link ? extLink(link, 'evidence') : null),
        h('div', { class: 'row-actions' },
          canDecide ? button('Approve', () => decide(a, 'approve', null, onChange), { small: true, kind: 'primary', ariaLabel: `Approve "${a.title}"` }) : null,
          canDecide || a.status === 'approved' ? button('Reject', () => decide(a, 'reject', null, onChange), { small: true, ariaLabel: `Reject "${a.title}"` }) : null,
          ['demand_review', 'demand_start'].includes(a.kind) ? null :
            button('Edit', async () => { if (await actionDialog({ row: a, lock })) onChange(); }, { small: true, ariaLabel: `Edit "${a.title}"` }))),
      a.detail || a.result ? h('details', { class: 'card-detail' }, h('summary', a.result ? 'What and why, and what happened' : 'What and why'),
        a.detail ? md(a.detail) : null,
        a.result ? [h('p', { class: 'mini-label' }, 'Result'), md(a.result)] : null) : null);
  }));
}
