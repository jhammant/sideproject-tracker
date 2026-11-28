// Real money: the Spend panel on a project's Growth tab and the spending line on the Revenue page.
// Loaded by its own <script> tag. It watches the page area and adds itself when one of those pages is drawn, so the
// page modules need no change. The Spend page itself (#/spend) is pages/spend.js, which reuses the dialogs exported
// here. Rules: app/logic/spend.py and docs/GROWTH.md ("Money").
//
// Setting a budget, the portfolio caps, resuming an item or marking a trial live is the owner's decision alone. The server
// turns each into an approval action that changes nothing until it is approved; the owner's button here files the request
// and approves it in one step, through the same Approve call as every other approval. The server takes a spending
// approval only from this page (and with the owner's key when SP_OWNER_KEY is set: api.js asks for it once).
import { ownerInSentence, actorLabel } from './identity.js';
import { h } from './dom.js';
import { api, ApiError } from './api.js';
import { money, day, ago } from './format.js';
import { block, button, chip, progress, attempt, toast, formDialog, confirmDialog, empty } from './ui.js';
import { md } from './md.js';

const enc = encodeURIComponent;
const PROJECT_TAB = /^#\/p\/([^/?]+)\/growth(?:[?/]|$)/;
const REVENUE = /^#\/revenue(?:[?/]|$)/;
const STATUS = {
  needs_budget: ['needs a budget', 'watch'], superseded: ['replaced', 'faint'],
  proposed: [`waiting for ${ownerInSentence}`, 'watch'], approved: ['approved, not live yet', 'accent'], live: ['live', 'good'],
  paused: ['paused', 'faint'], stop_requested: ['stop requested', 'poor'], stopped: ['stopped', 'faint'],
  closed: ['reviewed', 'faint'], rejected: ['not approved', 'faint'],
};
const METRIC = {
  cost_per_signup: 'cost per sign-up', cost_per_checkout: 'cost per checkout', cost_per_paid: 'cost per paying customer',
  click_through: 'click-through rate',
};
const KIND = { ads: 'Ads', listing: 'Paid listing', sponsorship: 'Sponsorship', tool: 'Tool', other: 'Other' };
const CAP = {
  launch_budget: 'the launch budget', max_drawdown: 'the maximum drawdown',
  portfolio_drawdown: "the portfolio's maximum drawdown", portfolio_month: "the portfolio's monthly cap",
};

async function put(path, body) {
  let response;
  try {
    response = await fetch(path, { method: 'PUT', headers: { Accept: 'application/json', 'Content-Type': 'application/json' }, body: JSON.stringify(body) });
  } catch (error) {
    throw new ApiError('Could not reach the server. Check the connection and try again.', 0);
  }
  const text = await response.text();
  let data = null;
  try { data = text ? JSON.parse(text) : null; } catch (error) { data = null; }
  if (!response.ok) {
    throw new ApiError(data && typeof data.detail === 'string' ? data.detail : `The server answered ${response.status}.`,
      response.status, data && Array.isArray(data.errors) ? data.errors : []);
  }
  return data;
}

export const spendApi = {
  project: (slug) => api.get(`/api/projects/${enc(slug)}/spend`),
  portfolio: () => api.get('/api/spend'),
  /** the owner's own request, approved by the owner in the same click. Inside the limits he delegated the server has already
   *  approved it (200, approved_under_limit), so approving it again would only be refused. */
  envelope: async (slug, body) => {
    const asked = await put(`/api/projects/${enc(slug)}/spend/envelope`, { ...body, author: 'owner' });
    if (asked.approved_under_limit || asked.waiting_for_owner === false) return asked;
    return api.approve(asked.action.id, `Set by ${ownerInSentence} on the project page`);
  },
  caps: async (body) => {
    const asked = await put('/api/spend/settings', { ...body, author: 'owner' });
    return api.approve(asked.action.id, `Set by ${ownerInSentence} on the Revenue page`);
  },
  /** the owner's delegated limits. Raising one comes back as an approval action, approved here in the same click (the operator’s
   *  key is asked for once, by api.js); lowering is applied by the server at once and needs no key. */
  limits: async (body) => {
    const asked = await put('/api/spend/limits', { ...body, author: 'owner' });
    if (asked.applied) return asked;
    return api.approve(asked.action.id, `Set by ${ownerInSentence} in the Limits for Gaffer box`);
  },
  clearLimits: () => api.del('/api/spend/limits?author=owner'),
  resume: async (id) => {
    const asked = await api.post(`/api/spend/${enc(id)}/resume`, { author: 'owner' });
    return api.approve(asked.action.id, `Resumed by ${ownerInSentence} on the project page`);
  },
  live: async (id) => {
    const asked = await api.post(`/api/spend/${enc(id)}/live`, { author: 'owner', note: 'Set up on the platform as approved' });
    return api.approve(asked.action.id, `Marked live by ${ownerInSentence} on the project page`);
  },
  pause: (id) => api.post(`/api/spend/${enc(id)}/pause`, { author: 'owner', note: `Paused by ${ownerInSentence} on the project page` }),
  stop: (id) => api.post(`/api/spend/${enc(id)}/stop`, { author: 'owner', note: `Stopped by ${ownerInSentence} on the project page` }),
  actual: (id, body) => api.post(`/api/spend/${enc(id)}/actual`, body),
};

