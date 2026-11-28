// #/p/{slug}/{tab}  One project: health, patterns, plan, growth, agent, settings.
import { projectAnalytics } from './analytics.js';
import { h, clear, join } from '../dom.js';
import { num, money, pct, change, ago, day, time, plural, titleCase, repoUrl, safeUrl, todayIso, humanise, NONE } from '../format.js';
import { md } from '../md.js';
import { chart, sparkline } from '../charts.js';
import { api } from '../api.js';
import { forgetProjects } from '../store.js';
import {
  block, meter, gradeWord, chip, select, labelled, empty, button, progress, attempt, toast, notice,
  extLink, stateMark, stateWord, fieldset, formDialog, confirmDialog, copyButton,
} from '../ui.js';
import { taskBoard, goalList, noteList, experimentTable, costTable, approvalCard, actionLog, goalValue } from '../planning.js';
import { tillChecks, tillLine } from '../tills.js';
import {
  taskDialog, goalDialog, noteDialog, experimentDialog, costDialog, actionDialog, projectFieldSpecs,
  STATUSES, STATUS_OPTIONS, AGENT_MODES,
} from '../forms.js';

const TABS = [['health', 'Health'], ['analytics', 'Analytics'], ['patterns', 'Patterns'], ['plan', 'Plan'], ['growth', 'Growth'], ['agent', 'Gaffer'], ['settings', 'Settings']];
const ui = { patternFilter: 'all', expanded: new Set(), slug: null };    // small per-visit choices that survive a reload

// ---------- header ----------

const DETAIL_WORD = {
  tagline: 'tagline', description: 'description', category: 'family', revenue_model: 'revenue model', url: 'URL', repo: 'repository',
  hosting: 'hosting', launched_on: 'launch date', north_star: 'north star', north_star_target: 'north star target', tags: 'tags',
};

