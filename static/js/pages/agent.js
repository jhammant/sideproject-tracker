// #/agent  Gaffer, the side-projects growth agent: what waits for approval, its runs, and everything it has logged.
import { h } from '../dom.js';
import { num, ago, time, plural, titleCase } from '../format.js';
import { md } from '../md.js';
import { api } from '../api.js';
import { projects as loadProjects, projectOptions } from '../store.js';
import { pageHead, block, empty, button, select, labelled, chip, attempt, lazyDetails, loadInto, progress, formDialog } from '../ui.js';
import { approvalCard, actionLog } from '../planning.js';
import { actionDialog } from '../forms.js';
import { sessionsCard } from '../sessions.js';

const prefs = { status: '', project: '', run: '' };
const STATUSES = ['proposed', 'approved', 'running', 'done', 'failed', 'rejected'];

function runState(run) {
  if (run.skipped) return chip('skipped', 'plain');
  if (!run.finished_at) return chip('running', 'accent');
  if (run.ok === true) return chip('finished', 'good');
  if (run.ok === false) return chip('failed', 'poor');
  return chip('finished', 'plain');
}

function runsTable(runs, ctx, onChange) {
  if (!runs.length) {
    return empty('Gaffer has not run yet', 'Set a budget and schedule agent/run.sh (see agent/README.md). Each run, what it did and anything it wants you to approve appear on this page.');
  }
  return h('div', { class: 'scroll-x' }, h('table', { class: 'table table-stack' },
    h('thead', h('tr', h('th', { class: 'num', scope: 'col' }, 'Run'), h('th', { scope: 'col' }, 'Started'), h('th', { scope: 'col' }, 'State'), h('th', { scope: 'col' }, 'Engine'),
      h('th', { scope: 'col' }, 'Summary'), h('th', { class: 'num', scope: 'col' }, 'Cost'), h('th', { class: 'num', scope: 'col' }, 'Actions'), h('th', { scope: 'col' }, h('span', { class: 'sr' }, 'Controls')))),
    h('tbody', runs.map((run) => h('tr', { class: String(run.id) === prefs.run ? 'is-selected' : null },
      h('th', { scope: 'row', class: 'num c-name' }, String(run.id), run.agent_name ? h('span', { class: 'row-sub' }, run.agent_name) : null),
      h('td', { dataset: { label: 'Started' } }, h('span', { title: time(run.started_at) }, ago(run.started_at))),
      h('td', { dataset: { label: 'State' } }, runState(run)),
      h('td', { class: 'mono', dataset: { label: 'Engine' } }, run.engine || h('span', { class: 'muted' }, 'not given')),
      h('td', { class: 'c-summary', dataset: { label: 'Summary' } }, run.summary ? md(run.summary, 'md md-quiet') : h('span', { class: 'muted' }, run.finished_at ? 'No summary' : 'Still going')),
      h('td', { class: 'num', dataset: { label: 'Cost' } }, run.cost_unknown || run.cost_usd == null ? 'cost unknown' : usd(run.cost_usd), run.turns != null ? h('span', { class: 'row-sub' }, `${num(run.turns)} steps`) : null),
      h('td', { class: 'num', dataset: { label: 'Actions' } }, num(run.actions),
        h('span', { class: 'row-sub' }, `${num(run.actions_done)} done${run.actions_waiting ? `, ${num(run.actions_waiting)} waiting` : ''}`)),
      h('td', { class: 'c-actions', dataset: { label: 'Controls' } }, h('div', { class: 'row-actions' },
        button(String(run.id) === prefs.run ? 'Show every run' : 'Show its actions', () => { prefs.run = String(run.id) === prefs.run ? '' : String(run.id); ctx.reload(); }, { small: true, fk: `run-${run.id}`, ariaLabel: `Filter the log to run ${run.id}` }),
        run.finished_at ? null : button('Mark finished', async () => {
          if (await attempt(() => api.patch(`/api/agent/runs/${run.id}`, { finished: true }), `Run ${run.id} marked finished`)) onChange();
        }, { small: true, kind: 'quiet', ariaLabel: `Mark run ${run.id} finished`, title: 'For a run that stopped without closing itself' })))))),
  ));
}

