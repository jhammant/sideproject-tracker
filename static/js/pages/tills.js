// #/tills  Can each earning product still take a payment? Every payment path, walked daily without paying.
import { h } from '../dom.js';
import { num, ago, time } from '../format.js';
import { api } from '../api.js';
import { pageHead, block, empty, button, toast, notice, extLink, projectLink } from '../ui.js';
import { tillChip, tillChecks, tillLine } from '../tills.js';

export async function render(ctx) {
  ctx.title('Tills');
  const data = await api.tills();
  const c = data.counts;

  const walkNow = button('Walk every till now', async () => {
    try {
      const run = await api.collect('till');
      if (run.ok === false) notice(`The till walk failed: ${run.error || 'no reason given'}`);
      else toast(run.summary || 'Walked');
    } catch (error) {
      notice(`The tills could not be walked: ${error.message}`);
    }
    ctx.reload();
  }, { fk: 'walk-tills', title: 'Requests each payment path now (about half a minute). Nothing is bought.' });

  const summary = data.checked_at
    ? `${num(c.ok)} working, ${num(c.broken)} broken, ${num(c.closed)} not on sale yet${c.unchecked ? `, ${num(c.unchecked)} not checked` : ''}. Last walked ${ago(data.checked_at)} (${time(data.checked_at)}).`
    : 'Not walked yet. The first walk runs by itself soon after the app starts, then once a day.';

  const rows = h('div', { class: 'scroll-x' }, h('table', { class: 'table table-stack' },
    h('thead', h('tr', h('th', { scope: 'col' }, 'Product'), h('th', { scope: 'col' }, 'Till'), h('th', { scope: 'col' }, 'What is wrong'), h('th', { scope: 'col' }, 'Checked'))),
    h('tbody', data.products.map((p) => h('tr', null,
      h('th', { scope: 'row', class: 'c-name' }, projectLink(p.slug, p.name), h('span', { class: 'row-sub' }, p.price), h('span', { class: 'row-sub' }, extLink(p.page))),
      h('td', { dataset: { label: 'Till' } }, tillChip(p), p.archived ? h('span', { class: 'row-sub' }, 'archived: not walked') : null),
      h('td', { dataset: { label: 'What is wrong' } }, p.problems.length
        ? h('ul', { class: 'reasons' }, p.problems.map((line) => h('li', { class: 'tone-poor' }, line)))
        : h('span', { class: 'muted' }, p.state === 'closed' ? 'The product says it is not on sale yet.' : p.state ? 'Nothing' : 'Not checked yet')),
      h('td', { dataset: { label: 'Checked' } }, p.checked_at ? h('span', { title: time(p.checked_at) }, ago(p.checked_at)) : h('span', { class: 'muted' }, 'never')))))));

  return h('div', { class: 'page page-tills' },
    pageHead('Tills', 'Each earning product\'s payment path, walked once a day without paying: the pricing page and its buy button, the Stripe links on it, and a request the checkout must refuse before it reaches Stripe. Discord hears once when a till breaks and once when it works again.', [walkNow]),
    h('p', { class: `callout${c.broken ? '' : ' callout-quiet'}` }, summary),
    data.products.length ? block('Every till', { count: data.products.length }, rows) : empty('No tills', 'The catalogue is empty.'),
    data.products.map((p) => block(p.name, { note: p.price, actions: [projectLink(p.slug, 'Project page')] },
      tillLine(p), tillChecks(p))),
    h('p', { class: 'muted' }, 'A Stripe payment link answers 200 whether or not it is still active; only Stripe\'s own API can say it is live. TermTally\'s checkout is never posted to: it creates a Stripe session and emails you.'));
}
