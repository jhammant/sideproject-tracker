// #/demand  The demand radar, in two lanes ranked on their own: the top 3 changes to a site we run ("Change what we
// have": Hand to <Site>) and the top 5 separate products ("Build something new": Test this). Each shows its brief
// (collapsed to the one-line change or product, expanded to the whole brief), the model panel's range and the score
// line (expected, proven, could reach, how many parts are measured). Then the validation tests (Plan the build once
// one passes), every opportunity, the Keyword Planner upload with the seed keywords, and the sources. Below them, the
// Hacker News threads asking for what a focus product sells. Nothing here is posted anywhere, and nothing new is
// built until a cheap test passes.
import { h } from '../dom.js';
import { num, money, ago, time, day, plural, pct } from '../format.js';
import { api } from '../api.js';
import { md } from '../md.js';
import { pageHead, block, empty, button, toast, notice, extLink, chip, copyButton, projectLink, formDialog, confirmDialog, attempt, select, labelled } from '../ui.js';
import { openInClaude } from '../sessions.js';

const STATE_CHIP = {
  open: ['open', 'plain'], watching: ['watching', 'accent'], testing: ['testing', 'accent'], handed: ['handed', 'accent'],
  dismissed: ['dismissed', 'faint'], passed: ['test passed', 'good'], killed: ['killed', 'poor'],
};
const CONFIDENCE_TONE = { low: 'watch', medium: 'plain', high: 'good' };
const LANE_WORD = { modify: 'change', new: 'new' };
const SOURCE_CHIP = {
  connected: ['connected', 'good'], not_connected: ['not connected', 'faint'], failing: ['failing', 'poor'], not_run: ['not run yet', 'unknown'],
};
const TEST_CHIP = { building: ['page not live yet', 'watch'], running: ['running', 'accent'], build: ['passed: build', 'good'], kill: ['killed', 'poor'] };

function stateChip(state) {
  const [word, tone] = STATE_CHIP[state] || [state, 'plain'];
  return chip(word, tone);
}

// ---------- the radar ----------

function pips(value) {
  if (value == null) return h('span', { class: 'radar-pips is-unknown', title: 'Unknown: nothing backs this part yet, so it adds nothing to the score' }, 'unknown');
  const bars = h('span', { class: 'radar-pips', role: 'img', 'aria-label': `${value} of 5` });
  for (let i = 1; i <= 5; i += 1) bars.append(h('i', { class: i <= Math.round(value) ? 'on' : '' }));
  bars.append(h('span', { class: 'num' }, ` ${value}`));
  return bars;
}

const SOURCE_WORD = { govuk: 'GOV.UK deadline', keyword_planner: 'Keyword Planner', wikipedia: 'Wikipedia', radar: 'Gaffer' };

function partsTable(o) {
  return h('table', { class: 'table table-compact radar-parts' },
    h('caption', { class: 'sr' }, `Score parts for ${o.name}`),
    h('thead', h('tr', h('th', { scope: 'col' }, 'Part'), h('th', { scope: 'col' }, 'Value'), h('th', { scope: 'col' }, 'Evidence'))),
    h('tbody', Object.entries(o.parts).map(([name, part]) => h('tr', { dataset: { part: name } },
      h('th', { scope: 'row' }, part.label, h('span', { class: 'row-sub' }, `weight ${part.weight}`)),
      h('td', pips(part.value)),
      h('td', part.evidence || h('span', { class: 'muted' }, 'Nothing yet'),
        part.measured ? h('span', { class: 'row-sub' }, chip(`measured: ${SOURCE_WORD[part.measured] || part.measured.replace('_', ' ')}`, 'good'),
          part.said && part.said.value != null ? `Gaffer said ${part.said.value}: ${part.said.evidence}` : '') : null,
        part.sources && part.sources.length > 1 ? h('span', { class: 'row-sub' }, 'The strongest counts, none lowers another: ',
          part.sources.map((g, i) => [i ? ' · ' : '', `${SOURCE_WORD[g.source] || g.source} ${g.value}`])) : null)))));
}

// Section 2's score line: "expected 45 (proven 26, could reach 65)" and how many of the four measured parts have a
// measurement. Each lane ranks on expected, and a tie goes to the one with more measured.
function scoreLine(o) {
  return h('p', { class: 'radar-score' },
    h('span', { class: 'muted' }, 'expected '),
    h('span', { class: 'radar-score-value num', title: 'The ranking figure: the midpoint of what the evidence proves and what it could reach if every unknown part turned out well' }, String(o.expected)),
    h('span', { class: 'radar-score-range' }, ` (proven ${o.score}, could reach ${o.ceiling})`),
    h('span', { class: 'row-sub' }, chip(`${o.confidence} confidence: ${o.measured} of 4 measured`, CONFIDENCE_TONE[o.confidence] || 'plain',
      'How many of the four measured parts (demand, growth, money, weakness) have a measurement behind them'),
    o.unknown.length ? ` unknown: ${o.unknown.join(', ')}` : ''));
}