function header(data, ctx) {
  const p = data.project;
  const sm = data.summary;
  const patch = (body, message) => attempt(() => api.patchProject(p.slug, body), message).then((ok) => { if (ok) { forgetProjects(); ctx.reload(); } });
  const links = [];
  const site = safeUrl(p.url);
  if (site) links.push(extLink(site));
  const repo = repoUrl(p.repo);
  if (repo) links.push(extLink(repo, p.repo.replace(/^https?:\/\/(www\.)?github\.com\//i, '')));
  else if (p.repo) links.push(h('span', { class: 'mono' }, p.repo));
  for (const hst of data.hosts) {
    if (site && site.replace(/^https?:\/\/(www\.)?/i, '').replace(/\/.*$/, '') === hst.host) continue;
    links.push(extLink(`https://${hst.host}`, hst.host));
  }
  const star = p.north_star
    ? h('div', { class: 'northstar' },
      h('span', { class: 'northstar-label' }, 'North star'),
      h('span', { class: 'mono' }, p.north_star),
      p.north_star_target != null
        ? [progress(sm.north_star_progress, 'North star progress'),
          h('span', { class: 'num' }, `${goalValue(sm.north_star_current)} of ${goalValue(p.north_star_target)}`,
            sm.north_star_progress != null ? ` (${Math.round(sm.north_star_progress * 100)}%)` : '')]
        : h('span', { class: 'num' }, sm.north_star_current == null ? 'not measured yet' : `${goalValue(sm.north_star_current)} now, no target set`))
    : h('div', { class: 'northstar northstar-none' }, h('span', { class: 'northstar-label' }, 'North star'),
      h('span', { class: 'muted' }, 'Not chosen. '), h('a', { href: `#/p/${encodeURIComponent(p.slug)}/settings` }, 'Pick the one number this project is judged on'));

  return h('header', { class: 'project-head' },
    h('nav', { class: 'crumbs', 'aria-label': 'Breadcrumb' }, h('a', { href: '#/' }, 'Overview'), h('span', { 'aria-hidden': 'true' }, ' / '), h('span', p.name)),
    h('div', { class: 'project-title' },
      h('h1', p.name),
      meter(data.health),
      chip(titleCase(p.kind)),
      p.category ? chip(p.category, 'faint', 'Family') : null,
      p.status === 'retired' ? chip('Archived', 'faint', 'Kept with its history. Not probed, not audited, not worked on by Gaffer.') : null,
      (p.tags || []).map((t) => chip(t, 'faint'))),
    p.tagline ? h('p', { class: 'page-sub' }, p.tagline) : null,
    (data.details_missing || []).length && p.status !== 'retired' ? h('p', { class: 'meta details-missing' },
      `Still to fill in: ${data.details_missing.map((f) => DETAIL_WORD[f] || f).join(', ')}. `,
      p.agent_mode === 'off' ? null : 'Gaffer fills these in on its runs, or ', h('a', { href: `#/p/${encodeURIComponent(p.slug)}/settings` }, p.agent_mode === 'off' ? 'Fill them in' : 'do it now')) : null,
    (data.filled_by_agent || []).length ? h('p', { class: 'meta' }, `Filled in by Gaffer: ${data.filled_by_agent.map((f) => DETAIL_WORD[f] || f).join(', ')}. Edit any of them and it becomes yours.`) : null,
    p.description ? h('details', { class: 'about' }, h('summary', 'About this project'), md(p.description)) : null,
    links.length || p.hosting ? h('p', { class: 'project-links' }, join(links, '  '), p.hosting ? h('span', { class: 'meta' }, `hosted on ${p.hosting}`) : null) : null,
    h('div', { class: 'project-controls' },
      labelled('Status', select(STATUS_OPTIONS, p.status, { dataset: { fk: 'p-status' }, onchange: (e) => patch({ status: e.target.value }, `Status is now ${e.target.value === 'retired' ? 'archived' : e.target.value}`) })),
      labelled('Priority', select([1, 2, 3, 4, 5].map((n) => [n, n === 1 ? '1 (top)' : String(n)]), p.priority, { dataset: { fk: 'p-priority' }, onchange: (e) => patch({ priority: Number(e.target.value) }, `Priority is now ${e.target.value}`) })),
      labelled('Gaffer', select(AGENT_MODES.map(([v]) => [v, titleCase(v)]), p.agent_mode, { dataset: { fk: 'p-agent' }, onchange: (e) => patch({ agent_mode: e.target.value }, `Gaffer is now on "${e.target.value}" here`) })),
      p.status === 'retired'
        ? button('Restore', () => patch({ status: 'paused' }, `${p.name} is back, as paused`), { small: true, fk: 'p-archive', title: 'Bring it back as a paused project' })
        : button('Archive', () => patch({ status: 'retired' }, `${p.name} is archived`), { small: true, fk: 'p-archive', title: 'Keep it and its history, but take it out of the everyday views. Its hosts stop being probed and Gaffer leaves it alone.' }),
      star));
}

function tabsNav(slug, active, data) {
  const counts = {
    patterns: (() => { const a = data.patterns.filter((x) => x.state !== 'na'); return `${a.filter((x) => x.state === 'yes').length}/${a.length}`; })(),
    plan: data.tasks.filter((t) => t.lane !== 'done').length || null,
    growth: data.experiments.filter((x) => x.status === 'idea' || x.status === 'running').length || null,
    agent: data.actions.filter((a) => a.status === 'proposed' && a.risk === 'approval').length || null,
  };
  return h('nav', { class: 'tabs', 'aria-label': 'Project sections' }, TABS.map(([id, label]) => h('a', {
    href: `#/p/${encodeURIComponent(slug)}/${id}`, class: 'tab', 'aria-current': id === active ? 'page' : null, dataset: { fk: `tab-${id}` },
  }, label, counts[id] != null ? h('span', { class: 'count num' }, String(counts[id])) : null)));
}

// ---------- Health ----------

const METRIC_SPECS = {
  revenue_gbp: { title: 'Revenue', kind: 'bar', format: money },
  stars: { title: 'Stars', zero: false },
  forks: { title: 'Forks', zero: false },
  open_issues: { title: 'Open issues' },
  commits: { title: 'Commits', note: 'Commits in the trailing 7 days, sampled at each sync from the Mac.' },
  commits_30d: { title: 'Commits, trailing 30 days' },
  uptime_pct: { title: 'Uptime', zero: false, max: 100, format: (v) => pct(v, 1) },
  response_ms: { title: 'Response time', format: (v) => `${num(v)} ms` },
  errors: { title: 'Errors' },
  calls: { title: 'API calls' },
  callers: { title: 'API callers' },
};
const METRIC_ORDER = ['revenue_gbp', 'stars', 'uptime_pct', 'response_ms', 'commits', 'calls', 'callers', 'errors', 'forks', 'open_issues'];

// What to do about an empty visitors chart depends on why it is empty.
function noVisitorsAdvice(data) {
  const analytics = (data.patterns.find((p) => p.key === 'analytics') || {});
  if (analytics.state === 'na') return 'This project is marked as not measured (Analytics is n/a on the Patterns tab).';
  if (analytics.state === 'yes' && /google/i.test(analytics.evidence || '') && !/a\.js|posthog/i.test(analytics.evidence || '')) {
    return 'The site uses Google Analytics, which cannot be read here. Add the shared analytics loader beside it to see numbers.';
  }
  if (analytics.state === 'yes') return 'Analytics is on the page but no numbers have arrived. Sites without daily stats files are only counted through PostHog: check that PostHog is connected on the Sources page.';
  return 'No visitor numbers in this period. Add the shared analytics loader to the site; the numbers then arrive through PostHog (see the Sources page).';
}

function chartsFor(metrics, data) {
  const { dates, series, sources = {} } = metrics;
  const from = (key) => (sources[key] ? `Source: ${sources[key]}.` : null);
  const asOf = metrics.as_of ? `Up to ${day(metrics.as_of)}, the last complete day.` : null;
  const byPostHog = sources.visitors === 'posthog' ? 'PostHog gives every page view a new id, so its visitors are page views, not people.' : null;
  // A project with no host has no site to count: no chart, rather than advice that cannot apply.
  const out = data.hosts.length ? [chart({
    title: 'Visitors and views', dates,
    series: [{ name: 'Visitors', values: series.visitors || [], key: 'a' }, { name: 'Views', values: series.views || [], key: 'b' }],
    note: join([from('visitors'), byPostHog, asOf], ' ').join('') || null, height: 200,
    empty: noVisitorsAdvice(data),
  })] : [];
  const rest = Object.keys(series).filter((k) => k !== 'visitors' && k !== 'views')
    .sort((a, b) => ((METRIC_ORDER.indexOf(a) + 1) || 99) - ((METRIC_ORDER.indexOf(b) + 1) || 99) || a.localeCompare(b));
  const small = rest.map((key) => {
    const spec = METRIC_SPECS[key] || { title: titleCase(key), zero: !(Math.min(...series[key].filter((v) => v != null)) > 0) };
    return chart({
      title: spec.title, dates, series: [{ name: spec.title, values: series[key], key: 'a' }],
      kind: spec.kind || 'line', format: spec.format || num, zero: spec.zero, max: spec.max, height: 150,
      note: join([spec.note, from(key)], ' ').join('') || null,
    });
  });
  return h('div', { class: 'charts' }, out, small.length ? h('div', { class: 'charts-grid' }, small) : null);
}

function hostTable(data) {
  if (!data.hosts.length) {
    return empty('No hosts yet', 'Add the site\'s host in Settings to get uptime, response time, certificate checks and the pattern audit.',
      h('a', { class: 'btn', href: `#/p/${encodeURIComponent(data.project.slug)}/settings` }, 'Add a host'));
  }
  const perHost = (data.metrics && data.metrics.hosts) || {};
  const dates = data.metrics.dates || [];
  return h('div', { class: 'scroll-x' }, h('table', { class: 'table table-stack' },
    h('thead', h('tr', ['Host', 'State'].map((t) => h('th', { scope: 'col' }, t)), h('th', { class: 'num', scope: 'col' }, 'Response'),
      h('th', { class: 'num', scope: 'col' }, 'Certificate'), h('th', { scope: 'col' }, 'Checked'), h('th', { scope: 'col' }, 'Visitors, 30 days'))),
    h('tbody', data.hosts.map((hst) => {
      const st = hst.status;
      const state = !hst.probe ? h('span', { class: 'state state-na' }, h('span', { class: 'state-glyph', 'aria-hidden': 'true' }, '–'), 'Not probed')
        : !st ? h('span', { class: 'state state-unknown' }, h('span', { class: 'state-glyph', 'aria-hidden': 'true' }, '?'), 'Not checked yet')
          : st.ok ? h('span', { class: 'state state-yes' }, h('span', { class: 'state-glyph', 'aria-hidden': 'true' }, '●'), `Up${st.status_code ? ` (${st.status_code})` : ''}`)
            : h('span', { class: 'state state-no' }, h('span', { class: 'state-glyph', 'aria-hidden': 'true' }, '✕'), 'Down');
      const visitors = (perHost[hst.host] && perHost[hst.host].visitors) || [];
      return h('tr', null,
        h('th', { scope: 'row', class: 'c-name' }, extLink(`https://${hst.host}`, hst.host), hst.is_primary ? h('span', { class: 'row-sub' }, 'primary') : null),
        h('td', { dataset: { label: 'State' } }, state, st && !st.ok ? h('span', { class: 'row-sub tone-poor' }, join([humanise(st.error), st.down_since ? `down since ${time(st.down_since)}` : null], '; ')) : null),
        h('td', { class: 'num', dataset: { label: 'Response' } }, st && st.ms != null ? `${num(st.ms)} ms` : h('span', { class: 'muted' }, NONE)),
        h('td', { class: 'num', dataset: { label: 'Certificate' } }, st && st.cert_days != null
          ? h('span', { class: st.cert_days < 7 ? 'tone-poor' : st.cert_days < 14 ? 'tone-watch' : null }, st.cert_days < 0 ? 'expired' : st.cert_days === 0 ? 'expires today' : `${plural(st.cert_days, 'day')} left`) : h('span', { class: 'muted' }, NONE)),
        h('td', { dataset: { label: 'Checked' } }, st ? h('span', { title: time(st.checked_at) }, ago(st.checked_at)) : h('span', { class: 'muted' }, NONE)),
        h('td', { class: 'c-spark', dataset: { label: 'Visitors, 30 days' } }, sparkline(visitors.slice(-30), { dates: dates.slice(-30), label: 'visitors', focusable: true })));
    }))));
}

function healthBreakdown(health) {
  const parts = health.components || [];
  return h('div', { class: 'scroll-x' }, h('table', { class: 'table table-stack' },
    h('thead', h('tr', h('th', { scope: 'col' }, 'What is judged'), h('th', { class: 'num', scope: 'col' }, 'Points'), h('th', { scope: 'col' }, 'Score'), h('th', { scope: 'col' }, 'Why'))),
    h('tbody', parts.map((c) => h('tr', null,
      h('th', { scope: 'row', class: 'c-name' }, c.label),
      h('td', { class: 'num', dataset: { label: 'Points' } }, c.score == null ? h('span', { class: 'muted' }, `${NONE} of ${c.weight}`) : `${num(Math.round(c.points * 10) / 10)} of ${c.weight}`),
      h('td', { dataset: { label: 'Score' } }, c.score == null ? h('span', { class: 'muted' }, 'not judged') : progress(c.score, `${c.label}: ${Math.round(c.score * 100)}%`)),
      h('td', { dataset: { label: 'Why' } }, c.reason || h('span', { class: 'muted' }, c.score == null ? 'Nothing to judge yet' : 'Fine')))))));
}

function topLists(top) {
  const hosts = Object.keys(top || {});
  if (!hosts.length) return null;
  const list = (title, rows, nameKey, valueKey) => h('div', { class: 'toplist' }, h('h3', title),
    rows && rows.length ? h('table', { class: 'table table-compact' }, h('tbody', rows.map((r) => h('tr', null, h('td', { class: 'mono cut' }, r[nameKey] || '(direct)'), h('td', { class: 'num' }, num(r[valueKey]))))))
      : h('p', { class: 'muted' }, 'Nothing recorded.'));
  return block('Top pages and referrers', { note: 'Last 30 days, from PostHog.' }, hosts.map((host) => h('div', { class: 'toplists' },
    hosts.length > 1 ? h('p', { class: 'mono toplists-host' }, host) : null,
    list('Pages by views', top[host].pages, 'path', 'views'), list('Referrers by visitors', top[host].referrers, 'referrer', 'visitors'))));
}

function healthTab(data, ctx) {
  const sm = data.summary; const hl = data.health; const slug = data.project.slug;
  const stat = (label, value, extra) => h('div', { class: 'ledger-item' }, h('dt', label), h('dd', h('span', { class: 'ledger-value num' }, value), extra && extra.length !== 0 ? h('span', { class: 'ledger-extra' }, extra) : null));
  const strip = h('dl', { class: 'ledger ledger-small' },
    stat(sm.visitors_source === 'posthog' ? 'Page views, 7 days' : 'Visitors, 7 days', num(sm.visitors_7d), sm.visitors_change_pct == null
      ? (sm.measured === false ? 'not measured' : sm.traffic_days && !sm.traffic_days.comparable ? `not compared: ${sm.traffic_days.week} of 7 days this week, ${sm.traffic_days.previous_week} of 7 the week before` : null)
      : `${change(sm.visitors_change_pct)} on the week before`),
    stat(sm.visitors_source === 'posthog' ? 'Page views, 30 days' : 'Visitors, 30 days', num(sm.visitors_30d),
      sm.visitors_source === 'posthog' ? 'counted by PostHog' : sm.views_30d != null ? `${num(sm.views_30d)} views` : null),
    stat('Revenue, 30 days', money(sm.revenue_30d), join([sm.revenue_30d == null ? 'none recorded' : null, sm.monthly_cost ? `${money(sm.monthly_cost)} a month in costs` : null], ', ')),
    stat('Stars', num(sm.stars)),
    stat('Uptime, 7 days', sm.uptime_7d == null ? NONE : pct(sm.uptime_7d, 2), sm.response_ms != null ? `${num(sm.response_ms)} ms response` : null),
    stat('Last push', sm.last_push ? ago(sm.last_push) : NONE, sm.last_push ? day(sm.last_push) : null));

  const chartsEl = h('div');
  let days = 90;
  const ranges = h('div', { class: 'segmented', role: 'group', 'aria-label': 'Period' });
  const paintRanges = () => {
    clear(ranges).append(...[30, 90, 365].map((n) => h('button', {
      type: 'button', class: 'seg', 'aria-pressed': String(n === days), onclick: async (event) => {
        const btn = event.currentTarget;
        btn.disabled = true;
        try {
          const m = await api.metrics(slug, n);
          days = n; paintRanges(); clear(chartsEl).append(chartsFor(m, data));
        } catch (error) { notice(`Could not load ${n} days: ${error.message}`); btn.disabled = false; }
      },
    }, `${n} days`)));
  };
  paintRanges();
  chartsEl.append(chartsFor(data.metrics, data));

  return h('div', { class: 'tab-body' },
    strip,
    block('Health score', { note: hl.score == null ? 'Nothing to judge yet.' : `${hl.score} of 100, ${gradeWord(hl.grade)}.` },
      hl.reasons && hl.reasons.length ? h('ul', { class: 'reasons' }, hl.reasons.map((r) => h('li', r))) : h('p', { class: 'muted' }, hl.score == null ? 'Add a host or a repository and this project will be scored.' : 'Nothing is pulling the score down.'),
      h('details', { class: 'breakdown' }, h('summary', 'How the score is made up'), healthBreakdown(hl))),
    block('Hosts', { count: data.hosts.length }, hostTable(data)),
    data.till ? block('Till', { note: `${data.till.name}, ${data.till.price}: the payment path, walked once a day without paying.`,
      actions: [h('a', { href: '#/tills', class: 'btn btn-small' }, 'Every till')] },
    tillLine(data.till), tillChecks(data.till)) : null,
    block('Numbers', { actions: ranges }, chartsEl),
    topLists(data.top));
}

// ---------- Patterns ----------

function patternRow(p, slug, ctx) {
  const evidence = h('input', { type: 'text', value: p.evidence || '', 'aria-label': `Evidence for ${p.label}`, placeholder: 'What was seen, or a URL' });
  const note = h('textarea', { rows: 2, 'aria-label': `Note for ${p.label}`, placeholder: 'Note (Markdown)' });
  note.value = p.note || '';
  const save = (body, message) => attempt(() => api.patchPattern(slug, p.key, body), message).then((ok) => ok && ctx.reload());
  const choices = [['yes', 'Yes'], ['no', 'No'], ['doing', 'Doing'], ['na', 'n/a'], ['', p.auto ? 'Use the audit' : 'Clear']];
  const evidenceLink = safeUrl(p.evidence);
  return h('li', { class: `pattern pattern-${p.state}` },
    h('details', { class: 'pattern-details' },
      h('summary', { dataset: { fk: `pat-${p.key}` } },
        stateMark(p.state),
        h('span', { class: 'pattern-label' }, p.label),
        h('span', { class: 'card-meta' },
          p.manual_state ? chip('set by hand', 'faint') : (p.auto ? chip('audited', 'faint', p.checked_at ? `Checked ${time(p.checked_at)}` : 'Not audited yet') : null),
          p.evidence ? h('span', { class: 'meta cut' }, p.evidence) : null)),
      h('div', { class: 'pattern-body' },
        p.why ? [h('p', { class: 'mini-label' }, 'Why it matters'), md(p.why)] : null,
        p.how ? [h('p', { class: 'mini-label' }, 'How to do it'), md(p.how)] : null,
        p.auto ? h('p', { class: 'meta' }, `The audit says: ${stateWord(p.auto_state)}${p.checked_at ? `, checked ${ago(p.checked_at)}` : ', not checked yet'}.`) : h('p', { class: 'meta' }, 'Nothing checks this automatically: set it by hand.'),
        evidenceLink ? h('p', null, extLink(evidenceLink, 'Open the evidence')) : null,
        p.note ? md(p.note) : null,
        h('div', { class: 'pattern-edit' },
          h('div', { class: 'segmented', role: 'group', 'aria-label': `State of ${p.label}` }, choices.map(([value, label]) => h('button', {
            type: 'button', class: 'seg', 'aria-pressed': String(p.manual_state === value), dataset: { fk: `pat-${p.key}-${value || 'auto'}` },
            onclick: () => save({ manual_state: value }, value ? `${p.label}: ${label}` : `${p.label}: handed back`),
          }, label))),
          evidence, note,
          button('Save evidence and note', () => save({ evidence: evidence.value.trim(), note: note.value }, `Saved ${p.label}`), { small: true })))));
}

function patternsTab(data, ctx) {
  const slug = data.project.slug;
  const applicable = data.patterns.filter((p) => p.state !== 'na');
  const have = applicable.filter((p) => p.state === 'yes').length;
  const filter = ui.patternFilter;
  const shown = data.patterns.filter((p) => (filter === 'gaps' ? (p.state === 'no' || p.state === 'unknown' || p.state === 'doing') : filter === 'all' ? p.state !== 'na' : true));
  const groups = [];
  for (const p of shown) {
    let g = groups.find((x) => x.name === p.group);
    if (!g) { g = { name: p.group, items: [] }; groups.push(g); }
    g.items.push(p);
  }
  const pick = select([['all', 'Everything that applies'], ['gaps', 'Only the gaps'], ['every', 'Including n/a']], filter, {
    'aria-label': 'Which patterns to show', dataset: { fk: 'pat-filter' }, onchange: (e) => { ui.patternFilter = e.target.value; ctx.reload(); },
  });
  return h('div', { class: 'tab-body' },
    block('Shared patterns', { note: `${num(have)} of ${num(applicable.length)} in place for a ${titleCase(data.project.kind).toLowerCase()} project. Open one to see why it matters, how to do it, and to set it.`, actions: [pick, h('a', { class: 'btn btn-small', href: '#/patterns' }, 'Open the grid')] },
      groups.length ? groups.map((g) => h('div', { class: 'pattern-group' },
        h('h3', g.name, h('span', { class: 'count num' }, `${g.items.filter((p) => p.state === 'yes').length}/${g.items.filter((p) => p.state !== 'na').length}`)),
        h('ul', { class: 'pattern-list' }, g.items.map((p) => patternRow(p, slug, ctx)))))
        : empty(filter === 'gaps' ? 'No gaps' : 'No patterns apply', filter === 'gaps' ? 'Every pattern that applies to this project is in place.' : 'Nothing in the catalogue applies to this kind of project.')));
}

// ---------- Plan ----------

function planTab(data, ctx) {
  const slug = data.project.slug;
  const today = todayIso();
  const common = { lock: slug, showProject: false, onChange: ctx.reload, today };
  return h('div', { class: 'tab-body' },
    block('Goals', { count: data.goals.filter((g) => g.status === 'open').length, actions: button('Add a goal', async () => { if (await goalDialog({ lock: slug })) ctx.reload(); }, { small: true }) },
      goalList(data.goals, common)),
    block('Tasks', { count: data.tasks.filter((t) => t.lane !== 'done').length, actions: button('Add a task', async () => { if (await taskDialog({ lock: slug })) ctx.reload(); }, { small: true }) },
      taskBoard(data.tasks, { ...common, expanded: ui.expanded, onExpand: (lane) => { ui.expanded.add(lane); ctx.reload(); } })),
    block('Notes and decisions', { count: data.notes.length, actions: [
      button('Add a note', async () => { if (await noteDialog({ lock: slug })) ctx.reload(); }, { small: true }),
      button('Record a decision', async () => { if (await noteDialog({ lock: slug, defaults: { kind: 'decision' } })) ctx.reload(); }, { small: true }),
    ] }, noteList(data.notes, common)));
}

// ---------- Growth ----------

function growthTab(data, ctx) {
  const slug = data.project.slug;
  const common = { lock: slug, showProject: false, onChange: ctx.reload };
  const byScore = (a, b) => b.score - a.score;
  const running = data.experiments.filter((x) => x.status === 'running');
  const ideas = data.experiments.filter((x) => x.status === 'idea').sort(byScore);
  const closed = data.experiments.filter((x) => x.status === 'done' || x.status === 'dropped');
  const pb = data.playbook;
  const taskTitles = new Set(data.tasks.map((t) => t.title));
  return h('div', { class: 'tab-body' },
    block('Running experiments', { count: running.length },
      experimentTable(running, { ...common, emptyText: ['Nothing is running', 'Start the best idea below. One experiment at a time gives the clearest answer.'] })),
    block('Ideas', { count: ideas.length, note: 'Ranked by impact x confidence x ease.', actions: button('Add an idea', async () => { if (await experimentDialog({ lock: slug })) ctx.reload(); }, { small: true }) },
      experimentTable(ideas, { ...common, noun: 'Idea', emptyText: ['No ideas yet', 'Add one with a hypothesis and three scores from 1 to 10. The playbook below is a good place to find some.'] })),
    closed.length ? block('Finished and dropped', { count: closed.length }, experimentTable(closed, common)) : null,
    block(pb ? pb.title : 'Playbook', { note: pb ? 'The usual order of work for this kind of project.' : null },
      pb && pb.steps && pb.steps.length
        ? h('ol', { class: 'playbook' }, pb.steps.map((step, i) => h('li', null,
          h('div', { class: 'playbook-step' },
            h('span', { class: 'playbook-title' }, step.title), step.channel ? chip(titleCase(step.channel)) : null,
            taskTitles.has(step.title) ? h('span', { class: 'meta' }, 'on the plan')
              : button('Add as a task', async () => {
                if (await attempt(() => api.create('tasks', { project: slug, title: step.title, detail: step.detail || '', kind: 'growth', lane: 'next' }), 'Added to Next')) ctx.reload();
              }, { small: true, ariaLabel: `Add step ${i + 1} as a task: ${step.title}` })),
          step.detail ? md(step.detail, 'md md-quiet') : null)))
        : empty('No playbook for this kind of project', `seed/playbooks.json has no playbook for "${data.project.kind}".`)));
}

// ---------- Agent ----------

function agentTab(data, ctx) {
  const p = data.project; const slug = p.slug;
  const common = { lock: slug, showProject: false, onChange: () => { ctx.refreshBadges(); ctx.reload(); } };
  const waiting = data.actions.filter((a) => a.status === 'proposed' && a.risk === 'approval');
  const approved = data.actions.filter((a) => a.status === 'approved');
  const modeText = {
    auto: 'Gaffer may act on its own here. Only posts or emails in your name, and anything that costs money, wait for your approval.',
    propose: 'Gaffer only proposes here: every action waits for your approval.',
    off: 'Gaffer is switched off for this project. It cannot log or do anything here.',
  }[p.agent_mode];
  return h('div', { class: 'tab-body' },
    h('p', { class: `callout${p.agent_mode === 'off' ? ' callout-quiet' : ''}` }, h('strong', `Gaffer's mode: ${p.agent_mode}. `), modeText, ' Change it with the Gaffer control above.'),
    waiting.length ? block('Waiting for your approval', { count: waiting.length }, waiting.map((a) => approvalCard(a, common))) : null,
    approved.length ? block('Approved, not done yet', { count: approved.length }, actionLog(approved, common)) : null,
    block('Activity', { count: data.actions.length, note: data.actions.length >= 100 ? 'The latest 100. The Gaffer page has the full log.' : null,
      actions: button('Log an action', async () => { if (await actionDialog({ lock: slug })) common.onChange(); }, { small: true }) },
    actionLog(data.actions, { ...common, emptyText: ['Nothing logged for this project', 'When Gaffer works on it, each action appears here. You can also log something you did yourself.'] })));
}

// ---------- Settings ----------

function settingsTab(data, ctx) {
  const p = data.project; const slug = p.slug;
  const today = todayIso();

  // project fields
  const set = fieldset(projectFieldSpecs(), p);
  const problem = h('p', { class: 'form-error', role: 'alert' });
  const saveBtn = h('button', { type: 'submit', class: 'btn btn-primary' }, 'Save changes');
  const form = h('form', { class: 'form' }, set.el, problem, h('div', { class: 'form-actions' }, saveBtn));
  form.addEventListener('submit', async (event) => {
    event.preventDefault();
    const changed = set.changed();
    problem.textContent = '';
    set.clearErrors();
    if (!Object.keys(changed).length) { toast('Nothing changed'); return; }
    saveBtn.disabled = true;
    try {
      await api.patchProject(slug, changed);
      forgetProjects();
      toast('Saved the project');
      ctx.reload();
    } catch (error) {
      set.showErrors(error);
      problem.textContent = error.message;
      toast(error.message, 'error');
    } finally { saveBtn.disabled = false; }
  });

  // hosts
  const hostInput = h('input', { type: 'text', placeholder: 'example.com or a URL', 'aria-label': 'New host', maxlength: 300, dataset: { fk: 'host-new' } });
  const probeBox = h('input', { type: 'checkbox', checked: true });
  const hostForm = h('form', { class: 'inline-form' }, hostInput, h('label', { class: 'check' }, probeBox, ' Probe it'), h('button', { type: 'submit', class: 'btn' }, 'Add host'));
  hostForm.addEventListener('submit', async (event) => {
    event.preventDefault();
    if (!hostInput.value.trim()) { hostInput.focus(); return; }
    const made = await attempt(() => api.addHost(slug, { host: hostInput.value.trim(), probe: probeBox.checked }), (r) => `Added ${r.host}`);
    if (made) { forgetProjects(); ctx.reload(); }
  });
  const hostRows = data.hosts.map((hst) => h('tr', null,
    h('th', { scope: 'row', class: 'c-name mono' }, hst.host),
    h('td', { dataset: { label: 'Primary' } }, hst.is_primary ? chip('primary', 'solid')
      : button('Make primary', async () => { if (await attempt(() => api.patchHost(hst.id, { is_primary: true }), `${hst.host} is now the primary host`)) { forgetProjects(); ctx.reload(); } }, { small: true, ariaLabel: `Make ${hst.host} the primary host` })),
    h('td', { dataset: { label: 'Probe' } }, h('label', { class: 'check' }, h('input', {
      type: 'checkbox', checked: hst.probe, dataset: { fk: `probe-${hst.id}` },
      onchange: async (e) => { await attempt(() => api.patchHost(hst.id, { probe: e.target.checked }), e.target.checked ? `${hst.host} will be probed` : `${hst.host} will not be probed`); ctx.reload(); },
    }), ' Uptime checks and audit')),
    h('td', { class: 'c-actions', dataset: { label: 'Actions' } }, button('Remove', async () => {
      const sure = await confirmDialog({ title: `Remove ${hst.host}?`, message: 'Its stored daily numbers stay, but they stop counting towards this project. If it was the primary host, another one is promoted.', confirmLabel: 'Remove host' });
      if (sure && await attempt(() => api.deleteHost(hst.id), `Removed ${hst.host}`)) { forgetProjects(); ctx.reload(); }
    }, { small: true, kind: 'quiet', ariaLabel: `Remove ${hst.host}` }))));

  // manual metric
  const metricNames = Object.keys(data.metrics.series || {}).filter((k) => !['visitors', 'views', 'errors', 'callers', 'calls', 'uptime_pct', 'response_ms'].includes(k));
  const mSet = fieldset([
    { name: 'metric', label: 'Metric', required: true, list: 'metric-names', placeholder: 'subscribers', help: 'Lowercase letters, digits and underscores. The per-host numbers (visitors, views, uptime...) cannot be typed in.' },
    { name: 'value', label: 'Value', type: 'number', required: true },
    { name: 'day', label: 'Day', type: 'date', help: 'The same metric and day again replaces the value' },
  ], { day: today });
  const mProblem = h('p', { class: 'form-error', role: 'alert' });
  const mForm = h('form', { class: 'form' }, mSet.el, mProblem, h('div', { class: 'form-actions' }, h('button', { type: 'submit', class: 'btn' }, 'Record the number')));
  mForm.addEventListener('submit', async (event) => {
    event.preventDefault();
    mProblem.textContent = '';
    mSet.clearErrors();
    const v = mSet.read();
    if (v.value == null) { mProblem.textContent = 'Type a value.'; return; }
    try {
      const saved = await api.addMetric(slug, { metric: v.metric, value: v.value, ...(v.day ? { day: v.day } : {}) });
      toast(`Recorded ${saved.metric} = ${num(saved.value)} for ${day(saved.day)}`);
      ctx.reload();
    } catch (error) {
      mSet.showErrors(error);
      mProblem.textContent = error.message;
      toast(error.message, 'error');
    }
  });

  const removeProject = button('Delete this project', async () => {
    const typed = await formDialog({
      title: `Delete ${p.name}?`, submitLabel: 'Delete the project',
      intro: 'This deletes the project and everything under it: hosts, goals, tasks, notes, experiments, costs, patterns, agent actions and its own metrics. Inbox items filed under it go back to new. It cannot be undone.',
      fields: [{ name: 'confirm', label: `Type the slug "${slug}" to confirm`, required: true, wide: true }],
      onSubmit: async (read) => {
        if (read.confirm !== slug) throw new Error(`That is not the slug. Type ${slug} exactly.`);
        await api.deleteProject(slug);
        return true;
      },
    });
    if (typed) { forgetProjects(); toast(`Deleted ${p.name}`); ctx.go('#/'); }
  }, { kind: 'danger' });

  return h('div', { class: 'tab-body' },
    block('Project', { note: `Slug ${slug} (cannot be changed). Added ${day(p.created_at)}, last changed ${ago(p.updated_at)}.` }, form),
    block('Hosts', { count: data.hosts.length, note: 'A project\'s traffic is the sum over its hosts.' },
      data.hosts.length ? h('div', { class: 'scroll-x' }, h('table', { class: 'table table-stack' },
        h('thead', h('tr', h('th', { scope: 'col' }, 'Host'), h('th', { scope: 'col' }, 'Primary'), h('th', { scope: 'col' }, 'Probe'), h('th', { scope: 'col' }, h('span', { class: 'sr' }, 'Actions')))),
        h('tbody', hostRows))) : empty('No hosts', 'Add the host the site answers on. The first one becomes the primary host.'),
      hostForm),
    block('Costs', { count: data.costs.length, actions: button('Add a cost', async () => { if (await costDialog({ lock: slug })) ctx.reload(); }, { small: true }) },
      costTable(data.costs, { lock: slug, showProject: false, onChange: ctx.reload, today })),
    block('Record a number by hand', { note: metricNames.length ? `Already tracked here: ${metricNames.join(', ')}.` : 'For numbers no collector can see, such as subscribers or monthly recurring revenue. Each becomes a chart on the Health tab.' }, mForm),
    block('Local path', null, p.local_path ? h('p', { class: 'copy-line' }, h('code', p.local_path), copyButton(p.local_path)) : h('p', { class: 'muted' }, 'No path on the Mac recorded.')),
    block('Delete', { class: 'block-danger' }, h('p', 'Deleting removes the project and everything under it. The seed will not re-create it.'), removeProject));
}

const RENDER = { health: healthTab, analytics: projectAnalytics, patterns: patternsTab, plan: planTab, growth: growthTab, agent: agentTab, settings: settingsTab };

export async function render(ctx) {
  const [slug, tabParam] = ctx.params;
  const tab = RENDER[tabParam] ? tabParam : 'health';
  const data = await api.project(slug);
  if (ui.slug !== slug) { ui.slug = slug; ui.expanded = new Set(); ui.patternFilter = 'all'; }
  ctx.title(`${data.project.name}, ${tab}`);
  return h('div', { class: 'page page-project' }, header(data, ctx), tabsNav(slug, tab, data), RENDER[tab](data, ctx));
}
