// Numbers, money and dates, all en-GB. A missing value prints as a dash, never as 0.
const NUM = new Intl.NumberFormat('en-GB', { maximumFractionDigits: 0 });
const NUM1 = new Intl.NumberFormat('en-GB', { maximumFractionDigits: 1 });
const NUM2 = new Intl.NumberFormat('en-GB', { maximumFractionDigits: 2 });
const GBP = new Intl.NumberFormat('en-GB', { style: 'currency', currency: 'GBP' });
const COMPACT = new Intl.NumberFormat('en-GB', { notation: 'compact', maximumFractionDigits: 1 });
const DAY = new Intl.DateTimeFormat('en-GB', { day: 'numeric', month: 'short', timeZone: 'UTC' });
const DAY_YEAR = new Intl.DateTimeFormat('en-GB', { day: 'numeric', month: 'short', year: 'numeric', timeZone: 'UTC' });
const TIME = new Intl.DateTimeFormat('en-GB', { day: 'numeric', month: 'short', hour: '2-digit', minute: '2-digit' });

export const NONE = '–';

const missing = (v) => v == null || (typeof v === 'number' && Number.isNaN(v));

export function num(v) { return missing(v) ? NONE : NUM.format(v); }
export function num1(v) { return missing(v) ? NONE : NUM1.format(v); }
export function num2(v) { return missing(v) ? NONE : NUM2.format(v); }
export function compact(v) { return missing(v) ? NONE : COMPACT.format(v); }
export function money(v) { return missing(v) ? NONE : GBP.format(v); }

/** The amounts that show as at least a penny. All of them when they only reach a penny (`total`) together. */
export function pennies(rows, total) {
  const seen = rows.filter((row) => Math.abs(row.gbp) >= 0.005);
  return seen.length || !total ? seen : rows;
}
export function pct(v, digits = 1) { return missing(v) ? NONE : `${v.toFixed(digits).replace(/\.0+$/, '')}%`; }

/** +6.8% / -61.3%, or a dash when there is nothing to compare with. */
export function change(v) {
  if (missing(v)) return NONE;
  const body = Math.abs(v) >= 100 ? Math.round(Math.abs(v)).toString() : Math.abs(v).toFixed(1).replace(/\.0$/, '');
  return `${v > 0 ? '+' : v < 0 ? '−' : ''}${body}%`;
}

export function signed(v) {
  if (missing(v)) return NONE;
  return `${v > 0 ? '+' : v < 0 ? '−' : ''}${NUM.format(Math.abs(v))}`;
}

function parse(value) {
  if (!value) return null;
  const d = new Date(/^\d{4}-\d{2}-\d{2}$/.test(value) ? `${value}T00:00:00Z` : value);
  return Number.isNaN(d.getTime()) ? null : d;
}

export function todayIso() { return new Date().toISOString().slice(0, 10); }

/** 2026-11-19 -> "19 Nov" (the year is added when it is not this year). */
export function day(value) {
  const d = parse(value);
  if (!d) return NONE;
  return d.getUTCFullYear() === new Date().getUTCFullYear() ? DAY.format(d) : DAY_YEAR.format(d);
}

/** A timestamp in local time: "20 Nov, 09:51". */
export function time(value) {
  const d = parse(value);
  return d ? TIME.format(d) : NONE;
}

/** Server sentences sometimes carry raw UTC stamps ("down since 2026-11-20T06:25:00Z"): show them as local times. */
export function humanise(text) {
  return String(text ?? '').replace(/\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z/g, (stamp) => time(stamp));
}

export function daysBetween(fromIso, toIso) {
  const a = parse(fromIso); const b = parse(toIso);
  if (!a || !b) return null;
  return Math.round((b - a) / 86400000);
}

/** "3 h ago", "2 d ago", "in 40 min". */
export function ago(value, now = Date.now()) {
  const d = parse(value);
  if (!d) return NONE;
  const diff = now - d.getTime();
  const abs = Math.abs(diff);
  let text;
  if (abs < 60000) return 'just now';
  if (abs < 3600000) text = `${Math.round(abs / 60000)} min`;
  else if (abs < 86400000) text = `${Math.round(abs / 3600000)} h`;
  else if (abs < 86400000 * 60) text = `${Math.round(abs / 86400000)} d`;
  else if (abs < 86400000 * 730) text = `${Math.round(abs / (86400000 * 30.4))} mo`;
  else text = `${Math.round(abs / (86400000 * 365))} y`;
  return diff >= 0 ? `${text} ago` : `in ${text}`;
}

/** A due day against today: {text: "due 30 Nov" | "9 days overdue", overdue: bool}. */
export function due(value, today = todayIso()) {
  if (!value) return null;
  const left = daysBetween(today, value);
  if (left == null) return null;
  if (left < 0) return { text: `${-left} ${-left === 1 ? 'day' : 'days'} overdue`, overdue: true };
  if (left === 0) return { text: 'due today', overdue: false };
  if (left === 1) return { text: 'due tomorrow', overdue: false };
  return { text: `due ${day(value)}`, overdue: false };
}

export function plural(n, one, many = `${one}s`) { return `${num(n)} ${n === 1 ? one : many}`; }

const WORDS = { oss: 'Open source', api: 'API', seo: 'SEO', na: 'n/a', 'one-off': 'One-off' };

/** A stored value as a label: "one-off" -> "One-off", "oss" -> "Open source", "north_star" -> "North star". */
export function titleCase(text) {
  const raw = String(text ?? '');
  if (WORDS[raw]) return WORDS[raw];
  const t = raw.replace(/[_-]+/g, ' ');
  return t.charAt(0).toUpperCase() + t.slice(1);
}

/** "owner/name" -> its GitHub URL; a full http(s) URL is kept; anything else is not a link. */
export function repoUrl(repo) {
  if (!repo) return null;
  if (/^https?:\/\//i.test(repo)) return repo;
  return /^[\w.-]+\/[\w.-]+$/.test(repo) ? `https://github.com/${repo}` : null;
}

/** Only http(s) URLs are ever put in an href. */
export function safeUrl(url) { return typeof url === 'string' && /^https?:\/\//i.test(url) ? url : null; }