const usd = (v) => (v == null ? '–' : `$${Number(v).toLocaleString('en-GB', { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`);

/** What the agent may spend and where it may work: the two things that keep it from burning credit on its own. */
function controls(state, onChange) {
  const b = state.budget || {};
  const capped = b.weekly_usd != null;
  const configured = capped || b.per_run_usd != null;
  const editBudget = button(configured ? 'Change the budget' : 'Set a budget', async () => {
    const saved = await formDialog({
      title: 'Agent budget', submitLabel: 'Save the budget',
      intro: 'Set a weekly budget, a per-run budget, or both in US dollars. Clearing both switches model work off.',
      fields: [
        { name: 'weekly_usd', label: 'A week (Monday to Sunday)', type: 'number', help: 'Checked before each model call, including probes and retries' },
        { name: 'per_run_usd', label: 'One run', type: 'number', help: 'Shared by the run and all its panel views and radar calls' },
      ],
      values: { weekly_usd: b.weekly_usd, per_run_usd: b.per_run_usd },
      onSubmit: async (read) => api.post('/api/agent/budget', {
        weekly_usd: read.weekly_usd ? Number(read.weekly_usd) : null, per_run_usd: read.per_run_usd ? Number(read.per_run_usd) : null }),
    });
    if (saved) onChange();
  }, { small: true });
  const scope = select([['earning', 'Only projects that earn'], ['all', 'Every project']], state.focus || 'all', {
    dataset: { fk: 'agent-scope' },
    onchange: async (event) => {
      const focus = event.target.value;
      if (await attempt(() => api.post('/api/agent/scope', { focus }), focus === 'earning' ? 'Gaffer now works only on projects that earn' : 'Gaffer may work on every project')) onChange();
    },
  });
  const stat = (label, value, extra, tone) => h('div', { class: `ledger-item${tone ? ` tone-${tone}` : ''}` },
    h('dt', label), h('dd', h('span', { class: 'ledger-value num' }, value), extra ? h('span', { class: 'ledger-extra' }, extra) : null));
  return block('Spend and scope', { actions: editBudget, note: 'Claude can overshoot its USD budget on the last turn. DeepSeek cost is inferred from its balance. Unpriced engines have time and step limits only. Codex takes its step limit from the prompt.' },
    h('dl', { class: 'ledger ledger-small' },
      stat('Priced spend this week', usd(b.spent_week_usd), capped ? [progress(b.spent_week_usd / b.weekly_usd, 'Spent of the weekly budget'), ` of ${usd(b.weekly_usd)}`] : 'No weekly cap set', b.allowed === false ? 'poor' : null),
      stat('Left this week', capped ? usd(b.remaining_usd) : '–', b.held_usd ? `${usd(b.held_usd)} held for outstanding calls` : null, b.allowed === false ? 'poor' : null),
      stat('One run', b.per_run_usd == null ? 'No cap' : usd(b.per_run_usd), 'estimated calls must fit'),
      stat('Runs this week', num(b.runs_week || 0), `${num(b.turns_week || 0)} steps${b.unpriced_runs ? `, ${num(b.unpriced_runs)} with no cost reported` : ''}`)),
    configured ? labelled('Unpriced engines', select([['off', 'Skip'], ['on', 'Allow (cost unknown)']],
      b.allow_unpriced ? 'on' : 'off', {
        onchange: async (event) => {
          await attempt(() => api.post('/api/agent/unpriced-engines', { enabled: event.target.value === 'on' }), 'Unpriced engine setting saved');
          onChange();
        },
      })) : null,
    h('div', { class: 'filters' }, labelled('Works on', scope),
      h('p', { class: 'table-count' }, state.focus === 'earning'
        ? 'Gaffer sees and changes only projects whose revenue model is ads, subscriptions, one-off or affiliate. Anything else it tries is refused.'
        : 'Gaffer may work on any project that is live or building.')));
}

