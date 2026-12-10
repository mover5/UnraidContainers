import { test } from 'node:test';
import assert from 'node:assert/strict';
import {
  currentSession,
  dayKey,
  fmtLength,
  fmtMinutes,
  lastDays,
  lastWeeks,
  logStats,
  patternStats,
  progressStats,
  sizeStats,
  stepTimes,
  targetRows,
} from './stats.ts';
import { mergeLogs } from './merge.ts';
import type { LogEntry, Project } from './types.ts';

// Local times, so the tests hold in any timezone.
const at = (day: number, h: number, m = 0) => new Date(2026, 11, day, h, m).getTime(); // December 2026
const tap = (t: number, d = 1): LogEntry => ({ t, d, by: 'phone' });
/** `n` taps `gap` minutes apart, starting at `start`. */
const taps = (start: number, n: number, gap = 5) => Array.from({ length: n }, (_, i) => tap(start + i * gap * 60_000));

const colors = [
  { id: 'P', name: 'Purple', hex: '#6e3f8f' },
  { id: 'C', name: 'Camel', hex: '#c19a6b' },
];
const steps = [
  { id: 'a', rows: 8, color_id: 'P', text: '' },
  { id: 'b', rows: 20, color_id: 'C', text: '' },
  { id: 'c', rows: 6, color_id: 'C', text: 'seed st' },
  { id: 'd', rows: 4, color_id: 'P', text: '' },
];
const project = (over: Partial<Project> = {}): Project => ({
  id: 'x',
  name: 'Scarf',
  description: '',
  notes: '',
  colors,
  steps,
  rows_done: 0,
  status: 'active',
  deleted: false,
  created_at: at(1, 9),
  stamps: {} as Project['stamps'],
  stitches: null,
  rows_per_inch: null,
  target_length: null,
  log: [],
  ...over,
});

test('pattern stats: rows per color, runs, changes and ends', () => {
  const s = patternStats(project());
  assert.equal(s.total, 38);
  assert.deepEqual(
    s.byColor.map((c) => [c.color?.name, c.rows]),
    [['Purple', 12], ['Camel', 26]],
  );
  assert.equal(Math.round(s.byColor[1].share * 100), 68);
  // Camel steps b + c are one stripe.
  assert.deepEqual(s.runs.map((r) => r.rows), [8, 26, 4]);
  assert.equal(s.changes, 2);
  assert.equal(s.ends, 6);
  assert.equal(s.longest?.rows, 26);
  assert.equal(s.shortest?.rows, 4);
});

test('progress without a log: rough pace since the project started', () => {
  const p = progressStats(project({ rows_done: 19 }), at(10, 20)); // 10 calendar days
  assert.equal(p.days, 10);
  assert.equal(p.roughPerDay, 1.9);
  assert.equal(p.left, 19);
  assert.equal(dayKey(p.roughFinish!), '2026-12-19'); // 19 rows at 1.9/day = 10 days, today included
});

test('a target length sets the goal for a project without a pattern', () => {
  const p = project({ steps: [], rows_per_inch: 5, target_length: 60 });
  assert.equal(targetRows(p), 300);
  assert.equal(targetRows(project({ rows_per_inch: 5, target_length: 60 })), 38); // the pattern wins
});

test('log stats: daily totals, sessions, pace, streaks', () => {
  const log = [
    ...taps(at(7, 19), 6), // Mon evening: 6 rows, 5 min apart
    ...taps(at(8, 8), 4), // Tue morning: 4 rows
    tap(at(8, 8, 16), -1), // ...one undone
    ...taps(at(8, 20), 3), // Tue evening: new session
    ...taps(at(10, 21, 30), 2), // Thu night (skipped Wed)
    { t: at(10, 22), d: 10, by: 'phone', set: true as const }, // a jump: not knitting
  ];
  const s = logStats(log, at(10, 23));
  assert.equal(s.tracked, 14);
  assert.deepEqual(Object.fromEntries(s.daily), { '2026-12-07': 6, '2026-12-08': 6, '2026-12-10': 2 });
  assert.equal(s.sessions.length, 4);
  assert.equal(s.minPerRow, 5);
  // Spans 25 + 15(+1 undo) + 10 + 5 min, plus one row's time each.
  assert.equal(s.knitMinutes, 25 + 5 + 16 + 5 + 10 + 5 + 5 + 5);
  assert.equal(s.activeDays, 3);
  assert.equal(s.perActiveDay, 14 / 3);
  assert.equal(s.perCalendarDay, 14 / 4);
  assert.deepEqual(s.bestDay && [dayKey(s.bestDay.day), s.bestDay.rows], ['2026-12-07', 6]);
  assert.equal(s.streak, 1);
  assert.equal(s.longestStreak, 2);
  assert.deepEqual(s.weekday, [6, 6, 0, 2, 0, 0, 0]);
  assert.deepEqual(s.partOfDay, [3, 0, 9, 2]);
  assert.equal(s.recentPerDay, 14 / 4); // only 4 days of tracking so far
});

