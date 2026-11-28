// #/analytics  Where page views come from, where they land, what people search for, and which sites convert.
// Also exports projectAnalytics(data, ctx): the same breakdowns for one project, for a tab on the project page.
import { h } from '../dom.js';
import { num, num1, money, pct, change, day, time, ago, plural, NONE } from '../format.js';
import { chart } from '../charts.js';
import { api } from '../api.js';
import { pageHead, block, empty, button, chip, projectLink, loadInto, toast, notice } from '../ui.js';

const prefs = { allFindings: false, allSites: false };
const FINDINGS_SHOWN = 12;
const SITES_SHOWN = 25;

const FINDING_WORD = {
  search_drop: 'Search falling', search_rise: 'Search rising', low_click_rate: 'Low click rate', near_miss: 'Nearly ranking',
  earning_nothing: 'No revenue', no_way_to_earn: 'No way to earn', revenue_rate: 'Revenue per 1,000',
  one_channel: 'One channel', mostly_direct: 'Unknown sources', one_page: 'One page', no_search: 'No search traffic',
  ai: 'AI assistants', conversion: 'Conversion', channel_move: 'Channel moved', short_visits: 'Short visits', second_country: 'Second country',
};
const FINDING_TONE = { search_drop: 'poor', earning_nothing: 'watch', no_way_to_earn: 'watch', low_click_rate: 'watch', search_rise: 'good', conversion: 'good', revenue_rate: 'good' };
const CHANNEL_HELP = {
  search: 'Google, Bing, DuckDuckGo, Yahoo and other search results.',
  social: 'LinkedIn, Reddit, Hacker News, Facebook, WhatsApp and the like.',
  ai: 'ChatGPT, Perplexity, Claude, Gemini, Copilot.',
  referral: 'Any other site, and tagged links that name none of the above.',
  direct: 'No referrer: typed addresses, bookmarks, apps and messages.',
  internal: 'Page views that came from one of your own tracked sites, the same site included. Not counted as arrivals.',
};

// ---------- small pieces ----------

let regions = null;
try { regions = new Intl.DisplayNames(['en-GB'], { type: 'region' }); } catch (error) { regions = null; }

function country(code) {
  if (!code || code === '??') return 'Not placed';
  try { return (regions && regions.of(code)) || code; } catch (error) { return code; }
}

const unmeasured = (text = 'not measured') => h('span', { class: 'muted' }, text);
const share = (v) => (v == null ? NONE : pct(v, 1));
const span = (w) => (w && w.from ? `${day(w.from)} to ${day(w.to)}` : '');
const seconds = (v) => (v == null ? NONE : v >= 90 ? `${num1(v / 60)} min` : `${num1(v)} s`);
const position = (v) => (v == null ? NONE : num1(v));
const tabLink = (slug, name) => projectLink(slug, name, 'analytics');

/** One thin bar, drawn from zero. Its number always stands beside it, so the bar itself is decoration. */
function bar(value, max) {
  const width = max > 0 && value > 0 ? Math.max(1.5, (value / max) * 100) : 0;
  return h('span', { class: 'an-bar', 'aria-hidden': 'true' }, h('span', { class: 'an-bar-fill', style: `width:${width.toFixed(1)}%` }));
}

function stat(label, value, extra) {
  return h('div', { class: 'ledger-item' }, h('dt', label),
    h('dd', h('span', { class: 'ledger-value num' }, value), extra ? h('span', { class: 'ledger-extra' }, extra) : null));
}

/**
 * A ranked table with a bar per row. cols: [{head, cell(row), num}] come after the name, bar and value.
 * opts: {nameHead, valueHead, name(row), value(row), cols, compact, emptyText}
 */
function ranked(rows, opts) {
  if (!rows || !rows.length) return h('p', { class: 'muted' }, opts.emptyText || 'Nothing recorded.');
  const top = Math.max(...rows.map((r) => opts.value(r) || 0), 1);
  const cols = opts.cols || [];
  return h('div', { class: 'scroll-x' }, h('table', { class: `table an-ranked${opts.compact ? ' table-compact' : ' table-stack'}` },
    h('thead', h('tr', h('th', { scope: 'col' }, opts.nameHead), h('th', { scope: 'col' }, h('span', { class: 'sr' }, 'Bar')),
      h('th', { class: 'num', scope: 'col' }, opts.valueHead), cols.map((c) => h('th', { class: c.num ? 'num' : null, scope: 'col' }, c.head)))),
    h('tbody', rows.map((r) => h('tr', null,
      h('th', { scope: 'row', class: 'c-name' }, opts.name(r)),
      h('td', { class: 'c-pair an-bar-cell' }, bar(opts.value(r), top)),
      h('td', { class: 'num', dataset: { label: opts.valueHead } }, num(opts.value(r))),
      cols.map((c) => h('td', { class: c.num ? 'num' : null, dataset: { label: c.head } }, c.cell(r))))))));
}

