// #/revenue  The monthly target, the total, and where the money comes from: by site, family and source.
import { h, join } from '../dom.js';
import { num, money, pennies, pct, day, plural, change, NONE } from '../format.js';
import { chart } from '../charts.js';
import { pageHead, block, progress, statusChip, projectLink, empty, button, formDialog, toast } from '../ui.js';
import { api } from '../api.js';

const MODEL_WORD = { ads: 'Ads', subscriptions: 'Subscriptions', 'one-off': 'One-off sales', affiliate: 'Affiliate', none: 'None', '': 'Not chosen' };

function stat(label, value, extra, tone) {
  return h('div', { class: `ledger-item${tone ? ` tone-${tone}` : ''}` },
    h('dt', label), h('dd', h('span', { class: 'ledger-value num' }, value), extra ? h('span', { class: 'ledger-extra' }, extra) : null));
}

function monthName(ym) {
  const [y, m] = ym.split('-').map(Number);
  return new Date(Date.UTC(y, m - 1, 1)).toLocaleDateString('en-GB', { month: 'long', timeZone: 'UTC' });
}

/** What stands between the number on this page and the truth: feeds with no key, and feeds that stopped answering. */
function trouble(data) {
  const lines = [];
  for (const name of data.not_connected || []) lines.push(h('li', null, h('strong', name), ' is not connected, so its money is missing from every number here. ', h('a', { href: '#/sources' }, 'How to connect it')));
  for (const line of data.failing || []) lines.push(h('li', null, h('strong', line.split(':')[0]), ' has a key but did not answer on the last run: ', line.split(':').slice(1).join(':').trim(), '.'));
  if (!lines.length) return null;
  return h('div', { class: 'callout' }, h('p', h('strong', 'These numbers are incomplete.')), h('ul', lines));
}

/** Which projects the recurring money is for, once a Stripe account is split by product. */
function recurringSplit(data) {
  const rec = data.recurring;
  if (!rec || !rec.projects) return '';
  const names = Object.fromEntries((data.projects || []).map((p) => [p.slug, p.name]));
  const parts = Object.entries(rec.projects).sort((a, b) => b[1] - a[1]).map(([slug, gbp]) => `${names[slug] || slug} ${money(gbp)}`);
  if (rec.unattributed_gbp) parts.push(`on no project ${money(rec.unattributed_gbp)}`);
  return parts.length ? `. ${parts.join(', ')}` : '';
}

function targetBlock(data, ctx) {
  const known = data.last_30d != null;
  const hasTarget = data.target_gbp != null;
  const share = hasTarget && known ? data.last_30d / data.target_gbp : null;
  const days = data.month_days;
  const rec = data.recurring;
  const edit = button(hasTarget ? 'Change the target' : 'Set a target', async () => {
    const saved = await formDialog({
      title: 'Monthly revenue target', submitLabel: 'Save the target',
      fields: [{ name: 'monthly_gbp', label: 'Pounds a month', type: 'number', min: 0.01, step: '0.01', help: 'Leave blank for no target.' }],
      values: { monthly_gbp: data.target_gbp },
      onSubmit: async (read) => api.post('/api/revenue/target', { monthly_gbp: read.monthly_gbp }),
    });
    if (saved) { toast('Target saved'); ctx.reload(); }
  }, { small: true });
  return block('Target', { note: `Counted to ${day(data.to)}. Today is never included.`, actions: edit },
    h('p', { class: 'target-line' },
      h('span', { class: 'target-now num' }, known ? money(data.last_30d) : 'Nothing recorded yet'),
      h('span', { class: 'target-of' }, hasTarget ? ` of ${money(data.target_gbp)} a month` : ' · No monthly target set'),
      known && hasTarget ? h('span', { class: 'target-pct num' }, ` · ${pct(data.pct_of_target)}`) : null),
    hasTarget ? h('div', { class: 'target-bar' }, progress(share, 'Last 30 days against the monthly target')) : null,
    h('dl', { class: 'ledger ledger-small' },
      stat('Last 30 days', money(data.last_30d), known && data.previous_30d ? `${change((data.last_30d - data.previous_30d) / data.previous_30d * 100)} on the 30 days before (${money(data.previous_30d)})` : known ? 'No earlier 30 days to compare with' : null),
      stat(`${monthName(data.month)} so far`, money(data.month_to_date), days.elapsed ? `${num(days.elapsed)} of ${num(days.of)} days. At this rate: ${money(data.projected_month)}` : 'The month has just started'),
      stat('A day, now', money(data.per_day_now), hasTarget ? `${money(data.per_day_needed)} a day reaches the target` : null),
      hasTarget ? stat('Still to find', money(data.gap_gbp), known ? 'a month, on the last 30 days' : null) : null,
      stat('Recurring', rec ? money(rec.gbp) : NONE, rec ? `a month from ${plural(rec.subscriptions || 0, 'subscription')}, as Stripe had it on ${day(rec.day)}${recurringSplit(data)}` : 'Stripe is not connected'),
      stat('After costs', money(data.after_costs_30d), data.monthly_cost == null ? 'No costs entered' : `${money(data.monthly_cost)} a month in costs`)));
}

