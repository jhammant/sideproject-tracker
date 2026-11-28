// #/growth  Where to push next: momentum, experiments, ranked ideas, blind spots, pattern gaps, the weekly review.
import { h } from '../dom.js';
import { num, money, change, signed, pct, day, plural, NONE } from '../format.js';
import { md } from '../md.js';
import { api } from '../api.js';
import { pageHead, block, empty, button, projectLink, meter, statusChip, progress, toast, lazyDetails, extLink, chip } from '../ui.js';
import { experimentTable } from '../planning.js';
import { experimentDialog } from '../forms.js';

const prefs = { allIdeas: false, allGaps: false, allReviewRows: false, draft: '', draftTitle: '' };   // the draft survives a reload of the page
const IDEAS_SHOWN = 20;
const GAPS_SHOWN = 12;

const DIRECTION = { up: ['▲', 'good', 'up'], down: ['▼', 'poor', 'down'], flat: ['', 'flat', 'flat'], new: ['', 'flat', 'new this week'], partial: ['', 'flat', 'not compared'] };

function momentum(rows) {
  if (!rows.length) return empty('No traffic recorded in the last two weeks', 'Momentum compares each project\'s last 7 days with the 7 before. Connect a traffic source on the Sources page.', h('a', { class: 'btn', href: '#/sources' }, 'Open Sources'));
  const top = Math.max(...rows.map((r) => Math.max(r.visitors_7d || 0, r.visitors_prev_7d || 0)), 1);
  return h('div', { class: 'scroll-x' }, h('table', { class: 'table table-stack' },
    h('thead', h('tr', h('th', { scope: 'col' }, 'Project'), h('th', { class: 'num', scope: 'col' }, 'Last 7 days'), h('th', { scope: 'col' }, h('span', { class: 'sr' }, 'Compared')),
      h('th', { class: 'num', scope: 'col' }, 'Week before'), h('th', { class: 'num', scope: 'col' }, 'Change'), h('th', { class: 'num', scope: 'col' }, '%'), h('th', { scope: 'col' }, 'Direction'))),
    h('tbody', rows.map((r) => {
      const [glyph, tone, word] = DIRECTION[r.direction] || DIRECTION.flat;
      return h('tr', null,
        h('th', { scope: 'row', class: 'c-name' }, projectLink(r.project, r.name, 'growth')),
        h('td', { class: 'num', dataset: { label: 'Last 7 days' } }, num(r.visitors_7d)),
        h('td', { class: 'c-pair', 'aria-hidden': 'true' },
          h('span', { class: 'pair' }, h('span', { class: 'pair-now', style: `width:${((r.visitors_7d || 0) / top * 100).toFixed(1)}%` }), h('span', { class: 'pair-before', style: `width:${((r.visitors_prev_7d || 0) / top * 100).toFixed(1)}%` }))),
        h('td', { class: 'num', dataset: { label: 'Week before' } }, num(r.visitors_prev_7d)),
        h('td', { class: 'num', dataset: { label: 'Change' } }, signed(r.change)),
        h('td', { class: 'num', dataset: { label: '%' } }, change(r.change_pct)),
        h('td', { dataset: { label: 'Direction' } }, h('span', { class: `delta delta-${tone}`, title: r.direction === 'partial' && r.days ? `${r.days.week} of 7 days reported this week, ${r.days.previous_week} of 7 the week before, or the source changed` : null }, glyph ? h('span', { class: 'delta-glyph', 'aria-hidden': 'true' }, glyph) : null, word)));
    }))));
}

const BLIND = [
  ['no_analytics', 'Not measured', 'Live with no analytics, or no numbers in 30 days.', 'health'],
  ['traffic_no_revenue_model', 'Traffic, no revenue model', '100 or more visitors in 30 days and no way to earn from them.', 'settings'],
  ['no_goal', 'No goal', 'Live with nothing it is aiming for.', 'plan'],
  ['no_north_star', 'No north star', 'Live with no single number it is judged on.', 'settings'],
];

