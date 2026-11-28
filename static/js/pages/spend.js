// #/spend and #/spend/<id>  Every paid trial Gaffer has proposed, on every site, newest first, grouped by where it
// stands: needs a budget, waiting for approval, live, in review, closed. Each shows its business case, the model
// panel's per-model table, and its site's budget and headroom, with Approve / Reject where it is the owner's turn.
// Each Discord post about a proposal links to #/spend/<id>: the page opens at that item.
// Rules: app/logic/spend.py and docs/GROWTH.md ("Money"). Approving spending needs the owner's key (api.js asks once).
import { h } from '../dom.js';
import { api } from '../api.js';
import { money, day, ago, plural, pct } from '../format.js';
import { md } from '../md.js';
import { pageHead, block, chip, button, attempt, confirmDialog, empty, projectLink, formDialog, toast } from '../ui.js';
import { capsDialog, envelopeDialog, spendApi } from '../spend.js';

const enc = encodeURIComponent;
const STATUS = {
  needs_budget: ['needs a budget', 'watch'], superseded: ['replaced by a newer proposal', 'faint'],
  proposed: ['waiting for your approval', 'watch'], approved: ['approved, not live yet', 'accent'], live: ['live', 'good'],
  paused: ['paused', 'faint'], stop_requested: ['stop requested', 'poor'], stopped: ['stopped', 'faint'],
  closed: ['reviewed', 'faint'], rejected: ['not approved', 'faint'],
};
const METRIC = {
  cost_per_signup: 'cost per sign-up', cost_per_checkout: 'cost per checkout', cost_per_paid: 'cost per paying customer',
  click_through: 'click-through rate',
};
const NOTES = {
  needs_budget: 'Complete proposals that do not fit the budget you have set (every budget starts at £0). Nothing is asked of you yet: when a budget or cap you set makes room, the proposal comes to you for approval.',
  waiting: 'The amount you approve is the most this trial may ever cost. Nothing can raise it.',
  live: 'Approved trials: set up, live, paused or stopping. Gaffer reads each one daily and applies its stop rules.',
  review: 'Trials that ran and have stopped or reached their last day. Gaffer files each review; nothing else closes a trial.',
  closed: 'Reviewed, stopped before they ran, not approved, or replaced by a newer proposal.',
};

function style() {
  if (document.getElementById('spend-page-style')) return;
  document.head.append(h('style', { id: 'spend-page-style' }, `
    .spend-item { border: 1px solid var(--line, rgba(127,127,127,.25)); border-radius: 10px; padding: 14px 16px; margin: 0 0 14px; }
    .spend-item:target, .spend-item.is-target { outline: 2px solid var(--accent, #4a7); outline-offset: 2px; }
    .spend-item-head { display: flex; flex-wrap: wrap; gap: 8px 12px; align-items: baseline; justify-content: space-between; }
    .spend-item-head h3 { margin: 0; font-size: 16px; }
    .spend-item p { margin: 6px 0; }
    .spend-item .row-actions { display: flex; flex-wrap: wrap; gap: 6px; margin-top: 8px; }
    .spend-site { color: var(--ink-2); font-size: 13px; }
    .spend-short { margin: 6px 0 0; padding-left: 18px; }
    .spend-totals { display: grid; grid-template-columns: repeat(auto-fit, minmax(180px, 1fr)); gap: 8px 20px; margin: 0 0 8px; }
    .spend-totals dt { font-size: 12px; color: var(--ink-2); }
    .spend-totals dd { margin: 0; font-size: 18px; }
    .spend-item details { margin-top: 8px; }
    .spend-item .md table { font-size: 13px; }
    .spend-item .md th, .spend-item .md td:first-child { white-space: nowrap; }
    .spend-limits-state { margin: 0 0 10px; }
    .spend-limit-rows dd { font-size: 14px; }
    .spend-limit-why { color: var(--ink-2); }
    .spend-never { font-size: 13px; margin-top: 10px; }
  `));
}

function statusChip(item) {
  const [word, tone] = STATUS[item.status] || [item.status, 'plain'];
  return chip(word, tone);
}

function threshold(item) {
  if (item.success_threshold == null) return '';
  return item.metric === 'click_through' ? `at least ${pct(item.success_threshold)}` : `at most ${money(item.success_threshold)}`;
}