function style() {
  if (document.getElementById('spend-style')) return;
  document.head.append(h('style', { id: 'spend-style' }, `
    .spend-bars { display: grid; grid-template-columns: repeat(auto-fit, minmax(240px, 1fr)); gap: 10px 24px; margin: 0 0 12px; }
    .spend-bar .progress { width: 100%; height: 8px; border-radius: 4px; }
    .spend-bar p { margin: 0 0 4px; font-size: 13px; color: var(--ink-2); }
    .spend-bar.over .progress-fill { background: var(--poor); }
    .spend-room { margin: 0 0 10px; }
    .spend-line { margin: 0 0 6px; color: var(--ink-2); }
  `));
}

function stat(label, value, extra, tone) {
  return h('div', { class: `ledger-item${tone ? ` tone-${tone}` : ''}` },
    h('dt', label), h('dd', h('span', { class: 'ledger-value num' }, value), extra ? h('span', { class: 'ledger-extra' }, extra) : null));
}

function bar(title, used, limit, words) {
  const share = limit > 0 ? used / limit : (used > 0 ? 1 : 0);
  return h('div', { class: `spend-bar${share >= 1 && used > 0 ? ' over' : ''}` },
    h('p', null, h('strong', title), ` · ${words}`), progress(share, `${title}: ${words}`));
}

function monthName(ym) {
  const [y, m] = ym.split('-').map(Number);
  return new Date(Date.UTC(y, m - 1, 1)).toLocaleDateString('en-GB', { month: 'long', timeZone: 'UTC' });
}

function statusChip(item) {
  const [word, tone] = STATUS[item.status] || [item.status, 'plain'];
  return chip(word, tone);
}

// ---------- the project panel ----------

async function decide(actionId, verb, done) {
  const ok = await attempt(() => (verb === 'approve' ? api.approve(actionId, 'Approved on the Spend panel') : api.reject(actionId, 'Rejected on the Spend panel')),
    verb === 'approve' ? 'Approved' : 'Rejected');
  if (ok) done();
}

/** the owner's budget for one site: `data` is {project, name, envelope: {launch_budget_gbp, max_drawdown_gbp}}. */
export function envelopeDialog(data, done) {
  const env = data.envelope;
  return async () => {
    const saved = await formDialog({
      title: `Spending budget for ${data.name}`, submitLabel: 'Set the budget',
      intro: 'Your decision alone. The launch budget is the most this site may ever have spent and committed, on ads or anything else. '
        + `The maximum drawdown is how far spending may run ahead of the revenue it brings in: reaching it freezes all spending here and asks Gaffer · ${data.name} to pause everything live. `
        + '£0 turns spending off. Setting the budget again also lifts a freeze.',
      fields: [
        { name: 'launch_budget_gbp', label: 'Launch budget (£)', type: 'number', min: 0, step: '0.01', required: true },
        { name: 'max_drawdown_gbp', label: 'Maximum drawdown (£)', type: 'number', min: 0, step: '0.01', required: true },
        { name: 'note', label: 'Note (optional)', wide: true },
      ],
      values: { launch_budget_gbp: env.launch_budget_gbp, max_drawdown_gbp: env.max_drawdown_gbp },
      onSubmit: async (read) => spendApi.envelope(data.project, {
        launch_budget_gbp: Number(read.launch_budget_gbp), max_drawdown_gbp: Number(read.max_drawdown_gbp), note: read.note || '',
      }),
    });
    if (saved) { toast('Budget set'); done(); }
  };
}