function findingList(findings, { showProject = true } = {}) {
  return h('ul', { class: 'an-findings' }, findings.map((f) => h('li', { class: 'an-finding' },
    h('span', { class: 'an-finding-kind' }, chip(FINDING_WORD[f.kind] || f.kind, FINDING_TONE[f.kind] || 'plain')),
    h('div', { class: 'an-finding-body' },
      h('p', null, f.text, showProject ? [' ', tabLink(f.project, 'Open')] : null),
      f.detail ? h('p', { class: 'meta' }, f.detail) : null))));
}

function channelTable(rows, { weeks, sites } = {}) {
  const outside = rows.filter((r) => r.channel !== 'internal');
  const top = Math.max(...outside.map((r) => r.views), 1);
  const compared = rows.some((r) => r.week != null);
  return h('div', { class: 'scroll-x' }, h('table', { class: 'table table-stack an-ranked' },
    h('thead', h('tr', h('th', { scope: 'col' }, 'Channel'), h('th', { scope: 'col' }, h('span', { class: 'sr' }, 'Bar')),
      h('th', { class: 'num', scope: 'col' }, 'Page views'), h('th', { class: 'num', scope: 'col' }, 'Share of arrivals'),
      compared ? [h('th', { class: 'num', scope: 'col' }, 'Last 7 days'), h('th', { class: 'num', scope: 'col' }, '7 before'), h('th', { class: 'num', scope: 'col' }, 'Change')] : null,
      sites ? h('th', { scope: 'col' }, 'Most from') : null)),
    h('tbody', rows.map((r) => h('tr', { class: r.channel === 'internal' ? 'an-aside' : null },
      h('th', { scope: 'row', class: 'c-name' }, h('span', { class: 'row-title' }, r.label), h('span', { class: 'row-sub' }, CHANNEL_HELP[r.channel])),
      h('td', { class: 'c-pair an-bar-cell' }, r.channel === 'internal' ? null : bar(r.views, top)),
      h('td', { class: 'num', dataset: { label: 'Page views' } }, num(r.views)),
      h('td', { class: 'num', dataset: { label: 'Share of arrivals' } }, r.channel === 'internal' ? h('span', { class: 'muted' }, 'not an arrival') : share(r.share_pct)),
      compared ? [
        h('td', { class: 'num', dataset: { label: 'Last 7 days' } }, num(r.week)),
        h('td', { class: 'num', dataset: { label: '7 before' } }, num(r.previous_week)),
        h('td', { class: 'num', dataset: { label: 'Change' } }, change(r.change_pct))] : null,
      sites ? h('td', { dataset: { label: 'Most from' } }, (r.sites || []).length
        ? h('span', null, (r.sites || []).slice(0, 3).map((s, i) => [i ? ', ' : null, tabLink(s.project, s.name), h('span', { class: 'meta' }, ` ${num(s.views)}`)]))
        : h('span', { class: 'muted' }, 'no site')) : null)))),
  weeks ? h('p', { class: 'meta' }, weeks) : null);
}

function queryTable(rows, { showProject = false, nameHead = 'Search', key = 'query' } = {}) {
  if (!rows || !rows.length) return h('p', { class: 'muted' }, 'Nothing recorded.');
  return h('div', { class: 'scroll-x' }, h('table', { class: 'table table-stack' },
    h('thead', h('tr', h('th', { scope: 'col' }, nameHead), showProject ? h('th', { scope: 'col' }, 'Project') : null,
      ['Clicks', 'Shown', 'Click rate', 'Position'].map((t) => h('th', { class: 'num', scope: 'col' }, t)))),
    h('tbody', rows.map((r) => h('tr', null,
      h('th', { scope: 'row', class: 'c-name an-wrap' }, key === 'page' ? h('span', { class: 'mono' }, r.page) : r.query),
      showProject ? h('td', { dataset: { label: 'Project' } }, tabLink(r.project, r.name)) : null,
      h('td', { class: 'num', dataset: { label: 'Clicks' } }, num(r.clicks)),
      h('td', { class: 'num', dataset: { label: 'Shown' } }, num(r.impressions)),
      h('td', { class: 'num', dataset: { label: 'Click rate' } }, r.ctr_pct == null ? NONE : pct(r.ctr_pct, 2)),
      h('td', { class: 'num', dataset: { label: 'Position' } }, position(r.position)))))));
}

function searchCharts(days, note) {
  return h('div', { class: 'charts-grid' },
    chart({ title: 'Clicks from Google', dates: days.dates, series: [{ name: 'Clicks', values: days.clicks, key: 'a' }], height: 160, note }),
    chart({ title: 'Times shown in Google', dates: days.dates, series: [{ name: 'Shown', values: days.impressions, key: 'a' }], height: 160 }));
}

