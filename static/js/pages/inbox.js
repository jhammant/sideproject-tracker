// #/inbox  Things the collectors found that no project owns yet: file them, make a project from them, or ignore them.
import { h } from '../dom.js';
import { num, ago, day, plural, titleCase, safeUrl } from '../format.js';
import { api } from '../api.js';
import { projects as loadProjects, projectOptions, forgetProjects } from '../store.js';
import { pageHead, block, empty, button, select, labelled, chip, attempt, toast, notice, formDialog, extLink, projectLink } from '../ui.js';
import { KINDS, STATUSES } from '../forms.js';

const prefs = { state: 'new', kind: 'all' };
let selected = new Set();

const KIND_LABEL = { host: 'Host', repo: 'GitHub repo', loom_app: 'App in loom', local_repo: 'Repo on the Mac', hlsite: 'Static page', railway: 'Railway project' };

/** A one-line description of what was found, per kind. Every value is text. */
function describe(item) {
  const d = item.detail || {};
  const parts = [];
  const add = (x) => { if (x != null && x !== '' && x !== false) parts.push(x); };
  switch (item.kind) {
    case 'host':
      add(d.visitors_7d != null ? `${num(d.visitors_7d)} visitors and ${num(d.views_7d || 0)} views in 7 days` : null);
      add(d.calls_7d ? `${num(d.calls_7d)} API calls` : null);
      add(d.days_seen != null ? `seen on ${plural(d.days_seen, 'day')}` : null);
      add(d.source ? `counted by ${d.source}` : null);
      break;
    case 'repo':
      add(d.description); add(d.language);
      add(d.stars != null ? plural(d.stars, 'star') : null);
      add(d.pushed_at ? `pushed ${ago(d.pushed_at)}` : null);
      add(d.archived ? 'archived' : null);
      break;
    case 'loom_app':
      add(d.description); add(d.access ? `${d.access} access` : null); add(d.status); add(d.runtime);
      break;
    case 'local_repo':
      add(d.remote || 'no remote');
      add(d.last_commit ? `last commit ${ago(d.last_commit)}` : null);
      add(d.commits_30d != null ? `${plural(d.commits_30d, 'commit')} in 30 days` : null);
      add(d.dirty ? 'uncommitted changes' : null);
      break;
    case 'hlsite':
      add(d.title && d.title !== item.label ? d.title : null); add(d.kind);
      add(d.listed === true ? 'listed' : d.listed === false ? 'not listed' : null);
      add(d.updated ? `updated ${day(d.updated)}` : null);
      break;
    case 'railway':
      add(Array.isArray(d.services) && d.services.length ? `services: ${d.services.join(', ')}` : null);
      break;
    default: break;
  }
  add(d.why);
  return parts.join('; ');
}

function itemLink(item) {
  const d = item.detail || {};
  const url = item.kind === 'host' ? `https://${item.key}`
    : item.kind === 'repo' ? (d.url || `https://github.com/${item.key}`)
      : item.kind === 'loom_app' ? d.public_url
        : item.kind === 'hlsite' ? (d.url || item.key) : null;
  return safeUrl(url);
}

async function fileUnder(item, projects) {
  return formDialog({
    title: `File ${item.label || item.key}`, submitLabel: 'File it',
    intro: { host: 'The host is added to the project.', repo: 'The project\'s repository is set to this one.', local_repo: 'The project\'s path on the Mac is set.', loom_app: 'The project\'s URL and hosting are filled in when empty, and free hosts are added.', hlsite: 'The project\'s URL is filled in when empty.', railway: 'The project\'s hosting is set to railway when empty.' }[item.kind],
    fields: [{ name: 'project', label: 'Project', type: 'project', required: true, options: projectOptions(projects, 'Choose a project') }],
    values: { project: '' },
    onSubmit: async (read) => {
      const out = await api.assign(item.id, { project: read.project });
      forgetProjects();
      toast(`Filed under ${out.project.name}`);
      return out;
    },
  });
}