function actualDialog(item, done) {
  return async () => {
    const saved = await formDialog({
      title: `Record spend: ${item.vendor}`, submitLabel: 'Record it',
      intro: `The total spent on this item so far, as ${item.vendor} shows it. It can only rise. More than the approved ${money(item.approved_gbp ?? 0)} freezes spending on this site.`,
      fields: [
        { name: 'actual_gbp', label: 'Spent so far (£)', type: 'number', min: 0, step: '0.01', required: true },
        { name: 'evidence', label: 'Where the figure comes from', required: true, wide: true, placeholder: 'A link, or the platform screen it was read from' },
      ],
      values: { actual_gbp: item.actual_gbp },
      onSubmit: async (read) => spendApi.actual(item.id, { actual_gbp: Number(read.actual_gbp), evidence: read.evidence }),
    });
    if (saved) { toast('Recorded'); done(); }
  };
}

function itemRow(item, done) {
  const spending = ['approved', 'live', 'stop_requested'].includes(item.status);
  const over = ['stopped', 'rejected', 'closed'].includes(item.status);
  const controls = [
    item.status === 'proposed' && item.action_id ? button('Approve', () => decide(item.action_id, 'approve', done), { small: true, kind: 'primary', ariaLabel: `Approve spending ${money(item.amount_gbp)} with ${item.vendor}` }) : null,
    item.status === 'proposed' && item.action_id ? button('Reject', () => decide(item.action_id, 'reject', done), { small: true, ariaLabel: `Reject spending with ${item.vendor}` }) : null,
    item.status === 'approved' ? button('Live', async () => {
      const sure = await confirmDialog({ title: `Is trial #${item.id} live on ${item.vendor}?`, message: `Only if you set it up as approved: the platform's own total budget ${money(item.approved_gbp)}, at most ${money(item.daily_cap_gbp)} a day, ending ${day(item.ends_on)}, with the tagged landing URL. Gaffer then reads it every day.`, confirmLabel: 'It is live', danger: false });
      if (sure && await attempt(() => spendApi.live(item.id), 'Marked live')) done();
    }, { small: true, kind: 'primary', ariaLabel: `Mark trial ${item.id} with ${item.vendor} live` }) : null,
    spending ? button('Pause', async () => { if (await attempt(() => spendApi.pause(item.id), 'Paused')) done(); }, { small: true, ariaLabel: `Pause ${item.vendor}` }) : null,
    item.status === 'paused' && item.approved_gbp != null ? button('Resume', async () => {
      const sure = await confirmDialog({ title: `Resume ${item.vendor}?`, message: `Up to ${money(Math.max(0, (item.approved_gbp ?? item.amount_gbp) - item.actual_gbp))} more may go out. The headroom is checked again first.`, confirmLabel: 'Resume', danger: false });
      if (sure && await attempt(() => spendApi.resume(item.id), 'Resumed, if the headroom allowed it')) done();
    }, { small: true, kind: 'primary', ariaLabel: `Resume ${item.vendor}` }) : null,
    !over && item.status !== 'superseded' ? button(item.status === 'needs_budget' ? 'Withdraw' : 'Stop', async () => {
      const sure = await confirmDialog({ title: `Stop ${item.vendor}?`, message: 'Stopped is final: starting again needs a new proposal. A trial that ran still needs its review.', confirmLabel: 'Stop it' });
      if (sure && await attempt(() => spendApi.stop(item.id), 'Stopped')) done();
    }, { small: true, kind: 'quiet', ariaLabel: `Stop ${item.vendor}` }) : null,
    !['rejected', 'proposed', 'closed', 'needs_budget', 'superseded'].includes(item.status) ? button('Record spend', actualDialog(item, done), { small: true, kind: 'quiet', ariaLabel: `Record spend on ${item.vendor}` }) : null,
  ];
  return h('tr', null,
    h('th', { scope: 'row', class: 'c-name' }, h('a', { href: `#/spend/${item.id}` }, item.what),
      h('span', { class: 'row-sub' }, `${KIND[item.kind] || item.kind} · ${item.vendor}`, item.starts_on ? ` · ${day(item.starts_on)}${item.ends_on ? ` to ${day(item.ends_on)}` : ''}` : '')),
    h('td', { dataset: { label: 'Status' } }, statusChip(item), item.review_due ? h('span', { class: 'row-sub tone-poor' }, 'review due') : null,
      item.status === 'needs_budget' && (item.budget_short || []).length
        ? h('span', { class: 'row-sub' }, `Short by ${item.budget_short.map((s) => `${money(s.short_gbp)} under ${s.name}`).join('; ')}.`) : null,
      item.note ? h('span', { class: 'row-sub' }, item.note) : null),
    h('td', { class: 'num', dataset: { label: 'Approved' } }, item.approved_gbp == null ? h('span', { class: 'muted' }, `${money(item.amount_gbp)} asked`) : money(item.approved_gbp)),
    h('td', { class: 'num', dataset: { label: 'Spent' } }, money(item.actual_gbp), item.over_gbp ? h('span', { class: 'row-sub tone-poor' }, `${money(item.over_gbp)} over`) : null),
    h('td', { class: 'num', dataset: { label: 'Committed' } }, money(item.committed_gbp)),
    h('td', { class: 'c-actions', dataset: { label: 'Actions' } }, h('div', { class: 'row-actions' }, controls)));
}

