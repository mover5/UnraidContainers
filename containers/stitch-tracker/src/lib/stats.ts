// Project statistics. Pattern and progress numbers come from the project as it
// is; everything about pace and time comes from the row log (taps of Row done /
// Undo; jumps and typed counts are logged as `set` and left out of pace).
import { colorById, stepStarts, totalRows } from './pattern.ts';
import type { LogEntry, Project, YarnColor } from './types.ts';

const MIN = 60_000;
const HOUR = 60 * MIN;

// ------------------------------------------------------------ calendar helpers

/** Local midnight of the day containing `t`. */
export function dayStart(t: number): number {
  const d = new Date(t);
  d.setHours(0, 0, 0, 0);
  return d.getTime();
}
/** Local midnight `n` days after the day containing `t` (DST-safe). */
export function addDays(t: number, n: number): number {
  const d = new Date(dayStart(t));
  d.setDate(d.getDate() + n);
  return d.getTime();
}
/** Local calendar date key, YYYY-MM-DD. */
export function dayKey(t: number): string {
  const d = new Date(t);
  return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}-${String(d.getDate()).padStart(2, '0')}`;
}
/** Whole calendar days from `a` to `b` (local). */
export const daysBetween = (a: number, b: number) => Math.round((dayStart(b) - dayStart(a)) / (24 * HOUR));
/** Monday of the week containing `t`. */
export const weekStart = (t: number) => addDays(t, -((new Date(t).getDay() + 6) % 7));

function median(xs: number[]): number | null {
  if (!xs.length) return null;
  const s = [...xs].sort((a, b) => a - b);
  const m = s.length >> 1;
  return s.length % 2 ? s[m] : (s[m - 1] + s[m]) / 2;
}

// ------------------------------------------------------------ pattern

export interface Run {
  color: YarnColor | null;
  rows: number;
  firstStep: number;
  lastStep: number;
}

export interface PatternStats {
  total: number;
  byColor: { color: YarnColor | null; rows: number; share: number; steps: number[] }[];
  runs: Run[];
  /** Places the yarn color changes between consecutive rows. */
  changes: number;
  /** Roughly two tails per stripe of yarn: one where it's joined, one where it's cut. */
  ends: number;
  longest: Run | null;
  shortest: Run | null;
}

export function patternStats(p: Pick<Project, 'steps' | 'colors'>): PatternStats {
  const total = totalRows(p);
  const runs: Run[] = [];
  p.steps.forEach((s, i) => {
    const last = runs[runs.length - 1];
    if (last && (last.color?.id ?? null) === s.color_id) {
      last.rows += s.rows;
      last.lastStep = i;
    } else {
      runs.push({ color: colorById(p.colors, s.color_id), rows: s.rows, firstStep: i, lastStep: i });
    }
  });

  const byId = new Map<string, PatternStats['byColor'][number]>();
  p.steps.forEach((s, i) => {
    const key = s.color_id ?? '';
    const row = byId.get(key) ?? { color: colorById(p.colors, s.color_id), rows: 0, share: 0, steps: [] };
    row.rows += s.rows;
    row.steps.push(i);
    byId.set(key, row);
  });
  // Palette order first, then anything uncolored.
  const order = (c: YarnColor | null) => (c ? p.colors.findIndex((x) => x.id === c.id) : 1e9);
  const byColor = [...byId.values()]
    .map((r) => ({ ...r, share: total ? r.rows / total : 0 }))
    .sort((a, b) => order(a.color) - order(b.color));

  const colored = runs.filter((r) => r.color);
  const changes = colored.length > 1 ? colored.length - 1 : 0;
  const bySize = [...colored].sort((a, b) => b.rows - a.rows || a.firstStep - b.firstStep);
  return {
    total,
    byColor,
    runs,
    changes,
    ends: colored.length * 2,
    longest: bySize[0] ?? null,
    shortest: bySize.length > 1 ? bySize[bySize.length - 1] : null,
  };
}

// ------------------------------------------------------------ progress (no log needed)

/** Rows the project is aiming for: the pattern, or the target length at the given gauge. */
export function targetRows(p: Pick<Project, 'steps' | 'target_length' | 'rows_per_inch'>): number {
  const total = totalRows(p);
  if (total > 0) return total;
  return p.target_length && p.rows_per_inch ? Math.round(p.target_length * p.rows_per_inch) : 0;
}

export interface ProgressStats {
  done: number;
  target: number;
  share: number | null;
  left: number | null;
  /** Calendar days since the project was created (at least 1). */
  days: number;
  /** rows_done / days — idle days count against it. */
  roughPerDay: number;
  roughFinish: number | null;
  lastKnit: number | null;
}

export function progressStats(p: Project, now: number): ProgressStats {
  const target = targetRows(p);
  const done = target ? Math.min(p.rows_done, target) : p.rows_done;
  const days = Math.max(1, daysBetween(p.created_at, now) + 1);
  const roughPerDay = p.rows_done / days;
  const left = target ? Math.max(0, target - p.rows_done) : null;
  const taps = p.log.filter((e) => isTap(e) && e.d > 0);
  const lastTap = taps.length ? taps[taps.length - 1].t : null;
  return {
    done,
    target,
    share: target ? done / target : null,
    left,
    days,
    roughPerDay,
    roughFinish: left && roughPerDay > 0 ? finishDate(left, roughPerDay, now) : null,
    lastKnit: lastTap ?? (p.rows_done > 0 ? (p.stamps?.rows_done ?? null) : null),
  };
}

/** The day `left` rows get done at `perDay`, counting today as the first. */
export const finishDate = (left: number, perDay: number, now: number) =>
  addDays(now, Math.max(0, Math.ceil(left / perDay) - 1));

// ------------------------------------------------------------ the row log

export interface Session {
  start: number;
  end: number;
  rows: number; // net rows (taps minus undos)
  minutes: number; // from the Start session tap, or span plus one typical row (the first row is knitted before its tap)
}

export interface LogStats {
  /** Net rows from Row done / Undo, by local day key. */
  daily: Map<string, number>;
  tracked: number;
  firstTap: number | null;
  lastTap: number | null;
  sessions: Session[];
  /** Median time between taps within a session. */
  minPerRow: number | null;
  knitMinutes: number;
  rowsPerHour: number | null;
  activeDays: number;
  perActiveDay: number | null;
  perCalendarDay: number | null;
  perWeek: number | null;
  /** Rows per day over the last 14 days (or since tracking began, if sooner). */
  recentPerDay: number | null;
  bestDay: { day: number; rows: number } | null;
  streak: number;
  longestStreak: number;
  /** Rows by weekday, Monday first. */
  weekday: number[];
  /** Rows by part of day: morning, afternoon, evening, night. */
  partOfDay: number[];
}

export const PARTS_OF_DAY = [
  { label: 'Morning', hours: '5am–noon' },
  { label: 'Afternoon', hours: 'noon–5pm' },
  { label: 'Evening', hours: '5–9pm' },
  { label: 'Night', hours: '9pm–5am' },
];
const partOfDay = (t: number) => {
  const h = new Date(t).getHours();
  return h >= 5 && h < 12 ? 0 : h >= 12 && h < 17 ? 1 : h >= 17 && h < 21 ? 2 : 3;
};

/** A gap longer than this ends a knitting session. */
export function sessionGap(taps: LogEntry[]): number {
  const gaps: number[] = [];
  for (let i = 1; i < taps.length; i++) {
    const g = taps[i].t - taps[i - 1].t;
    if (g < 2 * HOUR) gaps.push(g);
  }
  return Math.max(30 * MIN, 3 * (median(gaps) ?? 0));
}

/** Row done / Undo taps: not jumps or typed counts, not session-start markers. */
export const isTap = (e: LogEntry) => !e.set && !e.start;

interface Group {
  /** Time of the Start session tap that opened this session, if any. */
  mark: number | null;
  taps: LogEntry[];
}

/**
 * Split the log into sessions. A tap more than `sessionGap` after the previous
 * one starts a new session; so does a Start session marker, as long as the
 * next tap follows it within that gap (an older marker is ignored). With a
 * marker, the session's first row is timed from the marker; without one it
 * gets a typical row's time. Returns the taps in order with each one's
 * session and time spent on it.
 */
function splitSessions(log: LogEntry[]) {
  const entries = log.filter((e) => !e.set).sort((a, b) => a.t - b.t);
  const taps = entries.filter(isTap);
  const gap = sessionGap(taps);
  const groups: Group[] = [];
  const sessionOf: number[] = [];
  let mark: number | null = null;
  for (const e of entries) {
    if (e.start) {
      mark = e.t;
      continue;
    }
    const cur = groups[groups.length - 1];
    if (mark !== null && e.t - mark <= gap) groups.push({ mark, taps: [e] });
    else if (cur && e.t - cur.taps[cur.taps.length - 1].t <= gap) cur.taps.push(e);
    else groups.push({ mark: null, taps: [e] });
    sessionOf.push(groups.length - 1);
    mark = null;
  }
  // Time per row: gaps between consecutive forward taps in a session, plus
  // the first row after a Start session tap.
  const intervals: number[] = [];
  for (const g of groups) {
    if (g.mark !== null && g.taps[0].d > 0) intervals.push(g.taps[0].t - g.mark);
    for (let i = 1; i < g.taps.length; i++) {
      if (g.taps[i].d > 0 && g.taps[i - 1].d > 0) intervals.push(g.taps[i].t - g.taps[i - 1].t);
    }
  }
  const perRow = median(intervals);
  const spent = taps.map((e, k) => {
    const g = groups[sessionOf[k]];
    if (k > 0 && sessionOf[k - 1] === sessionOf[k]) return e.t - taps[k - 1].t;
    return g.mark !== null ? e.t - g.mark : (perRow ?? 0);
  });
  return { taps, groups, sessionOf, spent, perRow, gap, pendingMark: mark };
}

/** Session minutes: from the Start session tap if there was one, else span plus one typical row. */
const groupMinutes = (g: Group, perRow: number | null) =>
  (g.taps[g.taps.length - 1].t - (g.mark ?? g.taps[0].t - (perRow ?? 0))) / MIN;

export interface CurrentSession {
  start: number;
  rows: number;
  /** Started with the Start session button (vs. inferred from taps). */
  marked: boolean;
}

/** The session in progress at `now`, if any: a fresh Start session tap, or recent taps. */
export function currentSession(log: LogEntry[], now: number): CurrentSession | null {
  const { groups, perRow, gap, pendingMark } = splitSessions(log);
  if (pendingMark !== null && now - pendingMark <= gap) return { start: pendingMark, rows: 0, marked: true };
  const g = groups[groups.length - 1];
  if (!g || now - g.taps[g.taps.length - 1].t > gap) return null;
  return {
    start: g.mark ?? g.taps[0].t - (perRow ?? 0),
    rows: g.taps.reduce((n, e) => n + e.d, 0),
    marked: g.mark !== null,
  };
}

export function logStats(log: LogEntry[], now: number): LogStats {
  const { taps, groups, perRow } = splitSessions(log);
  const daily = new Map<string, number>();
  const weekday = [0, 0, 0, 0, 0, 0, 0];
  const parts = [0, 0, 0, 0];
  let tracked = 0;
  for (const e of taps) {
    const k = dayKey(e.t);
    daily.set(k, (daily.get(k) ?? 0) + e.d);
    weekday[(new Date(e.t).getDay() + 6) % 7] += e.d;
    parts[partOfDay(e.t)] += e.d;
    tracked += e.d;
  }

  const sessions: Session[] = groups.map((g) => ({
    start: g.mark ?? g.taps[0].t,
    end: g.taps[g.taps.length - 1].t,
    rows: g.taps.reduce((n, e) => n + e.d, 0),
    minutes: groupMinutes(g, perRow),
  }));
  const timed = sessions.filter((s) => s.rows > 0);
  const knitMinutes = timed.reduce((n, s) => n + s.minutes, 0);
  const timedRows = timed.reduce((n, s) => n + s.rows, 0);

  // Days with knitting, for averages, best day and streaks.
  const active = [...daily.entries()].filter(([, n]) => n > 0).sort(([a], [b]) => (a < b ? -1 : 1));
  const firstTap = taps.length ? taps[0].t : null;
  const calendarDays = firstTap === null ? 0 : daysBetween(firstTap, now) + 1;
  const best = active.reduce<[string, number] | null>((b, d) => (!b || d[1] > b[1] ? d : b), null);

  let longest = 0;
  let run = 0;
  let prev: number | null = null;
  for (const [k] of active) {
    const t = keyToTime(k);
    run = prev !== null && daysBetween(prev, t) === 1 ? run + 1 : 1;
    longest = Math.max(longest, run);
    prev = t;
  }
  let streak = 0;
  // Still alive if you knitted yesterday but haven't yet today.
  let day = (daily.get(dayKey(now)) ?? 0) > 0 ? dayStart(now) : addDays(now, -1);
  while ((daily.get(dayKey(day)) ?? 0) > 0) {
    streak++;
    day = addDays(day, -1);
  }

  let recentPerDay: number | null = null;
  if (firstTap !== null) {
    const window = Math.min(14, calendarDays);
    let rows = 0;
    for (let i = 0; i < window; i++) rows += daily.get(dayKey(addDays(now, -i))) ?? 0;
    recentPerDay = Math.max(0, rows) / window;
  }

  return {
    daily,
    tracked,
    firstTap,
    lastTap: taps.length ? taps[taps.length - 1].t : null,
    sessions,
    minPerRow: perRow === null ? null : perRow / MIN,
    knitMinutes,
    rowsPerHour: knitMinutes > 0 ? timedRows / (knitMinutes / 60) : null,
    activeDays: active.length,
    perActiveDay: active.length ? tracked / active.length : null,
    perCalendarDay: calendarDays ? tracked / calendarDays : null,
    perWeek: calendarDays ? (tracked / calendarDays) * 7 : null,
    recentPerDay,
    bestDay: best ? { day: keyToTime(best[0]), rows: best[1] } : null,
    streak,
    longestStreak: longest,
    weekday,
    partOfDay: parts,
  };
}

function keyToTime(k: string): number {
  const [y, m, d] = k.split('-').map(Number);
  return new Date(y, m - 1, d).getTime();
}

/** Rows per day for the last `n` days, oldest first. */
export function lastDays(daily: Map<string, number>, now: number, n: number) {
  return Array.from({ length: n }, (_, i) => {
    const day = addDays(now, i - n + 1);
    return { start: day, rows: Math.max(0, daily.get(dayKey(day)) ?? 0) };
  });
}

/** Rows per Monday-based week for the last `n` weeks, oldest first. */
export function lastWeeks(daily: Map<string, number>, now: number, n: number) {
  const thisWeek = weekStart(now);
  return Array.from({ length: n }, (_, i) => {
    const start = addDays(thisWeek, (i - n + 1) * 7);
    let rows = 0;
    for (let d = 0; d < 7; d++) rows += daily.get(dayKey(addDays(start, d))) ?? 0;
    return { start, rows: Math.max(0, rows) };
  });
}

// ------------------------------------------------------------ time per step

export interface StepTime {
  rows: number; // tracked net rows in this step
  minutes: number;
  sessions: number;
  first: number | null;
  last: number | null;
}

/** Rows completed before the log began (or lost to a merge), so the log's positions line up. */
export const untrackedRows = (p: Pick<Project, 'rows_done' | 'log'>) =>
  p.rows_done - p.log.reduce((n, e) => n + e.d, 0);

/**
 * Attribute each logged tap to the pattern step it completed, and the time
 * since the previous tap (or one typical row, for a session's first tap) to it.
 */
export function stepTimes(p: Pick<Project, 'steps' | 'rows_done' | 'log'>): StepTime[] {
  const out: StepTime[] = p.steps.map(() => ({ rows: 0, minutes: 0, sessions: 0, first: null, last: null }));
  if (!p.steps.length) return out;
  const starts = stepStarts(p.steps);
  const stepOfRow = (row: number) => {
    // `row` is 0-based; past the end clamps to the last step.
    let i = starts.length - 1;
    while (i > 0 && starts[i] > row) i--;
    return i;
  };
  const log = [...p.log].sort((a, b) => a.t - b.t);
  const { sessionOf, spent } = splitSessions(log);
  const seen = out.map(() => new Set<number>());

  let pos = Math.max(0, untrackedRows(p));
  let k = -1; // index into the taps
  for (const e of log) {
    if (e.start) continue;
    if (e.set) {
      pos = Math.max(0, pos + e.d);
      continue;
    }
    k++;
    if (e.d > 0) {
      const i = stepOfRow(pos); // the row this tap completed
      const s = out[i];
      s.rows += e.d;
      s.minutes += spent[k] / MIN;
      seen[i].add(sessionOf[k]);
      s.first ??= e.t;
      s.last = e.t;
    } else if (pos > 0) {
      out[stepOfRow(pos - 1)].rows += e.d;
    }
    pos = Math.max(0, pos + e.d);
  }
  out.forEach((s, i) => (s.sessions = seen[i].size));
  return out;
}

// ------------------------------------------------------------ size

export interface SizeStats {
  stitchesDone: number | null;
  stitchesTotal: number | null;
  stitchesPerMin: number | null;
  lengthDone: number | null; // inches
  lengthTarget: number | null;
}

export function sizeStats(p: Project, minPerRow: number | null): SizeStats {
  const target = targetRows(p);
  const st = p.stitches;
  const rpi = p.rows_per_inch;
  return {
    stitchesDone: st ? st * p.rows_done : null,
    stitchesTotal: st && target ? st * target : null,
    stitchesPerMin: st && minPerRow ? st / minPerRow : null,
    lengthDone: rpi ? p.rows_done / rpi : null,
    lengthTarget: p.target_length ?? (rpi && target ? target / rpi : null),
  };
}

// ------------------------------------------------------------ formatting

export function fmtMinutes(m: number): string {
  if (m < 1) return '<1m';
  const h = Math.floor(m / 60);
  const r = Math.round(m % 60);
  return h ? (r ? `${h}h ${r}m` : `${h}h`) : `${r}m`;
}

export function fmtLength(inches: number): string {
  if (inches < 36) return `${round1(inches)} in`;
  const ft = Math.floor(inches / 12);
  const r = Math.round(inches - ft * 12);
  return r === 12 ? `${ft + 1} ft` : r ? `${ft} ft ${r} in` : `${ft} ft`;
}

export const round1 = (n: number) => (Math.round(n * 10) / 10).toLocaleString();

export function fmtAgo(t: number, now: number): string {
  const d = daysBetween(t, now);
  return d <= 0 ? 'Today' : d === 1 ? 'Yesterday' : `${d} days ago`;
}

export const fmtDay = (t: number, opts: Intl.DateTimeFormatOptions = { month: 'short', day: 'numeric' }) =>
  new Date(t).toLocaleDateString(undefined, opts);
