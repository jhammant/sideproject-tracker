// Hand-drawn inline SVG: sparklines and time-series charts. One y-axis per chart, a visible baseline,
// values on hover and on keyboard focus, and a plain sentence when there is nothing to draw.
import { h, s, clear } from './dom.js';
import { num, compact, day, NONE } from './format.js';

// ---------- the shared tooltip ----------

let tipEl = null;

function tip() {
  if (!tipEl) {
    tipEl = h('div', { class: 'tip', role: 'presentation', hidden: true });
    document.body.append(tipEl);
  }
  return tipEl;
}

function showTip(x, y, content) {
  const el = tip();
  clear(el).append(content);
  el.hidden = false;
  const box = el.getBoundingClientRect();
  const vw = document.documentElement.clientWidth;
  let left = x + 12;
  if (left + box.width > vw - 8) left = x - box.width - 12;
  if (left < 8) left = 8;
  let top = y - box.height - 10;
  if (top < 8) top = y + 16;
  el.style.left = `${Math.round(left)}px`;
  el.style.top = `${Math.round(top)}px`;
}

export function hideTip() { if (tipEl) tipEl.hidden = true; }

function tipContent(title, rows) {
  return h('div', null,
    h('div', { class: 'tip-title' }, title),
    rows.map((r) => h('div', { class: 'tip-row' },
      r.key ? h('span', { class: `tip-key key-${r.key}`, 'aria-hidden': 'true' }) : null,
      h('span', { class: 'tip-name' }, r.name), h('span', { class: 'tip-value num' }, r.value))));
}

// ---------- helpers ----------

const has = (v) => v != null && !Number.isNaN(v);

function niceMax(v) {
  if (!(v > 0)) return 1;
  const pow = 10 ** Math.floor(Math.log10(v));
  for (const step of [1, 1.5, 2, 2.5, 3, 4, 5, 6, 8, 10]) if (step * pow >= v) return step * pow;
  return 10 * pow;
}

function niceMin(v) {
  if (!(v > 0)) return 0;
  const pow = 10 ** Math.floor(Math.log10(v));
  let best = 0;
  for (const step of [1, 1.5, 2, 2.5, 3, 4, 5, 6, 8, 10]) if (step * pow <= v) best = step * pow;
  return best;
}

/** Path data for a series with gaps: each run of consecutive numbers is its own stroke. */
function linePath(values, x, y) {
  let d = '';
  let pen = false;
  values.forEach((v, i) => {
    if (!has(v)) { pen = false; return; }
    d += `${pen ? 'L' : 'M'}${x(i).toFixed(1)} ${y(v).toFixed(1)}`;
    pen = true;
  });
  return d;
}

/** Indexes whose neighbours are both missing: a line cannot show them, so they get a dot. */
function lonePoints(values) {
  const out = [];
  values.forEach((v, i) => { if (has(v) && !has(values[i - 1]) && !has(values[i + 1])) out.push(i); });
  return out;
}

function lastIndex(values) {
  for (let i = values.length - 1; i >= 0; i -= 1) if (has(values[i])) return i;
  return -1;
}

// ---------- sparkline ----------

/**
 * A small trend line drawn from zero, with its baseline and a dot on the latest value.
 * opts: {dates, label ("visitors"), width, height, focusable}. Hover (and arrow keys when focusable) read values.
 */