function trialLine(trial) {
  if (!trial) return null;
  const words = {
    proposed: 'waits for your approval', approved: 'is approved: set it up from the task, then press Live',
    live: `is live${trial.day ? `, day ${trial.day}` : ''} until ${day(trial.ends_on)}`, paused: 'is paused',
    stop_requested: 'is asked to stop on the platform', stopped: 'has stopped',
  }[trial.status] || trial.status;
  return h('p', { class: 'spend-line' }, h('strong', `Trial #${trial.id} with ${trial.vendor} `), words,
    `: ${money(trial.actual_gbp)} spent of ${money(trial.approved_gbp ?? 0)}, aiming for ${METRIC[trial.metric] || trial.metric} `,
    trial.metric === 'click_through' ? `of at least ${trial.success_threshold}%` : `of at most ${money(trial.success_threshold)}`, '.',
    trial.review_due ? h('strong', { class: 'tone-poor' }, ' Its review is due.') : null);
}

function logList(entries) {
  if (!entries || !entries.length) return null;
  return h('ul', { class: 'plain-list' }, entries.map((e) => h('li', null,
    h('span', { class: 'meta' }, `${ago(e.created_at)} · ${actorLabel(e.author)} · `), e.what, e.why ? h('span', { class: 'muted' }, ` (${e.why})`) : null)));
}

function itemDetail(item) {
  return h('details', { class: 'card-detail' },
    h('summary', `#${item.id} ${item.vendor}: the plan${item.review_md ? ', the review' : ''} and what happened`),
    item.review_md ? md(item.review_md, 'md') : null,
    item.plan_md ? md(item.plan_md, 'md md-quiet') : (item.why ? md(item.why, 'md md-quiet') : null),
    item.log && item.log.length ? [h('p', { class: 'mini-label' }, 'Log'), logList(item.log)] : null);
}

