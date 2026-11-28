// A product's till (its payment path, walked daily without paying): shared by the Tills page and a project's page.
import { h } from './dom.js';
import { num, ago, time, NONE } from './format.js';
import { chip, extLink } from './ui.js';

const TONE = { ok: 'good', closed: 'watch', broken: 'poor' };

export function tillChip(till) {
  return chip(till.state_word, TONE[till.state] || 'unknown',
    till.state && till.since ? `${till.state_word} since ${time(till.since)}` : null);
}

function checkState(c) {
  if (c.ok == null) return h('span', { class: 'muted' }, 'not checked');
  if (c.ok) return chip('passed', 'good');
  return c.closed ? chip('not on sale', 'watch') : chip('failed', 'poor');
}

/** One row per check: what it asks, what it expects, what it found. */
export function tillChecks(till) {
  return h('div', { class: 'scroll-x' }, h('table', { class: 'table table-stack' },
    h('thead', h('tr', h('th', { scope: 'col' }, 'Check'), h('th', { scope: 'col' }, 'Result'),
      h('th', { scope: 'col' }, 'Found'), h('th', { class: 'num', scope: 'col' }, 'Time'))),
    h('tbody', till.checks.map((c) => h('tr', null,
      h('th', { scope: 'row', class: 'c-name' }, h('span', { class: 'row-title' }, c.name),
        h('span', { class: 'row-sub' }, h('span', { class: 'mono' }, c.method), ' ', extLink(c.url)),
        h('span', { class: 'row-sub' }, `Passes when ${c.expects}.`)),
      h('td', { dataset: { label: 'Result' } }, checkState(c)),
      h('td', { dataset: { label: 'Found' } }, c.detail || h('span', { class: 'muted' }, NONE),
        c.ok === false && !c.closed && c.hint ? h('span', { class: 'row-sub tone-poor' }, c.hint) : null),
      h('td', { class: 'num', dataset: { label: 'Time' } }, c.ms != null ? `${num(c.ms)} ms` : NONE))))));
}

/** The one-line state: "Working, checked 3 hours ago" and since when. */
export function tillLine(till) {
  if (!till.state) return h('p', { class: 'muted' }, 'Not walked yet. The till collector walks every payment path once a day.');
  return h('p', null, tillChip(till), ' ',
    h('span', { title: time(till.checked_at) }, `checked ${ago(till.checked_at)}`),
    till.since ? h('span', { class: 'muted' }, `; ${till.state_word.toLowerCase()} since ${time(till.since)}`) : null,
    till.state !== 'ok' && till.last_ok_at ? h('span', { class: 'muted' }, `; last worked ${ago(till.last_ok_at)}`) : null);
}
