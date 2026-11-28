// A small, safe Markdown renderer. The whole text is HTML-escaped FIRST; after that the only tags that can
// exist are the ones written below. Supported: headings, lists, bold, italic, inline and fenced code,
// links (http/https only), paragraphs, plus rules and pipe tables (the weekly review the server saves uses both).
const ESCAPES = { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' };

export function escapeHtml(text) {
  return String(text ?? '').replace(/[&<>"']/g, (c) => ESCAPES[c]);
}

function inlineText(text) {
  // Links are lifted out while bold and italic run, so a "_" or "*" inside a URL can never be restyled.
  const links = [];
  const held = text.replace(/\[([^\]\n]+)\]\(([^)\s]+)\)/g, (all, label, url) => {
    if (!/^https?:\/\//i.test(url)) return label;
    links.push(`<a href="${url}" target="_blank" rel="noopener noreferrer">${label}</a>`);
    return `\u0000${links.length - 1}\u0000`;
  });
  return held
    .replace(/\*\*([^*\n]+?)\*\*/g, '<strong>$1</strong>')
    .replace(/(^|[^\w*])\*([^*\s](?:[^*\n]*?[^*\s])?)\*(?![\w*])/g, '$1<em>$2</em>')
    .replace(/(^|[^\w_])_([^_\s](?:[^_\n]*?[^_\s])?)_(?![\w_])/g, '$1<em>$2</em>')
    .replace(/\u0000(\d+)\u0000/g, (all, n) => links[Number(n)] ?? '');
}

/** Inline Markdown on text that is ALREADY escaped. Code spans are cut out first so nothing inside them is styled. */
function inline(escaped) {
  return escaped.split(/(`[^`\n]+`)/).map((part) => (
    part.length > 2 && part.startsWith('`') && part.endsWith('`')
      ? `<code>${part.slice(1, -1)}</code>`
      : inlineText(part))).join('');
}

function cells(line) {
  return line.trim().replace(/^\|/, '').replace(/\|$/, '').split('|').map((c) => c.trim());
}

const isRule = (line) => /^\s*(-{3,}|\*{3,}|_{3,})\s*$/.test(line);
const isTableRow = (line) => /^\s*\|.*\|\s*$/.test(line);
const isTableSep = (line) => /^\s*\|?\s*:?-{2,}:?\s*(\|\s*:?-{2,}:?\s*)*\|?\s*$/.test(line) && line.includes('-');
const bullet = (line) => /^\s*[-*+]\s+(.*)$/.exec(line);
const ordered = (line) => /^\s*\d+[.)]\s+(.*)$/.exec(line);
const heading = (line) => /^\s*(#{1,6})\s+(.*?)\s*#*\s*$/.exec(line);
const fence = (line) => /^\s*```/.test(line);

export function renderMarkdown(source) {
  const lines = escapeHtml(source).replace(/\u0000/g, '').replace(/\r\n?/g, '\n').split('\n');
  const out = [];
  let i = 0;
  while (i < lines.length) {
    const line = lines[i];
    if (!line.trim()) { i += 1; continue; }
    if (fence(line)) {
      const body = [];
      i += 1;
      while (i < lines.length && !fence(lines[i])) { body.push(lines[i]); i += 1; }
      i += 1;
      out.push(`<pre><code>${body.join('\n')}</code></pre>`);
      continue;
    }
    const head = heading(line);
    if (head) {
      const level = Math.min(head[1].length + 2, 6);      // "#" starts at h3: the page owns h1 and h2
      out.push(`<h${level}>${inline(head[2])}</h${level}>`);
      i += 1;
      continue;
    }
    if (isRule(line)) { out.push('<hr>'); i += 1; continue; }
    if (isTableRow(line) && i + 1 < lines.length && isTableSep(lines[i + 1])) {
      const header = cells(line);
      const align = cells(lines[i + 1]).map((c) => (c.endsWith(':') ? ' class="num"' : ''));
      i += 2;
      const rows = [];
      while (i < lines.length && isTableRow(lines[i])) { rows.push(cells(lines[i])); i += 1; }
      out.push('<div class="scroll-x"><table><thead><tr>'
        + header.map((c, n) => `<th${align[n] || ''}>${inline(c)}</th>`).join('')
        + '</tr></thead><tbody>'
        + rows.map((r) => `<tr>${r.map((c, n) => `<td${align[n] || ''}>${inline(c)}</td>`).join('')}</tr>`).join('')
        + '</tbody></table></div>');
      continue;
    }
    const first = bullet(line) ? bullet : ordered(line) ? ordered : null;
    if (first) {
      const items = [];
      while (i < lines.length) {
        const m = first(lines[i]);
        if (m) { items.push(m[1]); i += 1; continue; }
        // an indented continuation line belongs to the item above
        if (lines[i].trim() && /^\s{2,}/.test(lines[i]) && items.length) { items[items.length - 1] += ` ${lines[i].trim()}`; i += 1; continue; }
        break;
      }
      const tag = first === bullet ? 'ul' : 'ol';
      out.push(`<${tag}>${items.map((item) => `<li>${inline(item)}</li>`).join('')}</${tag}>`);
      continue;
    }
    const para = [];
    while (i < lines.length && lines[i].trim() && !fence(lines[i]) && !heading(lines[i]) && !isRule(lines[i])
      && !bullet(lines[i]) && !ordered(lines[i])
      && !(isTableRow(lines[i]) && i + 1 < lines.length && isTableSep(lines[i + 1]))) {
      para.push(lines[i].trim());
      i += 1;
    }
    out.push(`<p>${para.map(inline).join('<br>')}</p>`);
  }
  return out.join('');
}

/** A <div class="md"> holding the rendered text. This is the only place fetched text reaches innerHTML. */
export function md(source, className = 'md') {
  const el = document.createElement('div');
  el.className = className;
  el.innerHTML = renderMarkdown(source);
  return el;
}