function eventTable(rows, { showProject = false } = {}) {
  if (!rows.length) return empty('No custom events', 'No site sends its own events to PostHog yet. A signup, a search or a "buy" click sent with posthog.capture() would show here as a rate.');
  return h('div', { class: 'scroll-x' }, h('table', { class: 'table table-stack' },
    h('thead', h('tr', h('th', { scope: 'col' }, 'Event'), showProject ? h('th', { scope: 'col' }, 'Project') : null, h('th', { scope: 'col' }, 'Host'),
      h('th', { class: 'num', scope: 'col' }, 'Times'), h('th', { class: 'num', scope: 'col' }, 'Page views with it'), h('th', { class: 'num', scope: 'col' }, 'Of all page views'))),
    h('tbody', rows.map((e) => h('tr', null,
      h('th', { scope: 'row', class: 'c-name' }, h('span', { class: 'mono' }, e.event), e.kind === 'conversion' ? h('span', { class: 'row-sub' }, chip('conversion', 'good')) : null),
      showProject ? h('td', { dataset: { label: 'Project' } }, tabLink(e.project, e.name)) : null,
      h('td', { class: 'mono', dataset: { label: 'Host' } }, e.host),
      h('td', { class: 'num', dataset: { label: 'Times' } }, num(e.count)),
      h('td', { class: 'num', dataset: { label: 'Page views with it' } }, `${num(Math.min(e.loads, e.views))} of ${num(e.views)}`),
      h('td', { class: 'num', dataset: { label: 'Of all page views' } }, share(e.rate_pct)))))));
}

function sourcesNote(sources) {
  const ph = sources.posthog; const gsc = sources.gsc;
  const line = (name, s, extra) => h('li', null, h('strong', `${name}: `),
    s.collected ? [`read ${ago(s.updated_at)} (${time(s.updated_at)}), covering ${span(s)}, ${plural(s.hosts || 0, 'host')}.`, extra] : (s.step || 'not read yet.'),
    s.failed && s.failed.length ? h('span', { class: 'tone-watch' }, ` Not read on the last run: ${s.failed.join('; ')}.`) : null);
  return h('ul', { class: 'an-sources' },
    line('PostHog', ph, ' Every page view has its own id (the shared loader is cookieless), so these are page views, not people.'),
    line('Google Search Console', gsc, gsc.not_filed && gsc.not_filed.length ? ` Properties with no tracked host: ${gsc.not_filed.join(', ')}.` : null));
}

async function runCollector(name, ctx) {
  try {
    const run = await api.collect(name);
    if (run.ok === false) notice(`${name} failed: ${run.error || 'no reason given'}`);
    else toast(`${name}: ${run.summary || 'finished'}`);
  } catch (error) {
    notice(`${name} could not be run: ${error.message}`);
  }
  ctx.reload();
}

// ---------- the portfolio page ----------

function sitesTable(sites) {
  const shown = prefs.allSites ? sites : sites.slice(0, SITES_SHOWN);
  const channelShare = (s, name) => {
    const row = (s.channels || []).find((c) => c.channel === name);
    return row ? share(row.share_pct) : NONE;
  };
  return h('div', { class: 'scroll-x' }, h('table', { class: 'table table-stack an-sites' },
    h('thead', h('tr', h('th', { scope: 'col' }, 'Project'),
      ['Page views', 'Arrivals', 'Search', 'Social', 'AI', 'Other sites', 'Direct'].map((t) => h('th', { class: 'num', scope: 'col' }, t)),
      h('th', { scope: 'col' }, 'Top landing page'), h('th', { scope: 'col' }, 'Top country'),
      ['Phone or tablet', 'Time on page', 'Google clicks', 'Click rate', '£ per 1,000'].map((t) => h('th', { class: 'num', scope: 'col' }, t)))),
    h('tbody', shown.map((s) => h('tr', null,
      h('th', { scope: 'row', class: 'c-name' }, tabLink(s.project, s.name), s.revenue_model && s.revenue_model !== 'none' ? h('span', { class: 'row-sub' }, `earns from ${s.revenue_model}`) : h('span', { class: 'row-sub' }, 'no way to earn set')),
      h('td', { class: 'num', dataset: { label: 'Page views' } }, s.measured ? num(s.views)
        : [unmeasured('not on PostHog'), s.visitors_30d != null ? h('span', { class: 'row-sub' }, `${num(s.visitors_30d)} visitors from ${s.visitors_source || 'another source'}`) : null]),
      h('td', { class: 'num', dataset: { label: 'Arrivals' } }, num(s.arrivals)),
      ['search', 'social', 'ai', 'referral', 'direct'].map((name, i) => h('td', { class: 'num', dataset: { label: ['Search', 'Social', 'AI', 'Other sites', 'Direct'][i] } }, channelShare(s, name))),
      h('td', { dataset: { label: 'Top landing page' } }, s.top_page ? [h('span', { class: 'mono cut', title: s.top_page.path }, s.top_page.path), h('span', { class: 'row-sub' }, `${share(s.top_page.share_pct)} of arrivals`)] : h('span', { class: 'muted' }, NONE)),
      h('td', { dataset: { label: 'Top country' } }, s.top_country ? [country(s.top_country.code), h('span', { class: 'row-sub' }, share(s.top_country.share_pct))] : h('span', { class: 'muted' }, NONE)),
      h('td', { class: 'num', dataset: { label: 'Phone or tablet' } }, share(s.mobile_pct)),
      h('td', { class: 'num', dataset: { label: 'Time on page' } }, seconds(s.median_seconds)),
      h('td', { class: 'num', dataset: { label: 'Google clicks' } }, s.search ? num(s.search.clicks) : unmeasured('no property')),
      h('td', { class: 'num', dataset: { label: 'Click rate' } }, s.search && s.search.ctr_pct != null ? pct(s.search.ctr_pct, 2) : NONE),
      h('td', { class: 'num', dataset: { label: '£ per 1,000' } }, s.revenue.per_1000 == null ? NONE : money(s.revenue.per_1000)))))));
}