function siteLine(site) {
  if (!site) return null;
  const set = site.launch_budget_gbp > 0 || site.max_drawdown_gbp > 0;
  const budget = set
    ? `launch budget ${money(site.launch_budget_gbp)}, maximum drawdown ${money(site.max_drawdown_gbp)}; ${money(site.spent_gbp)} spent, ${money(site.committed_gbp)} committed`
    : 'no budget set (£0: spending is off here)';
  const room = site.spending_on
    ? `${money(site.headroom_gbp)} headroom, decided by ${site.binding_name}`
    : (site.why_not ? `${site.why_not.charAt(0).toUpperCase()}${site.why_not.slice(1)}` : 'No headroom');
  return h('p', { class: 'spend-site' }, h('strong', `${site.name}: `), `${budget}. ${room}.`, site.frozen ? h('strong', { class: 'tone-poor' }, ' Frozen.') : null);
}

function shortList(item) {
  if (!item.budget_short || !item.budget_short.length) return null;
  return h('ul', { class: 'spend-short' }, item.budget_short.map((s) => h('li', null,
    h('strong', `Short by ${money(s.short_gbp)}`), ` under ${s.name}`, s.set ? ` (${money(s.left_gbp)} left: ${s.detail})` : ' (not set: £0)')));
}

function decide(item, verb, done) {
  return async () => {
    const ok = await attempt(() => (verb === 'approve'
      ? api.approve(item.action_id, 'Approved on the Spend page')
      : api.reject(item.action_id, 'Rejected on the Spend page')), verb === 'approve' ? 'Approved' : 'Rejected');
    if (ok) done();
  };
}

function controls(item, done) {
  const site = item.site || {};
  const parts = [];
  if (item.status === 'proposed' && item.action_id) {
    parts.push(button('Approve', decide(item, 'approve', done), { small: true, kind: 'primary', ariaLabel: `Approve trial ${item.id}: up to ${money(item.amount_gbp)} with ${item.vendor} for ${site.name}` }));
    parts.push(button('Reject', decide(item, 'reject', done), { small: true, ariaLabel: `Reject trial ${item.id} with ${item.vendor}` }));
  }
  if (item.status === 'needs_budget') {
    parts.push(button(`Set ${site.name}'s budget`, envelopeDialog({
      project: item.project, name: site.name,
      envelope: { launch_budget_gbp: site.launch_budget_gbp, max_drawdown_gbp: site.max_drawdown_gbp },
    }, done), { small: true, kind: 'primary', ariaLabel: `Set ${site.name}'s spending budget` }));
    parts.push(button('Withdraw', async () => {
      const sure = await confirmDialog({ title: `Withdraw trial #${item.id}?`, message: 'It stops waiting for a budget. Gaffer can propose again later.', confirmLabel: 'Withdraw it' });
      if (sure && await attempt(() => spendApi.stop(item.id), 'Withdrawn')) done();
    }, { small: true, kind: 'quiet', ariaLabel: `Withdraw trial ${item.id}` }));
  }
  if (['approved', 'live', 'paused', 'stop_requested'].includes(item.status)) {
    parts.push(h('a', { class: 'btn btn-small', href: `#/p/${enc(item.project)}/growth` }, `Manage on ${site.name}'s Growth tab`));
  }
  return parts.length ? h('div', { class: 'row-actions' }, parts) : null;
}

function itemCard(item, done, target) {
  const site = item.site || {};
  const spent = item.approved_gbp != null
    ? `${money(item.actual_gbp)} spent of ${money(item.approved_gbp)} approved`
    : `${money(item.amount_gbp)} asked`;
  const open = ['needs_budget', 'proposed'].includes(item.status) || target;
  return h('article', { class: `spend-item${target ? ' is-target' : ''}`, id: `spend-${item.id}` },
    h('header', { class: 'spend-item-head' },
      h('h3', `#${item.id} `, projectLink(item.project, site.name, 'growth'), ` · ${item.vendor} · ${money(item.amount_gbp)}`),
      statusChip(item)),
    h('p', { class: 'meta' }, `${item.author_name || 'Gaffer'} proposed it ${ago(item.created_at)}`,
      item.starts_on ? ` · ${day(item.starts_on)} to ${day(item.ends_on)}` : '',
      item.window_passed && item.status === 'needs_budget' ? h('strong', { class: 'tone-poor' }, ' · its window has passed: Gaffer proposes it again with new dates') : null),
    h('p', null, h('strong', item.what), ` · ${spent}`,
      item.metric ? ` · aiming for a ${METRIC[item.metric] || item.metric} of ${threshold(item)}` : ''),
    item.status === 'needs_budget' ? [h('p', null, h('strong', 'Waiting for a budget.'), ' Nothing is asked of you until a budget you set makes room:'), shortList(item)] : null,
    item.status === 'proposed' && item.limit_why ? h('p', { class: 'spend-limit-why' }, h('strong', 'Outside your limits: '), `${item.limit_why}.`) : null,
    item.status === 'superseded' && item.superseded_by ? h('p', { class: 'muted' }, 'Replaced by ', h('a', { href: `#/spend/${item.superseded_by}` }, `#${item.superseded_by}`), '.') : null,
    item.note && !['needs_budget', 'superseded'].includes(item.status) ? h('p', { class: 'muted' }, item.note) : null,
    siteLine(site),
    controls(item, done),
    item.review_md ? h('details', { open: target }, h('summary', 'The review'), md(item.review_md, 'md')) : null,
    item.plan_md ? h('details', { open }, h('summary', 'The trial and its business case'), md(item.plan_md, 'md md-quiet')) : null,
    item.panel
      ? h('details', { open }, h('summary', `The model panel: ${plural(item.panel.views.length, 'view')}${item.panel.disagree.length ? `, models disagree on ${item.panel.disagree.join(', ')}` : ''}`),
        md(item.panel.table_md, 'md md-quiet'))
      : h('p', { class: 'muted' }, 'No model panel was attached to this proposal.'));
}