export function sparkline(values, opts = {}) {
  const { dates = [], label = 'value', width = 132, height = 30, focusable = false, format = num } = opts;
  const data = values || [];
  const known = data.filter(has);
  if (!known.length) {
    return h('span', { class: 'spark spark-empty', role: 'img', 'aria-label': `No ${label} recorded` },
      s('svg', { width, height, viewBox: `0 0 ${width} ${height}`, 'aria-hidden': 'true' },
        s('line', { class: 'spark-base', x1: 0, x2: width, y1: height - 2.5, y2: height - 2.5, 'stroke-dasharray': '2 3' })));
  }
  const max = Math.max(...known, 1);
  const pad = 3;
  const base = height - 2.5;
  const step = data.length > 1 ? (width - pad * 2) / (data.length - 1) : 0;
  const x = (i) => pad + i * step;
  const y = (v) => base - (v / max) * (base - pad - 1);
  const last = lastIndex(data);
  const marker = s('circle', { class: 'spark-marker', r: 3, cx: 0, cy: 0, visibility: 'hidden' });
  const svg = s('svg', { width, height, viewBox: `0 0 ${width} ${height}`, 'aria-hidden': 'true' },
    s('line', { class: 'spark-base', x1: 0, x2: width, y1: base, y2: base }),
    s('path', { class: 'spark-line', d: linePath(data, x, y) }),
    lonePoints(data).filter((i) => i !== last).map((i) => s('circle', { class: 'spark-dot', r: 1.5, cx: x(i), cy: y(data[i]) })),
    s('circle', { class: 'spark-last', r: 2.5, cx: x(last), cy: y(data[last]) }),
    marker);
  const low = Math.min(...known);
  const summary = `${label}, ${data.length} days: latest ${format(data[last])}, low ${format(low)}, high ${format(Math.max(...known))}`;
  const wrap = h('span', { class: 'spark', role: 'img', 'aria-label': summary, tabindex: focusable ? 0 : null }, svg);

  let current = last;
  const show = (i) => {
    current = Math.max(0, Math.min(data.length - 1, i));
    const v = data[current];
    const box = svg.getBoundingClientRect();
    if (has(v)) {
      marker.setAttribute('cx', x(current)); marker.setAttribute('cy', y(v)); marker.setAttribute('visibility', 'visible');
    } else {
      marker.setAttribute('visibility', 'hidden');
    }
    showTip(box.left + x(current), box.top + (has(v) ? y(v) : base),
      tipContent(dates[current] ? day(dates[current]) : `Day ${current + 1}`, [{ name: label, value: has(v) ? format(v) : 'no data' }]));
  };
  const hide = () => { marker.setAttribute('visibility', 'hidden'); hideTip(); };
  wrap.addEventListener('pointermove', (event) => {
    const box = svg.getBoundingClientRect();
    show(step ? Math.round((event.clientX - box.left - pad) / step) : 0);
  });
  wrap.addEventListener('pointerleave', hide);
  if (focusable) {
    wrap.addEventListener('focus', () => show(last));
    wrap.addEventListener('blur', hide);
    wrap.addEventListener('keydown', (event) => {
      if (event.key === 'ArrowLeft') { show(current - 1); event.preventDefault(); }
      else if (event.key === 'ArrowRight') { show(current + 1); event.preventDefault(); }
      else if (event.key === 'Escape') hide();
    });
  }
  return wrap;
}

// ---------- time-series chart ----------

/**
 * A chart of one or two series that share a unit (and so one axis).
 * opts: {
 *   title, dates, series: [{name, values, key: 'a' | 'b'}], kind: 'line' | 'bar', format, height,
 *   zero: true to start the axis at 0 (always for bars), note: text under the title, empty: text when no data
 * }
 * Returns a <figure>. It redraws itself to the width it is given.
 */