// The brief: collapsed to the one-line change or product, expanded to the whole brief (the tracker's rendering, with
// its own figures in it).
function briefBox(o) {
  const b = o.brief;
  if (!b) {
    return h('p', { class: 'radar-brief is-missing' }, chip('no brief yet', 'faint'), ' ',
      o.lane === 'modify' ? 'Gaffer writes what to change, page by page, with the clicks it should bring, in the weekly pass.'
        : 'Gaffer writes what to build, who pays, the MVP and the validation page in the weekly pass.');
  }
  return h('details', { class: 'radar-brief', dataset: { brief: String(o.id) } },
    h('summary', h('span', { class: 'radar-brief-kind' }, o.lane === 'modify' ? 'The change' : 'The product'), ' ',
      h('span', { class: 'radar-brief-line' }, b.line), ' ',
      chip(`brief v${b.version}`, 'faint', `Written ${ago(b.created_at)}${b.engine ? ` by ${b.engine}` : ''}${b.cost_usd != null ? ` for $${b.cost_usd.toFixed(2)}` : ''}`),
      o.brief_due ? [' ', chip('a new brief is due', 'watch', o.brief_due_why || 'The evidence or lane changed since it was written')] : null),
    md(b.markdown, 'md radar-brief-body'));
}

function handoffBox(o) {
  const ho = o.handoff;
  if (!ho) return null;
  const task = ho.task;
  return h('div', { class: 'callout callout-quiet radar-handoff' },
    h('p', h('strong', `Handed to ${ho.to}`), ` on ${day(ho.at)}: `,
      task ? [`task #${task.id} on `, projectLink(ho.project, ho.project_name || ho.project), task.done_at ? [' ', chip(`done ${day(task.done_at)}`, 'good')] : ` (${task.lane})`] : 'its task was deleted',
      o.handoff.outcome_due_on ? ` · outcome read from ${day(o.handoff.outcome_due_on)}` : ''),
    task ? openInClaude(task, 'task') : null,
    o.outcome && o.outcome.kind === 'handed' ? h('p', o.outcome.line) : null);
}

function panelBox(o) {
  const p = o.panel;
  if (!p) return h('p', { class: 'muted radar-panel' }, 'No model panel yet: Gaffer asks the panel about the week\'s eight (the top 3 changes and the top 5 new ideas) each Monday ("could this make £500 a month within 6 months").');
  const diversity = { high: 'good', medium: 'watch', low: 'poor' }[p.diversity] || 'plain';
  return h('div', { class: 'radar-panel' },
    h('p', h('strong', 'Model panel'), ' ', chip(`diversity ${p.diversity || 'unknown'}`, diversity, 'How many different engines answered: three or more is high'),
      p.engines && p.engines.length ? h('span', { class: 'meta' }, ` ${p.engines.join(', ')}`) : null),
    p.question ? h('p', { class: 'meta' }, p.question) : null,
    h('ul', { class: 'plain-list' }, p.lines.map((line) => h('li', null,
      h('span', { class: 'mono' }, line.line), ': ',
      h('strong', { class: 'num' }, num(line.expected)), h('span', { class: 'muted' }, ` expected, ${num(line.low)} to ${num(line.high)}`),
      line.disagree ? [' ', chip('models disagree', 'watch')] : null))),
    p.assumptions && p.assumptions.length ? h('details', { class: 'breakdown' }, h('summary', 'Assumptions'),
      h('ul', { class: 'reasons' }, p.assumptions.map((a) => h('li', null, h('strong', `${a.engine}${a.role === 'premortem' ? ' (pre-mortem)' : ''}: `),
        a.assumes ? `assumes ${a.assumes}` : '', a.would_change_mind ? `; would change its mind if ${a.would_change_mind}` : '')))) : null,
    p.skipped && p.skipped.length ? h('p', { class: 'meta' }, `Not asked: ${p.skipped.map((s) => s.engine + (s.why ? ` (${s.why})` : '')).join(', ')}`) : null);
}

function evidenceList(o) {
  const links = (o.evidence || []).slice(0, 6);
  if (!links.length && !(o.signals || []).length) return null;
  return h('div', { class: 'radar-evidence' },
    links.length ? h('ul', { class: 'reasons' }, links.map((e) => h('li', null, e.url ? extLink(e.url, e.title) : e.title))) : null,
    (o.signals || []).length ? h('p', { class: 'meta' }, `${plural(o.signals.length, 'signal')} behind it: `,
      o.signals.slice(0, 5).map((s, i) => [i ? ' · ' : '', s.url ? extLink(s.url, `${s.source}: ${s.title}`) : `${s.source}: ${s.title}`])) : null);
}

