// #/  The portfolio at a glance: totals, what needs attention today, and every project in one table.
import { h, clear, join } from '../dom.js';
import { num, money, change, pct, ago, day, plural, titleCase, humanise, NONE } from '../format.js';
import { sparkline } from '../charts.js';
import { pageHead, block, meter, statusChip, select, labelled, empty, button } from '../ui.js';
import { api } from '../api.js';
import { newProjectDialog, KINDS, STATUSES, STATUS_OPTIONS, setCategories } from '../forms.js';

const PREFS_KEY = 'sp.overview';
const PREFS_VERSION = 2;         // 2: archived projects are hidden unless asked for, and the table can be grouped
const DEFAULTS = { v: PREFS_VERSION, status: 'current', kind: 'all', category: 'all', grade: 'all', q: '', sort: 'priority', dir: 'asc', group: 'category' };
const NOT_FILED = 'Not filed';
const GROUPS = {
  none: null,
  category: (p) => p.category || NOT_FILED,
  kind: (p) => p.kind,
  status: (p) => (p.status === 'retired' ? 'archived' : p.status),
  earns: (p) => ({ ads: 'Ads', subscriptions: 'Subscriptions', 'one-off': 'One-off sales', affiliate: 'Affiliate', none: 'Not meant to earn' }[p.revenue_model] || 'No revenue model chosen'),
};

function loadPrefs() {
  try {
    const saved = JSON.parse(localStorage.getItem(PREFS_KEY) || '{}');
    if (saved.v !== PREFS_VERSION) { delete saved.status; delete saved.group; }      // an older layout: take the new defaults
    return { ...DEFAULTS, ...saved, v: PREFS_VERSION };
  } catch (error) { return { ...DEFAULTS }; }
}
function savePrefs(prefs) {
  try { localStorage.setItem(PREFS_KEY, JSON.stringify(prefs)); } catch (error) { /* not remembered */ }
}

const COLUMNS = [
  { key: 'health', label: 'Health', get: (p) => p.health.score, first: 'asc' },
  { key: 'name', label: 'Project', get: (p) => p.name.toLowerCase(), first: 'asc', text: true },
  { key: 'status', label: 'Status', get: (p) => STATUSES.indexOf(p.status), first: 'asc' },
  { key: 'priority', label: 'Pri', title: 'Priority, 1 is top', get: (p) => p.priority, first: 'asc', numeric: true },
  { key: 'visitors', label: 'Visitors 7d', get: (p) => p.visitors_7d, first: 'desc', numeric: true },
  { key: 'trend', label: '30 days', sortable: false },
  { key: 'change', label: 'Week', title: 'Visitors, last 7 days against the 7 before', get: (p) => p.visitors_change_pct, first: 'asc', numeric: true },
  { key: 'revenue', label: 'Revenue 30d', get: (p) => p.revenue_30d || null, first: 'desc', numeric: true },
  { key: 'stars', label: 'Stars', get: (p) => p.stars, first: 'desc', numeric: true },
  { key: 'uptime', label: 'Uptime 7d', get: (p) => p.uptime_7d, first: 'asc', numeric: true },
  { key: 'push', label: 'Last push', get: (p) => p.last_push, first: 'desc', text: true },
  { key: 'task', label: 'Next task', get: (p) => (p.next_task ? p.next_task.title.toLowerCase() : null), first: 'asc', text: true },
];

function compare(col, dir) {
  const sign = dir === 'asc' ? 1 : -1;
  return (a, b) => {
    const va = col.get(a); const vb = col.get(b);
    if (va == null && vb == null) return a.priority - b.priority || a.name.localeCompare(b.name);
    if (va == null) return 1;                 // no number sorts last whichever way the column runs
    if (vb == null) return -1;
    const order = col.text ? String(va).localeCompare(String(vb)) : va - vb;
    return order * sign || a.priority - b.priority || a.name.localeCompare(b.name);
  };
}

// Why there is no week-on-week figure, when the numbers are there but cannot be compared (see traffic_days).
function partialWeek(days) {
  if (!days || days.comparable) return null;
  if (days.week < 7 || days.previous_week < 7) return `Not compared: ${days.week} of 7 days reported this week, ${days.previous_week} of 7 the week before`;
  return 'Not compared: the numbers began, or changed source, inside these two weeks';
}

