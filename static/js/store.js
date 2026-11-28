// The project list, fetched once and shared by every picker. Forget it after anything that changes it.
import { api } from './api.js';

let cache = null;

export function projects() {
  if (!cache) {
    cache = api.projects().then((r) => r.projects).catch((error) => { cache = null; throw error; });
  }
  return cache;
}

export function forgetProjects() { cache = null; }

/** Options for a <select>: an optional "none" entry, then every project by name. */
export function projectOptions(list, noneLabel) {
  const sorted = [...list].sort((a, b) => a.name.localeCompare(b.name, 'en-GB', { sensitivity: 'base' }));
  const options = sorted.map((p) => [p.slug, p.status === 'retired' ? `${p.name} (retired)` : p.name]);
  return noneLabel == null ? options : [['', noneLabel], ...options];
}
