// Building blocks for the Stats pages: tiles, a tap-to-read bar chart, and the
// sections that come from the row log (shared by one project and all projects).
import { useState, type ReactNode } from 'react';
import {
  PARTS_OF_DAY,
  fmtDay,
  fmtMinutes,
  lastDays,
  lastWeeks,
  round1,
  type LogStats,
} from '../lib/stats.ts';

const WOOL = '#f0a77c';

export function Tile({ label, value, sub }: { label: string; value: ReactNode; sub?: ReactNode }) {
  return (
    <div className="min-w-0 rounded-xl bg-panel2 px-3 py-2.5">
      <div className="truncate text-[11px] font-medium uppercase tracking-wide text-muted">{label}</div>
      <div className="mt-0.5 truncate text-xl font-semibold tabular-nums">{value}</div>
      {sub && <div className="text-xs leading-snug text-muted">{sub}</div>}
    </div>
  );
}

export function Card({ title, aside, children }: { title: string; aside?: ReactNode; children: ReactNode }) {
  return (
    <section className="card space-y-3 p-4">
      <div className="flex items-center justify-between gap-2">
        <h2 className="heading text-lg">{title}</h2>
        {aside}
      </div>
      {children}
    </section>
  );
}

export interface Bar {
  key: string;
  value: number;
  /** Shown in the readout when the bar is selected. */
  label: string;
  /** Axis label under the bar, if any. */
  tick?: string;
}

/**
 * Single-series column chart. Hover (desktop) or tap (phone) a column to read
 * its value in the line above; otherwise that line shows `summary`.
 */
export function Bars({
  data,
  summary,
  unit = 'rows',
  height = 'h-32',
  color = WOOL,
}: {
  data: Bar[];
  summary: ReactNode;
  unit?: string;
  height?: string;
  color?: string;
}) {
  const [sel, setSel] = useState<string | null>(null);
  const max = Math.max(1, ...data.map((d) => d.value));
  const picked = data.find((d) => d.key === sel);
  const anyTicks = data.some((d) => d.tick);

  return (
    <div>
      <div className="mb-2 min-h-[1.25rem] text-sm tabular-nums" aria-live="polite">
        {picked ? (
          <>
            <span className="text-muted">{picked.label} · </span>
            <b>{picked.value}</b> {picked.value === 1 ? unit.replace(/s$/, '') : unit}
          </>
        ) : (
          <span className="text-muted">{summary}</span>
        )}
      </div>
      <div className="relative">
        {/* recessive scale: the top value and the baseline */}
        <div className="pointer-events-none absolute inset-x-0 top-0 border-t border-dashed border-edge" />
        <span className="pointer-events-none absolute -top-2 right-0 bg-panel pl-1 text-[10px] leading-none text-muted">
          {max}
        </span>
        <div className={`flex items-end gap-[2px] border-b border-edge ${height}`} onMouseLeave={() => setSel(null)}>
          {data.map((d) => (
            <button
              key={d.key}
              type="button"
              className="flex h-full min-w-0 flex-1 items-end"
              aria-label={`${d.label}: ${d.value} ${unit}`}
              onMouseEnter={() => setSel(d.key)}
              onClick={() => setSel(d.key)}
            >
              {d.value > 0 && (
                <span
                  className="block w-full rounded-t-[4px] transition-opacity"
                  style={{
                    height: `${Math.max(3, (d.value / max) * 100)}%`,
                    background: color,
                    opacity: sel && sel !== d.key ? 0.45 : 1,
                  }}
                />
              )}
            </button>
          ))}
        </div>
      </div>
      {anyTicks && (
        <div className="mt-1 flex gap-[2px]">
          {data.map((d) => (
            <span key={d.key} className="relative h-4 min-w-0 flex-1">
              {d.tick && (
                <span className="absolute left-1/2 -translate-x-1/2 whitespace-nowrap text-[10px] text-muted">{d.tick}</span>
              )}
            </span>
          ))}
        </div>
      )}
    </div>
  );
}

const per = (n: number | null) => (n === null ? '—' : round1(n));