function searchBlock(data, ctx) {
  const s = data.search; const gsc = data.sources.gsc;
  if (!s) {
    return block('Search (Google Search Console)', null,
      empty(gsc.collected ? 'No tracked site has a Search Console property' : 'Search Console is not connected',
        gsc.collected ? 'The service account can read no property that belongs to a tracked host. Add the sites in Search Console and add the service account as a user of each.' : gsc.step,
        gsc.connected ? button('Read Search Console now', () => runCollector('gsc', ctx)) : h('a', { class: 'btn', href: '#/sources' }, 'Open Sources')));
  }
  const t = data.totals;
  return block('Search (Google Search Console)', { count: s.sites.length, note: `What Google showed and what was clicked, ${span(gsc)}. The last day or two can still grow.`,
    actions: button('Read Search Console now', () => runCollector('gsc', ctx), { small: true }) },
  h('dl', { class: 'ledger ledger-small' },
    stat('Clicks', num(t.search_clicks)), stat('Times shown', num(t.search_impressions)),
    stat('Click rate', t.search_ctr_pct == null ? NONE : pct(t.search_ctr_pct, 2), 'clicks out of times shown'),
    stat('Sites with a property', num(t.search_sites), `of ${num(t.sites)} projects`)),
  searchCharts(s.days, 'All sites with a property added together.'),
  h('h3', { class: 'an-sub' }, 'By site'),
  h('div', { class: 'scroll-x' }, h('table', { class: 'table table-stack' },
    h('thead', h('tr', h('th', { scope: 'col' }, 'Project'), ['Clicks', 'Shown', 'Click rate', 'Position', 'Clicks, last 7 days', '7 before', 'Change'].map((x) => h('th', { class: 'num', scope: 'col' }, x)))),
    h('tbody', s.sites.map((r) => h('tr', null,
      h('th', { scope: 'row', class: 'c-name' }, tabLink(r.project, r.name), h('span', { class: 'row-sub mono' }, r.properties.join(', '))),
      h('td', { class: 'num', dataset: { label: 'Clicks' } }, num(r.clicks)),
      h('td', { class: 'num', dataset: { label: 'Shown' } }, num(r.impressions)),
      h('td', { class: 'num', dataset: { label: 'Click rate' } }, r.ctr_pct == null ? NONE : pct(r.ctr_pct, 2)),
      h('td', { class: 'num', dataset: { label: 'Position' } }, position(r.position)),
      h('td', { class: 'num', dataset: { label: 'Clicks, last 7 days' } }, r.weeks ? num(r.weeks.clicks) : NONE),
      h('td', { class: 'num', dataset: { label: '7 before' } }, r.weeks ? num(r.weeks.previous_clicks) : NONE),
      h('td', { class: 'num', dataset: { label: 'Change' } }, r.weeks ? change(r.weeks.clicks_change_pct) : NONE)))))),
  h('div', { class: 'an-two' },
    h('div', null, h('h3', { class: 'an-sub' }, 'Searches that bring the most clicks'), queryTable(s.queries, { showProject: s.sites.length > 1 })),
    h('div', null, h('h3', { class: 'an-sub' }, 'Shown a lot, ranked 4th to 20th'),
      h('p', { class: 'meta' }, 'Where a better title, a better snippet or a little more ranking is worth the most clicks.'),
      queryTable(s.opportunities, { showProject: s.sites.length > 1 }))),
  h('p', { class: 'meta' }, 'Google hides rare searches, so the searches listed never add up to the totals.'));
}