const SOURCE_NOTE = {
  posthog: 'Counted by PostHog. The shared loader gives every page view a new id, so these are page views, not people.',
  mixed: 'Part of this comes from PostHog (page views) and part from the edge log (visitors).',
};

function changeCell(v, days) {
  const why = v == null ? partialWeek(days) : null;
  if (why) return h('span', { class: 'muted', title: why }, 'partial');
  if (v == null) return h('span', { class: 'muted' }, NONE);
  const tone = v <= -40 ? 'poor' : v <= -10 ? 'watch' : v >= 10 ? 'good' : 'flat';
  const glyph = v >= 10 ? '▲' : v <= -10 ? '▼' : '';
  return h('span', { class: `delta delta-${tone} num` }, glyph ? h('span', { class: 'delta-glyph', 'aria-hidden': 'true' }, glyph) : null, change(v));
}

function uptimeCell(v) {
  if (v == null) return h('span', { class: 'muted' }, NONE);
  const tone = v < 95 ? 'poor' : v < 99 ? 'watch' : 'flat';
  return h('span', { class: `num tone-${tone}` }, pct(v, v >= 99.95 ? 0 : 2));
}

const SEVERITY = { high: ['poor', 'Urgent'], medium: ['watch', 'Soon'], low: ['unknown', 'Tidy up'] };

function attentionTarget(item) {
  const ref = item.ref || {};
  const p = item.project ? `#/p/${encodeURIComponent(item.project)}` : null;
  switch (ref.type) {
    case 'host': return p ? `${p}/health` : '#/';
    case 'action': return '#/agent';
    case 'task': return p ? `${p}/plan` : '#/plan';
    case 'cost': return p ? `${p}/settings` : '#/plan';
    case 'project': return ref.id ? `#/p/${encodeURIComponent(ref.id)}` : p || '#/';
    default: return p || '#/';
  }
}

function attentionItem(item) {
  const [tone, word] = SEVERITY[item.severity] || SEVERITY.low;
  return h('li', { class: `attn attn-${tone}` },
    h('span', { class: `attn-sev tone-${tone}` }, word),
    h('div', { class: 'attn-body' },
      h('a', { class: 'attn-title', href: attentionTarget(item) }, item.title),
      h('span', { class: 'attn-detail' }, join([item.project_name, humanise(item.detail)], ': '))));
}

function attention(items) {
  if (!items.length) {
    return block('Needs attention', { count: 0 }, empty('Nothing needs you today', 'Hosts are up, certificates are valid, nothing is overdue and nothing is waiting for approval.'));
  }
  const loud = items.filter((i) => i.severity !== 'low');
  const quiet = items.filter((i) => i.severity === 'low');
  const body = [];
  if (loud.length) body.push(h('ul', { class: 'attn-list' }, loud.map(attentionItem)));
  if (quiet.length) {
    const byKind = new Map();
    for (const item of quiet) byKind.set(item.title, (byKind.get(item.title) || 0) + 1);
    const summary = [...byKind].map(([title, n]) => (n > 1 ? `${title} (${num(n)})` : title)).slice(0, 3).join(', ');
    const list = h('ul', { class: 'attn-list attn-quiet' }, quiet.map(attentionItem));
    body.push(loud.length || quiet.length > 6
      ? h('details', { class: 'attn-more' }, h('summary', `${plural(quiet.length, 'lower-priority item')}: ${summary}`), list)
      : list);
  }
  return block('Needs attention', { count: items.length }, body);
}