function projectPanel(data, done) {
  const env = data.envelope;
  const room = data.headroom;
  const set = env.launch_budget_gbp > 0 || env.max_drawdown_gbp > 0;
  const counting = data.revenue_why ? ` ${data.revenue_why}.` : (data.revenue_known ? '' : ' (no revenue recorded for this site, so it counts as £0)');
  const head = { note: [set ? `Budget set ${day(env.changed_at)}. Revenue counts from ${day(data.revenue_from)}, collected figures only${counting}. ` : 'No budget yet: spending is off here. ',
    h('a', { href: '#/spend' }, 'Every site on the Spend page')],
    actions: button(set ? 'Change the budget' : 'Set a budget', envelopeDialog(data, done), { small: true, kind: set ? null : 'primary' }) };
  const waiting = (data.waiting_for_owner || []).filter((w) => w.what !== 'proposal');
  return block('Spend', head,
    data.frozen || data.portfolio_frozen ? h('div', { class: 'callout' }, h('p', h('strong', 'Spending is frozen. '), data.why_not || data.frozen_why)) : null,
    h('div', { class: 'spend-bars' },
      bar('Launch budget', data.spent_gbp + data.committed_gbp, env.launch_budget_gbp,
        `${money(data.spent_gbp)} spent and ${money(data.committed_gbp)} committed of ${money(env.launch_budget_gbp)}`),
      bar('Drawdown', Math.max(0, data.drawdown_gbp), env.max_drawdown_gbp,
        `${money(data.drawdown_gbp)} (spent ${money(data.spent_gbp)} less ${money(data.revenue_since_gbp)} revenue) of ${money(env.max_drawdown_gbp)}`)),
    h('p', { class: 'spend-room' }, data.spending_on
      ? [h('strong', money(data.headroom_gbp)), ` may still be proposed, decided by ${CAP[room.binding] || room.binding}.`]
      : h('span', { class: 'muted' }, `${data.why_not.charAt(0).toUpperCase()}${data.why_not.slice(1)}.`)),
    trialLine(data.open_trial),
    waiting.length ? h('ul', { class: 'plain-list' }, waiting.map((w) => h('li', null, `Waiting for approval: ${w.title} `,
      button('Approve', () => decide(w.action_id, 'approve', done), { small: true, kind: 'primary' }),
      button('Reject', () => decide(w.action_id, 'reject', done), { small: true })))) : null,
    data.items.length
      ? h('div', { class: 'scroll-x' }, h('table', { class: 'table table-stack' },
        h('thead', h('tr', h('th', { scope: 'col' }, 'Item'), h('th', { scope: 'col' }, 'Status'), h('th', { class: 'num', scope: 'col' }, 'Approved'),
          h('th', { class: 'num', scope: 'col' }, 'Spent'), h('th', { class: 'num', scope: 'col' }, 'Committed'), h('th', { scope: 'col' }, h('span', { class: 'sr' }, 'Actions')))),
        h('tbody', data.items.map((item) => itemRow(item, done)))))
      : empty('Nothing proposed', `Gaffer · ${data.name} proposes a week-long trial here with its business case and the exact amount; each one waits for your approval, and the amount you approve can never be raised.`),
    data.items.map(itemDetail));
}

async function loadProject(slot, slug) {
  try {
    const data = await spendApi.project(slug);
    slot.replaceChildren(projectPanel(data, () => loadProject(slot, slug)));
  } catch (error) {
    slot.replaceChildren(block('Spend', null, empty('Could not load the spending', error.message)));
  }
}

// ---------- the portfolio line ----------

/** the owner's portfolio caps: `data` is {settings}. */
export function capsDialog(data, done) {
  return async () => {
    const saved = await formDialog({
      title: 'Portfolio spending caps', submitLabel: 'Set the caps',
      intro: 'Your decision alone. The maximum drawdown is the most all the sites together may be down (only the sites that are down count); reaching it freezes all spending. '
        + 'The monthly cap is the most spent and committed across every site in a calendar month. £0 turns spending off. Setting them again also lifts a portfolio freeze.',
      fields: [
        { name: 'portfolio_max_drawdown_gbp', label: 'Maximum drawdown (£)', type: 'number', min: 0, step: '0.01', required: true },
        { name: 'portfolio_monthly_cap_gbp', label: 'Monthly cap (£)', type: 'number', min: 0, step: '0.01', required: true },
        { name: 'note', label: 'Note (optional)', wide: true },
      ],
      values: data.settings,
      onSubmit: async (read) => spendApi.caps({
        portfolio_max_drawdown_gbp: Number(read.portfolio_max_drawdown_gbp), portfolio_monthly_cap_gbp: Number(read.portfolio_monthly_cap_gbp), note: read.note || '',
      }),
    });
    if (saved) { toast('Caps set'); done(); }
  };
}

