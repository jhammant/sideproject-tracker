// The create / edit dialogs for every kind of row, in one place so each page asks the same questions.
import { ownerName } from './identity.js';
import { api } from './api.js';
import { toast, formDialog, confirmDialog, attempt } from './ui.js';
import { projects, projectOptions, forgetProjects } from './store.js';

export const KINDS = ['product', 'site', 'game', 'api', 'oss', 'tool', 'idea'];
export const STATUSES = ['idea', 'building', 'live', 'paused', 'retired'];
/** 'retired' is the stored word for an archived project: kept with its history, hidden from the everyday views. */
export const STATUS_OPTIONS = [['idea', 'Idea'], ['building', 'Building'], ['live', 'Live'], ['paused', 'Paused'], ['retired', 'Archived']];
export const statusWord = (status) => (status === 'retired' ? 'archived' : status);

/** Fill the list the Family field offers: the families in use, then the suggested ones. */
export function setCategories(names) {
  const list = document.getElementById('category-names');
  if (list && Array.isArray(names)) list.replaceChildren(...names.map((name) => Object.assign(document.createElement('option'), { value: name })));
}
export const REVENUE_MODELS = [['', 'Not decided'], ['ads', 'Ads'], ['subscriptions', 'Subscriptions'], ['one-off', 'One-off'], ['affiliate', 'Affiliate'], ['none', 'None']];
export const AGENT_MODES = [['auto', 'Auto: acts on its own'], ['propose', 'Propose: everything needs approval'], ['off', 'Off: hands off']];
export const LANES = ['now', 'next', 'later', 'done'];
export const LANE_LABEL = { now: 'Now', next: 'Next', later: 'Later', done: 'Done' };
export const TASK_KINDS = ['build', 'growth', 'ops', 'fix'];
export const CHANNELS = [['', 'No channel'], 'seo', 'ads', 'launch', 'content', 'product', 'pricing', 'partnerships', 'email'];
export const ACTION_KINDS = ['audit', 'code', 'seo', 'submit', 'launch', 'content', 'outreach', 'monetise', 'ops'];
const PRIORITIES = [[1, '1 (top)'], [2, '2'], [3, '3'], [4, '4'], [5, '5']];
const SCORES = Array.from({ length: 10 }, (unused, i) => [i + 1, String(i + 1)]);
const OWNERS = [['owner', ownerName], ['agent', 'Gaffer']];

/** What an action may move to from each status through PATCH (approve and reject have their own buttons). */
export const ACTION_MOVES = {
  proposed: ['running', 'done', 'failed'],
  approved: ['running', 'done', 'failed'],
  running: ['done', 'failed'],
  failed: ['running', 'proposed'],
  done: [],
  rejected: [],
};

async function projectField(lock, noneLabel, required = false) {
  if (lock) return null;                       // on a project page the project is fixed
  const list = await projects();
  return { name: 'project', label: 'Project', type: 'project', required, options: projectOptions(list, noneLabel) };
}

const withProject = (lock, values) => (lock ? { ...values, project: lock } : values);

/** Generic create-or-edit for the five planning resources. */
async function planningDialog({ res, noun, row, lock, defaults, fields, noneLabel, needsProject }) {
  const pf = await projectField(lock, noneLabel, needsProject);
  const all = pf ? [pf, ...fields] : fields;
  const values = row ? { ...row, project: row.project || '' } : { project: '', ...defaults };
  return formDialog({
    title: row ? `Edit ${noun}` : `Add ${noun}`,
    fields: all,
    values,
    submitLabel: row ? 'Save changes' : `Add ${noun}`,
    onSubmit: async (read, changed) => {
      if (row) {
        if (!Object.keys(changed).length) { toast('Nothing changed'); return row; }
        const saved = await api.update(res, row.id, changed);
        toast(`Saved the ${noun}`);
        return saved;
      }
      const saved = await api.create(res, withProject(lock, read));
      toast(`Added the ${noun}`);
      return saved;
    },
  });
}

export function taskDialog({ row, lock, defaults } = {}) {
  return planningDialog({
    res: 'tasks', noun: 'task', row, lock, noneLabel: 'Whole portfolio',
    defaults: { lane: 'next', kind: 'build', owner: 'owner', priority: 3, ...defaults },
    fields: [
      { name: 'title', label: 'Task', required: true, wide: true },
      { name: 'detail', label: 'Detail', type: 'textarea', help: 'Markdown' },
      { name: 'lane', label: 'Lane', type: 'select', options: LANES.map((l) => [l, LANE_LABEL[l]]) },
      { name: 'kind', label: 'Kind', type: 'select', options: TASK_KINDS },
      { name: 'owner', label: 'Owner', type: 'select', options: OWNERS },
      { name: 'priority', label: 'Priority', type: 'select', numeric: true, options: PRIORITIES },
      { name: 'due', label: 'Due', type: 'date' },
    ],
  });
}