function portfolioBlock(data, done) {
  const p = data.portfolio;
  const cap = p.settings;
  const t = p.totals;
  const on = cap.portfolio_max_drawdown_gbp > 0 && cap.portfolio_monthly_cap_gbp > 0;
  const requests = (p.waiting_for_owner || []).filter((w) => w.what !== 'proposal');
  return block('Portfolio', {
    note: 'Real money across every site, against the caps you set. Each site also has its own budget.',
    actions: button(on ? 'Change the caps' : 'Set the caps', capsDialog({ settings: cap }, done), { small: true }),
  },
  p.frozen ? h('div', { class: 'callout' }, h('p', h('strong', 'Spending is frozen across the portfolio. '), p.frozen_why, '. Set the caps again to lift it.')) : null,
  h('dl', { class: 'spend-totals' },
    [['Monthly cap', on ? `${money(cap.portfolio_monthly_cap_gbp)}` : '£0 (off)'],
      ['Maximum drawdown', on ? money(cap.portfolio_max_drawdown_gbp) : '£0 (off)'],
      [`Spent this month`, money(t.spent_month_gbp)],
      ['Committed', money(t.committed_gbp)],
      ['Drawdown', money(t.drawdown_gbp)],
      ['Waiting for a budget', money(p.needs_budget_gbp || 0)]]
      .map(([label, value]) => h('div', null, h('dt', label), h('dd', { class: 'num' }, value)))),
  requests.length ? h('ul', { class: 'plain-list' }, requests.map((w) => h('li', null, `Waiting for your approval: ${w.title} `,
    button('Approve', async () => { if (await attempt(() => api.approve(w.action_id, 'Approved on the Spend page'), 'Approved')) done(); }, { small: true, kind: 'primary' }),
    ' ',
    button('Reject', async () => { if (await attempt(() => api.reject(w.action_id, 'Rejected on the Spend page'), 'Rejected')) done(); }, { small: true }),
    w.limit_why ? h('span', { class: 'row-sub' }, `Outside your limits: ${w.limit_why}.`) : null)))
    : null);
}

// ---------- Limits for Gaffer (the owner's delegated approvals) ----------

const KIND_WORD = { envelope: 'Budget', owner: 'Owner', trial: 'Trial' };

function stageOptions() {
  return [['', 'No owners'], ['0', 'Stage 0 (launch kit), $3 a week'], ['1', 'Stage 1 (getting found), $3 a week'],
    ['2', 'Stage 2 (search tests), $8 a week'], ['3', 'Stage 3 (conversion tests), $15 a week'], ['4', 'Stage 4 (revenue), $15 a week']];
}

