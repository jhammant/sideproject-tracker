// #/plan  One board for every project: tasks by lane, open goals, costs, and portfolio-wide notes.
import { ownerName } from '../identity.js';
import { h } from '../dom.js';
import { money, plural, titleCase, todayIso } from '../format.js';
import { api } from '../api.js';
import { projects as loadProjects, projectOptions } from '../store.js';
import { pageHead, block, select, labelled, button } from '../ui.js';
import { taskBoard, goalList, noteList, costTable } from '../planning.js';
import { taskDialog, goalDialog, noteDialog, costDialog, KINDS, TASK_KINDS } from '../forms.js';

const prefs = { project: '', projectKind: 'all', taskKind: 'all', owner: 'all', closedGoals: false, allGoals: false, expanded: new Set() };
const LANE_LIMIT = 15;
const GOALS_SHOWN = 20;

export async function render(ctx) {
  ctx.title('Plan');
  const [tasks, goals, costs, notes, projects] = await Promise.all([
    api.list('tasks'), api.list('goals'), api.list('costs'), api.list('notes'), loadProjects(),
  ]);
  const kindOf = new Map(projects.map((p) => [p.slug, p.kind]));
  const rank = new Map(projects.map((p) => [p.slug, p.priority]));
  // Across projects, the top-priority projects come first; inside one project the server's order is kept.
  const byProjectPriority = (rows) => rows.map((row, i) => [row, i]).sort((a, b) => (rank.get(a[0].project) ?? 0) - (rank.get(b[0].project) ?? 0) || a[1] - b[1]).map(([row]) => row);
  if (prefs.project && !kindOf.has(prefs.project)) prefs.project = '';
  const today = todayIso();

  const inScope = (row) => {
    if (prefs.project === '(none)') { if (row.project) return false; }
    else if (prefs.project && row.project !== prefs.project) return false;
    if (prefs.projectKind !== 'all' && kindOf.get(row.project) !== prefs.projectKind) return false;
    return true;
  };
  const shownTasks = byProjectPriority(tasks.items.filter((t) => inScope(t)
    && (prefs.taskKind === 'all' || t.kind === prefs.taskKind) && (prefs.owner === 'all' || t.owner === prefs.owner)));
  const scopedGoals = goals.items.filter(inScope);
  const matchingGoals = byProjectPriority(scopedGoals.filter((g) => prefs.closedGoals || g.status === 'open'));
  const shownGoals = prefs.allGoals ? matchingGoals : matchingGoals.slice(0, GOALS_SHOWN);
  const closedCount = scopedGoals.length - scopedGoals.filter((g) => g.status === 'open').length;
  const shownCosts = costs.items.filter(inScope);
  const portfolioNotes = notes.items.filter((n) => !n.project);

  const on = (key) => (event) => { prefs[key] = event.target.value; prefs.expanded = new Set(); ctx.reload(); };
  const lock = prefs.project && prefs.project !== '(none)' ? prefs.project : null;
  const defaults = lock ? { project: lock } : {};
  const filters = h('div', { class: 'filters' },
    labelled('Project', select([['', 'Every project'], ['(none)', 'Whole portfolio only'], ...projectOptions(projects)], prefs.project, { onchange: on('project'), dataset: { fk: 'plan-project' } })),
    labelled('Project kind', select([['all', 'Any kind'], ...KINDS.map((k) => [k, titleCase(k)])], prefs.projectKind, { onchange: on('projectKind'), dataset: { fk: 'plan-pkind' } })),
    labelled('Task kind', select([['all', 'Any task'], ...TASK_KINDS.map((k) => [k, titleCase(k)])], prefs.taskKind, { onchange: on('taskKind'), dataset: { fk: 'plan-tkind' } })),
    labelled('Owner', select([['all', 'Anyone'], ['owner', ownerName], ['agent', 'Gaffer']], prefs.owner, { onchange: on('owner'), dataset: { fk: 'plan-owner' } })),
    h('p', { class: 'table-count', role: 'status' }, `${plural(shownTasks.filter((t) => t.lane !== 'done').length, 'open task')}${shownTasks.length !== tasks.items.length ? ` of ${tasks.items.filter((t) => t.lane !== 'done').length}` : ''}`));

  const common = { showProject: true, onChange: ctx.reload, today };
  const monthly = shownCosts.reduce((sum, c) => sum + (c.monthly_gbp || 0), 0);

  return h('div', { class: 'page page-plan' },
    pageHead('Plan', 'What is being worked on across every project. Move a card with its buttons or by dragging it to another lane.', [
      button('Add a task', async () => { if (await taskDialog({ defaults })) ctx.reload(); }, { kind: 'primary' }),
    ]),
    filters,
    block('Tasks', { note: lock ? null : 'Top-priority projects first. Each lane shows its first 15 until you ask for more.' },
      taskBoard(shownTasks, { ...common, project: lock, limit: LANE_LIMIT, expanded: prefs.expanded, onExpand: (lane) => { prefs.expanded.add(lane); ctx.reload(); } })),
    block('Goals', { count: matchingGoals.length, actions: [
      matchingGoals.length > GOALS_SHOWN ? button(prefs.allGoals ? `Show the first ${GOALS_SHOWN}` : `Show all ${matchingGoals.length}`, () => { prefs.allGoals = !prefs.allGoals; ctx.reload(); }, { small: true }) : null,
      closedCount ? button(prefs.closedGoals ? 'Hide closed goals' : `Show ${plural(closedCount, 'closed goal')}`, () => { prefs.closedGoals = !prefs.closedGoals; ctx.reload(); }, { small: true }) : null,
      button('Add a goal', async () => { if (await goalDialog({ defaults })) ctx.reload(); }, { small: true }),
    ] }, goalList(shownGoals, common)),
    block('Costs', { count: shownCosts.length, note: shownCosts.length ? `${money(monthly)} a month across what is shown. Yearly costs count as a twelfth; one-off costs as nothing.` : null,
      actions: button('Add a cost', async () => { if (await costDialog({ defaults })) ctx.reload(); }, { small: true }) },
    costTable(shownCosts, common)),
    block('Portfolio notes and decisions', { count: portfolioNotes.length, note: 'Notes that belong to no single project, including saved weekly reviews.', actions: [
      button('Add a note', async () => { if (await noteDialog({})) ctx.reload(); }, { small: true }),
      button('Record a decision', async () => { if (await noteDialog({ defaults: { kind: 'decision' } })) ctx.reload(); }, { small: true }),
    ] }, noteList(portfolioNotes, { ...common, showProject: false, emptyHint: 'Decisions that cut across projects go here. Notes for one project live on its Plan tab.' })));
}