async function testThis(o, ctx, defaults) {
  const made = await formDialog({
    title: `Test this: ${o.name}`,
    intro: `A validation test before anything is built: an idea project, and a task for you in Now ("Build the validation page") with the Open in Claude Code button. The page is a landing page with a waiting list; a pre-order link only if you set a price. The page goes on a host of its own, so the tracker counts its visitors and sign-ups. Gaffer proposes a £${defaults.trial_gbp} trial through the spend path once it is live (the idea project only proposes, so the trial waits for your approval) and reviews the test on its last day from what the tracker measured.`,
    fields: [
      { name: 'hypothesis', label: 'Hypothesis', type: 'textarea', rows: 3, placeholder: `People looking for ${o.name.toLowerCase()} will join a waiting list.`, help: 'Left empty, the bar below is the hypothesis.' },
      { name: 'bar_signup_pct', label: 'The bar: % of visitors who join', type: 'number', min: 0.1, max: 100, step: 0.1, help: 'Your default is 3%.' },
      { name: 'bar_preorders', label: 'Or this many pre-orders', type: 'int', min: 1, max: 1000, help: 'Counts only once you set a price on the test.' },
      { name: 'days', label: 'Days', type: 'int', min: 3, max: 30 },
    ],
    values: { bar_signup_pct: defaults.bar_signup_pct, bar_preorders: defaults.bar_preorders, days: defaults.days },
    submitLabel: 'Start the test',
    onSubmit: (values) => api.post(`/api/demand/opportunities/${o.id}/test`, { ...values, hypothesis: values.hypothesis.trim(), author: 'owner' }),
  });
  if (made) { toast(`Test #${made.id} made: the task is in Now on ${made.project ? made.project.name : 'its idea project'}`); ctx.reload(); }
}

async function handIt(o, ctx) {
  const t = o.target;
  const message = t.owner_on
    ? `A task in Now on ${t.name} for ${t.agent_name}, with this brief as its detail. The owner works assigned tasks first: it ships the change within its level (level ${t.level}), else proposes it to you. The opportunity is then handed and leaves the list; four weeks after the task is done the radar pass writes the clicks before and after.`
    : `${t.name} has no owner on, so the task is yours: in Now on ${t.name}, with this brief as its detail and the Open in Claude Code button. The opportunity is then handed and leaves the list; four weeks after the task is done the radar pass writes the clicks before and after.`;
  if (!await confirmDialog({ title: `Hand to ${t.name}: ${o.name}`, message, confirmLabel: `Hand to ${t.name}`, danger: false })) return;
  if (await attempt(() => api.post(`/api/demand/opportunities/${o.id}/hand`), `Handed to ${t.hand_to}: the task is in Now on ${t.name}`)) ctx.reload();
}

async function dismissIt(o, ctx) {
  const done = await formDialog({
    title: `Dismiss: ${o.name}`,
    intro: 'Dismissed for good: the weekly pass never puts it back (you can reopen it from the full list).',
    fields: [{ name: 'reason', label: 'Why', type: 'textarea', rows: 2, required: true, placeholder: 'Too crowded / not ours to sell / ...' }],
    submitLabel: 'Dismiss',
    onSubmit: (values) => api.post(`/api/demand/opportunities/${o.id}/dismiss`, { reason: values.reason.trim(), author: 'owner' }),
  });
  if (done) { toast(`Dismissed: ${o.name}`); ctx.reload(); }
}

// The one button that applies: a change is handed to its site, a new product is tested first. Only a brief written for
// the site and evidence as they are now is handed (the tracker refuses an out-of-date one too).
function mainButton(o, ctx, defaults) {
  if (o.lane === 'modify') {
    const t = o.target;
    const b = o.brief;
    const stale = b && (o.brief_due || b.lane !== 'modify' || b.target_project !== o.target_project);
    return button(t ? `Hand to ${t.name}` : 'Hand to the site', () => handIt(o, ctx), {
      kind: 'primary', small: true, fk: `hand-${o.id}`, disabled: !b || !t || stale,
      title: !b ? 'Needs its brief first: Gaffer writes it in the weekly pass'
        : !t ? `The site it changes (${o.target_project || 'none named'}) is not in the tracker`
          : stale ? `Its brief is out of date (${o.brief_due_why || 'the evidence, lane or site changed'}): Gaffer rewrites it on its next hourly tick`
            : `A task on ${t.name} for ${t.hand_to}, with this brief`,
    });
  }
  return button('Test this', () => testThis(o, ctx, defaults), { kind: 'primary', small: true, fk: `test-${o.id}` });
}