export function goalDialog({ row, lock, defaults } = {}) {
  return planningDialog({
    res: 'goals', noun: 'goal', row, lock, noneLabel: 'Whole portfolio',
    defaults: { status: 'open', ...defaults },
    fields: [
      { name: 'title', label: 'Goal', required: true, wide: true },
      { name: 'metric', label: 'Metric', list: 'metric-names', help: 'Progress is worked out when this names a number we hold, such as visitors_30d, revenue_30d or stars' },
      { name: 'baseline', label: 'Starting from', type: 'number' },
      { name: 'target', label: 'Target', type: 'number' },
      { name: 'due', label: 'Due', type: 'date' },
      { name: 'status', label: 'Status', type: 'select', options: ['open', 'hit', 'missed', 'dropped'] },
    ],
  });
}

export function noteDialog({ row, lock, defaults } = {}) {
  return planningDialog({
    res: 'notes', noun: 'note', row, lock, noneLabel: 'Whole portfolio',
    defaults: { kind: 'note', author: 'owner', ...defaults },
    fields: [
      { name: 'kind', label: 'Kind', type: 'select', options: ['note', 'decision', 'review'] },
      { name: 'author', label: 'Written by', type: 'select', options: OWNERS },
      { name: 'title', label: 'Title', wide: true },
      { name: 'body', label: 'Text', type: 'textarea', rows: 8, help: 'Markdown. A note needs a title or some text.' },
    ],
  });
}

export function experimentDialog({ row, lock, defaults } = {}) {
  return planningDialog({
    res: 'experiments', noun: row && row.status !== 'idea' ? 'experiment' : 'idea', row, lock, noneLabel: 'Choose a project', needsProject: true,
    defaults: { status: 'idea', verdict: '', channel: '', impact: 5, confidence: 5, ease: 5, author: 'owner', ...defaults },
    fields: [
      { name: 'title', label: 'Title', required: true, wide: true },
      { name: 'hypothesis', label: 'Hypothesis', type: 'textarea', rows: 2, help: 'What you believe will happen, and why' },
      { name: 'change', label: 'Change', type: 'textarea', rows: 2, help: 'What will be done' },
      { name: 'channel', label: 'Channel', type: 'select', options: CHANNELS },
      { name: 'metric', label: 'Metric', list: 'metric-names' },
      { name: 'impact', label: 'Impact (1-10)', type: 'select', numeric: true, options: SCORES },
      { name: 'confidence', label: 'Confidence (1-10)', type: 'select', numeric: true, options: SCORES },
      { name: 'ease', label: 'Ease (1-10)', type: 'select', numeric: true, options: SCORES },
      { name: 'status', label: 'Status', type: 'select', options: ['idea', 'running', 'done', 'dropped'] },
      { name: 'baseline', label: 'Baseline', type: 'number' },
      { name: 'target', label: 'Target', type: 'number' },
      { name: 'result', label: 'Result', type: 'number' },
      { name: 'verdict', label: 'Verdict', type: 'select', options: [['', 'No verdict yet'], 'win', 'loss', 'inconclusive'] },
      { name: 'min_count', label: 'Fewest events worth reading', type: 'int', min: 1, help: 'Needed to start it' },
      { name: 'read_on', label: 'Read on', type: 'date', help: 'Needed to start it: after today. It is not read before' },
      { name: 'pages', label: 'Pages', type: 'tags', help: 'The page group it changes, comma separated' },
      { name: 'started', label: 'Started', type: 'date' },
      { name: 'ended', label: 'Ended', type: 'date' },
      { name: 'learnings', label: 'What was learned', type: 'textarea', rows: 3, help: 'Markdown' },
    ],
  });
}

export function costDialog({ row, lock, defaults } = {}) {
  return planningDialog({
    res: 'costs', noun: 'cost', row, lock, noneLabel: 'Shared across projects',
    defaults: { period: 'month', amount_gbp: 0, ...defaults },
    fields: [
      { name: 'item', label: 'What it pays for', required: true, wide: true },
      { name: 'amount_gbp', label: 'Amount (GBP)', type: 'number', min: 0, step: '0.01', required: true },
      { name: 'period', label: 'Charged', type: 'select', options: [['month', 'Every month'], ['year', 'Every year'], ['once', 'Once']] },
      { name: 'renews_on', label: 'Renews on', type: 'date', help: 'Shows in the attention list 30 days before' },
      { name: 'note', label: 'Note', type: 'textarea', rows: 2 },
    ],
  });
}