/** "Set the limits": pre-filled with the limits in force, or the defaults offered when none are. */
function limitsDialog(lim, done) {
  return async () => {
    const now = lim.active && lim.limits ? lim.limits : lim.defaults;
    const saved = await formDialog({
      title: 'Limits for Gaffer', submitLabel: 'Set the limits',
      intro: 'Your decision. A request inside every limit here (from Gaffer, from the coordinator, or one you make on a project page) is approved by the tracker at once, the same way your Approve button does it, and posted to Discord. Anything outside waits for you, with the limit it exceeds. '
        + 'Raising a limit needs your key; lowering or clearing never does. When you set them, everything waiting for you is checked against them once.',
      fields: [
        { name: 'site_budget_max_gbp', label: "A site's launch budget and maximum drawdown, each up to (£)", type: 'number', min: 0, step: '0.01', required: true, wide: true },
        { name: 'site_budgets_total_max_gbp', label: "Every site's launch budgets together, up to (£)", type: 'number', min: 0, step: '0.01', required: true, wide: true,
          help: `${money(lim.site_budgets_total_gbp)} set now. Never above the portfolio's maximum drawdown (${money(lim.portfolio_max_drawdown_gbp)} now).` },
        { name: 'trial_max_gbp', label: 'A spend trial, up to (£)', type: 'number', min: 0, step: '0.01', required: true, wide: true,
          help: 'It must still pass every other rule: its business case, the headroom, one trial per site, the freeze and its 7-day window. You still mark it live yourself.' },
        { name: 'owner_enable_max_stage', label: 'Turn on an owner for a site at stage, up to', type: 'select', options: stageOptions(), wide: true },
        { name: 'expires_on', label: 'Until', type: 'date', required: true, help: 'After this day nothing is approved for you until you set them again.' },
        { name: 'note', label: 'Note (optional)', wide: true },
      ],
      values: { ...now, owner_enable_max_stage: now.owner_enable_max_stage == null ? '' : String(now.owner_enable_max_stage) },
      onSubmit: async (read) => spendApi.limits({
        site_budget_max_gbp: Number(read.site_budget_max_gbp || 0), site_budgets_total_max_gbp: Number(read.site_budgets_total_max_gbp || 0),
        trial_max_gbp: Number(read.trial_max_gbp || 0),
        owner_enable_max_stage: read.owner_enable_max_stage === '' ? null : Number(read.owner_enable_max_stage),
        expires_on: read.expires_on, note: read.note || '',
      }),
    });
    if (saved) { toast(saved.applied ? 'Limits lowered' : 'Limits set'); done(); }
  };
}

function limitRows(l, lim) {
  const stage = l.owner_enable_max_stage;
  return [
    ["A site's budget", l.site_budget_max_gbp > 0 ? `launch budget and maximum drawdown up to ${money(l.site_budget_max_gbp)} each` : 'never (£0)'],
    ['Every site together', l.site_budget_max_gbp > 0 ? `launch budgets up to ${money(l.site_budgets_total_max_gbp)} in all (${money(lim.site_budgets_total_gbp)} set now), never above the portfolio's maximum drawdown (${money(lim.portfolio_max_drawdown_gbp)})` : 'never'],
    ['A trial', l.trial_max_gbp > 0 ? `up to ${money(l.trial_max_gbp)}, if it passes every other rule; you still mark it live` : 'never (£0)'],
    ['An owner', stage == null ? 'never' : `for a site at stage ${stage} or lower ($${lim.owner_budget_usd} a week of agent cost)`],
    ['Until', l.expires_on ? day(l.expires_on) : 'no date'],
  ];
}