function projectsBlock(data) {
  const rows = data.projects || [];
  if (!rows.length) return block('By site', null, empty('No site has a revenue model yet', 'Set one in a project\'s settings (ads, subscriptions, one-off or affiliate) and it appears here.'));
  const earning = rows.filter((r) => r.connected);
  const silent = rows.filter((r) => !r.connected);
  const table = (list) => h('div', { class: 'scroll-x' }, h('table', { class: 'table table-stack' },
    h('thead', h('tr', h('th', { scope: 'col' }, 'Site'), h('th', { scope: 'col' }, 'Earns by'),
      ['Last 30 days', 'Share', 'Before', 'This month', 'Visitors 30d', 'Per 1,000 visitors', 'Costs'].map((c) => h('th', { class: 'num', scope: 'col' }, c)))),
    h('tbody', list.map((r) => h('tr', null,
      h('th', { scope: 'row', class: 'c-name' }, projectLink(r.slug, r.name), h('span', { class: 'row-sub' }, join([r.category || 'not filed', r.primary_host], ' · '), ' ', statusChip(r.status === 'retired' ? 'archived' : r.status))),
      h('td', { dataset: { label: 'Earns by' } }, MODEL_WORD[r.revenue_model] || r.revenue_model),
      h('td', { class: 'num', dataset: { label: 'Last 30 days' } }, r.connected ? money(r.last_30d) : h('span', { class: 'muted', title: 'No revenue figure has ever arrived for this site' }, 'not connected')),
      h('td', { class: 'num', dataset: { label: 'Share' } }, r.share_pct == null ? NONE : pct(r.share_pct)),
      h('td', { class: 'num', dataset: { label: 'The 30 days before' } }, r.connected ? money(r.previous_30d) : NONE),
      h('td', { class: 'num', dataset: { label: 'This month' } }, r.connected ? money(r.month_to_date) : NONE),
      h('td', { class: 'num', dataset: { label: 'Visitors 30d' } }, r.visitors_30d == null ? h('span', { class: 'muted' }, 'not measured') : num(r.visitors_30d)),
      h('td', { class: 'num', dataset: { label: 'Per 1,000 visitors' } }, r.per_1000_visitors == null ? h('span', { class: 'muted', title: 'Needs at least 7 days that have both a visitor count and a revenue figure' }, NONE) : h('span', { title: `Over the ${r.per_1000_days} days that have both a visitor count and a revenue figure` }, money(r.per_1000_visitors))),
      h('td', { class: 'num', dataset: { label: 'Costs a month' } }, r.monthly_cost == null ? NONE : money(r.monthly_cost)))))));
  return block('By site', { count: rows.length, note: 'Every site that has earned, or is set up to earn. "Per 1,000 visitors" only uses days that have both a visitor count and a revenue figure, and needs 7 of them.' },
    earning.length ? table(earning) : null,
    silent.length ? h('details', { class: 'attn-more', open: !earning.length || null }, h('summary', `${plural(silent.length, 'site')} set up to earn with no revenue figure yet`), table(silent)) : null);
}

const STEP_MARK = { yes: ['✓', 'good', 'in place'], no: ['✗', 'poor', 'missing'], doing: ['…', 'watch', 'being done'], unknown: ['?', 'watch', 'not checked'] };

