// Hash routing: "#/p/pailpal/plan?x=1" -> {path: "/p/pailpal/plan", query}. The server sends index.html
// for any path, so the hash is the only thing that decides what is on screen.
export function parseHash(hash = location.hash) {
  const raw = hash.replace(/^#/, '') || '/';
  const [pathPart, queryPart = ''] = raw.split('?');
  let path = pathPart.startsWith('/') ? pathPart : `/${pathPart}`;
  if (path.length > 1) path = path.replace(/\/+$/, '');
  return { path, query: new URLSearchParams(queryPart) };
}

function decode(part) {
  if (part == null) return part;
  try { return decodeURIComponent(part); } catch (error) { return part; }
}

/**
 * routes: [{pattern: RegExp, page: {render(ctx)}, nav: 'overview'}]
 * onRoute(match) is called on every hash change with {route, params, path, query} or null for no match.
 */
export function startRouter(routes, onRoute) {
  const resolve = () => {
    const { path, query } = parseHash();
    for (const route of routes) {
      const m = route.pattern.exec(path);
      if (m) { onRoute({ route, params: m.slice(1).map(decode), path, query }); return; }
    }
    onRoute(null);
  };
  window.addEventListener('hashchange', resolve);
  resolve();
  return resolve;
}

export function go(hash) {
  if (location.hash === hash) window.dispatchEvent(new HashChangeEvent('hashchange'));
  else location.hash = hash;
}
