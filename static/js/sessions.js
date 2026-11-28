// "Open in Claude Code": the button on an operator task in Now or Next and on an action awaiting approval, and the card
// "Claude Code sessions with you" on the Gaffer page. The server decides which items carry a link
// (`open_in_claude`: app/logic/sessions.py); this file only draws it.
//
// Version 2 (23 Nov 2026): the button's link is our own, sideprojects-item://open?kind=task&id=313. On the Mac the
// "Side Project Tracker Item" app hands it to item_open.py, which starts the item's one Claude Code session in herdr (Remote
// Control on, "/sideproject work task 313" typed in and not sent) or brings the running one forward. While a session
// runs, the item shows "session running" and its claude.ai link (`open_in_claude.live`, reported by the Mac). Claude
// Code's own claude-cli link stays as a small "plain link" for when the app is missing.
//
// The session log's "opened": the button logs nothing itself. item_open.py logs "opened" on the Mac only when it
// starts the item's session, so a later press that brings a running session forward (even days on, from a page
// loaded before the session started) is never counted as a second session. The plain link always starts a new
// one-off session, so a click on it logs "opened" (POST /api/sessions) without waiting, then the browser follows it.
import { ownerName } from './identity.js';
import { h } from './dom.js';
import { num, ago, plural } from './format.js';
import { block, chip, empty, projectLink } from './ui.js';

const ITEM_SCHEME = /^sideprojects-item:\/\/open\?/;
const PLAIN_SCHEME = /^claude-cli:\/\/open\?/;
const REMOTE = /^https:\/\/claude\.ai\/code\/session_[A-Za-z0-9]+$/;
const NEEDED_ORDER = ['hands', 'secret', 'judgement', 'access', 'agent'];
const AVOIDABLE = new Set(['access', 'agent']);
const STATUS_WORD = { idle: 'waiting for you', done: 'waiting for you', working: 'working', blocked: 'asking you something' };