/** Rows per day / week chart with the averages under it. */
export function RowsChart({ log, now }: { log: LogStats; now: number }) {
  const [mode, setMode] = useState<'days' | 'weeks'>('days');
  const days = lastDays(log.daily, now, 30);
  const weeks = lastWeeks(log.daily, now, 12);
  const data: Bar[] =
    mode === 'days'
      ? days.map((d, i) => ({
          key: String(d.start),
          value: d.rows,
          label: fmtDay(d.start, { weekday: 'short', month: 'short', day: 'numeric' }),
          tick: (days.length - 1 - i) % 7 === 0 ? (i === days.length - 1 ? 'Today' : fmtDay(d.start)) : undefined,
        }))
      : weeks.map((w, i) => ({
          key: String(w.start),
          value: w.rows,
          label: `Week of ${fmtDay(w.start)}`,
          tick: (weeks.length - 1 - i) % 3 === 0 ? fmtDay(w.start) : undefined,
        }));
  const sum = data.reduce((n, d) => n + d.value, 0);

  return (
    <Card
      title="Rows per day"
      aside={
        <div className="flex rounded-lg bg-panel2 p-0.5 text-xs">
          {(['days', 'weeks'] as const).map((m) => (
            <button
              key={m}
              className={`rounded-md px-2.5 py-1 ${mode === m ? 'bg-edge text-cream' : 'text-muted'}`}
              onClick={() => setMode(m)}
            >
              {m === 'days' ? '30 days' : '12 weeks'}
            </button>
          ))}
        </div>
      }
    >
      <Bars data={data} summary={`${sum} rows in the last ${mode === 'days' ? '30 days' : '12 weeks'} · tap a bar`} />
      <div className="-mb-1 text-[11px] font-medium uppercase tracking-wide text-muted">Rows per…</div>
      <div className="grid grid-cols-3 gap-2">
        <Tile label="Knit day" value={per(log.perActiveDay)} sub={`avg of ${log.activeDays} day${log.activeDays === 1 ? '' : 's'}`} />
        <Tile label="Any day" value={per(log.perCalendarDay)} sub="avg, days off too" />
        <Tile label="Week" value={per(log.perWeek)} sub="avg" />
      </div>
    </Card>
  );
}

/** Sessions, speed, records and streaks. */
export function PaceCard({ log, stitchesPerMin }: { log: LogStats; stitchesPerMin?: number | null }) {
  const timed = log.sessions.filter((s) => s.rows > 0);
  const avgSession = timed.length && log.knitMinutes ? log.knitMinutes / timed.length : null;
  return (
    <Card title="Pace">
      <div className="grid grid-cols-2 gap-2">
        <Tile
          label="Time knitting"
          value={log.knitMinutes ? fmtMinutes(log.knitMinutes) : '—'}
          sub={`${timed.length} session${timed.length === 1 ? '' : 's'}${avgSession ? ` · ~${fmtMinutes(avgSession)} each` : ''}`}
        />
        <Tile
          label="Rows per hour"
          value={log.rowsPerHour ? round1(log.rowsPerHour) : '—'}
          sub={log.minPerRow ? `~${round1(log.minPerRow)} min per row` : 'needs two taps in a row'}
        />
        {stitchesPerMin ? <Tile label="Stitches per min" value={round1(stitchesPerMin)} sub="while knitting" /> : null}
        <Tile
          label="Best day"
          value={log.bestDay ? log.bestDay.rows : '—'}
          sub={log.bestDay ? fmtDay(log.bestDay.day, { weekday: 'short', month: 'short', day: 'numeric' }) : undefined}
        />
        <Tile label="Streak" value={`${log.streak} day${log.streak === 1 ? '' : 's'}`} sub={`longest ${log.longestStreak}`} />
      </div>
    </Card>
  );
}

const WEEKDAYS = ['Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat', 'Sun'];
const WEEKDAY_NAMES = ['Monday', 'Tuesday', 'Wednesday', 'Thursday', 'Friday', 'Saturday', 'Sunday'];

/** Day of week and part of day. */
export function WhenCard({ log }: { log: LogStats }) {
  const topDay = log.weekday.indexOf(Math.max(...log.weekday));
  const topPart = log.partOfDay.indexOf(Math.max(...log.partOfDay));
  return (
    <Card title="When you knit">
      <Bars
        height="h-20"
        summary={<>Most rows on <b className="text-cream">{WEEKDAY_NAMES[topDay]}s</b></>}
        data={log.weekday.map((v, i) => ({ key: WEEKDAYS[i], value: Math.max(0, v), label: WEEKDAY_NAMES[i], tick: WEEKDAYS[i] }))}
      />
      <Bars
        height="h-20"
        summary={<>Mostly in the <b className="text-cream">{PARTS_OF_DAY[topPart].label.toLowerCase()}</b></>}
        data={log.partOfDay.map((v, i) => ({
          key: PARTS_OF_DAY[i].label,
          value: Math.max(0, v),
          label: `${PARTS_OF_DAY[i].label} (${PARTS_OF_DAY[i].hours})`,
          tick: PARTS_OF_DAY[i].label,
        }))}
      />
    </Card>
  );
}

export function NoHistory({ children }: { children?: ReactNode }) {
  return (
    <section className="card space-y-1 p-4 text-sm">
      <h2 className="heading text-lg">Pace &amp; history</h2>
      <p className="text-muted">
        Tap <b className="text-cream">Row done</b> while you knit and rows per day, sessions, speed, and streaks show up
        here.
      </p>
      {children}
    </section>
  );
}