function totalsStrip(t, rev) {
  const item = (label, value, extra, tone) => h('div', { class: `ledger-item${tone ? ` tone-${tone}` : ''}` },
    h('dt', label), h('dd', h('span', { class: 'ledger-value num' }, value), extra ? h('span', { class: 'ledger-extra' }, extra) : null));
  const s = t.by_status || {};
  const statusText = ['live', 'building', 'idea', 'paused', 'retired'].filter((k) => s[k]).map((k) => `${num(s[k])} ${k === 'retired' ? 'archived' : k}`).join(', ');
  const up = t.hosts - t.hosts_down;
  return h('dl', { class: 'ledger', 'aria-label': 'Portfolio totals' },
    item('Visitors, 7 days', num(t.visitors_7d), t.visitors_change_pct == null ? `${num(t.visitors_prev_7d)} the week before` : [changeCell(t.visitors_change_pct),
      t.visitors_compared ? ` on the week before, across the ${plural(t.visitors_compared.projects, 'project')} with two full weeks` : ' on the week before']),
    item('Views, 7 days', num(t.views_7d)),
    item('Revenue, 30 days', money(rev && rev.last_30d != null ? rev.last_30d : t.revenue_30d), join([
      rev ? h('a', { href: '#/revenue' }, rev.target_gbp == null ? 'Set a monthly target' : rev.last_30d == null ? `Target ${money(rev.target_gbp)} a month` : `${pct(rev.pct_of_target)} of the ${money(rev.target_gbp)} a month target`) : null,
      (t.revenue_not_connected || []).length ? h('a', { href: '#/sources' }, `${t.revenue_not_connected.join(' and ')} not connected`) : null,
      rev && (rev.failing || []).length ? h('a', { href: '#/revenue' }, `${rev.failing.map((line) => line.split(':')[0]).join(' and ')} not answering`) : null,
      t.monthly_cost == null ? (t.costs_without_amount ? `Costs not entered (${plural(t.costs_without_amount, 'item')} with no amount)` : 'No costs entered') : `${money(t.monthly_cost)} a month in costs`,
    ], '. '), rev && ((rev.failing || []).length || (t.revenue_not_connected || []).length) ? 'watch' : null),
    item('Stars', num(t.stars)),
    item('Hosts up', t.hosts ? `${num(up)} of ${num(t.hosts)}` : NONE,
      t.hosts_down ? `Down: ${(t.hosts_down_list || []).join(', ')}` : (t.hosts ? 'All answering' : 'Not probed yet'), t.hosts_down ? 'poor' : null),
    item('Projects', num(t.projects - (s.retired || 0)), statusText),
    item('Open tasks', num(t.open_tasks), t.overdue_tasks ? `${num(t.overdue_tasks)} overdue` : 'None overdue', t.overdue_tasks ? 'watch' : null));
}

function row(p, days) {
  const href = `#/p/${encodeURIComponent(p.slug)}`;
  const down = p.hosts_down && p.hosts_down.length;
  const sub = p.primary_host || p.tagline || '';
  const next = p.next_task;
  const cell = (label, cls, ...kids) => h('td', { class: cls || null, dataset: { label } }, kids);
  return h('tr', { dataset: { href } },
    cell('Health', 'c-health', meter(p.health)),
    h('th', { scope: 'row', class: 'c-name' },
      h('a', { href, class: 'row-link', title: p.tagline || null }, p.name),
      h('span', { class: 'row-sub' }, down ? h('span', { class: 'tone-poor' }, `Down: ${p.hosts_down.join(', ')}`) : sub,
        ' ', h('span', { class: 'row-kind' }, p.kind), p.category ? h('span', { class: 'row-kind row-family' }, p.category) : null)),
    cell('Status', 'c-status', statusChip(p.status)),
    cell('Priority', 'num c-pri', String(p.priority)),
    cell('Visitors 7d', 'num', p.measured === false && p.visitors_7d == null ? h('span', { class: 'muted', title: 'No visitor numbers in the last 30 days' }, 'not measured')
      : SOURCE_NOTE[p.visitors_source] ? h('span', { title: SOURCE_NOTE[p.visitors_source] }, num(p.visitors_7d), h('span', { class: 'row-sub' }, p.visitors_source === 'posthog' ? 'page views' : 'mixed sources')) : num(p.visitors_7d)),
    cell('30 days', 'c-spark', sparkline(p.visitors_series, { dates: days, label: 'visitors' })),
    cell('Week', 'num', changeCell(p.visitors_change_pct, p.traffic_days)),
    cell('Revenue 30d', 'num', p.revenue_30d ? money(p.revenue_30d) : h('span', { class: 'muted', title: p.revenue_30d == null ? 'No revenue has been recorded for this project' : null }, p.revenue_30d === 0 ? money(0) : NONE)),
    cell('Stars', 'num', p.stars == null ? h('span', { class: 'muted' }, NONE) : num(p.stars)),
    cell('Uptime 7d', 'num', uptimeCell(p.uptime_7d)),
    cell('Last push', 'c-push', p.last_push ? h('span', { title: day(p.last_push) }, ago(p.last_push)) : h('span', { class: 'muted' }, NONE)),
    cell('Next task', 'c-task', next
      ? [h('span', { class: 'task-title', title: next.title }, next.title), p.open_tasks > 1 ? h('span', { class: 'muted' }, ` +${p.open_tasks - 1}`) : null,
        p.overdue_tasks ? h('span', { class: 'tone-watch' }, ` ${num(p.overdue_tasks)} overdue`) : null]
      : h('span', { class: 'muted' }, NONE)));
}

