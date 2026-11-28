// The Owner panel on a project page (#/p/{slug} and #/p/{slug}/agent): Gaffer · <Site>, the agent run in charge of growing this
// one project. It shows the stage and why, the level, cadence, this week's owner budget, the charter, the running
// experiment, the funnel and what is waiting for the owner, with the owner's controls (owner on or off, pin the stage, level,
// cadence, kill date, charter). It adds itself to the page the project view draws, so pages/project.js is
// unchanged: index.html loads this file next to app.js.
import { h } from './dom.js';
import { api } from './api.js';
import { num, day, ago, plural, NONE } from './format.js';
import { md } from './md.js';
import { go } from './router.js';
import { block, chip, select, labelled, button, attempt, toast, confirmDialog, formDialog, progress, empty } from './ui.js';
import { approvalCard } from './planning.js';
import { openInClaude, sessionsLine } from './sessions.js';

const enc = encodeURIComponent;
const TABS = new Set(['health', 'agent']);         // where the panel goes: the landing tab and the agent's own
const STAGES = ['Launch kit', 'Getting found', 'Search tests', 'Conversion tests', 'Revenue'];
const LEVELS = { 1: 'Propose', 2: 'Ship within limits' };
const STEPS = [['visit', 'Visits'], ['signup', 'Sign-ups'], ['checkout', 'Checkouts'], ['paid', 'Paid']];
const EXTRA_STEPS = [['promo_click', 'Promo clicks'], ['cta_click', 'Call-to-action clicks']];
const LEVEL_TWO = 'At level 2 Gaffer ships reversible changes on its own, each with an automatic undo if a number '
  + 'drops: titles, descriptions and internal links, pages built from the site\'s data, promo-slot offers, free '
  + 'directory listings and split tests. Anything in your name, mailings, money, prices, deletions, accounts and '
  + 'legal text still wait for you, and any harm sends it back to level 1.';

const main = document.getElementById('main');

