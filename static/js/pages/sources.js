// #/sources  Where the numbers come from: each collector's last run, and what is not connected yet.
import { h } from '../dom.js';
import { num, money, pennies, ago, time, plural } from '../format.js';
import { api } from '../api.js';
import { projects as loadProjects, projectOptions } from '../store.js';
import { pageHead, block, empty, chip, toast, notice, copyButton, select, attempt } from '../ui.js';

function every(minutes) {
  if (minutes == null) return 'on demand';
  if (minutes % 1440 === 0) return minutes === 1440 ? 'daily' : `every ${minutes / 1440} days`;
  if (minutes % 60 === 0) return `every ${minutes / 60} h`;
  return `every ${minutes} min`;
}

export async function render(ctx) {
  ctx.title('Sources');
  const [data, projects] = await Promise.all([api.sources(), loadProjects()]);
  const now = Date.parse(data.now) || Date.now();

  const runNow = (c) => {
    const btn = h('button', { type: 'button', class: 'btn btn-small', disabled: !c.registered || c.running, dataset: { fk: `run-${c.name}` }, 'aria-label': `Run the ${c.name} collector now` }, c.running ? 'Running' : 'Run now');
    btn.addEventListener('click', async () => {
      btn.disabled = true;
      btn.textContent = 'Running';
      btn.setAttribute('aria-busy', 'true');
      try {
        const run = await api.collect(c.name);
        if (run.ok === false) notice(`${c.name} failed: ${run.error || 'no reason given'}`);
        else toast(`${c.name}: ${run.summary || 'finished'}`);
      } catch (error) {
        notice(`${c.name} could not be run: ${error.message}`);
      }
      ctx.refreshBadges();
      ctx.reload();
    });
    return btn;
  };

  const collectors = data.collectors || [];
  const table = collectors.length ? h('div', { class: 'scroll-x' }, h('table', { class: 'table table-stack' },
    h('thead', h('tr', h('th', { scope: 'col' }, 'Collector'), h('th', { scope: 'col' }, 'Runs'), h('th', { scope: 'col' }, 'Last run'), h('th', { scope: 'col' }, 'Result'), h('th', { scope: 'col' }, 'Next due'), h('th', { scope: 'col' }, h('span', { class: 'sr' }, 'Run')))),
    h('tbody', collectors.map((c) => {
      const run = c.last_run;
      const state = !c.registered ? chip('not installed', 'faint')
        : c.running || (run && run.ok == null) ? chip('running', 'accent')
          : !run ? chip('never ran', 'unknown')
            : run.ok ? chip('ok', 'good') : chip('failed', 'poor');
      const late = c.next_due && Date.parse(c.next_due) <= now;
      return h('tr', null,
        h('th', { scope: 'row', class: 'c-name' }, h('span', { class: 'row-title mono' }, c.name), h('span', { class: 'row-sub' }, c.what)),
        h('td', { dataset: { label: 'Runs' } }, every(c.every_minutes)),
        h('td', { dataset: { label: 'Last run' } }, run ? h('span', { title: time(run.started_at) }, ago(run.finished_at || run.started_at, now)) : h('span', { class: 'muted' }, 'never'),
          c.last_ok_at && run && !run.ok ? h('span', { class: 'row-sub' }, `last good ${ago(c.last_ok_at, now)}`) : null),
        h('td', { class: 'c-summary', dataset: { label: 'Result' } }, state, run ? h('span', { class: `row-sub${run.ok === false ? ' tone-poor' : ''}` }, run.ok === false ? (run.error || run.summary || 'No reason recorded') : (run.summary || '')) : null),
        h('td', { dataset: { label: 'Next due' } }, !data.scheduler_on ? h('span', { class: 'muted' }, 'by hand only') : late ? 'now' : h('span', { title: time(c.next_due) }, ago(c.next_due, now))),
        h('td', { class: 'c-actions', dataset: { label: 'Run' } }, runNow(c)));
    })))) : empty('No collectors are registered', 'The collectors package did not load. Check the server log.');

  const missing = data.not_connected || [];

  // The Mac sync is not a collector (it runs on the Mac and posts here), so it has its own line.
  const sync = data.mac_sync;
  const macSync = sync ? block('Mac sync', { note: sync.what },
    h('ul', { class: 'connect-list' }, h('li', { class: 'connect' },
      h('div', { class: 'connect-text' },
        h('h3', sync.last_sync ? ['Last ran ', h('span', { title: time(sync.last_sync) }, ago(sync.last_sync, now)), ' ', sync.stale ? chip('stale', 'watch') : chip('fresh', 'good')] : ['Has never run ', chip('never ran', 'unknown')]),
        h('p', `It is not scheduled: run it on the Mac. After ${plural(sync.stale_after_days, 'day')} without a run, commit age is no longer judged for repositories only the Mac can see.`)),
      h('div', { class: 'connect-cmd' }, h('code', sync.command), copyButton(sync.command, 'Copy the command'))))) : null;

  // Money the pulse collector read but could not put on a project.
  const rev = data.revenue;
  const mapped = (rev && rev.map) || {};
  const amounts = rev ? pennies(rev.unattributed, rev.unattributed_gbp) : [];
  const loose = rev ? rev.unattributed.filter((u) => amounts.includes(u) || mapped[u.label]) : [];
  const other = rev ? Object.entries(rev.other_currencies || {}) : [];
  const mapTo = (label) => select([['', 'No project'], ...projectOptions(projects)], mapped[label] || '', {
    'aria-label': `Project that ${label} belongs to`, class: 'select-small', dataset: { fk: `map-${label}` },
    onchange: async (event) => {
      if (await attempt(() => api.mapRevenue(label, event.target.value), event.target.value ? `${label} goes to ${event.target.value} from the next pulse run` : `${label} is no longer mapped`)) ctx.reload();
    },
  });
  const revenue = rev && (loose.length || other.length || Object.keys(mapped).length) ? block('Revenue not on a project',
    { note: `Last ${rev.days} days: ${money(rev.unattributed_gbp)} of ${money(rev.total_gbp)} could not be placed, so it is included in the portfolio total but missing from every project's revenue.` },
    loose.length ? h('div', { class: 'scroll-x' }, h('table', { class: 'table table-stack' },
      h('thead', h('tr', h('th', { scope: 'col' }, 'Where it came from'), h('th', { class: 'num', scope: 'col' }, 'Amount'), h('th', { class: 'num', scope: 'col' }, 'Days'), h('th', { scope: 'col' }, 'Count it under'))),
      h('tbody', loose.map((u) => h('tr', null,
        h('th', { scope: 'row', class: 'c-name mono' }, u.label),
        h('td', { class: 'num', dataset: { label: 'Amount' } }, money(u.gbp)),
        h('td', { class: 'num', dataset: { label: 'Days' } }, num(u.days)),
        h('td', { dataset: { label: 'Count it under' } }, mapTo(u.label))))))) : null,
    Object.keys(mapped).filter((label) => !loose.some((u) => u.label === label)).map((label) => h('p', null, h('span', { class: 'mono' }, label), ' is counted under ', mapTo(label))),
    other.length ? h('p', { class: 'muted' }, `Not converted and not counted: ${other.map(([currency, amount]) => `${num(amount)} ${currency.toUpperCase()}`).join(', ')}.`) : null) : null;

  return h('div', { class: 'page page-sources' },
    pageHead('Sources', 'Collectors bring the numbers in. Anything listed under "Not connected" is a number this console cannot see yet.'),
    h('p', { class: `callout${data.scheduler_on ? '' : ' callout-quiet'}` }, data.scheduler_on
      ? 'The scheduler is on: collectors run by themselves when they are due.'
      : 'The scheduler is off on this server (SP_COLLECT is not 1), so collectors only run when you press "Run now".'),
    block('Collectors', { count: collectors.length }, table),
    macSync,
    revenue,
    block('Not connected', { count: missing.length },
      missing.length ? h('ul', { class: 'connect-list' }, missing.map((m) => h('li', { class: 'connect' },
        h('div', { class: 'connect-text' }, h('h3', m.label), h('p', m.why)),
        h('div', { class: 'connect-cmd' }, h('code', m.command), copyButton(m.command, 'Copy the command')))))
        : empty('Everything is connected', `Every source is feeding numbers. ${num(collectors.length)} collectors are registered.`)),
    demandSources(data.demand_sources || []));
}