/** Paying customers: for each product someone pays for, every step from stranger to counted payment. */
function paidBlock(data) {
  const paid = data.paid || { funnel: [] };
  if (!paid.funnel.length) return null;
  const known = data.last_30d != null;
  return block('Paying customers', { count: paid.funnel.length,
    note: 'Every product a customer pays for, and each step between a stranger and a counted payment. "Not checked" is not "in place": an unproven checkout is the usual reason for no sales.' },
    h('p', { class: 'target-line' },
      h('span', { class: 'target-now num' }, paid.last_30d == null ? 'Not known' : money(paid.last_30d)),
      h('span', { class: 'target-of' }, ' from paying customers in the last 30 days'),
      known && paid.ads_last_30d != null ? h('span', { class: 'target-of' }, `, against ${money(paid.ads_last_30d)} from ads`) : null,
      (data.not_connected || []).includes('Stripe') ? h('span', { class: 'target-pct' }, ' · Stripe is not connected, so payments cannot be seen') : null),
    h('div', { class: 'scroll-x' }, h('table', { class: 'table table-stack' },
      h('thead', h('tr', h('th', { scope: 'col' }, 'Product'), h('th', { class: 'num', scope: 'col' }, 'Visitors 30d'), h('th', { class: 'num', scope: 'col' }, 'Paid 30d'),
        h('th', { scope: 'col' }, 'Steps in place'), h('th', { scope: 'col' }, 'First thing in the way'))),
      h('tbody', paid.funnel.map((r) => h('tr', null,
        h('th', { scope: 'row', class: 'c-name' }, projectLink(r.slug, r.name, 'patterns'), h('span', { class: 'row-sub' }, MODEL_WORD[r.revenue_model] || r.revenue_model, ' ', statusChip(r.status))),
        h('td', { class: 'num', dataset: { label: 'Visitors 30d' } }, r.visitors_30d == null ? h('span', { class: 'muted' }, 'not measured') : num(r.visitors_30d)),
        h('td', { class: 'num', dataset: { label: 'Paid 30d' } }, r.revenue_30d == null ? h('span', { class: 'muted' }, 'not connected') : money(r.revenue_30d)),
        h('td', { dataset: { label: 'Steps in place' } }, h('span', { class: 'funnel-steps' }, r.steps.filter((s) => s.state !== 'na').map((s) => {
          const [glyph, tone, word] = STEP_MARK[s.state] || STEP_MARK.unknown;
          return h('span', { class: `funnel-step tone-${tone}`, title: `${s.label}: ${word}` }, glyph);
        })), h('span', { class: 'row-sub' }, `${num(r.in_place)} of ${num(r.of)}`)),
        h('td', { dataset: { label: 'First thing in the way' } }, r.next_step
          ? [r.next_step.label, h('span', { class: 'row-sub' }, (STEP_MARK[r.next_step.state] || STEP_MARK.unknown)[2])]
          : h('span', { class: 'tone-good' }, 'Nothing: every step is in place'))))))));
}

function familiesBlock(data) {
  const rows = (data.categories || []).filter((c) => c.projects);
  if (!rows.length) return null;
  const top = Math.max(...rows.map((r) => r.last_30d), 0);
  return block('By family', { note: 'The same money, grouped by the family each site is filed under.' },
    h('div', { class: 'scroll-x' }, h('table', { class: 'table table-stack' },
      h('thead', h('tr', h('th', { scope: 'col' }, 'Family'), h('th', { class: 'num', scope: 'col' }, 'Sites'), h('th', { class: 'num', scope: 'col' }, 'Last 30 days'), h('th', { scope: 'col' }, 'Share'), h('th', { class: 'num', scope: 'col' }, 'This month'))),
      h('tbody', rows.map((r) => h('tr', null,
        h('th', { scope: 'row' }, r.category),
        h('td', { class: 'num', dataset: { label: 'Sites' } }, num(r.projects)),
        h('td', { class: 'num', dataset: { label: 'Last 30 days' } }, money(r.last_30d)),
        h('td', { dataset: { label: 'Share' } }, progress(top ? r.last_30d / top : 0, `${r.category}: ${money(r.last_30d)}`)),
        h('td', { class: 'num', dataset: { label: 'This month' } }, money(r.month_to_date))))))));
}

function sourcesBlock(data) {
  const sources = data.sources || [];
  const loose = pennies(data.unattributed || [], data.unattributed_gbp);
  const other = Object.entries(data.other_currencies || {});
  if (!sources.length && !loose.length && !other.length) return null;
  return block('By source', { note: 'Last 30 days, as each feed reported it.' },
    sources.length ? h('ul', { class: 'plain-list' }, sources.map((s) => h('li', null, h('span', { class: 'num' }, money(s.gbp)), ' ', s.source))) : null,
    loose.length ? h('p', null, h('strong', `${money(data.unattributed_gbp)} is on no site: `), loose.map((l) => `${l.label} ${money(l.gbp)}`).join(', '), '. ', h('a', { href: '#/sources' }, 'Put it on a project')) : null,
    other.length ? h('p', { class: 'muted' }, 'Taken in other currencies and not counted above: ', other.map(([cur, amount]) => `${num(amount)} ${cur.toUpperCase()}`).join(', '), '.') : null);
}

export async function render(ctx) {
  ctx.title('Revenue');
  const data = await api.get('/api/revenue');
  const series = data.series || { dates: [], gbp: [] };
  return h('div', { class: 'page page-revenue' },
    pageHead('Revenue', data.target_gbp == null ? 'Revenue by site, family and source.' : 'Every pound the sites take, against the monthly target.'),
    trouble(data),
    targetBlock(data, ctx),
    block('Each day', null, chart({
      title: 'Revenue a day', dates: series.dates, kind: 'bar', format: money,
      series: [{ name: 'Revenue', values: series.gbp, key: 'a' }],
      empty: 'No revenue has been recorded yet. Connect AdSense and Stripe on the Sources page.',
    })),
    paidBlock(data),
    projectsBlock(data),
    familiesBlock(data),
    sourcesBlock(data));
}