function actions(o, ctx, defaults) {
  if (o.state === 'open' || o.state === 'watching') {
    const noOwner = o.lane === 'modify' && o.target && !o.target.owner_on;
    return h('div', { class: 'row-actions' },
      mainButton(o, ctx, defaults),
      button('Dismiss', () => dismissIt(o, ctx), { small: true, fk: `dismiss-${o.id}` }),
      button(o.state === 'watching' ? 'Stop watching' : 'Watch', async () => {
        if (await attempt(() => api.post(`/api/demand/opportunities/${o.id}/watch`, { watch: o.state !== 'watching', author: 'owner' }),
          o.state === 'watching' ? 'No longer watched' : 'Watched: it stays on the list and the weekly pass keeps it up to date')) ctx.reload();
      }, { small: true, fk: `watch-${o.id}` }),
      noOwner ? h('span', { class: 'meta radar-no-owner' }, `${o.target.name} has no owner on: the task will be yours, with the Open in Claude Code button.`) : null);
  }
  if (o.state === 'dismissed' || o.state === 'killed') {
    return h('div', { class: 'row-actions' }, button('Reopen', async () => {
      if (await attempt(() => api.post(`/api/demand/opportunities/${o.id}/reopen`), `Reopened: ${o.name}`)) ctx.reload();
    }, { small: true, fk: `reopen-${o.id}` }));
  }
  return null;
}

function laneChip(o) {
  if (o.lane === 'modify') return chip(o.target ? `change ${o.target.name}` : 'change', 'accent', 'An existing site serves this need: the brief says what to change on it');
  return chip('new product', 'plain', 'A separate product: tested with a waiting-list page before anything is built');
}

function card(o, rank, ctx, defaults, target) {
  return h('article', { class: `radar-card${target ? ' is-target' : ''}`, id: `opp-${o.id}`, dataset: { lane: o.lane } },
    h('header', { class: 'radar-card-head' },
      h('h3', typeof rank === 'number' ? [h('span', { class: 'radar-rank num' }, `#${rank}`), ' '] : null, o.name, ' ', laneChip(o), o.state !== 'open' ? [' ', stateChip(o.state)] : null),
      scoreLine(o)),
    o.who ? h('p', h('strong', 'Who: '), o.who) : null,
    o.summary ? h('p', o.summary) : null,
    o.why_now ? h('p', h('strong', 'Why now: '), o.why_now) : null,
    briefBox(o),
    panelBox(o),
    handoffBox(o),
    actions(o, ctx, defaults),
    h('details', { class: 'breakdown radar-why' }, h('summary', 'Score parts and evidence'), partsTable(o), evidenceList(o)));
}

// What the tracker counted for the test's page so far. A figure it did not measure is shown as not measured, never 0.
function measuredLine(t) {
  const m = t.measured;
  if (!m) return t.status === 'running' ? h('p', { class: 'meta' }, 'Measured: nothing yet (its first day is not complete).') : null;
  const figure = (value, word) => value == null ? `${word}s not measured` : plural(value, word);
  const rate = m.visits && m.signups != null ? ` (${pct(m.signups / m.visits * 100)})` : '';
  return h('div', { class: 'radar-measured' },
    h('p', h('strong', `Measured ${day(m.from)} to ${day(m.to)}: `), figure(m.visits, 'visitor'), ', ', figure(m.signups, 'sign-up'), rate,
      t.price_gbp != null ? [', ', figure(m.preorders, 'pre-order')] : null,
      m.complete ? '' : ' so far', '.',
      m.visits != null && m.visits < t.min_visits ? [' ', chip(`under ${num(t.min_visits)} visitors`, 'watch')] : null),
    m.missing ? h('p', { class: 'meta' }, m.missing) : null);
}