// The demand radar's sources (#/demand has the same list with Collect now): each with its status and, for one that
// is not connected, the exact step that would connect it.
const DEMAND_CHIP = { connected: ['connected', 'good'], not_connected: ['not connected', 'faint'], failing: ['failing', 'poor'], not_run: ['not run yet', 'unknown'] };

function demandSources(found) {
  if (!found.length) return null;
  return block('Demand radar sources', { count: found.filter((s) => s.status === 'connected').length, id: 'demand-sources',
    note: 'Signals of demand for the Demand page. Each reads robots.txt first and obeys it; titles, links, counts and short excerpts only.' },
  h('ul', { class: 'connect-list' }, found.map((s) => {
    const [word, tone] = DEMAND_CHIP[s.status] || [s.status, 'plain'];
    return h('li', { class: 'connect', dataset: { source: s.name } },
      h('div', { class: 'connect-text' }, h('h3', s.label, ' ', chip(word, tone)), h('p', s.what),
        s.collected_at ? h('p', { class: 'meta' }, `Last collected ${ago(s.collected_at)}: ${s.summary}`) : null),
      h('div', { class: 'connect-cmd' }, s.status === 'failing' && s.why ? h('p', { class: 'tone-poor' }, s.why) : null,
        s.setup ? h('p', { class: 'radar-setup' }, s.setup) : null,
        h('a', { href: '#/demand' }, 'Demand page')));
  })));
}