export async function render(ctx) {
  ctx.title('Analytics');
  const data = await api.get('/api/analytics');
  const t = data.totals; const ph = data.sources.posthog;
  const when = span(data.window);
  const actions = [
    button('Read PostHog again', () => runCollector('breakdown', ctx), { disabled: !ph.connected, title: ph.connected ? 'Run the breakdown collector now' : 'PostHog is not connected' }),
    h('a', { class: 'btn', href: '#/sources' }, 'Sources'),
  ];
  const head = pageHead('Analytics', data.window
    ? `Page views from PostHog, ${when} (the last 30 complete days). These are page views, not people: every page view has its own id.`
    : 'Where visitors come from, where they land and what they search for.', actions);

  if (!data.window && !data.search) {
    return h('div', { class: 'page page-analytics' }, head,
      empty('Nothing has been read yet', ph.step, ph.connected ? button('Read PostHog now', () => runCollector('breakdown', ctx), { kind: 'primary' }) : h('a', { class: 'btn', href: '#/sources' }, 'Open Sources')),
      block('Where these numbers come from', null, sourcesNote(data.sources)));
  }

  const findings = prefs.allFindings ? data.findings : data.findings.slice(0, FINDINGS_SHOWN);
  const weeksNote = data.weeks.sites
    ? `Week on week counts only the ${plural(data.weeks.sites, 'site')} of ${num(data.weeks.of)} that PostHog measured through both weeks (from ${day(data.weeks.previous_week_from)}).`
    : data.window ? 'No site has been on PostHog for two full weeks yet, so weeks are not compared.' : null;
  const searchShare = (data.channels || []).find((c) => c.channel === 'search');

  return h('div', { class: 'page page-analytics' }, head,
    h('dl', { class: 'ledger' },
      stat('Page views', t.views == null ? NONE : num(t.views), t.views == null ? 'not measured' : `${plural(t.sites_measured, 'site')} on PostHog, ${when}`),
      stat('Arrivals', t.arrivals == null ? NONE : num(t.arrivals), t.arrivals == null ? null : `${num(t.internal)} more came from your own sites`),
      stat('Arrivals from search', searchShare ? share(searchShare.share_pct) : NONE, searchShare ? `${num(searchShare.views)} page views` : null),
      stat('Clicks from Google', t.search_clicks == null ? NONE : num(t.search_clicks), t.search_clicks == null ? 'Search Console not connected' : `${plural(t.search_sites, 'site')}, ${span(data.sources.gsc)}`),
      stat('Times shown in Google', t.search_impressions == null ? NONE : num(t.search_impressions), t.search_ctr_pct == null ? null : `${pct(t.search_ctr_pct, 2)} clicked`)),

    block('Findings', { count: data.findings.length, note: 'Worked out by fixed rules from the numbers below. Each one names what it rests on.' },
      data.findings.length ? findingList(findings) : empty('Nothing stands out', 'No rule fired. More sites on PostHog and Search Console give the rules more to work with.'),
      data.findings.length > FINDINGS_SHOWN ? h('p', null, button(prefs.allFindings ? `Show the first ${FINDINGS_SHOWN}` : `Show all ${num(data.findings.length)} findings`, () => { prefs.allFindings = !prefs.allFindings; ctx.reload(); }, { small: true })) : null),

    data.channels ? block('Where arrivals come from', { note: `All measured sites, ${when}. An arrival is a page view that did not come from one of your own sites.` },
      channelTable(data.channels, { weeks: weeksNote, sites: true })) : null,

    block('Sites', { count: data.sites.length, note: `Channel columns are shares of that site's arrivals, ${when}. A dash means not measured, never zero.` },
      data.sites.length ? sitesTable(data.sites) : empty('No site has numbers yet', ph.step || 'No tracked host had a page view in this period.'),
      data.sites.length > SITES_SHOWN ? h('p', null, button(prefs.allSites ? `Show the top ${SITES_SHOWN}` : `Show all ${plural(data.sites.length, 'site')}`, () => { prefs.allSites = !prefs.allSites; ctx.reload(); }, { small: true })) : null),

    data.window ? block('Referrers, countries and devices', { note: `Page views, ${when}, all measured sites.` },
      h('div', { class: 'toplists' },
        h('div', { class: 'toplist' }, h('h3', 'Top referrers'), ranked(data.referrers, {
          compact: true, nameHead: 'Site', valueHead: 'Page views', value: (r) => r.views, emptyText: 'No page view came from another site.',
          name: (r) => [h('span', { class: 'mono' }, r.referrer), h('span', { class: 'row-sub' }, `${r.channel === 'ai' ? 'AI assistant' : r.channel}, to ${r.sites.map((x) => x.name).join(', ')}${r.site_count > r.sites.length ? ` and ${r.site_count - r.sites.length} more` : ''}`)],
        })),
        h('div', { class: 'toplist' }, h('h3', 'Countries'), ranked(data.countries, {
          compact: true, nameHead: 'Country', valueHead: 'Page views', value: (r) => r.views, name: (r) => country(r.code),
          cols: [{ head: 'Share', num: true, cell: (r) => share(r.share_pct) }],
        })),
        h('div', { class: 'toplist' }, h('h3', 'Devices'), ranked(data.devices, {
          compact: true, nameHead: 'Device', valueHead: 'Page views', value: (r) => r.views, name: (r) => r.device,
          cols: [{ head: 'Share', num: true, cell: (r) => share(r.share_pct) }],
        })))) : null,

    data.window ? block('Biggest landing pages', { count: data.landing_pages.length, note: `The pages people arrive on, across every site, ${when}.` },
      ranked(data.landing_pages, {
        nameHead: 'Page', valueHead: 'Arrivals', value: (r) => r.arrivals, emptyText: 'Landing pages were not read on the last run.',
        name: (r) => [h('span', { class: 'mono an-wrap' }, r.path), h('span', { class: 'row-sub' }, r.host)],
        cols: [{ head: 'Project', cell: (r) => tabLink(r.project, r.name) },
          { head: 'Of the site\'s arrivals', num: true, cell: (r) => share(r.share_of_site_pct) },
          { head: 'All page views', num: true, cell: (r) => num(r.views) }],
      })) : null,

    searchBlock(data, ctx),

    data.window ? block('Traffic but no search', { count: data.no_search.length, note: 'Sites people reach, but never from a search engine, and with no Google click on record.' },
      data.no_search.length ? h('div', { class: 'scroll-x' }, h('table', { class: 'table table-stack' },
        h('thead', h('tr', h('th', { scope: 'col' }, 'Project'), h('th', { class: 'num', scope: 'col' }, 'Arrivals'), h('th', { scope: 'col' }, 'They come from'), h('th', { scope: 'col' }, 'Search Console'))),
        h('tbody', data.no_search.map((r) => h('tr', null,
          h('th', { scope: 'row', class: 'c-name' }, tabLink(r.project, r.name)),
          h('td', { class: 'num', dataset: { label: 'Arrivals' } }, num(r.arrivals)),
          h('td', { dataset: { label: 'They come from' } }, r.top_channel ? `${r.top_channel.label} (${share(r.top_channel.share_pct)})` : NONE),
          h('td', { dataset: { label: 'Search Console' } }, r.search_console ? `shown ${num(r.search_console.impressions)} times, no click` : unmeasured('no property: impressions not known')))))))
        : h('p', { class: 'spot-clear' }, 'None. Every measured site with real traffic gets some of it from search.')) : null,

    block('Revenue per 1,000', { count: data.revenue.length, note: 'Pounds earned for every 1,000 visitors, over the days that have both a visitor number and a revenue figure.' },
      data.revenue.length ? h('div', { class: 'scroll-x' }, h('table', { class: 'table table-stack' },
        h('thead', h('tr', h('th', { scope: 'col' }, 'Project'), h('th', { class: 'num', scope: 'col' }, '£ per 1,000'), h('th', { class: 'num', scope: 'col' }, 'Revenue'), h('th', { class: 'num', scope: 'col' }, 'Visitors'), h('th', { scope: 'col' }, 'Days measured together'), h('th', { class: 'num', scope: 'col' }, 'Revenue, 30 days'))),
        h('tbody', data.revenue.map((r) => h('tr', null,
          h('th', { scope: 'row', class: 'c-name' }, tabLink(r.project, r.name), r.revenue_model ? h('span', { class: 'row-sub' }, r.revenue_model) : null),
          h('td', { class: 'num', dataset: { label: '£ per 1,000' } }, r.per_1000 == null ? unmeasured(r.days ? 'nothing earned' : 'no day has both') : money(r.per_1000)),
          h('td', { class: 'num', dataset: { label: 'Revenue' } }, money(r.revenue)),
          h('td', { class: 'num', dataset: { label: 'Visitors' } }, r.visitors == null ? NONE : `${num(r.visitors)} ${r.unit}`),
          h('td', { dataset: { label: 'Days measured together' } }, r.days ? `${plural(r.days, 'day')}, ${day(r.from)} to ${day(r.to)}` : h('span', { class: 'muted' }, 'none')),
          h('td', { class: 'num', dataset: { label: 'Revenue, 30 days' } }, money(r.revenue_30d)))))))
        : empty('No revenue recorded', 'No project has a revenue figure yet. Connect AdSense or Stripe on the Sources page, or type revenue in on a project\'s Settings tab.', h('a', { class: 'btn', href: '#/sources' }, 'Open Sources'))),

    data.window ? block('What visitors do', { count: data.conversions.length, note: `Custom events the sites send to PostHog, ${when}. The rate is the share of that host's page views on which the event happened.` },
      eventTable(data.conversions, { showProject: true })) : null,

    block('Where these numbers come from', null, sourcesNote(data.sources)));
}