function limitsBlock(lim, done) {
  const l = lim.limits;
  const set = Boolean(l) && lim.summary !== 'nothing delegated';
  const clear = set ? button('Clear the limits', async () => {
    const sure = await confirmDialog({ title: 'Clear the limits?', message: 'Everything Gaffer asks for waits for your approval again. Clearing never needs your key.', confirmLabel: 'Clear them' });
    if (sure && await attempt(() => spendApi.clearLimits(), 'Limits cleared')) done();
  }, { small: true, kind: 'quiet' }) : null;
  const approved = lim.approved || [];
  const outside = lim.outside || [];
  return block('Limits for Gaffer', {
    id: 'spend-limits', class: 'spend-limits',
    note: 'What Gaffer may have approved without asking you. Inside these limits the tracker approves a request at once, the same way your Approve button does, and posts it to Discord; anything outside waits for you.',
    actions: [button(set ? 'Change the limits' : 'Set the limits', limitsDialog(lim, done), { small: true, kind: set ? null : 'primary' }), clear],
  },
  set
    ? h('p', { class: 'spend-limits-state' }, lim.active ? chip('in force', 'good') : chip('not in force', 'poor'), ' ',
      lim.set_at ? `Set by you ${day(lim.set_at)}${lim.narrowed_at ? `, lowered ${day(lim.narrowed_at)}` : ''}.` : '',
      lim.active ? '' : ` ${lim.why_inactive.charAt(0).toUpperCase()}${lim.why_inactive.slice(1)}.`)
    : h('p', { class: 'spend-limits-state' }, chip('none set', 'faint'), ' Everything Gaffer asks for waits for you. ', lim.key_configured ? 'Set the limits once and requests inside them stop waiting.' : 'Your approval key (SP_OWNER_KEY) is not set on the server yet, so limits cannot be set.'),
  set ? h('dl', { class: 'spend-totals spend-limit-rows' }, limitRows(l, lim).map(([label, value]) => h('div', null, h('dt', label), h('dd', value)))) : null,
  approved.length
    ? [h('p', { class: 'mini-label' }, `Approved under your limits (${approved.length}${lim.approved_trials_gbp ? `, trials ${money(lim.approved_trials_gbp)} in all` : ''})`),
      h('ul', { class: 'plain-list' }, approved.slice(0, 10).map((a) => h('li', null,
        h('span', { class: 'meta' }, `${KIND_WORD[a.kind] || a.kind} · ${ago(a.decided_at)} · `),
        h('a', { href: a.link }, a.title), a.status === 'failed' ? h('span', { class: 'muted' }, ' (not applied)') : null)))]
    : (set ? h('p', { class: 'muted' }, 'Nothing has been approved under them yet.') : null),
  outside.length
    ? [h('p', { class: 'mini-label' }, `Waiting for you, outside your limits (${outside.length})`),
      h('ul', { class: 'plain-list' }, outside.slice(0, 10).map((w) => h('li', null,
        h('span', { class: 'meta' }, `${KIND_WORD[w.kind] || w.kind}${w.project_name ? ` · ${w.project_name}` : ''} · `), w.title,
        h('span', { class: 'row-sub' }, `${w.why.charAt(0).toUpperCase()}${w.why.slice(1)}.`))))]
    : null,
  h('p', { class: 'muted spend-never' }, h('strong', 'Never approved for you: '),
    'the portfolio caps, these limits, resuming a paused trial, marking a trial live, level 2 (an owner that would come back at level 2 included), a higher stage, a later kill date, lifting a freeze, '
    + "or anything on a site whose agent mode is 'propose' or 'off' when it is checked. "
    + 'Nothing is approved after the limits expire, or while your key is not set on the server. '
    + 'Who asked does not matter: a budget or owner you or the coordinator ask for inside them is approved at once too. '
    + 'The agent-mode and site-status checks read each site as it stands, and those settings are not locked, so they are a guide; your figures and your key are the lock.'));
}

export async function render(ctx) {
  ctx.title('Spend');
  style();
  const target = ctx.params && ctx.params[0] ? Number(ctx.params[0]) : null;
  const [data, lim] = await Promise.all([api.get('/api/spend/items'), api.get('/api/spend/limits')]);
  const done = () => ctx.reload();
  const found = target ? data.groups.some((g) => g.items.some((i) => i.id === target)) : true;
  const groups = data.groups.map((g) => {
    if (!g.items.length && g.key !== 'needs_budget' && g.key !== 'waiting') return null;
    const cards = g.items.length ? g.items.map((item) => itemCard(item, done, item.id === target))
      : empty(g.key === 'waiting' ? 'Nothing waits for your approval' : 'Nothing waits for a budget', g.key === 'waiting'
        ? 'When a proposal fits a budget you set, it appears here with its business case and the model panel.'
        : 'Gaffer proposes each trial with its business case even at £0, so you can see what every site would spend before you choose figures.');
    const holdsTarget = g.items.some((i) => i.id === target);
    if (g.key === 'closed' && !holdsTarget) {
      return h('details', { class: 'block' }, h('summary', h('strong', `${g.label} (${g.count})`)), h('p', { class: 'block-note' }, NOTES[g.key]), cards);
    }
    return block(g.label, { count: g.count, note: NOTES[g.key], id: `spend-${g.key}` }, cards);
  });
  if (target && found) {
    requestAnimationFrame(() => {
      const el = document.getElementById(`spend-${target}`);
      if (el) el.scrollIntoView({ block: 'start' });
    });
  }
  return h('div', { class: 'page page-spend' },
    pageHead('Spend', 'Every paid trial Gaffer has proposed, on every site. Each is a week at most, with its business case and the range of views from the model panel. Approving binds the exact amount.', [
      h('a', { class: 'btn', href: '#/revenue' }, 'Revenue'),
    ]),
    data.key_configured ? null : h('div', { class: 'callout' }, h('p', h('strong', 'Your approval key is not set on the server. '),
      'Until SP_OWNER_KEY is configured, no budget or cap above £0 can be set and no spending can be approved. Proposals still arrive here, marked as needing a budget.')),
    target && !found ? h('div', { class: 'callout callout-quiet' }, h('p', `There is no spend item #${target}.`)) : null,
    portfolioBlock(data, done),
    limitsBlock(lim, done),
    data.count ? groups : empty('Nothing proposed yet', 'Gaffer proposes a week-long trial for a site with its business case and the model panel. Each one appears here, and you approve the exact amount.'));
}