function testCard(t, ctx) {
  const [word, tone] = TEST_CHIP[t.status] || [t.status, 'plain'];
  const r = t.review;
  const trial = t.trial || {};
  return h('article', { class: 'radar-test', id: `test-${t.id}` },
    h('header', { class: 'radar-card-head' },
      h('h3', `Test #${t.id}: `, t.opportunity ? t.opportunity.name : 'an opportunity', ' ', chip(word, tone)),
      t.project ? h('p', { class: 'meta' }, 'Idea project: ', projectLink(t.project.slug, t.project.name)) : null),
    h('p', h('strong', 'Hypothesis: '), t.hypothesis),
    h('p', h('strong', 'The bar: '), t.bar, `, within ${plural(t.days, 'day')}.`),
    t.page_url ? h('p', h('strong', 'Page: '), extLink(t.page_url)) : null,
    t.status === 'running' ? h('p', `Started ${day(t.started_on)}; ends ${day(t.ends_on)}`, t.review_due ? [' ', chip('review due', 'watch')] : t.days_left != null ? ` (${plural(t.days_left, 'day')} left)` : '') : null,
    t.status === 'running' ? measuredLine(t) : null,
    t.task && t.status === 'building' ? h('div', { class: 'radar-task' },
      h('p', h('strong', 'Your task: '), t.task.title, t.task.done_at ? [' ', chip('done', 'good')] : null), openInClaude(t.task, 'task')) : null,
    h('p', h('strong', `£${t.trial_gbp} trial: `), trial.item ? [h('a', { href: `#/spend/${trial.item.id}` }, `#${trial.item.id}`), ` ${trial.item.status}. `] : null, trial.note || ''),
    r ? h('div', { class: 'callout callout-quiet' },
      h('p', h('strong', `Review (${day(r.on)}): ${r.verdict}`), ` ${num(r.signups)} of ${num(r.visits)} visitors joined (${r.signup_pct == null ? '–' : pct(r.signup_pct)})`,
        r.preorders != null ? `, ${plural(r.preorders, 'pre-order')}` : '', r.cost_gbp ? `, ${money(r.cost_gbp)} spent` : '',
        r.cost_per_signup_gbp != null ? ` (${money(r.cost_per_signup_gbp)} a sign-up)` : '', '. ', r.bar_met ? chip('bar met', 'good') : chip('bar not met', 'poor')),
      h('p', r.why)) : null,
    t.can_plan ? h('div', { class: 'row-actions' }, button('Plan the build', async () => {
      if (!await confirmDialog({ title: `Plan the build: ${t.opportunity ? t.opportunity.name : `test #${t.id}`}`, message: 'One build task for you per MVP feature of the brief, on the idea project (the first in Now, with the Open in Claude Code button; the rest in Next), and the idea project set to building.', confirmLabel: 'Plan the build', danger: false })) return;
      if (await attempt(() => api.post(`/api/demand/tests/${t.id}/plan`), (r) => `${plural(r.build_tasks.length, 'build task')} on ${r.project ? r.project.name : 'the idea project'}`)) ctx.reload();
    }, { kind: 'primary', small: true, fk: `plan-${t.id}` })) : null,
    (t.build_tasks || []).length ? h('div', { class: 'radar-build' },
      h('p', h('strong', `Planned ${day(t.planned_at)}: `), `${plural(t.build_tasks.length, 'build task')} from the brief's MVP`),
      h('ul', { class: 'plain-list' }, t.build_tasks.map((bt) => h('li', null, bt.title, ' ', bt.done_at ? chip('done', 'good') : chip(bt.lane, 'faint'), ' ', openInClaude(bt, 'task'))))) : null,
    t.status === 'building' || t.status === 'running' ? h('div', { class: 'row-actions' },
      button('Change the bar', async () => {
        const done = await formDialog({
          title: `The bar for test #${t.id}`,
          intro: 'Yours to set: the bar decides the verdict, so Gaffer does not change it. A pre-order link goes on the page only once you set a price.',
          fields: [
            { name: 'bar_signup_pct', label: '% of visitors who join', type: 'number', min: 0.1, max: 100, step: 0.1 },
            { name: 'bar_preorders', label: 'Or this many pre-orders', type: 'int', min: 1, max: 1000 },
            { name: 'price_gbp', label: 'Price (£), for pre-orders', type: 'number', min: 0.01, step: 0.01, help: 'Empty: no pre-order link.' },
            { name: 'days', label: 'Days', type: 'int', min: 3, max: 30 },
          ],
          values: { bar_signup_pct: t.bar_signup_pct, bar_preorders: t.bar_preorders, price_gbp: t.price_gbp, days: t.days },
          onSubmit: (values, changed) => api.patch(`/api/demand/tests/${t.id}`, changed),
        });
        if (done) { toast('The bar is changed'); ctx.reload(); }
      }, { small: true, fk: `bar-${t.id}` })) : null);
}

function opportunityRow(o, ctx, defaults) {
  return h('tr', { id: `row-${o.id}` },
    h('th', { scope: 'row' }, h('a', { href: `#/demand/${o.id}` }, o.name), o.who ? h('span', { class: 'row-sub' }, o.who) : null,
      o.reason ? h('span', { class: 'row-sub' }, o.reason) : null),
    h('td', LANE_WORD[o.lane] || o.lane, o.target ? h('span', { class: 'row-sub' }, o.target.name) : null),
    h('td', { class: 'num' }, String(o.expected), h('span', { class: 'row-sub' }, `proven ${o.score}, up to ${o.ceiling}`)),
    h('td', stateChip(o.state)),
    h('td', day(o.week)),
    h('td', actions(o, ctx, defaults)));
}

function allTable(found, ctx, defaults) {
  if (!found.length) return empty('No opportunities yet', 'Each Monday at 06:30 UTC Gaffer reads the week\'s signals and puts the opportunities it finds here.');
  const filter = select([['', 'Every state'], ...Object.keys(STATE_CHIP).map((s) => [s, STATE_CHIP[s][0]])], '', { 'aria-label': 'Show opportunities in this state', class: 'select-small' });
  const body = h('tbody', found.map((o) => opportunityRow(o, ctx, defaults)));
  filter.addEventListener('change', () => {
    body.replaceChildren(...found.filter((o) => !filter.value || o.state === filter.value).map((o) => opportunityRow(o, ctx, defaults)));
  });
  return [h('div', { class: 'filters' }, labelled('State', filter)),
    h('div', { class: 'scroll-x' }, h('table', { class: 'table' },
      h('thead', h('tr', h('th', { scope: 'col' }, 'Opportunity'), h('th', { scope: 'col' }, 'Lane'), h('th', { scope: 'col', class: 'num' }, 'Expected'), h('th', { scope: 'col' }, 'State'), h('th', { scope: 'col' }, 'Week'), h('th', { scope: 'col' }, h('span', { class: 'sr' }, 'Actions')))),
      body))];
}

function upload(ctx, imports, seeds) {
  const input = h('input', { type: 'file', accept: '.csv,text/csv,text/tab-separated-values', 'aria-label': 'Keyword Planner CSV export', dataset: { fk: 'kp-file' } });
  const send = button('Upload', async () => {
    const file = input.files && input.files[0];
    if (!file) { notice('Choose the CSV file Keyword Planner exported first.'); return; }
    const bytes = new Uint8Array(await file.arrayBuffer());
    // Keyword Planner exports UTF-16 with a byte-order mark; a spreadsheet's CSV is UTF-8.
    const encoding = bytes[0] === 0xff && bytes[1] === 0xfe ? 'utf-16le' : bytes[0] === 0xfe && bytes[1] === 0xff ? 'utf-16be' : 'utf-8';
    const text = new TextDecoder(encoding).decode(bytes);
    const done = await attempt(() => api.post('/api/demand/import', { csv: text, filename: file.name }),
      (r) => `${plural(r.keywords, 'keyword')} read; ${plural(r.matched, 'opportunity', 'opportunities')} now measured by them`);
    if (done) ctx.reload();
  }, { kind: 'primary', small: true, fk: 'kp-upload' });
  const last = imports && imports.length ? imports[0] : null;
  const words = seeds || [];
  return [
    h('p', 'Volumes and cost per click from Google Ads. Each keyword measures the demand and money parts of the opportunities it matches.'),
    h('ol', { class: 'radar-howto' },
      h('li', `Copy the seed keywords (${plural(words.length, 'keyword')} from the open opportunities), then in Google Ads: Tools > Planning > Keyword Planner > Discover new keywords > paste them > Get results > Download keyword ideas (CSV).`),
      h('li', 'Upload that file here.')),
    h('div', { class: 'radar-upload' },
      words.length ? copyButton(words.join('\n'), 'Copy seed keywords') : button('Copy seed keywords', null, { small: true, disabled: true, title: 'No open opportunity has keywords yet' }),
      h('a', { class: 'btn btn-small', href: '/api/demand/keywords.csv', target: '_blank', rel: 'noopener' }, 'seed-keywords.csv'),
      input, send),
    last ? h('p', { class: 'meta' }, `Last import ${ago(last.at)}: ${last.filename || 'a file'}, ${plural(last.keywords, 'keyword')} (${num(last.new)} new), matching ${plural(last.matched, 'opportunity', 'opportunities')}.`,
      last.problems && last.problems.length ? ` ${last.problems.join('; ')}.` : '') : null,
  ];
}

function sourcesList(sources, ctx) {
  return h('ul', { class: 'connect-list' }, sources.map((s) => {
    const [word, tone] = SOURCE_CHIP[s.status] || [s.status, 'plain'];
    const run = s.collector ? button('Collect now', async () => {
      try {
        const r = await api.post(`/api/demand/sources/${encodeURIComponent(s.collector)}/collect`);
        if (r.ok === false) notice(`${s.label}: ${r.error || 'failed'}`); else toast(`${s.label}: ${r.summary || 'done'}`);
      } catch (error) { notice(`${s.label} could not be collected: ${error.message}`); }
      ctx.reload();
    }, { small: true, fk: `collect-${s.name}`, title: 'Collect this source now, even if this week\'s collection is done' }) : null;
    return h('li', { class: 'connect', dataset: { source: s.name } },
      h('div', { class: 'connect-text' },
        h('h3', s.label, ' ', chip(word, tone), s.kind === 'pluggable' ? [' ', chip('pluggable', 'faint')] : null),
        h('p', s.what),
        s.collected_at ? h('p', { class: 'meta' }, `Last collected ${ago(s.collected_at)}: ${s.summary}`) : null,
        s.signals_week ? h('p', { class: 'meta' }, `${plural(s.signals_week, 'signal')} in the last 7 days`) : null),
      h('div', { class: 'connect-cmd' },
        s.status === 'failing' && s.why ? h('p', { class: 'tone-poor' }, s.why) : null,
        s.setup ? h('p', { class: 'radar-setup' }, s.setup) : null,
        run));
  }));
}

// ---------- the Hacker News threads (unchanged) ----------

function thread(item) {
  const title = item.story_title || item.title || 'Thread';
  return h('article', { class: 'demand-item' },
    h('h3', projectLink(item.product, item.product_name), ' · ', extLink(item.url, title)),
    h('p', { class: 'row-sub' },
      `${item.kind === 'story' ? 'A post' : 'A comment'}`,
      item.created_at ? `, ${ago(item.created_at)}` : '',
      item.matched ? ` · matched “${item.matched}”` : '',
      item.kind === 'comment' && item.story_url ? [' · ', extLink(item.story_url, 'whole thread')] : null),
    h('p', h('strong', 'Why: '), item.reason || h('span', { class: 'muted' }, 'No reason given.')),
    item.text ? h('blockquote', { class: 'demand-quote' }, item.text) : null,
    h('div', { class: 'demand-reply' },
      h('div', { class: 'demand-reply-head' },
        h('strong', 'Draft reply'), ' ',
        item.mentions_product ? chip(`mentions ${item.product_name}`, 'accent') : chip('no product mention', 'faint'), ' ',
        item.reply ? copyButton(item.reply, 'Copy the draft') : null),
      item.reply ? h('p', { class: 'demand-draft' }, item.reply) : h('p', { class: 'muted' }, 'No draft.')));
}

function listBody(list) {
  const items = list.items || [];
  const by = list.drafted_by === 'template'
    ? 'No model answered, so the drafts are templates: read the thread before using one.'
    : list.drafted_by ? `Drafted by ${list.drafted_by}.` : '';
  return [
    h('p', { class: 'muted' }, `Threads from ${day(list.window.from)} to ${day(list.window.to)}: ${plural(list.searches, 'search', 'searches')}, ${plural(list.candidates, 'candidate')}, ${num(items.length)} kept. Made ${time(list.built_at)}. ${by}`),
    items.length ? items.map(thread) : empty('Nobody asked this week', 'No thread in the last 7 days asked for what the focus products sell. That is common: Hacker News rarely asks about UK bins or school places.'),
    list.problems && list.problems.length ? h('details', { class: 'breakdown' }, h('summary', `${plural(list.problems.length, 'problem')} while searching or drafting`),
      h('ul', { class: 'reasons' }, list.problems.map((p) => h('li', p)))) : null,
  ];
}

function threadsBlock(data, ctx) {
  const again = button('Search again now', async () => {
    try {
      const fresh = await api.refreshDemand();
      const n = (fresh.current && fresh.current.items || []).length;
      toast(`Searched again: ${plural(n, 'thread')} kept`);
    } catch (error) {
      notice(`Could not search again: ${error.message}`);
    }
    ctx.reload();
  }, { small: true, fk: 'demand-again', title: 'Searches Hacker News again now and replaces this week\'s list (up to a minute). Nothing is posted.' });
  const current = data.current;
  const stale = current && current.week !== data.this_week;
  return [
    block('Threads to answer', { note: `Once a week, Hacker News threads from the last ${data.window_days} days where someone asks for what a focus product sells, at most ${data.keep}, each with a drafted reply. Nothing is posted: post the ones you like yourself.`, actions: [again], id: 'threads' },
      stale ? h('p', { class: 'callout callout-quiet' }, `This is the list made ${day(current.built_at)}. This week's search runs by itself early on Monday (UTC).`) : null,
      current ? listBody(current) : empty('No list yet', 'The demand collector makes the first list soon after the app starts, then every Monday.')),
    (data.earlier || []).length ? block('Earlier weeks of threads', { count: data.earlier.length },
      data.earlier.map((list) => h('details', { class: 'breakdown' },
        h('summary', `Week of ${day(list.week)}: ${plural((list.items || []).length, 'thread')}`), listBody(list)))) : null,
    h('details', { class: 'breakdown' }, h('summary', 'What the threads search for'),
      h('ul', { class: 'reasons' }, data.topics.map((t) => h('li', null, projectLink(t.slug, t.product), `: ${t.sells}. `,
        h('span', { class: 'muted' }, t.phrases.join(', ')))))),
  ];
}

// ---------- the page ----------

export async function render(ctx) {
  ctx.title('Demand');
  const target = ctx.params && ctx.params[0] ? Number(ctx.params[0]) : null;
  const [radar, threads] = await Promise.all([api.radar(), api.demand()]);
  const defaults = radar.defaults;
  const stale = radar.week && radar.week !== radar.this_week;
  const inTop = target && radar.top.some((o) => o.id === target);
  const focus = target && !inTop ? radar.opportunities.find((o) => o.id === target) : null;
  if (target) {
    requestAnimationFrame(() => {
      const el = document.getElementById(`opp-${target}`) || document.getElementById(`row-${target}`);
      if (el) el.scrollIntoView({ block: 'start' });
    });
  }
  const openTests = radar.tests.filter((t) => t.status === 'building' || t.status === 'running' || t.can_plan);
  const lanes = radar.top_by_lane || { modify: [], new: [] };
  const scoring = 'Ranked on expected: the midpoint of what the evidence proves and what it could reach (out of 100; demand and money weigh 3, growth, weakness and test cost 2, fit with what we run 1).';
  return h('div', { class: 'page page-demand' },
    pageHead('Demand', 'The demand radar: signals from our own search data, Hacker News, GOV.UK, open data and trends, made into opportunities by Gaffer each Monday and scored on their evidence (an unknown part is shown as unknown, never guessed). Two lanes, ranked on their own: changes to a site we run, and new products. Each of the eight has a brief of what to build or change. Nothing new is built until a cheap test passes. Things far from what we run now are welcome.', [
      h('a', { class: 'btn', href: '#/sources' }, 'Sources'),
    ]),
    focus ? block('Opportunity', {}, card(focus, null, ctx, defaults, true)) : null,
    stale ? h('p', { class: 'callout callout-quiet' }, `These are from the pass of ${day(radar.week)}; this week's runs on Monday at 06:30 UTC.`) : null,
    block('Change what we have', {
      count: lanes.modify.length, id: 'top-modify',
      note: `The top 3 changes to a site we run${radar.week ? `, from the radar pass of ${day(radar.week)}` : ''}. Hand to <Site> gives the brief to the site's owner (Gaffer · <Site>) as a task it works first, or to you when the site has no owner on. ${scoring}`,
    },
    lanes.modify.length ? lanes.modify.map((o, i) => card(o, i + 1, ctx, defaults, o.id === target))
      : empty('No changes this week', 'A need lands here when the Search Console signals behind it all come from one of our live sites (or Gaffer names the site).')),
    block('Build something new', {
      count: lanes.new.length, id: 'top-new',
      note: `The top 5 separate products. Test this makes a waiting-list page test (with the brief's copy, bar and trial) before anything is built; Plan the build turns a passed test into tasks. ${scoring}`,
    },
    lanes.new.length ? lanes.new.map((o, i) => card(o, i + 1, ctx, defaults, o.id === target))
      : empty('No new ideas this week', 'Each Monday at 06:30 UTC Gaffer reads the week\'s signals (see Sources below) and puts its opportunities here, scored on their evidence.')),
    block('Validation tests', { count: openTests.length, id: 'tests', note: `Your default bar: ${pct(defaults.bar_signup_pct)} of visitors join the waiting list, or ${plural(defaults.bar_preorders, 'pre-order')}, in ${defaults.days} days.` },
      radar.tests.length ? radar.tests.map((t) => testCard(t, ctx)) : empty('No tests yet', 'Press Test this on an opportunity: it makes an idea project and a task for you, with the Open in Claude Code button.')),
    block('Every opportunity', { count: radar.opportunities.length, id: 'all' }, allTable(radar.opportunities, ctx, defaults)),
    block('Keyword Planner', { id: 'keyword-planner' }, upload(ctx, radar.imports, radar.seed_keywords)),
    block('Sources', { id: 'radar-sources', count: radar.sources.filter((s) => s.status === 'connected').length, note: 'Each collects once a week before Monday\'s pass (data.gov.uk daily). Every source reads robots.txt first and obeys it, uses a generic user agent, and keeps titles, links, counts and short excerpts only: never who wrote anything.' },
      sourcesList(radar.sources, ctx)),
    threadsBlock(threads, ctx));
}