/** Log an action by hand, or edit one. Status options follow the moves the server allows. */
export async function actionDialog({ row, lock, defaults } = {}) {
  const common = [
    { name: 'title', label: 'Action', required: true, wide: true },
    { name: 'kind', label: 'Kind', type: 'select', options: ACTION_KINDS },
  ];
  const text = [
    { name: 'detail', label: 'What and why', type: 'textarea', rows: 5, help: 'Markdown. Put the full draft here for anything that needs approval.' },
    { name: 'result', label: 'What happened', type: 'textarea', rows: 3, help: 'Markdown' },
    { name: 'evidence_url', label: 'Evidence link', type: 'url', wide: true, placeholder: 'https://' },
  ];
  if (row) {
    const moves = ACTION_MOVES[row.status] || [];
    const fields = [...common,
      { name: 'status', label: 'Status', type: 'select', options: [row.status, ...moves], help: moves.length ? '' : 'This status is final' },
      { name: 'risk', label: 'Risk', type: 'select', options: row.risk === 'approval' ? [['approval', 'Needs approval']] : [['auto', 'Agent may just do it'], ['approval', 'Needs approval']] },
      ...text];
    return formDialog({
      title: 'Edit action', fields, values: row, wide: true,
      onSubmit: async (read, changed) => {
        if (!Object.keys(changed).length) { toast('Nothing changed'); return row; }
        const saved = await api.patchAction(row.id, changed);
        toast('Saved the action');
        return saved;
      },
    });
  }
  const pf = await projectField(lock, 'Whole portfolio');
  const fields = [...(pf ? [pf] : []), ...common,
    { name: 'status', label: 'Status', type: 'select', options: ['proposed', 'running', 'done', 'failed'] },
    { name: 'risk', label: 'Risk', type: 'select', options: [['auto', 'Agent may just do it'], ['approval', 'Needs approval']] },
    { name: 'author', label: 'Logged by', type: 'select', options: OWNERS },
    ...text];
  return formDialog({
    title: 'Log an action', fields, wide: true, submitLabel: 'Log the action',
    values: { project: '', kind: 'ops', status: 'done', risk: 'auto', author: 'owner', ...defaults },
    onSubmit: async (read) => {
      const saved = await api.createAction(withProject(lock, read));
      toast('Logged the action');
      return saved;
    },
  });
}

export function projectFieldSpecs({ create = false } = {}) {
  return [
    { name: 'name', label: 'Name', required: true },
    ...(create ? [{ name: 'slug', label: 'Slug', help: 'Lowercase letters, digits and dashes. Left empty, it is made from the name. It cannot be changed later.' }] : []),
    { name: 'tagline', label: 'Tagline', wide: true },
    { name: 'kind', label: 'Kind', type: 'select', options: KINDS },
    { name: 'category', label: 'Family', list: 'category-names', help: 'The group it is filed under, such as Everyday utilities or Games and kids. Pick one from the list or type a new one' },
    { name: 'status', label: 'Status', type: 'select', options: STATUS_OPTIONS },
    { name: 'priority', label: 'Priority', type: 'select', numeric: true, options: PRIORITIES },
    { name: 'agent_mode', label: 'Gaffer', type: 'select', options: AGENT_MODES },
    { name: 'url', label: 'URL', type: 'url', placeholder: 'https://' },
    ...(create ? [{ name: 'hosts', label: 'Hosts', type: 'tags', help: 'Comma separated. The first is the primary host.' }] : []),
    { name: 'repo', label: 'Repository', placeholder: 'owner/name', help: 'On GitHub, or a full URL' },
    { name: 'local_path', label: 'Path on the Mac' },
    { name: 'hosting', label: 'Hosting', help: 'self-hosted, aws, railway, vercel, github or none' },
    { name: 'revenue_model', label: 'Revenue model', type: 'select', options: REVENUE_MODELS },
    { name: 'north_star', label: 'North star metric', list: 'metric-names', help: 'The one number this project is judged on' },
    { name: 'north_star_target', label: 'North star target', type: 'number' },
    { name: 'launched_on', label: 'Launched on', type: 'date' },
    { name: 'tags', label: 'Tags', type: 'tags', help: 'Comma separated' },
    { name: 'description', label: 'Description', type: 'textarea', rows: 5, help: 'Markdown' },
  ];
}

export function newProjectDialog(defaults = {}) {
  return formDialog({
    title: 'Add a project', wide: true, submitLabel: 'Add the project',
    fields: projectFieldSpecs({ create: true }),
    values: { kind: 'site', status: 'live', priority: 3, agent_mode: 'auto', revenue_model: '', ...defaults },
    onSubmit: async (read) => {
      const body = { ...read };
      if (!body.slug) delete body.slug;
      const saved = await api.createProject(body);
      forgetProjects();
      toast(`Added ${saved.name}`);
      return saved;
    },
  });
}

/** Ask, then delete a planning row. Resolves true when it was deleted. */
export async function removeRow(res, row, what) {
  const sure = await confirmDialog({ title: `Delete this ${what}?`, message: `"${row.title || row.item || 'Untitled'}" will be deleted. This cannot be undone.` });
  if (!sure) return false;
  return Boolean(await attempt(() => api.remove(res, row.id), `Deleted the ${what}`));
}