async function createFrom(item) {
  return formDialog({
    title: `Make a project from ${item.label || item.key}`, submitLabel: 'Create the project',
    intro: 'Leave a field empty to let it default from what was found (name, URL, kind, repository, hosting and tagline).',
    fields: [
      { name: 'name', label: 'Name', placeholder: item.label || item.key },
      { name: 'kind', label: 'Kind', type: 'select', options: [['', 'Decide from the item'], ...KINDS.map((k) => [k, titleCase(k)])] },
      { name: 'status', label: 'Status', type: 'select', options: [['', 'Default (live)'], ...STATUSES.map((s) => [s, titleCase(s)])] },
      { name: 'priority', label: 'Priority', type: 'select', options: [['', 'Default (3)'], ['1', '1 (top)'], '2', '3', '4', '5'] },
      { name: 'tagline', label: 'Tagline', wide: true },
    ],
    values: { name: '', kind: '', status: '', priority: '', tagline: '' },
    onSubmit: async (read) => {
      const create = {};
      for (const key of ['name', 'kind', 'status', 'tagline']) if (read[key]) create[key] = read[key];
      if (read.priority) create.priority = Number(read.priority);
      const out = await api.assign(item.id, { create });
      forgetProjects();
      toast(`Created ${out.project.name}`);
      return out;
    },
  });
}