// ---------- one project (a tab on the project page) ----------

function projectBody(d) {
  const when = span(d.window);
  const parts = [];

  if (d.findings.length) parts.push(block('Findings', { count: d.findings.length, note: 'Worked out by fixed rules from the numbers below.' }, findingList(d.findings, { showProject: false })));

  if (!d.measured) {
    parts.push(block('Where page views come from', null, empty('PostHog has no page views for this project', d.why_not_measured,
      d.visitors_30d != null ? h('p', { class: 'meta' }, `${num(d.visitors_30d)} visitors in 30 days are counted from ${d.visitors_source || 'another source'}, which does not say where they came from.`) : null)));
  } else {
    const stay = (d.engagement || [])[0];
    parts.unshift(h('dl', { class: 'ledger ledger-small' },
      stat('Page views', num(d.views), `${when}${d.first_day && d.first_day > d.window.from ? `, first seen ${day(d.first_day)}` : ''}`),
      stat('Arrivals', num(d.arrivals), `${num(d.internal)} more from your own sites`),
      stat('Biggest channel', d.top_channel ? d.top_channel.label : NONE, d.top_channel ? `${share(d.top_channel.share_pct)} of arrivals` : null),
      stat('Pages seen', d.pages == null ? NONE : `${num(d.pages)}${d.pages_capped ? '+' : ''}`, d.top_page ? `${share(d.top_page.share_pct)} of arrivals land on ${d.top_page.path}` : null),
      stat('Phone or tablet', share(d.mobile_pct), d.top_country ? `${share(d.top_country.share_pct)} from ${country(d.top_country.code)}` : null),
      stat('Time on page', stay ? seconds(stay.median_seconds) : NONE, stay ? `half stay longer${stay.scroll_pct != null ? `, ${stay.scroll_pct}% of the page scrolled` : ''}` : 'not measured')));

    parts.push(block('Where arrivals come from', { note: `${when}. An arrival is a page view that did not come from one of your own sites. Page views, not people.` },
      channelTable(d.channels, { weeks: d.weeks_comparable ? null : `Weeks are not compared: PostHog first saw this project on ${day(d.first_day)}, inside the earlier week.` })));

    parts.push(block('Referrers and tagged links', null, h('div', { class: 'toplists' },
      h('div', { class: 'toplist' }, h('h3', 'Referring sites'), ranked(d.referrers, {
        compact: true, nameHead: 'Site', valueHead: 'Page views', value: (r) => r.views, emptyText: 'No page view came from another site.',
        name: (r) => [h('span', { class: 'mono' }, r.referrer), h('span', { class: 'row-sub' }, r.channel === 'internal' ? 'one of your own sites' : r.channel === 'ai' ? 'AI assistant' : r.channel)],
      })),
      h('div', { class: 'toplist' }, h('h3', 'Tagged links (utm_source)'), ranked(d.utm, {
        compact: true, nameHead: 'Tag', valueHead: 'Page views', value: (r) => r.views, emptyText: 'No arrival carried a utm_source tag.',
        name: (r) => [h('span', { class: 'mono' }, r.source), h('span', { class: 'row-sub' }, r.channel === 'ai' ? 'AI assistant' : r.channel)],
      })))));

    parts.push(block('Landing pages', { count: d.landing_pages ? d.landing_pages.length : null, note: `The pages people arrive on, ${when}.` },
      d.landing_pages == null ? empty('Not measured', 'Landing pages could not be read on the last run.') : ranked(d.landing_pages, {
        nameHead: 'Page', valueHead: 'Arrivals', value: (r) => r.arrivals,
        name: (r) => [h('span', { class: 'mono an-wrap' }, r.path), d.hosts.length > 1 ? h('span', { class: 'row-sub' }, r.host) : null],
        cols: [{ head: 'Share of arrivals', num: true, cell: (r) => share(r.share_pct) }, { head: 'All page views', num: true, cell: (r) => num(r.views) }],
      })));

    parts.push(block('Countries and devices', { note: `Page views, ${when}.` }, h('div', { class: 'toplists' },
      h('div', { class: 'toplist' }, h('h3', 'Countries'), d.countries == null ? unmeasured() : ranked(d.countries, {
        compact: true, nameHead: 'Country', valueHead: 'Page views', value: (r) => r.views, name: (r) => country(r.code),
        cols: [{ head: 'Share', num: true, cell: (r) => share(r.share_pct) }],
      })),
      h('div', { class: 'toplist' }, h('h3', 'Devices'), d.devices == null ? unmeasured() : ranked(d.devices, {
        compact: true, nameHead: 'Device', valueHead: 'Page views', value: (r) => r.views, name: (r) => r.device,
        cols: [{ head: 'Share', num: true, cell: (r) => share(r.share_pct) }],
      })),
      h('div', { class: 'toplist' }, h('h3', 'Day of the week'), weekdayList(d.weekdays, d.visitors_source === 'posthog' ? 'page views' : 'visitors')))));

    parts.push(block('What visitors do', { count: d.events ? d.events.length : null, note: 'Custom events this site sends to PostHog. The rate is the share of page views on which the event happened.' },
      d.events == null ? empty('Not measured', 'Events could not be read on the last run.') : eventTable(d.events)));
  }

  const s = d.search;
  parts.push(s
    ? block('Search (Google Search Console)', { note: `${s.properties.join(', ')}, ${day(s.from)} to ${day(s.to)}. The last day or two can still grow.` },
      h('dl', { class: 'ledger ledger-small' },
        stat('Clicks', num(s.clicks), s.weeks ? `${num(s.weeks.clicks)} in the last 7 days, ${num(s.weeks.previous_clicks)} the 7 before` : null),
        stat('Times shown', num(s.impressions)),
        stat('Click rate', s.ctr_pct == null ? NONE : pct(s.ctr_pct, 2)),
        stat('Average position', position(s.position))),
      searchCharts(s.days),
      h('div', { class: 'an-two' },
        h('div', null, h('h3', { class: 'an-sub' }, 'Searches that bring the most clicks'), s.queries == null ? unmeasured() : queryTable(s.queries)),
        h('div', null, h('h3', { class: 'an-sub' }, 'Shown a lot, ranked 4th to 20th'), s.query_opportunities == null ? unmeasured() : queryTable(s.query_opportunities)),
        h('div', null, h('h3', { class: 'an-sub' }, 'Pages that bring the most clicks'), s.pages == null ? unmeasured() : queryTable(s.pages, { nameHead: 'Page', key: 'page' })),
        h('div', null, h('h3', { class: 'an-sub' }, 'Pages shown a lot, ranked 4th to 20th'), s.page_opportunities == null ? unmeasured() : queryTable(s.page_opportunities, { nameHead: 'Page', key: 'page' }))),
      h('div', { class: 'toplists' }, h('div', { class: 'toplist' }, h('h3', 'Clicks by day of the week'), weekdayList(s.weekdays, 'clicks'))),
      h('p', { class: 'meta' }, `Google hides rare searches, so the searches listed never add up to the totals.${s.queries_capped ? ' Only the 1,000 searches with the most clicks were read.' : ''}`))
    : block('Search (Google Search Console)', null, empty('No search numbers for this project', d.why_no_search)));

  const r = d.revenue;
  parts.push(block('Revenue per 1,000', null, r.per_1000 != null
    ? h('p', null, h('strong', { class: 'num' }, money(r.per_1000)), ` per 1,000 ${r.unit}: ${money(r.revenue)} from ${num(r.visitors)} ${r.unit} over the ${plural(r.days, 'day')} both were measured (${day(r.from)} to ${day(r.to)}).`)
    : h('p', { class: 'muted' }, r.revenue_30d == null ? 'No revenue has been recorded for this project, so there is no rate.' : r.days ? 'Nothing was earned on the days that have both a visitor number and a revenue figure.' : 'No day has both a visitor number and a revenue figure yet.')));

  parts.push(block('Where these numbers come from', null, sourcesNote(d.sources)));
  return h('div', null, parts);
}

function weekdayList(w, unit) {
  if (!w || !w.enough) {
    return h('p', { class: 'muted' }, `Needs two weeks of numbers to mean anything${w && w.days ? ` (has ${plural(w.days, 'day')})` : ''}.`);
  }
  return h('div', null,
    ranked(w.rows.filter((r) => r.average != null), {
      compact: true, nameHead: 'Day', valueHead: `Average ${unit}`, value: (r) => r.average, name: (r) => r.weekday,
      cols: [{ head: 'Days', num: true, cell: (r) => num(r.days) }],
    }),
    h('p', { class: 'meta' }, `${day(w.from)} to ${day(w.to)}, the ${plural(w.days, 'day')} that have a number.`));
}

/**
 * The analytics of one project, for the project page: `RENDER.analytics = projectAnalytics`.
 * Takes the project page's data (or just a slug), returns the tab's element at once and fills it when loaded.
 */
export function projectAnalytics(data) {
  const slug = typeof data === 'string' ? data : data.project.slug;
  const el = h('div', { class: 'tab-body an-project' });
  loadInto(el, async () => projectBody(await api.get(`/api/projects/${encodeURIComponent(slug)}/analytics`)));
  return el;
}