function portfolioLine(data, done) {
  const cap = data.settings;
  const t = data.totals;
  const on = cap.portfolio_max_drawdown_gbp > 0 && cap.portfolio_monthly_cap_gbp > 0;
  const waiting = (data.waiting_for_owner || []).filter((w) => w.what === 'settings');
  return block('Spending', {
    note: ['Real money on ads, listings and tools, against the limits you set. Each site has its own budget on its Growth tab. ',
      h('a', { href: '#/spend' }, 'Every proposal on the Spend page')],
    actions: button(on ? 'Change the caps' : 'Set the caps', capsDialog(data, done), { small: true }),
  },
  data.frozen ? h('div', { class: 'callout' }, h('p', h('strong', 'Spending is frozen across the portfolio. '), data.frozen_why, '. Set the caps again to lift it.')) : null,
  on ? h('dl', { class: 'ledger ledger-small' },
    stat(`Spent in ${monthName(data.month)}`, money(t.spent_month_gbp), `${money(t.month_left_gbp)} left of the ${money(cap.portfolio_monthly_cap_gbp)} monthly cap`),
    stat('Drawdown', money(t.drawdown_gbp), `${money(t.drawdown_left_gbp)} left of ${money(cap.portfolio_max_drawdown_gbp)}`, t.drawdown_gbp >= cap.portfolio_max_drawdown_gbp && t.drawdown_gbp > 0 ? 'poor' : null),
    stat('Committed', money(t.committed_gbp), 'approved or waiting, not yet spent'),
    stat('Spent in all', money(t.actual_gbp), `${money(t.revenue_since_gbp)} revenue since each budget was set`))
    : h('p', { class: 'spend-line' }, 'Spending is off: both caps are £0, so every proposal is refused until you set them.'),
  waiting.length ? h('p', { class: 'spend-line' }, `Waiting for approval: ${waiting[0].title} `,
    button('Approve', async () => { if (await attempt(() => api.approve(waiting[0].action_id), 'Approved')) done(); }, { small: true, kind: 'primary' })) : null,
  data.projects.length ? h('p', { class: 'spend-line' }, data.projects.map((p, i) => [i ? ' · ' : '',
    h('a', { href: `#/p/${enc(p.slug)}/growth` }, p.name), ` ${money(p.actual_gbp)} spent, ${money(p.headroom_gbp)} room`, p.frozen ? ' (frozen)' : ''])) : null,
  (data.trial_reviews || []).length ? [h('p', { class: 'mini-label' }, 'Latest trial reviews'),
    h('ul', { class: 'plain-list' }, data.trial_reviews.slice(0, 5).map((r) => h('li', null,
      h('a', { href: `#/p/${enc(r.project)}/growth` }, r.name), ` · ${r.platform} ${money(r.spend_gbp ?? 0)}: ${r.result}, `,
      h('strong', r.verdict), r.learning ? h('span', { class: 'muted' }, ` (${r.learning})`) : null)))] : null,
  data.calibration && data.calibration.lines && data.calibration.lines.length
    ? h('p', { class: 'spend-line' }, h('strong', 'Past plans: '), data.calibration.lines.slice(0, 3).map((l) => l.text).join('; '), '.') : null);
}

async function loadPortfolio(slot) {
  try {
    const data = await spendApi.portfolio();
    slot.replaceChildren(portfolioLine(data, () => loadPortfolio(slot)));
  } catch (error) {
    slot.replaceChildren(block('Spending', null, empty('Could not load the spending', error.message)));
  }
}

// ---------- placing the panels ----------

function place() {
  const main = document.getElementById('main');
  if (!main) return;
  const project = PROJECT_TAB.exec(location.hash);
  if (project) {
    const body = main.querySelector('.page-project .tab-body');
    if (body && !body.querySelector('[data-spend]')) {
      const slot = h('div', { dataset: { spend: 'project' } });
      body.prepend(slot);
      loadProject(slot, decodeURIComponent(project[1]));
    }
    return;
  }
  if (REVENUE.test(location.hash)) {
    const page = main.querySelector('.page-revenue');
    if (page && !page.querySelector('[data-spend]')) {
      const slot = h('div', { dataset: { spend: 'portfolio' } });
      const target = page.querySelector(':scope > section.block');
      if (target) target.after(slot); else page.append(slot);
      loadPortfolio(slot);
    }
  }
}

style();
const watched = document.getElementById('main');
if (watched) new MutationObserver(place).observe(watched, { childList: true, subtree: true });
place();