function blindSpots(spots) {
  return h('div', { class: 'spots' }, BLIND.map(([key, title, what, tab]) => {
    const rows = (spots && spots[key]) || [];
    const item = (r) => h('li', null, projectLink(r.project, r.name, tab), r.why && key !== 'no_goal' && key !== 'no_north_star' ? h('span', { class: 'meta' }, ` ${r.why}`) : null);
    return h('section', { class: 'spot' },
      h('h3', title, h('span', { class: `count num${rows.length ? '' : ' count-zero'}` }, num(rows.length))),
      h('p', { class: 'meta' }, what),
      rows.length
        ? [h('ul', { class: 'spot-list' }, rows.slice(0, 6).map(item)),
          rows.length > 6 ? lazyDetails(`${plural(rows.length - 6, 'more project')}`, () => h('ul', { class: 'spot-list' }, rows.slice(6).map(item))) : null]
        : h('p', { class: 'spot-clear' }, 'None. Every live project is covered.'));
  }));
}

function patternGaps(gaps, names) {
  if (!gaps.length) return empty('No gaps', 'Every live and building project has every pattern that applies to it.');
  const shown = prefs.allGaps ? gaps : gaps.slice(0, GAPS_SHOWN);
  return h('div', { class: 'scroll-x' }, h('table', { class: 'table table-stack' },
    h('thead', h('tr', h('th', { scope: 'col' }, 'Pattern'), h('th', { scope: 'col' }, 'Group'), h('th', { class: 'num', scope: 'col' }, 'Missing'), h('th', { scope: 'col' }, 'Coverage'), h('th', { scope: 'col' }, 'Projects without it'))),
    h('tbody', shown.map((g) => h('tr', null,
      h('th', { scope: 'row', class: 'c-name' }, h('span', { class: 'row-title' }, g.label), g.auto ? h('span', { class: 'row-sub' }, 'audited') : h('span', { class: 'row-sub' }, 'set by hand')),
      h('td', { dataset: { label: 'Group' } }, g.group),
      h('td', { class: 'num', dataset: { label: 'Missing' } }, `${num(g.missing)} of ${num(g.applicable)}`, g.unknown ? h('span', { class: 'row-sub' }, `${num(g.unknown)} unknown`) : null),
      h('td', { dataset: { label: 'Coverage' } }, progress(g.applicable ? g.have / g.applicable : 0, `${g.label}: ${num(g.have)} of ${num(g.applicable)} have it`)),
      h('td', { dataset: { label: 'Projects without it' } }, lazyDetails(plural(g.projects.length, 'project'), () => h('p', { class: 'gap-projects' },
        g.projects.map((slug, i) => [i ? ', ' : null, projectLink(slug, names.get(slug) || slug, 'patterns')]))))))),
  ));
}