export function chart(opts) {
  const { title, dates = [], series = [], kind = 'line', format = num, height = 170, note } = opts;
  const all = series.flatMap((sr) => (sr.values || []).filter(has));
  const figure = h('figure', { class: 'chart' });
  const lastOf = series[0] ? lastIndex(series[0].values || []) : -1;
  const caption = h('figcaption', { class: 'chart-cap' },
    h('span', { class: 'chart-title' }, title),
    series.length > 1
      ? h('span', { class: 'chart-legend' }, series.map((sr) => h('span', { class: 'legend-item' },
        h('span', { class: `tip-key key-${sr.key || 'a'}`, 'aria-hidden': 'true' }), sr.name)))
      : null,
    lastOf >= 0 ? h('span', { class: 'chart-latest' }, h('span', { class: 'num' }, format(series[0].values[lastOf])), ` on ${day(dates[lastOf])}`) : null);
  figure.append(caption);
  if (note) figure.append(h('p', { class: 'chart-note' }, note));
  if (!all.length) {
    figure.append(h('div', { class: 'chart-empty', style: `min-height:${Math.round(height * 0.6)}px` },
      h('span', { class: 'chart-empty-line', 'aria-hidden': 'true' }),
      h('p', opts.empty || 'No numbers in this period yet.')));
    return figure;
  }

  const zero = kind === 'bar' || opts.zero !== false;
  const dataMax = Math.max(...all);
  const dataMin = Math.min(...all);
  const top = opts.max != null ? opts.max : niceMax(dataMax);
  let bottom = zero ? Math.min(0, dataMin) : niceMin(dataMin);
  if (bottom >= top) bottom = Math.max(0, top - 1);
  const n = dates.length;
  const plot = h('div', { class: 'chart-plot' });
  figure.append(plot);

  let geom = null;       // {x, y, step, left, right}
  let cross = null; let dots = []; let svgEl = null;
  let current = lastOf >= 0 ? lastOf : n - 1;

  const draw = () => {
    const W = Math.max(240, Math.round(plot.clientWidth || 640));
    const H = height;
    const m = { left: 46, right: 10, top: 8, bottom: 22 };
    const innerW = W - m.left - m.right;
    const innerH = H - m.top - m.bottom;
    const step = kind === 'bar' ? innerW / Math.max(n, 1) : (n > 1 ? innerW / (n - 1) : 0);
    const x = (i) => (kind === 'bar' ? m.left + step * (i + 0.5) : m.left + step * i);
    const y = (v) => m.top + innerH - ((v - bottom) / (top - bottom)) * innerH;
    geom = { x, y, step, left: m.left, innerW, top: m.top, bottomY: m.top + innerH };

    const ticks = [bottom, bottom + (top - bottom) / 2, top];
    const grid = ticks.map((t, i) => [
      s('line', { class: i === 0 ? 'axis-base' : 'axis-grid', x1: m.left, x2: W - m.right, y1: y(t), y2: y(t) }),
      s('text', { class: 'axis-text', x: m.left - 6, y: y(t) + 3.5, 'text-anchor': 'end' }, Math.abs(t) >= 10000 ? compact(t) : format(t)),
    ]);
    const labelAt = n > 2 ? [0, Math.floor((n - 1) / 2), n - 1] : n === 2 ? [0, 1] : [0];
    const xLabels = labelAt.map((i, k) => s('text', {
      class: 'axis-text', x: x(i), y: H - 6,
      'text-anchor': k === 0 ? 'start' : k === labelAt.length - 1 ? 'end' : 'middle',
    }, day(dates[i])));

    const marks = [];
    if (kind === 'bar') {
      const w = Math.max(1, Math.min(18, step - (step > 4 ? 2 : 0.5)));
      (series[0].values || []).forEach((v, i) => {
        if (!has(v)) return;
        const hgt = Math.max(1, y(bottom) - y(v));
        const r = Math.min(2, w / 2, hgt);
        const x0 = x(i) - w / 2; const y0 = y(v);
        // rounded at the data end only; square on the baseline
        marks.push(s('path', { class: 'bar key-a', d: `M${x0.toFixed(1)} ${(y0 + hgt).toFixed(1)}V${(y0 + r).toFixed(1)}q0 ${-r} ${r} ${-r}h${(w - 2 * r).toFixed(1)}q${r} 0 ${r} ${r}V${(y0 + hgt).toFixed(1)}z` }));
      });
    } else {
      [...series].reverse().forEach((sr) => {
        const key = sr.key || 'a';
        marks.push(s('path', { class: `line key-${key}`, d: linePath(sr.values || [], x, y) }));
        lonePoints(sr.values || []).forEach((i) => marks.push(s('circle', { class: `dot key-${key}`, r: 2, cx: x(i), cy: y(sr.values[i]) })));
      });
    }
    cross = s('line', { class: 'cross', y1: m.top, y2: m.top + innerH, visibility: 'hidden' });
    dots = series.map((sr) => s('circle', { class: `hover-dot key-${sr.key || 'a'}`, r: 4, visibility: 'hidden' }));
    const first = dates[0]; const lastDay = dates[n - 1];
    svgEl = s('svg', {
      class: 'chart-svg', width: W, height: H, viewBox: `0 0 ${W} ${H}`, role: 'img', tabindex: 0,
      'aria-label': `${title}, ${day(first)} to ${day(lastDay)}. ${series.map((sr) => {
        const li = lastIndex(sr.values || []);
        return li >= 0 ? `${sr.name}: latest ${format(sr.values[li])}` : `${sr.name}: no data`;
      }).join('. ')}. Arrow keys read each day.`,
    }, grid, xLabels, marks, cross, dots,
    s('rect', { class: 'hit', x: m.left, y: m.top, width: Math.max(innerW, 1), height: innerH, fill: 'transparent' }));
    svgEl.addEventListener('pointermove', (event) => {
      const box = svgEl.getBoundingClientRect();
      const px = event.clientX - box.left;
      const i = kind === 'bar' ? Math.floor((px - m.left) / (step || 1)) : Math.round((px - m.left) / (step || 1));
      point(i);
    });
    svgEl.addEventListener('pointerdown', (event) => {
      const box = svgEl.getBoundingClientRect();
      const px = event.clientX - box.left;
      point(kind === 'bar' ? Math.floor((px - m.left) / (step || 1)) : Math.round((px - m.left) / (step || 1)));
    });
    svgEl.addEventListener('pointerleave', unpoint);
    svgEl.addEventListener('focus', () => point(current));
    svgEl.addEventListener('blur', unpoint);
    svgEl.addEventListener('keydown', (event) => {
      const moves = { ArrowLeft: -1, ArrowRight: 1, PageUp: -7, PageDown: 7 };
      if (event.key in moves) { point(current + moves[event.key]); event.preventDefault(); }
      else if (event.key === 'Home') { point(0); event.preventDefault(); }
      else if (event.key === 'End') { point(n - 1); event.preventDefault(); }
      else if (event.key === 'Escape') unpoint();
    });
    clear(plot).append(svgEl);
  };

  function point(i) {
    if (!geom || !svgEl || !n) return;
    current = Math.max(0, Math.min(n - 1, i));
    const cx = geom.x(current);
    cross.setAttribute('x1', cx); cross.setAttribute('x2', cx); cross.setAttribute('visibility', 'visible');
    let topY = geom.bottomY;
    series.forEach((sr, k) => {
      const v = (sr.values || [])[current];
      if (has(v)) {
        const cy = geom.y(v);
        dots[k].setAttribute('cx', cx); dots[k].setAttribute('cy', cy); dots[k].setAttribute('visibility', 'visible');
        topY = Math.min(topY, cy);
      } else {
        dots[k].setAttribute('visibility', 'hidden');
      }
    });
    const box = svgEl.getBoundingClientRect();
    showTip(box.left + cx, box.top + topY, tipContent(day(dates[current]), series.map((sr) => {
      const v = (sr.values || [])[current];
      return { key: sr.key || 'a', name: sr.name, value: has(v) ? format(v) : 'no data' };
    })));
  }

  function unpoint() {
    if (cross) cross.setAttribute('visibility', 'hidden');
    dots.forEach((d) => d.setAttribute('visibility', 'hidden'));
    hideTip();
  }

  draw();
  if (typeof ResizeObserver !== 'undefined') {
    let lastWidth = 0;
    const observer = new ResizeObserver(() => {
      const w = Math.round(plot.clientWidth);
      if (w && w !== lastWidth) { lastWidth = w; draw(); }
    });
    observer.observe(plot);
  }

  // The same numbers as a table, for reading exact values or copying them out.
  const table = h('details', { class: 'chart-table' }, h('summary', 'Show as a table'));
  let built = false;
  table.addEventListener('toggle', () => {
    if (!table.open || built) return;
    built = true;
    const rows = [];
    for (let i = n - 1; i >= 0; i -= 1) {
      if (!series.some((sr) => has((sr.values || [])[i]))) continue;
      rows.push(h('tr', h('td', day(dates[i])), series.map((sr) => h('td', { class: 'num' }, has(sr.values[i]) ? format(sr.values[i]) : NONE))));
    }
    table.append(h('div', { class: 'scroll-y' }, h('table', { class: 'table table-compact' },
      h('thead', h('tr', h('th', 'Day'), series.map((sr) => h('th', { class: 'num' }, sr.name)))), h('tbody', rows))));
  });
  figure.append(table);
  return figure;
}
