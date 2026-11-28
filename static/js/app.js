// Boot: the shell (navigation, theme, badges) and the page switcher.
import { h, clear } from './dom.js';
import { api } from './api.js';
import { day, num } from './format.js';
import { startRouter, go } from './router.js';
import { empty, button } from './ui.js';
import { hideTip } from './charts.js';
import * as overview from './pages/overview.js';
import * as project from './pages/project.js';
import * as patterns from './pages/patterns.js';
import * as plan from './pages/plan.js';
import * as growth from './pages/growth.js';
import * as agent from './pages/agent.js';
import * as inbox from './pages/inbox.js';
import * as sources from './pages/sources.js';
import * as revenue from './pages/revenue.js';
import * as analytics from './pages/analytics.js';
import * as chat from './pages/chat.js';
import * as tills from './pages/tills.js';
import * as demand from './pages/demand.js';
import * as spend from './pages/spend.js';
import { setCategories } from './forms.js';

const NAV = [
  { id: 'overview', href: '#/', label: 'Overview', key: 'o' },
  { id: 'revenue', href: '#/revenue', label: 'Revenue', key: 'r' },
  { id: 'analytics', href: '#/analytics', label: 'Analytics', key: 'n' },
  { id: 'patterns', href: '#/patterns', label: 'Patterns', key: 'p' },
  { id: 'plan', href: '#/plan', label: 'Plan', key: 'l' },
  { id: 'growth', href: '#/growth', label: 'Growth', key: 'g' },
  { id: 'spend', href: '#/spend', label: 'Spend', key: 'm' },
  { id: 'tills', href: '#/tills', label: 'Tills', key: 't' },
  { id: 'demand', href: '#/demand', label: 'Demand', key: 'd' },
  { id: 'agent', href: '#/agent', label: 'Gaffer', key: 'a', badge: 'awaiting_approval', badgeWord: 'waiting for approval' },
  { id: 'inbox', href: '#/inbox', label: 'Inbox', key: 'i', badge: 'inbox_new', badgeWord: 'to file' },
  { id: 'chat', href: '#/chat', label: 'Ask', key: 'c' },
  { id: 'sources', href: '#/sources', label: 'Sources', key: 's' },
];

const ROUTES = [
  { pattern: /^\/$/, page: overview, nav: 'overview' },
  { pattern: /^\/p\/([^/]+)(?:\/([a-z]+))?$/, page: project, nav: 'overview' },
  { pattern: /^\/revenue$/, page: revenue, nav: 'revenue' },
  { pattern: /^\/analytics$/, page: analytics, nav: 'analytics' },
  { pattern: /^\/patterns$/, page: patterns, nav: 'patterns' },
  { pattern: /^\/plan$/, page: plan, nav: 'plan' },
  { pattern: /^\/growth$/, page: growth, nav: 'growth' },
  { pattern: /^\/spend(?:\/(\d+))?$/, page: spend, nav: 'spend' },
  { pattern: /^\/tills$/, page: tills, nav: 'tills' },
  { pattern: /^\/demand(?:\/(\d+))?$/, page: demand, nav: 'demand' },
  { pattern: /^\/agent$/, page: agent, nav: 'agent' },
  { pattern: /^\/inbox$/, page: inbox, nav: 'inbox' },
  { pattern: /^\/chat(?:\/(\d+))?$/, page: chat, nav: 'chat' },
  { pattern: /^\/sources$/, page: sources, nav: 'sources' },
];

const main = document.getElementById('main');
const navEl = document.getElementById('nav');
const badges = new Map();
let renderToken = 0;
let currentMatch = null;
let started = false;       // the first page does not steal focus

// ---------- navigation ----------

function buildNav() {
  clear(navEl);
  for (const item of NAV) {
    const badge = item.badge ? h('span', { class: 'nav-badge num', hidden: true }) : null;
    if (badge) badges.set(item.badge, { el: badge, word: item.badgeWord });
    navEl.append(h('a', { href: item.href, class: 'nav-link', dataset: { nav: item.id }, title: `Keyboard: g then ${item.key}` }, h('span', item.label), badge));
  }
}

function markNav(id) {
  for (const link of navEl.querySelectorAll('.nav-link')) {
    if (link.dataset.nav === id) link.setAttribute('aria-current', 'page');
    else link.removeAttribute('aria-current');
  }
}

/** Counts beside Agent and Inbox, and the "numbers to" date. Any page that has the overview totals can pass them in. */
function setTotals(totals, asOf) {
  if (totals) {
    for (const [key, { el, word }] of badges) {
      const n = totals[key] || 0;
      el.hidden = n === 0;
      el.textContent = num(n);
      el.title = `${num(n)} ${word}`;
      el.setAttribute('aria-label', `${num(n)} ${word}`);
    }
  }
  const asof = document.getElementById('asof');
  if (asof && asOf) asof.textContent = `Traffic counted to ${day(asOf)}`;
}

async function refreshBadges() {
  try {
    const data = await api.overview();
    setTotals(data.totals, data.as_of);
    setCategories(data.categories);
  } catch (error) { /* the badges are a convenience; the page itself reports real failures */ }
}

// ---------- theme ----------

function currentTheme() {
  try {
    const stored = localStorage.getItem('sp.theme');
    return stored === 'light' || stored === 'dark' ? stored : 'auto';
  } catch (error) { return 'auto'; }
}

