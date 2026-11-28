// The one place that talks to the server. Errors carry the server's own message (`detail`).
export class ApiError extends Error {
  constructor(message, status, errors) {
    super(message);
    this.name = 'ApiError';
    this.status = status;
    this.errors = errors || [];      // [{field, message}] on a 422
  }
}

// Approving spending can need the owner's key (SP_OWNER_KEY on the server). It is asked for once, kept in this browser
// only, and sent only with approvals.
const OWNER_KEY = 'sp-owner-key';

async function request(method, path, body, retried) {
  const init = { method, headers: { Accept: 'application/json' } };
  if (body !== undefined) {
    init.headers['Content-Type'] = 'application/json';
    init.body = JSON.stringify(body);
  }
  const key = /\/approve$/.test(path) ? localStorage.getItem(OWNER_KEY) : null;
  if (key) init.headers['X-Owner-Key'] = key;
  let response;
  try {
    response = await fetch(path, init);
  } catch (error) {
    throw new ApiError('Could not reach the server. Check the connection and try again.', 0);
  }
  let data = null;
  const text = await response.text();
  if (text) {
    try { data = JSON.parse(text); } catch (error) { data = null; }
  }
  if (response.status === 403 && response.headers.get('X-Owner-Key') === 'needed' && !retried) {
    const typed = window.prompt('Approving spending needs your key (SP_OWNER_KEY on the server). It is kept in this browser only.');
    if (typed && typed.trim()) {
      localStorage.setItem(OWNER_KEY, typed.trim());
      return request(method, path, body, true);
    }
  }
  if (!response.ok) {
    const detail = data && typeof data.detail === 'string' ? data.detail : `The server answered ${response.status}.`;
    throw new ApiError(detail, response.status, data && Array.isArray(data.errors) ? data.errors : []);
  }
  return data;
}

function query(params) {
  const q = new URLSearchParams();
  for (const [key, value] of Object.entries(params || {})) {
    if (value != null && value !== '') q.set(key, value);
  }
  const text = q.toString();
  return text ? `?${text}` : '';
}

const enc = encodeURIComponent;

export const api = {
  get: (path, params) => request('GET', path + query(params)),
  post: (path, body) => request('POST', path, body),
  patch: (path, body) => request('PATCH', path, body),
  del: (path) => request('DELETE', path),

  overview: () => api.get('/api/overview'),
  projects: (params) => api.get('/api/projects', params),
  project: (slug) => api.get(`/api/projects/${enc(slug)}`),
  createProject: (body) => api.post('/api/projects', body),
  patchProject: (slug, body) => api.patch(`/api/projects/${enc(slug)}`, body),
  deleteProject: (slug) => api.del(`/api/projects/${enc(slug)}`),
  addHost: (slug, body) => api.post(`/api/projects/${enc(slug)}/hosts`, body),
  patchHost: (id, body) => api.patch(`/api/hosts/${enc(id)}`, body),
  deleteHost: (id) => api.del(`/api/hosts/${enc(id)}`),
  metrics: (slug, days) => api.get(`/api/projects/${enc(slug)}/metrics`, { days }),
  addMetric: (slug, body) => api.post(`/api/projects/${enc(slug)}/metrics`, body),

  // goals | tasks | notes | experiments | costs
  list: (res, project) => api.get(`/api/${res}`, { project }),
  create: (res, body) => api.post(`/api/${res}`, body),
  update: (res, id, body) => api.patch(`/api/${res}/${enc(id)}`, body),
  recordGoal: (id, body) => api.post(`/api/goals/${enc(id)}/value`, body),
  remove: (res, id) => api.del(`/api/${res}/${enc(id)}`),

  patterns: () => api.get('/api/patterns'),
  patchPattern: (slug, key, body) => api.patch(`/api/projects/${enc(slug)}/patterns/${enc(key)}`, body),

  inbox: (state, kind) => api.get('/api/inbox', { state, kind }),
  assign: (id, body) => api.post(`/api/inbox/${enc(id)}/assign`, body),
  ignore: (id) => api.post(`/api/inbox/${enc(id)}/ignore`),

  growth: () => api.get('/api/growth'),
  review: () => api.get('/api/review/weekly'),
  saveReview: (body) => api.post('/api/review/weekly', body),

  brief: (params) => api.get('/api/agent/brief', params),
  rules: () => api.get('/api/agent/rules'),
  runs: (limit = 20) => api.get('/api/agent/runs', { limit }),
  agentState: () => api.get('/api/agent/state'),
  setAgentState: (paused) => api.post('/api/agent/state', { paused }),
  actions: (params) => api.get('/api/actions', params),
  createAction: (body) => api.post('/api/actions', body),
  patchAction: (id, body) => api.patch(`/api/actions/${enc(id)}`, body),
  approve: (id, note) => api.post(`/api/actions/${enc(id)}/approve`, note ? { note } : {}),
  reject: (id, note) => api.post(`/api/actions/${enc(id)}/reject`, note ? { note } : {}),

  sources: () => api.get('/api/sources'),
  collect: (name) => api.post(`/api/collect/${enc(name)}`),
  mapRevenue: (label, project) => api.post('/api/sources/revenue-map', { label, project: project || null }),

  tills: () => api.get('/api/tills'),
  demand: () => api.get('/api/demand'),
  refreshDemand: () => api.post('/api/demand/refresh'),
  radar: () => api.get('/api/demand/radar'),
};