function reviewBlock(review, ctx) {
  const w = review.week; const t = review.totals;
  const active = (p) => p.visitors_7d || p.revenue_7d || p.tasks_done || p.experiments_ended || p.actions_done || p.commits_7d || p.stars_change;
  const busy = review.projects.filter(active);
  const rows = prefs.allReviewRows ? review.projects : busy;
  const stat = (label, value, extra) => h('div', { class: 'ledger-item' }, h('dt', label), h('dd', h('span', { class: 'ledger-value num' }, value), extra ? h('span', { class: 'ledger-extra' }, extra) : null));
  const title = h('input', { type: 'text', id: 'review-title', maxlength: 300, placeholder: `Weekly review, ${w.from} to ${w.to}` });
  const text = h('textarea', { id: 'review-text', rows: 7, placeholder: 'What moved, what did not, what you will do next week. Markdown.' });
  title.value = prefs.draftTitle;
  text.value = prefs.draft;
  title.addEventListener('input', () => { prefs.draftTitle = title.value; });
  text.addEventListener('input', () => { prefs.draft = text.value; });
  const form = h('form', { class: 'form review-form' },
    h('div', { class: 'fields' },
      h('div', { class: 'field field-wide' }, h('label', { for: 'review-text' }, 'Your review'), text, h('span', { class: 'field-help' }, 'Saved as a portfolio note with this week\'s numbers added underneath.')),
      h('div', { class: 'field field-wide' }, h('label', { for: 'review-title' }, 'Title (optional)'), title)),
    h('div', { class: 'form-actions' }, h('button', { type: 'submit', class: 'btn btn-primary' }, 'Save the review')));
  form.addEventListener('submit', async (event) => {
    event.preventDefault();
    const btn = form.querySelector('button[type=submit]');
    btn.disabled = true;
    try {
      const body = { text: text.value };
      if (title.value.trim()) body.title = title.value.trim();
      const note = await api.saveReview(body);
      prefs.draft = ''; prefs.draftTitle = '';
      toast(`Saved "${note.title}"`);
      ctx.reload();
    } catch (error) { toast(error.message, 'error'); } finally { btn.disabled = false; }
  });
  const doneList = (label, items, line) => (items.length ? h('div', { class: 'done-group' }, h('h3', label, h('span', { class: 'count num' }, num(items.length))), h('ul', { class: 'done-list' }, items.map(line))) : null);
  const done = review.done || { tasks: [], experiments: [], actions: [] };
  const nothingDone = !done.tasks.length && !done.experiments.length && !done.actions.length;

  return block('Weekly review', { id: 'review', note: `${day(w.from)} to ${day(w.to)}. Traffic counted to ${day(w.traffic_as_of)}.` },
    h('dl', { class: 'ledger ledger-small' },
      stat('Visitors', num(t.visitors_7d), t.visitors_change_pct == null ? null : `${change(t.visitors_change_pct)} on ${num(t.visitors_prev_7d)}`),
      stat('Revenue', money(t.revenue_7d)),
      stat('Tasks done', num(t.tasks_done)),
      stat('Experiments ended', num(t.experiments_ended)),
      stat('Agent actions done', num(t.actions_done))),
    rows.length ? h('div', { class: 'scroll-x' }, h('table', { class: 'table table-stack' },
      h('thead', h('tr', h('th', { scope: 'col' }, 'Project'), h('th', { scope: 'col' }, 'Health'), ['Visitors', 'Change', 'Revenue', 'Stars', 'Commits', 'Uptime', 'Tasks', 'Experiments', 'Gaffer'].map((c) => h('th', { class: 'num', scope: 'col' }, c)))),
      h('tbody', rows.map((p) => h('tr', null,
        h('th', { scope: 'row', class: 'c-name' }, projectLink(p.project, p.name), h('span', { class: 'row-sub' }, statusChip(p.status))),
        h('td', { dataset: { label: 'Health' } }, meter(p.health)),
        h('td', { class: 'num', dataset: { label: 'Visitors' } }, num(p.visitors_7d)),
        h('td', { class: 'num', dataset: { label: 'Change' } }, change(p.visitors_change_pct)),
        h('td', { class: 'num', dataset: { label: 'Revenue' } }, p.revenue_7d ? money(p.revenue_7d) : NONE),
        h('td', { class: 'num', dataset: { label: 'Stars' } }, num(p.stars), p.stars_change ? h('span', { class: 'row-sub' }, signed(p.stars_change)) : null),
        h('td', { class: 'num', dataset: { label: 'Commits' } }, num(p.commits_7d)),
        h('td', { class: 'num', dataset: { label: 'Uptime' } }, p.uptime_7d == null ? NONE : pct(p.uptime_7d, 1)),
        h('td', { class: 'num', dataset: { label: 'Tasks done' } }, p.tasks_done ? num(p.tasks_done) : NONE),
        h('td', { class: 'num', dataset: { label: 'Experiments ended' } }, p.experiments_ended ? num(p.experiments_ended) : NONE),
        h('td', { class: 'num', dataset: { label: 'Agent actions' } }, p.actions_done ? num(p.actions_done) : NONE))))))
      : empty('A quiet week', 'No project has traffic, revenue or finished work in the last 7 days.'),
    review.projects.length > busy.length || prefs.allReviewRows
      ? h('p', null, button(prefs.allReviewRows ? 'Show only projects with something to report' : `Show all ${plural(review.projects.length, 'project')}`, () => { prefs.allReviewRows = !prefs.allReviewRows; ctx.reload(); }, { small: true })) : null,
    h('div', { class: 'done' },
      nothingDone ? h('p', { class: 'muted' }, 'Nothing was finished this week: no tasks done, no experiments ended, no agent actions.') : null,
      doneList('Tasks done', done.tasks, (x) => h('li', null, x.title, ' ', h('span', { class: 'card-meta' }, projectLink(x.project, x.project_name, 'plan'), chip(x.kind), x.owner === 'agent' ? chip('Gaffer', 'accent') : null))),
      doneList('Experiments ended', done.experiments, (x) => h('li', null, x.title, ' ', h('span', { class: 'card-meta' }, projectLink(x.project, x.project_name, 'growth'), x.verdict ? chip(x.verdict) : null))),
      doneList('Gaffer\'s actions done', done.actions, (x) => h('li', null, x.title, ' ', h('span', { class: 'card-meta' }, projectLink(x.project, x.project_name, 'agent'), chip(x.kind),
        x.evidence_url && /^https?:\/\//i.test(x.evidence_url) ? extLink(x.evidence_url, 'evidence') : null), x.result ? md(x.result, 'md md-quiet') : null))),
    form,
    review.previous_reviews && review.previous_reviews.length
      ? h('div', { class: 'previous' }, h('h3', 'Earlier reviews', h('span', { class: 'count num' }, num(review.previous_reviews.length))),
        review.previous_reviews.map((n) => lazyDetails(`${n.title || 'Review'} (${day(n.created_at)})`, () => md(n.body || ''), { class: 'previous-item' })))
      : null);
}

export async function render(ctx) {
  ctx.title('Growth');
  const [g, review] = await Promise.all([api.growth(), api.review()]);
  const names = new Map(review.projects.map((p) => [p.project, p.name]));
  const common = { showProject: true, onChange: ctx.reload };
  const ideas = prefs.allIdeas ? g.ideas : g.ideas.slice(0, IDEAS_SHOWN);
  return h('div', { class: 'page page-growth' },
    pageHead('Growth', `Traffic counted to ${day(g.as_of)}.`, [
      button('Add an idea', async () => { if (await experimentDialog({})) ctx.reload(); }, { kind: 'primary' }),
      button('Write the weekly review', () => {
        const el = document.getElementById('review');
        if (el) el.scrollIntoView({ block: 'start' });
        const box = document.getElementById('review-text');
        if (box) box.focus({ preventScroll: true });
      }),
    ]),
    block('Momentum', { count: g.momentum.length, note: 'Visitors in the last 7 days against the 7 before, biggest movers first. Weeks with days missing are not compared.' }, momentum(g.momentum)),
    block('Running experiments', { count: g.running.length },
      experimentTable(g.running, { ...common, emptyText: ['Nothing is running', 'Start the top idea below, then come back with the result.'] })),
    block('Ideas, best first', { count: g.ideas.length, note: 'Score = impact x confidence x ease, each from 1 to 10.' },
      experimentTable(ideas, { ...common, noun: 'Idea', emptyText: ['No ideas in the backlog', 'Add one here, or open a project\'s Growth tab and turn a playbook step into an idea.'] }),
      g.ideas.length > IDEAS_SHOWN ? h('p', null, button(prefs.allIdeas ? `Show the top ${IDEAS_SHOWN}` : `Show all ${num(g.ideas.length)} ideas`, () => { prefs.allIdeas = !prefs.allIdeas; ctx.reload(); }, { small: true })) : null),
    block('Blind spots', { note: 'Live projects only.' }, blindSpots(g.blind_spots)),
    block('Pattern gaps', { count: g.pattern_gaps.length, note: 'Patterns that live and building projects lack, most-missed first.', actions: h('a', { class: 'btn btn-small', href: '#/patterns' }, 'Open the grid') },
      patternGaps(g.pattern_gaps, names),
      g.pattern_gaps.length > GAPS_SHOWN ? h('p', null, button(prefs.allGaps ? `Show the top ${GAPS_SHOWN}` : `Show all ${num(g.pattern_gaps.length)} patterns`, () => { prefs.allGaps = !prefs.allGaps; ctx.reload(); }, { small: true })) : null),
    reviewBlock(review, ctx));
}