function buildTheme() {
  const host = document.getElementById('theme');
  const options = [['auto', 'Auto', 'Follow the system setting'], ['light', 'Light', 'Light theme'], ['dark', 'Dark', 'Dark theme']];
  const paint = () => {
    const now = currentTheme();
    for (const btn of host.querySelectorAll('button')) btn.setAttribute('aria-pressed', String(btn.dataset.theme === now));
  };
  clear(host);
  for (const [value, label, title] of options) {
    host.append(h('button', {
      type: 'button', class: 'theme-btn', title, dataset: { theme: value },
      onclick: () => {
        try {
          if (value === 'auto') localStorage.removeItem('sp.theme'); else localStorage.setItem('sp.theme', value);
        } catch (error) { /* not remembered, still applied below */ }
        if (value === 'auto') document.documentElement.removeAttribute('data-theme');
        else document.documentElement.setAttribute('data-theme', value);
        paint();
      },
    }, label));
  }
  paint();
}

// ---------- pages ----------

/** Enough about the focused control to find it again after the page is redrawn. */
function focusMark(el) {
  if (!el || el === document.body || !main.contains(el)) return null;
  const label = (node) => node.getAttribute('aria-label') || node.getAttribute('name') || node.textContent.trim().slice(0, 80);
  const mark = { fk: el.dataset.fk || null, tag: el.tagName, label: label(el), nth: 0 };
  if (!mark.fk) {
    const same = [...main.querySelectorAll(mark.tag)].filter((node) => label(node) === mark.label);
    mark.nth = Math.max(0, same.indexOf(el));
  }
  return mark;
}

function refocus(mark) {
  if (!mark) return;
  let target = mark.fk ? main.querySelector(`[data-fk="${CSS.escape(mark.fk)}"]`) : null;
  if (!target && mark.label) {
    const same = [...main.querySelectorAll(mark.tag)].filter((node) => (
      (node.getAttribute('aria-label') || node.getAttribute('name') || node.textContent.trim().slice(0, 80)) === mark.label));
    target = same[mark.nth] || same[0] || null;
  }
  if (target && !target.disabled) target.focus({ preventScroll: true });
}

async function show(match, { keepScroll = false } = {}) {
  const token = renderToken += 1;
  currentMatch = match;
  hideTip();
  const scroll = keepScroll ? window.scrollY : 0;
  const mark = keepScroll ? focusMark(document.activeElement) : null;
  if (!keepScroll) for (const open of document.querySelectorAll('dialog[open]')) open.close();
  if (!match) {
    markNav(null);
    document.title = 'Not found - Side Project Tracker';
    clear(main).append(empty('There is no page at this address', 'Pick a section from the navigation.',
      h('a', { class: 'btn', href: '#/' }, 'Open the overview')));
    return;
  }
  markNav(match.route.nav);
  main.setAttribute('aria-busy', 'true');
  const slow = setTimeout(() => {
    if (token === renderToken && !keepScroll) clear(main).append(h('p', { class: 'loading' }, 'Loading'));
  }, 250);
  const ctx = {
    params: match.params,
    query: match.query,
    path: match.path,
    reload: () => (token === renderToken ? show(match, { keepScroll: true }) : Promise.resolve()),
    go,
    setTotals,
    refreshBadges,
    title: (text) => { document.title = text ? `${text} - Side Project Tracker` : 'Side Project Tracker'; },
    alive: () => token === renderToken,
  };
  try {
    const node = await match.route.page.render(ctx);
    if (token !== renderToken) return;
    clearTimeout(slow);
    clear(main).append(node);
    main.removeAttribute('aria-busy');
    if (keepScroll) {
      window.scrollTo(0, scroll);
      refocus(mark);
    } else {
      window.scrollTo(0, 0);
      if (started) main.focus({ preventScroll: true });     // keyboard and screen-reader users land on the new page
    }
    started = true;
  } catch (error) {
    if (token !== renderToken) return;
    clearTimeout(slow);
    main.removeAttribute('aria-busy');
    const notFound = error && error.status === 404;
    document.title = `${notFound ? 'Not found' : 'Could not load'} - Side Project Tracker`;
    clear(main).append(empty(
      notFound ? 'Not found' : 'This page could not be loaded',
      error && error.message ? error.message : String(error),
      h('div', { class: 'empty-actions' },
        button('Try again', () => show(match)), h('a', { class: 'btn', href: '#/' }, 'Open the overview'))));
    if (!(error && typeof error.status === 'number')) console.error(error);
  }
}

buildNav();
buildTheme();
document.body.append(h('datalist', { id: 'category-names' }));
document.body.append(h('datalist', { id: 'metric-names' },
  ['visitors_7d', 'visitors_30d', 'views_7d', 'views_30d', 'revenue_30d', 'uptime', 'stars', 'forks', 'subscribers', 'mrr_gbp', 'signups']
    .map((name) => h('option', { value: name }))));
startRouter(ROUTES, (match) => {
  const samePage = match && currentMatch && match.path === currentMatch.path;
  show(match, { keepScroll: Boolean(samePage) });
});
refreshBadges();

// Keyboard: "g" then a letter jumps between sections (o r n p l g m t d a i c s), unless typing in a field.
let chord = 0;
const JUMP = Object.fromEntries(NAV.map((item) => [item.key, item.href]));
document.addEventListener('keydown', (event) => {
  const t = event.target;
  if (event.metaKey || event.ctrlKey || event.altKey) return;
  if (t && (t.isContentEditable || /^(INPUT|TEXTAREA|SELECT)$/.test(t.tagName) || (t.closest && t.closest('dialog')))) return;
  const now = Date.now();
  if (now - chord < 1200 && JUMP[event.key]) { chord = 0; go(JUMP[event.key]); event.preventDefault(); return; }
  chord = event.key === 'g' ? now : 0;
});