/** Is it working? Week by week, from rows that already exist: no opinions. */
function scorecardBlock(card) {
  const gbp = (v) => (v == null ? '–' : `£${Number(v).toLocaleString('en-GB', { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`);
  const s = card.stuck;
  const stuck = [];
  if (s.approvals_waiting) stuck.push(`${num(s.approvals_waiting)} waiting for your approval (oldest ${ago(s.approvals_oldest)})`);
  if (s.proposals_open - s.approvals_waiting > 0) stuck.push(`${num(s.proposals_open - s.approvals_waiting)} proposed changes nobody has made yet`);
  if (s.your_tasks_now) stuck.push(`${num(s.your_tasks_now)} tasks of yours in Now (oldest ${ago(s.your_tasks_oldest)})`);
  return block('Is it working?', { note: 'Weeks run Monday to Sunday. A week is only compared with the one before when both have all seven days of revenue.' },
    h('p', { class: 'callout callout-quiet' }, h('strong', card.verdict)),
    stuck.length ? h('p', null, h('strong', 'Stuck: '), stuck.join('; '), '. ', h('a', { href: '#/plan' }, 'Open the plan')) : null,
    h('div', { class: 'scroll-x' }, h('table', { class: 'table table-stack' },
      h('thead', h('tr', h('th', { scope: 'col' }, 'Week from'), ['Revenue', 'Change', 'Agent cost', 'Runs', 'Shipped', 'Proposed', 'Approved', 'Tasks done', 'Experiments read'].map((c) => h('th', { class: 'num', scope: 'col' }, c)))),
      h('tbody', card.weeks.map((w) => h('tr', null,
        h('th', { scope: 'row' }, w.week_from, w.complete ? null : h('span', { class: 'row-sub' }, 'not finished')),
        h('td', { class: 'num', dataset: { label: 'Revenue' } }, gbp(w.revenue_gbp), w.revenue_gbp != null && w.days_counted < 7 ? h('span', { class: 'row-sub' }, `${w.days_counted} of 7 days`) : null),
        h('td', { class: 'num', dataset: { label: 'Change' } }, w.revenue_change_pct == null ? '–' : `${w.revenue_change_pct > 0 ? '+' : ''}${w.revenue_change_pct}%`),
        h('td', { class: 'num', dataset: { label: 'Agent cost' } }, w.unpriced_runs ? 'cost unknown' : w.agent_runs ? usd(w.agent_cost_usd) : '–'),
        h('td', { class: 'num', dataset: { label: 'Runs' } }, w.agent_runs ? num(w.agent_runs) : '–'),
        h('td', { class: 'num', dataset: { label: 'Changes shipped' } }, w.shipped ? num(w.shipped) : '–'),
        h('td', { class: 'num', dataset: { label: 'Proposed' } }, w.proposed ? num(w.proposed) : '–'),
        h('td', { class: 'num', dataset: { label: 'Approved' } }, w.approved ? num(w.approved) : '–'),
        h('td', { class: 'num', dataset: { label: 'Tasks done' } }, w.tasks_done ? num(w.tasks_done) : '–'),
        h('td', { class: 'num', dataset: { label: 'Experiments read' } }, (w.experiments_read.win + w.experiments_read.loss + w.experiments_read.inconclusive)
          ? `${w.experiments_read.win} won, ${w.experiments_read.loss} lost` : '–')))))));
}

function rules(r) {
  r = r || {};
  const list = (title, items) => (items && items.length ? [h('h3', title), h('ul', null, items.map((x) => h('li', x)))] : null);
  return h('div', { class: 'rules' },
    h('p', null, h('strong', `Mode: ${r.mode || 'not set'}. `), r.summary || ''),
    list('May do without asking', r.may_do_without_asking),
    list('Needs your approval', r.needs_approval),
    list('Never', r.never),
    list('Deploys', r.deploys),
    r.limits_per_run ? [h('h3', 'Limits per run'), h('p', r.limits_per_run)] : null,
    r.agent_mode ? [h('h3', 'Per-project modes'), h('dl', { class: 'deflist' }, Object.entries(r.agent_mode).map(([k, v]) => [h('dt', k), h('dd', v)]))] : null,
    list('How it reports', r.protocol),
    r.rule_book ? h('details', { class: 'breakdown' }, h('summary', 'The whole rule book (docs/GROWTH.md)'), md(r.rule_book, 'md')) : null);
}