/** A heading row for one group of the table, with what the group adds up to. */
function groupRow(name, list) {
  const sum = (get) => list.reduce((n, p) => n + (get(p) || 0), 0);
  const visitors = sum((p) => p.visitors_7d);
  const revenue = sum((p) => p.revenue_30d);
  const live = list.filter((p) => p.status === 'live').length;
  return h('tr', { class: 'group-head' }, h('th', { scope: 'colgroup', colspan: COLUMNS.length },
    h('span', { class: 'group-name' }, name),
    h('span', { class: 'group-sum' }, join([
      plural(list.length, 'project'), live !== list.length ? `${num(live)} live` : null,
      `${num(visitors)} visitors in 7 days`, revenue ? `${money(revenue)} in 30 days` : null,
    ], ' · '))));
}

export async function render(ctx) {
  ctx.title('Overview');
  const data = await api.overview();
  ctx.setTotals(data.totals, data.as_of);
  setCategories(data.categories);
  const prefs = loadPrefs();
  const projects = data.projects;

  const tbody = h('tbody');
  const countEl = h('p', { class: 'table-count', role: 'status' });
  const headRow = h('tr');
  const table = h('table', { class: 'table table-stack overview-table' }, h('thead', headRow), tbody);
  const tableWrap = h('div', { class: 'scroll-x' }, table);
  const none = h('div');

  const paintHead = () => {
    clear(headRow);
    for (const col of COLUMNS) {
      const numeric = col.numeric ? ' num' : '';
      if (col.sortable === false) { headRow.append(h('th', { scope: 'col', class: numeric.trim() || null }, col.label)); continue; }
      const active = prefs.sort === col.key;
      headRow.append(h('th', { scope: 'col', class: numeric.trim() || null, 'aria-sort': active ? (prefs.dir === 'asc' ? 'ascending' : 'descending') : null },
        h('button', {
          type: 'button', class: 'th-sort', title: col.title || `Sort by ${col.label.toLowerCase()}`, dataset: { fk: `sort-${col.key}` },
          onclick: () => {
            if (prefs.sort === col.key) prefs.dir = prefs.dir === 'asc' ? 'desc' : 'asc';
            else { prefs.sort = col.key; prefs.dir = col.first; }
            savePrefs(prefs); sortPick.value = prefs.sort; paintHead(); paintRows();
            const again = headRow.querySelector(`[data-fk="sort-${col.key}"]`);
            if (again) again.focus();
          },
        }, col.label, h('span', { class: 'sort-mark', 'aria-hidden': 'true' }, active ? (prefs.dir === 'asc' ? '▲' : '▼') : ''))));
    }
  };

  const paintRows = () => {
    const q = prefs.q.trim().toLowerCase();
    const shown = projects.filter((p) => {
      if (prefs.status === 'active' ? !(p.status === 'live' || p.status === 'building')
        : prefs.status === 'current' ? p.status === 'retired'
          : prefs.status !== 'all' && p.status !== prefs.status) return false;
      if (prefs.kind !== 'all' && p.kind !== prefs.kind) return false;
      if (prefs.category !== 'all' && (p.category || NOT_FILED) !== prefs.category) return false;
      if (prefs.grade !== 'all' && p.health.grade !== prefs.grade) return false;
      if (q) {
        const hay = [p.name, p.slug, p.tagline, p.category, p.primary_host, ...(p.hosts || []), ...(p.tags || []), p.repo].join(' ').toLowerCase();
        if (!hay.includes(q)) return false;
      }
      return true;
    });
    const col = COLUMNS.find((c) => c.key === prefs.sort) || COLUMNS[3];
    shown.sort(compare(col, prefs.dir));
    const keyOf = GROUPS[prefs.group] || null;
    clear(tbody);
    if (keyOf) {
      const groups = new Map();
      for (const p of shown) { const k = keyOf(p); if (!groups.has(k)) groups.set(k, []); groups.get(k).push(p); }
      // the groups that earn most come first, then the busiest; "Not filed" always last
      const weight = (list) => [list.reduce((n, p) => n + (p.revenue_30d || 0), 0), list.reduce((n, p) => n + (p.visitors_7d || 0), 0)];
      const ordered = [...groups].sort(([a, la], [b, lb]) => {
        if ((a === NOT_FILED) !== (b === NOT_FILED)) return a === NOT_FILED ? 1 : -1;
        const [ra, va] = weight(la); const [rb, vb] = weight(lb);
        return rb - ra || vb - va || a.localeCompare(b);
      });
      for (const [name, list] of ordered) tbody.append(groupRow(name, list), ...list.map((p) => row(p, data.series_days)));
    } else {
      tbody.append(...shown.map((p) => row(p, data.series_days)));
    }
    const hidden = prefs.status === 'current' ? projects.filter((p) => p.status === 'retired').length : 0;
    countEl.textContent = (shown.length === projects.length ? `${plural(projects.length, 'project')}` : `${num(shown.length)} of ${plural(projects.length, 'project')}`)
      + (hidden ? `, ${num(hidden)} archived hidden` : '');
    tableWrap.hidden = shown.length === 0;
    clear(none);
    if (!shown.length) {
      none.append(projects.length
        ? empty('No project matches these filters', 'Loosen a filter or clear the search.', button('Clear filters', () => {
          Object.assign(prefs, { status: 'current', kind: 'all', category: 'all', grade: 'all', q: '' }); savePrefs(prefs); ctx.reload();
        }))
        : empty('No projects yet', 'Add the first one, or file what the collectors found in the inbox.', h('a', { class: 'btn', href: '#/inbox' }, 'Open the inbox')));
    }
  };

  // The whole row opens the project, without getting in the way of links, text selection or the sparkline.
  tbody.addEventListener('click', (event) => {
    if (event.target.closest('a, button, .spark') || String(window.getSelection())) return;
    const tr = event.target.closest('tr');
    if (tr && tr.dataset.href) ctx.go(tr.dataset.href);
  });

  const onFilter = (key) => (event) => { prefs[key] = event.target.value; savePrefs(prefs); paintRows(); };
  const families = [...new Set(projects.map((p) => p.category || NOT_FILED))].sort((a, b) => (a === NOT_FILED) - (b === NOT_FILED) || a.localeCompare(b));
  const search = h('input', { type: 'search', placeholder: 'Name, host or tag', value: prefs.q, oninput: onFilter('q') });
  // On a phone the table is stacked and has no column headings to press, so sorting gets its own control.
  const sortPick = select(COLUMNS.filter((c) => c.sortable !== false).map((c) => [c.key, c.title ? c.title.split(',')[0] : c.label]), prefs.sort, {
    onchange: (event) => {
      const col = COLUMNS.find((c) => c.key === event.target.value);
      prefs.sort = col.key; prefs.dir = col.first; savePrefs(prefs); paintHead(); paintRows();
    },
  });
  const filters = h('div', { class: 'filters' },
    labelled('Search', search),
    labelled('Sort by', sortPick, 'filter only-narrow'),
    labelled('Group by', select([['category', 'Family'], ['earns', 'How it earns'], ['kind', 'Kind'], ['status', 'Status'], ['none', 'No grouping']], prefs.group, { onchange: onFilter('group') })),
    labelled('Family', select([['all', 'Any family'], ...families.map((c) => [c, c])], families.includes(prefs.category) ? prefs.category : 'all', { onchange: onFilter('category') })),
    labelled('Status', select([['current', 'Everything not archived'], ['active', 'Live and building'], ...STATUS_OPTIONS, ['all', 'Everything, with archived']], prefs.status, { onchange: onFilter('status') })),
    labelled('Kind', select([['all', 'Any kind'], ...KINDS.map((k) => [k, titleCase(k)])], prefs.kind, { onchange: onFilter('kind') })),
    labelled('Health', select([['all', 'Any health'], ['good', 'Good'], ['watch', 'Watch'], ['poor', 'Poor'], ['unknown', 'Not judged']], prefs.grade, { onchange: onFilter('grade') })),
    countEl);

  paintHead();
  paintRows();

  return h('div', { class: 'page page-overview' },
    pageHead('Overview', `Traffic counted to ${day(data.as_of)}. Today is never included, because it is not finished.`, [
      button('Add a project', async () => {
        const made = await newProjectDialog();
        if (made && made.slug) ctx.go(`#/p/${encodeURIComponent(made.slug)}`);
      }, { kind: 'primary' }),
    ]),
    totalsStrip(data.totals, data.revenue),
    attention(data.attention || []),
    block('Projects', { actions: null }, filters, tableWrap, none));
}