test('a streak survives until the end of the next day', () => {
  const log = [...taps(at(8, 20), 2), ...taps(at(9, 20), 2)];
  assert.equal(logStats(log, at(10, 12)).streak, 2); // nothing yet today
  assert.equal(logStats(log, at(11, 12)).streak, 0);
});

test('chart buckets: last N days and Monday-based weeks', () => {
  const { daily } = logStats([...taps(at(7, 9), 3), ...taps(at(13, 9), 2), ...taps(at(14, 9), 1)], at(14, 12));
  const days = lastDays(daily, at(14, 12), 8);
  assert.deepEqual(days.map((d) => d.rows), [3, 0, 0, 0, 0, 0, 2, 1]);
  const weeks = lastWeeks(daily, at(14, 12), 2); // Dec 7 and Dec 14 are Mondays
  assert.deepEqual(weeks.map((w) => [dayKey(w.start), w.rows]), [['2026-12-07', 5], ['2026-12-14', 1]]);
});

test('step times follow the counter, including rows done before tracking and jumps', () => {
  const log = [
    ...taps(at(7, 19), 3), // rows 7, 8 (Purple) then 9 (Camel)
    { t: at(7, 20), d: 21, by: 'phone', set: true as const }, // jump to the end of step b (30)
    ...taps(at(8, 19), 2, 10), // rows 31, 32 in step c
  ];
  const p = project({ rows_done: 32, log }); // so 6 rows were done before tracking
  const t = stepTimes(p);
  assert.deepEqual(t.map((s) => s.rows), [2, 1, 2, 0]);
  assert.equal(t[0].sessions, 1);
  // First tap of each session gets one typical row (the median gap of 5, 5, 10 = 5 min).
  assert.equal(t[0].minutes, 5 + 5);
  assert.equal(t[2].minutes, 5 + 10);
});

test('size: stitches and length from stitches per row and gauge', () => {
  const s = sizeStats(project({ rows_done: 20, stitches: 60, rows_per_inch: 8 }), 4);
  assert.equal(s.stitchesDone, 1200);
  assert.equal(s.stitchesTotal, 60 * 38);
  assert.equal(s.stitchesPerMin, 15);
  assert.equal(s.lengthDone, 2.5);
  assert.equal(s.lengthTarget, 38 / 8);
  assert.equal(sizeStats(project(), null).stitchesDone, null);
});

test('formatting', () => {
  assert.equal(fmtMinutes(45), '45m');
  assert.equal(fmtMinutes(200), '3h 20m');
  assert.equal(fmtLength(18.25), '18.3 in');
  assert.equal(fmtLength(52), '4 ft 4 in');
  assert.equal(fmtLength(72), '6 ft');
});

test('logs from two devices merge as a union', () => {
  const a = [tap(1), tap(3)];
  const b = [tap(2), tap(3), { t: 3, d: 1, by: 'laptop' }];
  assert.deepEqual(mergeLogs(a, b).map((e) => `${e.t}${e.by[0]}`), ['1p', '2p', '3p', '3l']);
});

const mark = (t: number): LogEntry => ({ t, d: 0, by: 'phone', start: true });

test('Start session splits a session early and times its first row', () => {
  const log = [
    ...taps(at(7, 19), 3), // 19:00, 19:05, 19:10
    mark(at(7, 19, 20)), // a 10-minute break, then Start session
    tap(at(7, 19, 28)),
    tap(at(7, 19, 33)),
  ];
  const s = logStats(log, at(7, 23));
  assert.equal(s.tracked, 5); // the marker isn't a row
  assert.equal(s.sessions.length, 2); // an 18-min gap alone would not split
  assert.equal(s.sessions[1].start, at(7, 19, 20));
  assert.equal(s.sessions[1].minutes, 13); // from the marker, not an estimate
  assert.equal(s.minPerRow, 5); // intervals 5, 5, 8, 5
  assert.equal(s.sessions[0].minutes, 10 + 5);

  const p = project({ rows_done: 5, log });
  assert.equal(stepTimes(p)[0].minutes, 5 + 5 + 5 + 8 + 5);
});

test('a stale Start session marker is ignored', () => {
  const log = [mark(at(7, 18)), ...taps(at(7, 19), 3)];
  const s = logStats(log, at(7, 23));
  assert.equal(s.sessions.length, 1);
  assert.equal(s.sessions[0].start, at(7, 19));
  assert.equal(s.sessions[0].minutes, 10 + 5); // typical row for the first one
});

test('current session: a fresh marker, recent taps, or none', () => {
  const log = [...taps(at(7, 19), 3), mark(at(7, 21))];
  assert.deepEqual(currentSession(log, at(7, 21, 5)), { start: at(7, 21), rows: 0, marked: true });
  const later = [...log, tap(at(7, 21, 7)), tap(at(7, 21, 13))];
  assert.deepEqual(currentSession(later, at(7, 21, 20)), { start: at(7, 21), rows: 2, marked: true });
  assert.deepEqual(currentSession(taps(at(7, 19), 3), at(7, 19, 20)), { start: at(7, 18, 55), rows: 3, marked: false });
  assert.equal(currentSession(later, at(7, 23)), null);
});