export async function render(ctx) {
  ctx.title('Gaffer');
  const [queue, approved, runs, log, projects, state, card, sessions] = await Promise.all([
    api.actions({ status: 'proposed', limit: 500 }),
    api.actions({ status: 'approved', limit: 200 }),
    api.runs(30),
    api.actions({ status: prefs.status, project: prefs.project, run: prefs.run, limit: 300 }),
    loadProjects(),
    api.agentState(),
    api.get('/api/scorecard'),
    api.get('/api/sessions/summary').catch(() => null),      // the card is extra: the page loads without it
  ]);
  const waiting = queue.actions.filter((a) => a.risk === 'approval');
  const onChange = () => { ctx.refreshBadges(); ctx.reload(); };
  const common = { showProject: true, onChange };
  const on = (key) => (event) => { prefs[key] = event.target.value; ctx.reload(); };
  const filtered = prefs.status || prefs.project || prefs.run;
  const filters = h('div', { class: 'filters' },
    labelled('Status', select([['', 'Any status'], ...STATUSES.map((s) => [s, titleCase(s)])], prefs.status, { onchange: on('status'), dataset: { fk: 'agent-status' } })),
    labelled('Project', select([['', 'Every project'], ...projectOptions(projects)], prefs.project, { onchange: on('project'), dataset: { fk: 'agent-project' } })),
    labelled('Run', select([['', 'Every run'], ...runs.runs.map((r) => [r.id, `Run ${r.id}, ${ago(r.started_at)}`])], prefs.run, { onchange: on('run'), dataset: { fk: 'agent-run' } })),
    filtered ? button('Clear filters', () => { Object.assign(prefs, { status: '', project: '', run: '' }); ctx.reload(); }, { small: true }) : null,
    h('p', { class: 'table-count', role: 'status' }, `${plural(log.actions.length, 'action')}${log.actions.length >= 300 ? ' (the latest 300)' : ''}`));

  const rulesBody = h('div');
  const rulesBlock = lazyDetails('The rules Gaffer works to', () => { loadInto(rulesBody, async () => rules(await api.rules())); return rulesBody; }, { class: 'rules-details' });

  return h('div', { class: 'page page-agent' },
    pageHead('Gaffer', 'Gaffer, your side-projects growth agent, acts on its own, except for anything said in your name, money, prices, deleting data, new accounts, legal text and reversing a decision of yours. Those wait here.', [
      button(state.paused ? 'Resume Gaffer' : 'Pause Gaffer', async () => {
        if (await attempt(() => api.setAgentState(!state.paused), state.paused ? 'Gaffer may run again' : 'Gaffer is paused')) onChange();
      }, { kind: state.paused ? undefined : 'quiet', title: state.paused ? 'Let scheduled runs start again' : 'Stop any new run from starting. A run already going finishes.' }),
      button('Log an action', async () => { if (await actionDialog({})) onChange(); }),
    ]),
    h('p', { class: `callout${state.paused ? '' : ' callout-quiet'}` }, state.budget?.weekly_usd == null && state.budget?.per_run_usd == null
      ? "No budget set: Gaffer won't run"
      : state.paused
      ? `Gaffer is paused${state.changed_at ? ` (since ${ago(state.changed_at)})` : ''}: no run will start until you resume it.`
      : (state.runner && state.runner.schedule
        ? `Gaffer is on. ${state.runner.schedule}${state.runner.model ? ` Model: ${state.runner.model}.` : ''}${state.runner.limits ? ` ${state.runner.limits}` : ''}`
        : 'Gaffer is on. Its runner has not reported in yet.')),
    controls(state, onChange),
    scorecardBlock(card),
    block('Waiting for your approval', { count: waiting.length },
      waiting.length ? waiting.map((a) => approvalCard(a, common))
        : empty('Nothing is waiting', 'When Gaffer wants to post, email or spend, the full draft appears here for you to approve or reject.')),
    approved.actions.length ? block('Approved, not done yet', { count: approved.actions.length, note: 'Gaffer picks these up on its next run.' }, actionLog(approved.actions, common)) : null,
    sessionsCard(sessions),
    block('Runs', { count: runs.runs.length }, runsTable(runs.runs, ctx, onChange)),
    block('Activity', null, filters,
      actionLog(log.actions, { ...common, emptyText: filtered ? ['No action matches these filters', 'Clear a filter to see more.'] : undefined })),
    rulesBlock);
}