/** Where on the page the button was pressed, as the log records it. */
function place(el) {
  if (el.closest('.owner-panel')) return 'owner';
  const path = location.hash.replace(/^#/, '');
  if (path.startsWith('/agent')) return 'gaffer';
  if (path.startsWith('/plan')) return 'plan';
  if (path.startsWith('/p/')) return 'project';
  return '';
}

/** Fire and forget: the log must never stand between the owner and the session. */
function logOpened(kind, ref, where) {
  try {
    fetch('/api/sessions', {
      method: 'POST', keepalive: true,
      headers: { Accept: 'application/json', 'Content-Type': 'application/json' },
      body: JSON.stringify({ event: 'opened', kind, ref, where }),
    }).catch(() => {});
  } catch (error) { /* not logged; the session still opens */ }
}

/** "session running", its herdr state, its claude.ai link, and when the Mac last said so if that was a while ago. */
function liveBits(live, kind) {
  if (!live) return null;
  const word = STATUS_WORD[live.status] || 'running';
  const seen = live.stale ? `last seen ${ago(live.seen_at)}` : '';
  return h('span', { class: 'claude-live' },
    chip('session running', live.status === 'blocked' ? 'watch' : 'accent',
      `Claude Code is running for this ${kind} on the Mac: ${word}${seen ? `, ${seen}` : ''}.`),
    typeof live.remote_url === 'string' && REMOTE.test(live.remote_url)
      ? h('a', { href: live.remote_url, target: '_blank', rel: 'noopener noreferrer', class: 'ext claude-remote',
        title: 'The same session at claude.ai/code (and in the Claude app)' }, 'claude.ai')
      : null,
    seen ? h('span', { class: 'meta' }, seen) : null);
}

/** The button for one task (kind 'task') or action (kind 'action'), or null when the item carries no link. */
export function openInClaude(item, kind) {
  const link = item && item.open_in_claude;
  if (!link || typeof link.url !== 'string' || !ITEM_SCHEME.test(link.url)) return null;
  const live = link.live || null;
  const log = (event) => logOpened(kind, item.id, place(event.currentTarget));
  const plain = typeof link.plain_url === 'string' && PLAIN_SCHEME.test(link.plain_url) ? link.plain_url : null;
  return h('span', { class: 'claude-open' },
    h('a', {
      class: 'btn btn-small btn-claude', href: link.url,
      title: live
        ? `Brings the running session for this ${kind} forward in iTerm.`
        : `Opens this ${kind}'s own Claude Code session in ${link.cwd} with "${link.prompt}" typed in. Nothing runs until you press Enter. It keeps running (also at claude.ai) until the session closes it.`,
      'aria-label': `${live ? 'Bring forward the session for' : 'Open'} ${kind} "${item.title}" in Claude Code`,
      dataset: { fk: `claude-${kind}-${item.id}`, claudeKind: kind, claudeRef: item.id },
    }, live ? 'Bring forward' : 'Open in Claude Code'),
    liveBits(live, kind),
    plain && !live ? h('a', {
      class: 'claude-plain', href: plain, onclick: log,
      title: 'If the Side Project Tracker Item app is not on this Mac: Claude Code\'s own link, a one-off session with the prompt typed in (no herdr, no claude.ai link).',
    }, 'plain link') : null);
}

function ledgerItem(label, value, extra, tone) {
  return h('div', { class: `ledger-item${tone ? ` tone-${tone}` : ''}` },
    h('dt', label), h('dd', h('span', { class: 'ledger-value num' }, value), extra ? h('span', { class: 'ledger-extra' }, extra) : null));
}

function recordedNote(week, unrecorded) {
  if (week.ended === week.sessions) return 'every session has an ending';
  if (unrecorded) return `${plural(unrecorded, 'session')} with no ending after 12 hours`;
  return `${plural(week.sessions - week.ended, 'session')} still going`;
}

function itemLabel(s) {
  return `${s.kind === 'task' ? 'Task' : 'Action'} #${s.ref}${s.title ? `: ${s.title}` : ''}`;
}

/** The sessions running on the Mac now, each with its claude.ai link. */
function running(live) {
  if (!live || !live.length) return null;
  return [h('p', { class: 'mini-label' }, 'Running now'), h('ul', { class: 'plain-list sessions-recent' }, live.map((s) => h('li', null,
    projectLink(s.project, s.project_name), ' · ', itemLabel(s), ' ', liveBits(s, s.kind === 'task' ? 'task' : 'action'),
    s.started_at ? h('span', { class: 'meta' }, ` · started ${ago(s.started_at)}`) : null)))];
}

/** The Gaffer page's card: this week against last, why each session needed the owner, the minutes, and the fixes still open. */
export function sessionsCard(summary) {
  if (!summary) return null;
  const t = summary.this_week; const l = summary.last_week; const labels = summary.labels || {};
  const fewer = t.sessions < l.sessions; const more = t.sessions > l.sessions;
  const reasons = NEEDED_ORDER.filter((k) => t.needed[k] || l.needed[k]);
  const note = 'Each "Open in Claude Code" press and each session the skill records. Weeks run Monday to Sunday (UTC). '
    + 'Access and agent mean Gaffer could have done it: each files a session-learning task so the next one goes to Gaffer.';
  if (!t.sessions && !l.sessions && !summary.learning_tasks_open.length && !(summary.live || []).length) {
    return block('Claude Code sessions with you', { note },
      empty('No sessions in the last two weeks', 'The "Open in Claude Code" button sits on your tasks in Now and Next and on what waits for your approval. Use it sparingly: most things should go to Gaffer.'));
  }
  return block('Claude Code sessions with you', { note, class: 'sessions-card' },
    h('dl', { class: 'ledger ledger-small' },
      ledgerItem('This week', num(t.sessions), `${num(l.sessions)} last week`, more ? 'watch' : null),
      ledgerItem('Minutes this week', num(t.minutes), `${num(l.minutes)} last week`),
      ledgerItem('Could have gone to Gaffer', num(t.avoidable), `access or agent; ${num(l.avoidable)} last week`, t.avoidable ? 'watch' : null),
      ledgerItem('Recorded', `${num(t.ended)} of ${num(t.sessions)}`, recordedNote(t, summary.unrecorded.length), summary.unrecorded.length ? 'watch' : null)),
    fewer ? h('p', { class: 'meta' }, 'Fewer than last week.') : null,
    reasons.length ? h('div', { class: 'scroll-x' }, h('table', { class: 'table table-compact' },
      h('thead', h('tr', h('th', { scope: 'col' }, 'What it needed from you'), h('th', { scope: 'col', class: 'num' }, 'This week'), h('th', { scope: 'col', class: 'num' }, 'Last week'))),
      h('tbody', reasons.map((k) => h('tr', null,
        h('th', { scope: 'row' }, h('strong', k), ' ', h('span', { class: 'meta' }, labels[k] || ''), AVOIDABLE.has(k) ? [' ', chip('avoidable', 'watch')] : null),
        h('td', { class: 'num' }, num(t.needed[k])), h('td', { class: 'num' }, num(l.needed[k]))))))) : null,
    summary.recent.length ? [h('p', { class: 'mini-label' }, 'Latest'), h('ul', { class: 'plain-list sessions-recent' }, summary.recent.map((s) => h('li', null,
      projectLink(s.project, s.project_name), ' · ', itemLabel(s), ' ',
      s.open ? chip('no ending yet', 'faint') : [chip(s.needed, AVOIDABLE.has(s.needed) ? 'watch' : 'plain'), ' ', chip(s.outcome, s.outcome === 'done' ? 'good' : 'faint')],
      h('span', { class: 'meta' }, ` ${ago(s.at)}${s.minutes ? `, ${num(s.minutes)} min` : ''}`),
      s.note ? h('div', { class: 'meta' }, s.note) : null)))] : null,
    running(summary.live),
    [h('p', { class: 'mini-label' }, 'Session-learning tasks still open'), summary.learning_tasks_open.length
      ? h('ul', { class: 'plain-list' }, summary.learning_tasks_open.map((task) => h('li', null,
        projectLink(task.project, task.project_name, 'plan'), ' · ', task.title, ' ',
        chip(task.owner === 'agent' ? 'Gaffer' : ownerName, task.owner === 'agent' ? 'accent' : 'plain'), ' ', chip(task.lane, 'faint'))))
      : h('p', { class: 'muted' }, 'None open.')]);
}

/** One line for a project's Owner panel. */
export function sessionsLine(line) {
  if (!line) return null;
  const extra = [];
  if (line.minutes_this_week) extra.push(`${num(line.minutes_this_week)} min`);
  if (line.avoidable_this_week) extra.push(`${num(line.avoidable_this_week)} could have gone to Gaffer`);
  if (line.learning_tasks_open) extra.push(`${plural(line.learning_tasks_open, 'session-learning task')} open`);
  return [`${num(line.this_week)} this week, ${num(line.last_week)} last week`, extra.length ? h('span', { class: 'meta' }, ` · ${extra.join(' · ')}`) : null];
}