export async function render(ctx) {
  ctx.title('Inbox');
  const [data, projects] = await Promise.all([api.inbox(prefs.state, prefs.kind === 'all' ? null : prefs.kind), loadProjects()]);
  const items = data.items;
  const ids = new Set(items.map((i) => i.id));
  selected = new Set([...selected].filter((id) => ids.has(id)));
  const onChange = () => { ctx.refreshBadges(); ctx.reload(); };
  const canIgnore = (item) => item.state !== 'ignored';
  const ignorable = items.filter(canIgnore);

  const bulkBtn = h('button', { type: 'button', class: 'btn', dataset: { fk: 'bulk-ignore' } });
  const allBox = h('input', { type: 'checkbox', 'aria-label': 'Select every item shown', dataset: { fk: 'select-all' } });
  const boxes = new Map();
  const paintBulk = () => {
    bulkBtn.textContent = selected.size ? `Ignore ${plural(selected.size, 'selected item')}` : 'Ignore selected';
    bulkBtn.disabled = selected.size === 0;
    allBox.checked = ignorable.length > 0 && selected.size === ignorable.length;
    allBox.indeterminate = selected.size > 0 && selected.size < ignorable.length;
  };
  allBox.addEventListener('change', () => {
    selected = new Set(allBox.checked ? ignorable.map((i) => i.id) : []);
    for (const [id, box] of boxes) box.checked = selected.has(id);
    paintBulk();
  });
  bulkBtn.addEventListener('click', async () => {
    const todo = [...selected];
    bulkBtn.disabled = true;
    let done = 0; let failed = 0; let lastError = '';
    for (const id of todo) {
      bulkBtn.textContent = `Ignoring ${done + failed + 1} of ${todo.length}`;
      try { await api.ignore(id); done += 1; selected.delete(id); } catch (error) { failed += 1; lastError = error.message; }
    }
    if (done) toast(`Ignored ${plural(done, 'item')}`);
    if (failed) notice(`${plural(failed, 'item')} could not be ignored: ${lastError}`);
    onChange();
  });

  const rows = items.map((item) => {
    const link = itemLink(item);
    const box = canIgnore(item) ? h('input', { type: 'checkbox', checked: selected.has(item.id), 'aria-label': `Select ${item.label || item.key}`, dataset: { fk: `sel-${item.id}` } }) : null;
    if (box) {
      boxes.set(item.id, box);
      box.addEventListener('change', () => { if (box.checked) selected.add(item.id); else selected.delete(item.id); paintBulk(); });
    }
    const text = describe(item);
    return h('tr', null,
      h('td', { class: 'c-check' }, box),
      h('th', { scope: 'row', class: 'c-name' },
        h('span', { class: 'row-title' }, item.label || item.key),
        item.label && item.label !== item.key ? h('span', { class: 'row-sub mono cut' }, item.key) : null,
        link ? h('span', { class: 'row-sub' }, extLink(link, 'Open it')) : null),
      h('td', { dataset: { label: 'Kind' } }, chip(KIND_LABEL[item.kind] || item.kind)),
      h('td', { class: 'c-summary', dataset: { label: 'What was found' } }, text || h('span', { class: 'muted' }, 'No detail recorded')),
      h('td', { dataset: { label: 'Seen' } }, h('span', { title: `First seen ${day(item.first_seen)}` }, ago(item.last_seen)),
        item.state === 'assigned' ? h('span', { class: 'row-sub' }, 'filed under ', projectLink(item.project, item.project_name)) : null,
        prefs.state === 'all' && item.state !== 'assigned' ? h('span', { class: 'row-sub' }, item.state) : null),
      h('td', { class: 'c-actions', dataset: { label: 'Actions' } }, h('div', { class: 'row-actions' },
        button(item.state === 'assigned' ? 'Move' : 'File under', async () => { if (await fileUnder(item, projects)) onChange(); }, { small: true, fk: `file-${item.id}`, ariaLabel: `File ${item.label || item.key} under a project` }),
        item.state === 'assigned' ? null : button('Make a project', async () => {
          const out = await createFrom(item);
          if (out && out.project) { ctx.refreshBadges(); ctx.go(`#/p/${encodeURIComponent(out.project.slug)}/settings`); }
        }, { small: true, ariaLabel: `Make a project from ${item.label || item.key}` }),
        canIgnore(item) ? button('Ignore', async () => { if (await attempt(() => api.ignore(item.id), `Ignored ${item.label || item.key}`)) { selected.delete(item.id); onChange(); } }, { small: true, kind: 'quiet', fk: `ignore-${item.id}`, ariaLabel: `Ignore ${item.label || item.key}` }) : null)));
  });
  paintBulk();

  const c = data.counts || {};
  const states = [['new', 'New'], ['assigned', 'Filed'], ['ignored', 'Ignored'], ['all', 'All']];
  const tabs = h('div', { class: 'segmented', role: 'group', 'aria-label': 'Which items to show' }, states.map(([value, label]) => h('button', {
    type: 'button', class: 'seg', 'aria-pressed': String(prefs.state === value), dataset: { fk: `state-${value}` },
    onclick: () => { prefs.state = value; selected = new Set(); ctx.reload(); },
  }, label, value === 'all' ? null : h('span', { class: 'count num' }, num(c[value] || 0)))));
  const kinds = h('div', { class: 'filters' }, tabs,
    labelled('Kind', select([['all', 'Any kind'], ...Object.entries(KIND_LABEL)], prefs.kind, { onchange: (e) => { prefs.kind = e.target.value; selected = new Set(); ctx.reload(); }, dataset: { fk: 'inbox-kind' } })),
    ignorable.length ? bulkBtn : null,
    h('p', { class: 'table-count', role: 'status' }, plural(items.length, 'item')));

  const emptyText = {
    new: ['The inbox is empty', 'Everything the collectors found is filed or ignored. New hosts, repos and apps appear here as they are spotted. Run the collectors from Sources to look again.'],
    assigned: ['Nothing has been filed yet', 'Items you file under a project are listed here.'],
    ignored: ['Nothing is ignored', 'Items you ignore stay ignored however often they are found again.'],
    all: ['Nothing has been found yet', 'Run the collectors from Sources, or the Mac sync, to fill the inbox.'],
  }[prefs.state];

  return h('div', { class: 'page page-inbox' },
    pageHead('Inbox', 'Hosts, repositories and apps that were found automatically and belong to no project yet.'),
    block('Found', null, kinds,
      items.length ? h('div', { class: 'scroll-x' }, h('table', { class: 'table table-stack inbox-table' },
        h('thead', h('tr', h('th', { class: 'c-check', scope: 'col' }, ignorable.length ? allBox : null), h('th', { scope: 'col' }, 'Item'), h('th', { scope: 'col' }, 'Kind'), h('th', { scope: 'col' }, 'What was found'), h('th', { scope: 'col' }, 'Seen'), h('th', { scope: 'col' }, h('span', { class: 'sr' }, 'Actions')))),
        h('tbody', rows)))
        : empty(emptyText[0], emptyText[1], prefs.state === 'new' ? h('a', { class: 'btn', href: '#/sources' }, 'Open Sources') : null)));
}
