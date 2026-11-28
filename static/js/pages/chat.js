// #/chat and #/chat/{id}  Ask about the portfolio in plain English. Answers are grounded in the site's own data
// by read-only look-ups; the page shows which model answered and what it looked at. It cannot change anything.
import { h, clear } from '../dom.js';
import { ago, time, plural } from '../format.js';
import { md } from '../md.js';
import { api } from '../api.js';
import { projects as loadProjects } from '../store.js';
import { pageHead, button, attempt, confirmDialog, notice } from '../ui.js';

const STARTERS = [
  'What should I do this week to get closer to the monthly revenue target?',
  'Which sites earn most per visitor?',
  'Where does the money come from right now, and what is not being measured?',
  'Which live sites get traffic but have no way to earn yet?',
  'What did Gaffer do this week, and what is waiting for me?',
];

// A reply may link to pages of this console as [label](#/path). The Markdown renderer only makes http(s) links,
// so these are lifted out before it runs and put back afterwards as real elements (never as HTML text).
const INTERNAL_LINK = /\[([^\]\n]+)\]\((#\/[A-Za-z0-9_\-/.%?=&]*)\)/g;
const HELD = /(\d+)/;

function replyBody(text) {
  const links = [];
  const held = String(text ?? '').replace(/[]/g, '').replace(INTERNAL_LINK, (all, label, href) => {
    links.push({ label: label.replace(/\*\*|`/g, ''), href });
    return `${links.length - 1}`;
  });
  const el = md(held, 'md chat-md');
  const walker = document.createTreeWalker(el, NodeFilter.SHOW_TEXT);
  const nodes = [];
  while (walker.nextNode()) nodes.push(walker.currentNode);
  for (const node of nodes) {
    if (!HELD.test(node.nodeValue)) continue;
    const parts = node.nodeValue.split(/(\d+)/);
    const pieces = parts.map((part, i) => {
      if (i % 2 === 0) return part;
      const link = links[Number(part)];
      return link ? h('a', { href: link.href }, link.label) : '';
    });
    node.replaceWith(...pieces.filter((piece) => piece !== ''));
  }
  return el;
}

/** "Answered by local (qwen/qwen3.6-27b)", "Looked at: revenue by site, project termtally", and what was skipped. */
function replyMeta(message) {
  const lines = [];
  if (message.provider) {
    lines.push(h('p', null, h('span', { class: 'chat-meta-key' }, 'Answered by '), message.provider,
      message.model ? h('span', { class: 'mono' }, ` (${message.model})`) : null,
      message.created_at ? h('span', { title: time(message.created_at) }, `, ${ago(message.created_at)}`) : null));
  }
  const looked = message.looked_at || [];
  const failed = (message.tools || []).filter((t) => !t.ok).length;
  lines.push(h('p', null, h('span', { class: 'chat-meta-key' }, 'Looked at: '),
    looked.length ? looked.join(', ') : 'nothing in the data (treat any number here with care)',
    failed ? ` (${plural(failed, 'look-up')} failed)` : null));
  const skipped = (message.attempts || []).filter((a) => !a.ok);
  if (skipped.length) {
    lines.push(h('p', null, h('span', { class: 'chat-meta-key' }, 'Skipped: '),
      skipped.map((a) => `${a.provider} (${a.reason})`).join('; ')));
  }
  if (message.capped) lines.push(h('p', null, `It used all ${message.rounds} rounds of look-ups, so the answer may be incomplete.`));
  return h('div', { class: 'chat-meta' }, lines);
}

function bubble(message) {
  if (message.role === 'user') {
    return h('div', { class: 'chat-msg chat-msg-user' }, h('span', { class: 'sr' }, 'You asked: '), message.content);
  }
  return h('div', { class: 'chat-msg chat-msg-assistant' }, h('span', { class: 'sr' }, 'Answer: '),
    replyBody(message.content), replyMeta(message));
}

/** One line per provider, in the order they are tried; a missing key is named by its variable. */
function chainLine(status) {
  const items = (status.providers || []).map((p, i) => h('li', { class: p.ready ? null : 'chat-provider-off' },
    h('span', { class: 'num' }, `${i + 1}. `), p.name, ' ', h('span', { class: 'mono' }, p.model),
    p.tools ? null : ' (no look-ups: it is given a summary)',
    p.ready ? null : h('strong', null, ` – ${p.missing} is not set, so it is skipped`)));
  return items.length ? h('ol', { class: 'chat-chain' }, items) : null;
}

function notConfigured(status) {
  return h('div', { class: 'callout chat-setup', role: 'status' },
    h('p', null, h('strong', `The chat is not set up: ${status.missing}.`)),
    status.fix ? h('p', null, status.fix) : null,
    chainLine(status),
    status.problems && status.problems.length ? h('ul', { class: 'chat-problems' }, status.problems.map((p) => h('li', p))) : null,
    h('p', { class: 'meta' }, 'Set it in the app\'s environment (.env next to the repo, or your container\'s settings) and restart the app.'));
}

export async function render(ctx) {
  ctx.title('Chat');
  const wanted = ctx.params[0] ? Number(ctx.params[0]) : null;
  const [status, listed, opened, projects] = await Promise.all([
    api.get('/api/chat/status'),
    api.get('/api/chat/conversations'),
    wanted ? api.get(`/api/chat/conversations/${wanted}`) : null,
    loadProjects().catch(() => []),
  ]);
  let conversationId = wanted;
  let waiting = false;

  const thread = h('div', { class: 'chat-thread', role: 'log', 'aria-live': 'polite', 'aria-label': 'Conversation' });
  const listEl = h('ul', { class: 'chat-conversations' });
  const input = h('textarea', {
    class: 'chat-input', rows: 2, name: 'question', 'aria-label': 'Your question', maxlength: 4000,
    placeholder: status.configured ? 'Ask about revenue, a project, or what to do next. Enter sends, Shift+Enter starts a new line.' : 'The chat is not set up yet.',
    disabled: !status.configured, dataset: { fk: 'chat-input' },
  });
  const send = h('button', { type: 'submit', class: 'btn btn-primary', disabled: !status.configured }, 'Send');
  const form = h('form', { class: 'chat-form' }, input, send);

  const drawList = (conversations) => {
    clear(listEl);
    if (!conversations.length) {
      listEl.append(h('li', { class: 'muted chat-conversations-empty' }, 'No conversations yet.'));
      return;
    }
    for (const c of conversations) {
      listEl.append(h('li', { class: c.id === conversationId ? 'is-current' : null },
        h('a', { href: `#/chat/${c.id}`, class: 'chat-conversation', 'aria-current': c.id === conversationId ? 'true' : null },
          h('span', { class: 'chat-conversation-title' }, c.title || 'Untitled'),
          h('span', { class: 'meta' }, `${ago(c.updated_at)}, ${plural(c.messages, 'message')}`)),
        h('button', {
          type: 'button', class: 'icon-btn chat-delete', 'aria-label': `Delete the conversation "${c.title || 'Untitled'}"`, title: 'Delete this conversation',
          onclick: async () => {
            const sure = await confirmDialog({ title: 'Delete this conversation?', message: `"${c.title || 'Untitled'}" and its ${plural(c.messages, 'message')} will be removed. Nothing else is touched.` });
            if (!sure) return;
            if (!await attempt(() => api.del(`/api/chat/conversations/${c.id}`), 'Conversation deleted')) return;
            if (c.id === conversationId) ctx.go('#/chat');
            else drawList((await api.get('/api/chat/conversations')).conversations);
          },
        }, '×')));
    }
  };

  const starters = () => {
    const top = [...projects].filter((p) => p.status === 'live').sort((a, b) => (a.priority || 9) - (b.priority || 9))[0];
    const questions = top ? [...STARTERS.slice(0, 2), `What is missing on ${top.name}?`, ...STARTERS.slice(2)] : STARTERS;
    return h('div', { class: 'chat-starters' },
      h('p', { class: 'mini-label' }, 'Questions to start with'),
      questions.map((q) => button(q, () => ask(q), { disabled: !status.configured })));
  };

  const scrollToEnd = () => { const last = thread.lastElementChild; if (last) last.scrollIntoView({ block: 'nearest' }); };

  async function ask(question) {
    const text = String(question || '').trim();
    if (!text || waiting || !status.configured) return;
    waiting = true;
    input.disabled = true;
    send.disabled = true;
    const startersEl = thread.querySelector('.chat-starters');
    if (startersEl) startersEl.remove();
    const pending = h('div', { class: 'chat-msg chat-msg-assistant chat-pending' }, h('p', { class: 'loading' }, 'Looking things up'),
      h('p', { class: 'meta' }, 'A hosted model answers in seconds; a local one can take a few minutes.'));
    thread.append(bubble({ role: 'user', content: text }), pending);
    scrollToEnd();
    try {
      const body = conversationId ? { message: text, conversation_id: conversationId } : { message: text };
      const reply = await api.post('/api/chat', body);
      if (!ctx.alive()) return;
      pending.replaceWith(bubble(reply.message));
      if (!conversationId) {
        conversationId = reply.conversation_id;
        history.replaceState(null, '', `#/chat/${conversationId}`);     // a reload comes back to this conversation
      }
      drawList((await api.get('/api/chat/conversations')).conversations);
    } catch (error) {
      if (!ctx.alive()) return;
      pending.replaceWith(h('div', { class: 'chat-msg chat-msg-error', role: 'alert' },
        h('p', null, h('strong', 'No answer. '), error && error.message ? error.message : String(error)),
        h('p', { class: 'meta' }, 'Your question was not saved. It is back in the box below: send it again when this is fixed.')));
      if (!input.value.trim()) input.value = text;
      if (!(error && typeof error.status === 'number')) notice('The chat request failed before the server answered.');
    } finally {
      waiting = false;
      input.disabled = !status.configured;
      send.disabled = !status.configured;
      if (ctx.alive()) { scrollToEnd(); input.focus({ preventScroll: true }); }
    }
  }

  form.addEventListener('submit', (event) => { event.preventDefault(); const text = input.value; input.value = ''; ask(text); });
  input.addEventListener('keydown', (event) => {
    if (event.key === 'Enter' && !event.shiftKey && !event.isComposing) { event.preventDefault(); form.requestSubmit(); }
  });

  if (opened) for (const message of opened.messages) thread.append(bubble(message));
  else thread.append(starters());
  drawList(listed.conversations);

  const last = status.last;
  return h('div', { class: 'page page-chat' },
    pageHead('Chat', 'Ask about the portfolio in plain English. It looks the answer up in this site\'s own data, shows what it looked at, and cannot change anything: it suggests, you decide.', [
      button('New conversation', () => ctx.go('#/chat'), { fk: 'chat-new' }),
    ]),
    status.configured ? null : notConfigured(status),
    h('div', { class: 'chat-layout' },
      h('aside', { class: 'chat-side', 'aria-label': 'Conversations' },
        h('h2', null, 'Conversations'),
        listEl,
        status.configured ? h('details', { class: 'chat-models' },
          h('summary', null, 'Models, in the order they are tried'),
          chainLine(status),
          status.problems && status.problems.length ? h('ul', { class: 'chat-problems' }, status.problems.map((p) => h('li', p))) : null,
          h('p', { class: 'meta' }, last ? `Last answer: ${last.provider}, ${ago(last.at)}.` : 'No answer yet.')) : null),
      h('section', { class: 'chat-main', 'aria-label': opened ? opened.conversation.title : 'New conversation' },
        opened ? h('h2', { class: 'chat-title' }, opened.conversation.title || 'Untitled') : null,
        thread,
        form)));
}