function where() {
  const path = location.hash.replace(/^#/, '').split('?')[0];
  const m = /^\/p\/([^/]+)(?:\/([a-z]+))?\/?$/.exec(path);
  if (!m) return null;
  try { return { slug: decodeURIComponent(m[1]), tab: m[2] || 'health' }; } catch (error) { return null; }
}

const sub = (text) => h('p', { class: 'mini-label' }, text);
const usd = (v) => (v == null ? NONE : `$${Number(v).toFixed(2)}`);
const reload = () => go(location.hash);              // the same page again, scroll kept: the log and badges refresh

// ---------- the owner's controls ----------

// Every change goes to PATCH /api/projects/{slug}/owner as the owner's. One that gives the owner more room (an owner, level 2,
// a higher stage, a later or no kill date) comes back as `{field}_request`, an action in the same approval queue as
// everything else that waits for the owner: here they approve it in a dialog. Cancelling rejects a request this click made,
// and leaves one the agent raised earlier awaiting approval on the Agent page.
async function change(data, field, value, ask) {
  const slug = data.project.slug;
  const before = data.owner[`${field}_request`];
  const answer = await attempt(() => api.patch(`/api/projects/${enc(slug)}/owner`, { [field]: value, author: 'owner' }));
  const request = answer && answer[`${field}_request`];
  const asked = 'asks' in ask ? ask.asks : value;      // what the request stores: owner_enabled asks for 1
  if (answer && request && request.value === asked && answer[field] !== value) {
    const yes = await confirmDialog({ title: ask.title, message: ask.message(answer), confirmLabel: ask.confirmLabel, danger: false });
    if (yes) await attempt(() => api.approve(request.id, 'Approved from the Owner panel'), ask.approved);
    else if (before && before.id === request.id) toast('Left waiting for your approval');
    else await attempt(() => api.reject(request.id, 'Cancelled from the Owner panel'), ask.cancelled);
  } else if (answer) {
    toast(ask.made(answer));
  }
  reload();
}

function setOwner(data, on) {
  const name = data.project.name;
  return change(data, 'owner_enabled', on, {
    asks: on ? 1 : null, title: `Give ${name} an owner?`, confirmLabel: 'Approve the owner',
    message: () => `Gaffer · ${name} is Gaffer, your side-projects growth agent, in charge of growing ${name}, at stage ${data.stage.number} (${data.stage.name}), level ${data.owner.level} (${(LEVELS[data.owner.level] || 'Propose').toLowerCase()}). Its runs may cost up to ${usd(data.budget.weekly_usd)} a week of agent cost, inside Gaffer's weekly cap. Switching it off later needs no approval.`,
    approved: `${name} has an owner`, cancelled: `${name} has no owner`,
    made: (a) => (a.owner_enabled ? `${name} has an owner` : `${name}'s owner is off`),
  });
}

function setLevel(data, level) {
  const name = data.project.name;
  return change(data, 'level', level, {
    title: `Give ${name}'s owner level 2?`, confirmLabel: 'Approve level 2', message: () => LEVEL_TWO,
    approved: `${name}'s owner is at level 2`, cancelled: 'Left at level 1',
    made: (a) => `${name}'s owner is at level ${a.level}`,
  });
}

function setStage(data, value) {
  const name = data.project.name;
  const stage = value === '' ? null : Number(value);
  return change(data, 'stage', stage, {
    title: stage == null ? `Let ${name}'s stage follow the numbers?` : `Pin ${name} at stage ${stage} (${STAGES[stage]})?`,
    confirmLabel: stage == null ? 'Approve unpinning' : 'Approve the pin',
    message: (a) => `It is at stage ${a.stage} (${STAGES[a.stage]}) now; the numbers say stage ${a.auto_stage} (${STAGES[a.auto_stage]}). `
      + `A higher stage changes Gaffer's weekly work here and raises its weekly budget. ${stage == null ? 'From then on the daily stage job sets the stage.' : 'It stays pinned until you set the stage back to Auto.'}`,
    approved: stage == null ? 'The stage follows the numbers again' : `${name} is pinned at stage ${stage}`,
    cancelled: 'The stage is unchanged',
    made: () => (stage == null ? 'The stage follows the numbers again' : `${name} is pinned at stage ${stage}`),
  });
}

function setKill(data, value) {
  const name = data.project.name;
  const kill = value || null;
  return change(data, 'kill_on', kill, {
    title: kill ? `Move ${name}'s kill date to ${day(kill)}?` : `Remove ${name}'s kill date?`,
    confirmLabel: 'Approve', approved: kill ? `Kill date set to ${day(kill)}` : 'No kill date', cancelled: 'The kill date is unchanged',
    message: (a) => `It is ${day(a.kill_on)} now. The kill date is the day the site is parked if no customer has paid by then; a later one, or none, keeps Gaffer working and costing for longer.`,
    made: (a) => (a.kill_on ? `Kill date set to ${day(a.kill_on)}` : 'No kill date'),
  });
}

function setPlain(data, body, message) {
  return attempt(() => api.patch(`/api/projects/${enc(data.project.slug)}/owner`, { ...body, author: 'owner' }), message).then(reload);
}

async function editCharter(slug, data) {
  const saved = await formDialog({
    title: `${data.project.name}: charter`, wide: true, submitLabel: 'Save the charter',
    intro: 'Buyer, goal, channel, till, stage, autonomy, budget, kill date and what this site must never do. Gaffer reads it on every run.',
    values: { charter_md: data.charter.markdown, charter_path: data.charter.path, channel: data.charter.channel, goal_metric: data.charter.goal_metric },
    fields: [
      { name: 'charter_md', label: 'Charter (Markdown)', type: 'textarea', rows: 14, wide: true },
      { name: 'charter_path', label: 'File in the repository', placeholder: 'GROWTH.md' },
      { name: 'channel', label: 'The one channel', placeholder: 'seo' },
      { name: 'goal_metric', label: 'Goal metric', placeholder: 'lookups' },
    ],
    onSubmit: (read) => api.patch(`/api/projects/${enc(slug)}/owner`, { ...read, author: 'owner' }),
  });
  if (saved) { toast('Saved the charter'); reload(); }
}

function controls(data) {
  const o = data.owner; const slug = data.project.slug;
  const auto = data.stage.auto_stage;
  const stageOptions = [['', `Auto${auto == null ? '' : ` (now ${auto})`}`], ...STAGES.map((label, n) => [n, `Pin ${n}: ${label}`])];
  const kill = h('input', { type: 'date', 'aria-label': 'Kill date', dataset: { fk: 'owner-kill' } });
  kill.value = o.kill_on || '';
  kill.addEventListener('change', () => setKill(data, kill.value));
  return h('div', { class: 'project-controls' },
    labelled('Owner', select([['on', 'On'], ['off', 'Off']], o.owner_enabled ? 'on' : 'off', {
      dataset: { fk: 'owner-on' }, onchange: (e) => setOwner(data, e.target.value === 'on'),
    })),
    labelled('Stage', select(stageOptions, o.stage_pinned ? o.stage : '', {
      dataset: { fk: 'owner-stage' }, onchange: (e) => setStage(data, e.target.value),
    })),
    labelled('Level', select([[1, '1: Propose'], [2, '2: Ship within limits']], o.level, {
      dataset: { fk: 'owner-level' }, onchange: (e) => setLevel(data, Number(e.target.value)),
    })),
    labelled('Cadence', select([['daily', 'Daily'], ['weekly', 'Weekly']], o.cadence, {
      dataset: { fk: 'owner-cadence' }, onchange: (e) => setPlain(data, { cadence: e.target.value }, `Runs ${e.target.value} now`),
    })),
    labelled('Kill date', kill),
    button('Edit the charter', () => editCharter(slug, data), { small: true, fk: 'owner-charter' }));
}

// ---------- what it shows ----------

function facts(data) {
  const o = data.owner; const lv = data.level; const b = data.budget;
  const toward = o.level === 1
    ? `${lv.merged_streak} of ${lv.promote_after} merges in a row toward level 2`
    : 'Any harm sends it back to level 1';
  const next = o.due ? 'A run is due' : `No run due: ${o.why_not_due}`;
  const kill = o.kill_on ? `${day(o.kill_on)} (${o.days_to_kill < 0 ? `${plural(-o.days_to_kill, 'day')} ago` : plural(o.days_to_kill, 'day')})` : 'None set';
  const used = b.weekly_usd ? b.spent_week_usd / b.weekly_usd : null;
  return h('dl', { class: 'deflist' },
    h('dt', 'Stage'), h('dd', h('strong', `${data.stage.number}: ${data.stage.name}`), ' ', chip(data.stage.source === 'pinned' ? 'pinned' : 'from the numbers', 'faint'),
      o.stage_request ? [' ', chip(o.stage_request.value == null ? 'unpinning waiting for you' : `pin at stage ${o.stage_request.value} waiting for you`, 'watch')] : null,
      h('div', { class: 'meta' }, data.stage.why || 'Not worked out yet: the daily stage job has not run.')),
    h('dt', 'Level'), h('dd', h('strong', `${lv.number}: ${LEVELS[lv.number] || lv.name}`), ' ', h('span', { class: 'meta' }, toward),
      lv.harm_count ? h('span', { class: 'meta' }, ` · harm reported ${plural(lv.harm_count, 'time')}`) : null,
      o.level_request ? h('div', null, chip('raise to level 2 waiting for you', 'watch')) : null),
    h('dt', 'Cadence'), h('dd', o.cadence === 'daily' ? 'Daily' : 'Weekly', o.live_trial ? [' ', chip('daily while a spend trial is live', 'accent')] : null,
      h('span', { class: 'meta' }, ` · ${next}`),
      h('span', { class: 'meta' }, o.last_run_at ? ` · last run ${ago(o.last_run_at)}` : ' · no owner run yet')),
    h('dt', 'Budget'), h('dd', progress(used, 'Owner budget used this week'), ' ',
      h('span', { class: 'num' }, `${usd(b.spent_week_usd)} of ${usd(b.weekly_usd)} this week`),
      b.held_usd ? h('span', { class: 'meta' }, ` · ${usd(b.held_usd)} held for a run still going`) : null,
      h('span', { class: 'meta' }, ` · ${plural(b.runs_week, 'run')} since ${day(b.week_from)}`)),
    h('dt', 'Kill date'), h('dd', kill, o.kill_on_request
      ? [' ', chip(o.kill_on_request.value == null ? 'removing it waits for you' : `${day(o.kill_on_request.value)} waits for you`, 'watch')] : null),
    h('dt', 'Channel'), h('dd', data.charter.channel || h('span', { class: 'muted' }, 'Not chosen')),
    h('dt', 'Goal'), h('dd', data.charter.goal_metric ? h('span', { class: 'mono' }, data.charter.goal_metric) : h('span', { class: 'muted' }, 'Not chosen')),
    h('dt', 'Paying customers'), h('dd', data.paying_customers.count == null
      ? h('span', { class: 'muted' }, `Not known (${data.paying_customers.source})`)
      : [num(data.paying_customers.count), h('span', { class: 'meta' }, ` · ${data.paying_customers.source}`)]),
    data.sessions_with_owner ? [h('dt', 'Claude Code sessions with you'), h('dd', { class: 'owner-sessions' }, sessionsLine(data.sessions_with_owner))] : null);
}

function experiment(data) {
  const e = data.experiment;
  if (!e) return h('p', { class: 'muted' }, `No experiment running. ${data.stage.tests}`);
  const reading = e.read_on
    ? (e.days_to_read > 0 ? `read on ${day(e.read_on)}, in ${plural(e.days_to_read, 'day')}` : `ready to read (since ${day(e.read_on)})`)
    : 'no read-on day';
  return h('div', null,
    h('p', null, h('strong', e.title), ' ', h('span', { class: 'meta' }, `#${e.id} · started ${day(e.started)} · ${reading}`)),
    h('p', { class: 'meta' }, `Read on ${e.metric || NONE}`, e.min_count ? `, after at least ${num(e.min_count)}` : '',
      e.pages && e.pages.length ? ` · pages ${e.pages.join(', ')}` : ''),
    e.hypothesis ? md(e.hypothesis, 'md md-quiet') : null,
    data.experiments_running > 1 ? h('p', { class: 'meta' }, `${num(data.experiments_running)} are running; only one should be.`) : null);
}

function funnel(data) {
  const f = data.funnel;
  const cell = (v) => h('td', { class: 'num' }, v == null ? h('span', { class: 'muted', title: 'Not measured: the site has not sent this event yet' }, 'not measured') : num(v));
  const extra = EXTRA_STEPS.filter(([key]) => f.last_28_days[key] != null);
  return h('div', null,
    h('table', { class: 'table table-compact' },
      h('thead', h('tr', h('th', { scope: 'col' }, 'Step'), h('th', { scope: 'col', class: 'num' }, '7 days'), h('th', { scope: 'col', class: 'num' }, '28 days'))),
      h('tbody', [...STEPS, ...extra].map(([key, label]) => h('tr', null, h('th', { scope: 'row' }, label), cell(f.last_7_days[key]), cell(f.last_28_days[key]))))),
    h('p', { class: 'meta' }, `To ${day(f.as_of)}. `, f.collected_at ? `Events read from PostHog ${ago(f.collected_at)}.` : 'Funnel events are not read from PostHog yet.'));
}

function waiting(data, tab) {
  const { approvals, tasks } = data.waiting_for_owner;
  if (!approvals.length && !tasks.length) return h('p', { class: 'muted' }, 'Nothing.');
  const onChange = reload;
  return h('div', null,
    approvals.length
      ? (tab === 'agent'
        ? h('p', null, `${plural(approvals.length, 'approval')}: listed under "Waiting for your approval" below.`)
        : approvals.map((a) => approvalCard(a, { showProject: false, onChange })))
      : null,
    tasks.length ? h('ul', { class: 'plain-list' }, tasks.map((t) => h('li', null, t.title, ' ', chip(t.lane, 'faint'), t.due ? h('span', { class: 'meta' }, ` due ${day(t.due)}`) : null,
      t.open_in_claude ? [' ', openInClaude(t, 'task')] : null))) : null);
}

function spend(data) {
  const s = data.spend;
  if (!s) return null;
  const pick = (k) => (s.envelope && s.envelope[k] != null ? s.envelope[k] : s[k]);
  const gbp = (v) => (v == null ? NONE : `£${Number(v).toFixed(2)}`);
  return h('p', null, `Launch budget ${gbp(pick('launch_budget_gbp'))}, maximum drawdown ${gbp(pick('max_drawdown_gbp'))}, drawdown now ${gbp(pick('drawdown_gbp'))}`,
    pick('frozen') ? [' ', chip('frozen', 'poor')] : null);
}

function panel(data, tab) {
  const o = data.owner; const p = data.project;
  if (!o.owner_enabled) {
    if (tab !== 'agent') return null;               // the Health tab stays as it was for a project with no owner
    return block(`Gaffer · ${p.name}`, { note: 'No owner yet. Giving it one puts Gaffer, your side-projects growth agent, in charge of growing this one project, under a charter, with a weekly budget it earns by stage.' },
      h('p', null, `By its numbers it would start at stage ${data.stage.number} (${data.stage.name}), level 1: `, h('span', { class: 'meta' }, data.stage.why)),
      o.owner_enabled_request ? h('p', null, chip('an owner is waiting for your approval', 'watch')) : null,
      button('Give it an owner', () => setOwner(data, true), { kind: 'primary', small: true, fk: 'owner-enable' }));
  }
  const charter = data.charter.present
    ? h('details', { class: 'about' }, h('summary', `Charter${data.charter.path ? ` (${data.charter.path})` : ''}`), md(data.charter.markdown))
    : empty('No charter yet', `Gaffer works to the stage playbook until one is written${data.charter.path ? ` (expected at ${data.charter.path})` : ''}.`);
  return block(o.agent_name || `Gaffer · ${p.name}`, { note: `The owner of ${p.name}. Stage ${data.stage.number}, level ${o.level}, ${o.cadence}.`, actions: o.due ? chip('run due', 'accent') : null },
    facts(data),
    charter,
    sub('Running experiment'), experiment(data),
    sub('Funnel'), funnel(data),
    data.spend ? [sub('Spend'), spend(data)] : null,
    sub('Waiting for you'), waiting(data, tab),
    h('details', { class: 'about' }, h('summary', `What stage ${data.stage.number} and level ${o.level} mean`),
      h('p', h('strong', `${data.stage.name}: `), data.stage.when),
      h('ul', { class: 'plain-list' }, data.stage.work.map((w) => h('li', w))),
      h('p', h('strong', `Level ${data.level.number} may: `)), h('ul', { class: 'plain-list' }, data.level.may.map((w) => h('li', w))),
      h('p', h('strong', 'Never: ')), h('ul', { class: 'plain-list' }, data.level.never.map((w) => h('li', w)))),
    sub('Your controls'), controls(data));
}

// ---------- fitting it into the project page ----------

async function attach() {
  const page = main.querySelector('.page-project');
  const at = where();
  if (!page || !at || !TABS.has(at.tab) || page.querySelector('.owner-panel')) return;
  const body = page.querySelector('.tab-body');
  if (!body) return;
  const slot = h('div', { class: 'owner-panel' });
  body.prepend(slot);
  let data;
  try {
    data = await api.get(`/api/projects/${enc(at.slug)}/owner`);
  } catch (error) {
    if (slot.isConnected) slot.replaceChildren(block('Gaffer', null, empty('Could not load the owner', error.message)));
    return;
  }
  if (!slot.isConnected) return;                    // the page moved on while this loaded
  const node = panel(data, at.tab);
  if (node) slot.replaceChildren(node); else slot.remove();
}

if (main) new MutationObserver(() => { attach(); }).observe(main, { childList: true });
