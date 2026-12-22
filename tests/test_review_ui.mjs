import assert from 'node:assert/strict';
import test from 'node:test';

// Run the real page builders against local responses and record text and accessible labels.
const responses = { '/api/config': {} };
globalThis.fetch = async path => Response.json(responses[path.split('?')[0]]);
const { actionLog } = await import('../static/js/planning.js');

function capturePage() {
  const labels = [], text = [];
  globalThis.Node = class {
    dataset = {};
    append() {}
    addEventListener() {}
    setAttribute(key, value) {
      if (key === 'aria-label') labels.push(value);
    }
  };
  globalThis.document = {
    createElement: () => new Node(),
    createTextNode(value) { text.push(value); return new Node(); },
  };
  return { labels, text };
}

test('demand approvals keep decision controls but only ordinary actions can be edited', () => {
  const { labels } = capturePage();
  const actions = ['demand_review', 'demand_start', 'ops'].map(kind => ({
    kind, title: kind, status: 'proposed', risk: 'approval', created_at: '2026-12-01T00:00:00Z',
  }));

  actionLog(actions, {});

  assert.deepEqual(labels, [
    'Approve "demand_review"', 'Reject "demand_review"',
    'Approve "demand_start"', 'Reject "demand_start"',
    'Approve "ops"', 'Reject "ops"', 'Edit "ops"',
  ]);
});

test('revenue uses the saved aggregate even when old ad labels rounded to zero', async () => {
  const { render } = await import('../static/js/pages/revenue.js');
  const { text } = capturePage();
  responses['/api/revenue'] = {
    month: '2026-12', month_days: {}, last_30d: 0.4, unattributed_gbp: 0.4,
    unattributed: [{ label: 'news.example', gbp: 0 }],
  };

  await render({ title() {} });

  assert.ok(text.some(line => line.includes('£0.40 is on no site')));
});

test('a leftover under half a penny is not offered as money on no site', async () => {
  const { render } = await import('../static/js/pages/revenue.js');
  const { text } = capturePage();
  const label = (name, gbp) => ({ label: name, gbp });
  const page = { month: '2026-12', month_days: {}, last_30d: 9 };
  responses['/api/revenue'] = { ...page, unattributed_gbp: 8, unattributed: [label('stripe:shop', 8), label('adsense', -0.001)] };

  await render({ title() {} });

  assert.ok(text.some(line => line.includes('stripe:shop')));
  assert.ok(!text.some(line => line.includes('adsense')));
});

test('legacy charge overflow leaves Gaffer controls and approvals available', async () => {
  const { render } = await import('../static/js/pages/agent.js');
  const { text, labels } = capturePage();
  Object.assign(responses, {
    '/api/actions': { actions: [{ title: 'Start test', kind: 'demand_start', status: 'proposed', risk: 'approval' }] },
    '/api/projects': { projects: [] },
    '/api/agent/runs': { runs: [] },
    '/api/agent/state': { budget: { weekly_usd: 10, spent_week_usd: null, remaining_usd: 0, allowed: false } },
    '/api/scorecard': { stuck: {}, weeks: [{ agent_runs: 2, agent_cost_usd: null, experiments_read: {} }] },
    '/api/sessions/summary': null,
  });

  await render({ title() {} });

  assert.ok(text.includes('Pause Gaffer'));
  assert.ok(labels.includes('Approve "Start test"'));
});
