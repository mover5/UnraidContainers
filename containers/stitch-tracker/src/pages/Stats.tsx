import { Link, useParams } from 'react-router-dom';
import { useProject } from '../hooks/useStore';
import {
  finishDate,
  fmtAgo,
  fmtDay,
  fmtLength,
  fmtMinutes,
  logStats,
  patternStats,
  progressStats,
  round1,
  sizeStats,
  stepTimes,
  untrackedRows,
  type StepTime,
} from '../lib/stats.ts';
import type { Project } from '../lib/types.ts';
import { EmptyState, StripeBar, Swatch } from '../components/ui';
import { Card, NoHistory, PaceCard, RowsChart, Tile, WhenCard } from '../components/StatsParts';
import { IconBack } from '../components/icons';

export default function Stats() {
  const { id } = useParams();
  const p = useProject(id);
  if (!p) {
    return (
      <EmptyState title="Project not found">
        <Link to="/" className="btn-ghost">
          Back to projects
        </Link>
      </EmptyState>
    );
  }
  return <ProjectStats p={p} />;
}

const sumTimes = (ts: StepTime[]) =>
  ts.reduce(
    (a, t) => ({
      rows: a.rows + t.rows,
      minutes: a.minutes + t.minutes,
      sessions: a.sessions + t.sessions,
      first: a.first ?? t.first,
      last: t.last ?? a.last,
    }),
    { rows: 0, minutes: 0, sessions: 0, first: null as number | null, last: null as number | null },
  );

function ProjectStats({ p }: { p: Project }) {
  const now = Date.now();
  const prog = progressStats(p, now);
  const log = logStats(p.log, now);
  const pat = patternStats(p);
  const size = sizeStats(p, log.minPerRow);
  const times = stepTimes(p);
  const before = Math.max(0, untrackedRows(p));
  const jumped = p.log.filter((e) => e.set).reduce((n, e) => n + e.d, 0);
  const hasLog = log.firstTap !== null;
  const missing = [
    p.stitches === null && ['stitches per row', 'stitch counts'],
    p.rows_per_inch === null && ['rows per inch', 'length'],
  ].filter((m): m is string[] => !!m);

  const pace = log.recentPerDay && log.recentPerDay > 0 ? log.recentPerDay : null;
  const finish = prog.left ? (pace ? finishDate(prog.left, pace, now) : prog.roughFinish) : null;
  const done = prog.left === 0;

  // Stripes when the pattern has colors; otherwise its steps.
  const colored = pat.runs.some((r) => r.color);
  const blocks = (colored ? pat.runs : p.steps.map((s, i) => ({ color: null, rows: s.rows, firstStep: i, lastStep: i })))
    .map((b) => ({ ...b, time: sumTimes(times.slice(b.firstStep, b.lastStep + 1)), text: p.steps[b.firstStep]?.text }))
    .filter((b) => b.time.rows > 0);

  return (
    <div className="space-y-4">
      <div className="flex items-center gap-2">
        <Link to={`/p/${p.id}`} className="btn-icon -ml-2" aria-label="Back to knitting">
          <IconBack className="h-5 w-5" />
        </Link>
        <div className="min-w-0">
          <h1 className="heading text-2xl">Stats</h1>
          <div className="truncate text-sm text-muted">{p.name || 'Untitled project'}</div>
        </div>
      </div>

      <Card title="Progress">
        {pat.total > 0 && <StripeBar project={p} height="h-3" />}
        <div className="grid grid-cols-2 gap-2">
          <Tile
            label="Rows done"
            value={prog.done}
            sub={prog.target ? `of ${prog.target} · ${Math.round((prog.share ?? 0) * 100)}%` : 'no row goal set'}
          />
          <Tile label="Rows left" value={prog.left ?? '—'} sub={prog.target ? undefined : 'add a pattern or length'} />
          <Tile
            label="Finish around"
            value={done ? 'Done 🎉' : finish ? fmtDay(finish) : '—'}
            sub={
              done
                ? undefined
                : finish
                  ? pace
                    ? `at ${round1(pace)} rows/day lately`
                    : `at ${round1(prog.roughPerDay)} rows/day overall`
                  : undefined
            }
          />
          <Tile
            label="Last knitted"
            value={prog.lastKnit ? fmtAgo(prog.lastKnit, now) : '—'}
            sub={prog.lastKnit ? fmtDay(prog.lastKnit, { weekday: 'short', month: 'short', day: 'numeric' }) : undefined}
          />
        </div>
        <p className="text-xs text-muted">
          Started {fmtDay(p.created_at, { month: 'short', day: 'numeric', year: 'numeric' })} · {prog.days} day
          {prog.days === 1 ? '' : 's'} · {round1(prog.roughPerDay)} rows/day overall
        </p>
      </Card>

      {hasLog ? (
        <>
          <RowsChart log={log} now={now} />
          <PaceCard log={log} stitchesPerMin={size.stitchesPerMin} />
          <WhenCard log={log} />
        </>
      ) : (
        <NoHistory />
      )}

      <Card title="Size">
        {size.stitchesDone !== null || size.lengthDone !== null ? (
          <div className="grid grid-cols-2 gap-2">
            {size.stitchesDone !== null && (
              <Tile
                label="Stitches knitted"
                value={size.stitchesDone.toLocaleString()}
                sub={size.stitchesTotal ? `of ${size.stitchesTotal.toLocaleString()}` : `${p.stitches} per row`}
              />
            )}
            {size.lengthDone !== null && (
              <Tile
                label="Length so far"
                value={fmtLength(size.lengthDone)}
                sub={size.lengthTarget ? `of ${fmtLength(size.lengthTarget)}` : `${p.rows_per_inch} rows per inch`}
              />
            )}
            {size.lengthDone !== null && size.lengthTarget && size.lengthTarget > size.lengthDone && (
              <Tile label="Length to go" value={fmtLength(size.lengthTarget - size.lengthDone)} />
            )}
            {p.target_length && pat.total > 0 && p.rows_per_inch && (
              <Tile label="Pattern length" value={fmtLength(pat.total / p.rows_per_inch)} sub="at your gauge" />
            )}
          </div>
        ) : null}
        {missing.length > 0 && (
          <p className="text-sm text-muted">
            Add {missing.map((m) => m[0]).join(' and ')} in{' '}
            <Link to={`/p/${p.id}/edit`} className="text-wool underline">
              Edit
            </Link>{' '}
            to see {missing.map((m) => m[1]).join(' and ')}.
          </p>
        )}
      </Card>

      {pat.total > 0 && (
        <Card title="Pattern">
          <ul className="space-y-2.5">
            {pat.byColor.map((c) => {
              const t = sumTimes(c.steps.map((i) => times[i]));
              return (
                <li key={c.color?.id ?? 'none'} className="space-y-1">
                  <div className="flex items-center gap-2 text-sm">
                    <Swatch color={c.color} />
                    <span className="min-w-0 flex-1 truncate">{c.color?.name ?? 'No color'}</span>
                    {t.minutes > 0 && <span className="text-xs text-muted">{fmtMinutes(t.minutes)}</span>}
                    <span className="w-16 text-right tabular-nums">
                      <b>{c.rows}</b> <span className="text-muted">rows</span>
                    </span>
                    <span className="w-10 text-right tabular-nums text-muted">{Math.round(c.share * 100)}%</span>
                  </div>
                  <div className="h-1.5 overflow-hidden rounded-full bg-panel2">
                    <div
                      className="h-full rounded-full"
                      style={{ width: `${c.share * 100}%`, background: c.color?.hex ?? '#5b4d52' }}
                    />
                  </div>
                </li>
              );
            })}
          </ul>
          <p className="text-xs text-muted">Share of the pattern's rows — roughly how the yarn splits between colors.</p>
          <div className="grid grid-cols-2 gap-2">
            <Tile label="Color changes" value={pat.changes} />
            <Tile label="Ends to weave in" value={`~${pat.ends}`} sub="two per stripe" />
            {pat.longest && (
              <Tile
                label="Longest stripe"
                value={`${pat.longest.rows} rows`}
                sub={`${pat.longest.color?.name ?? ''} · step ${pat.longest.firstStep + 1}`}
              />
            )}
            {pat.shortest && (
              <Tile
                label="Shortest stripe"
                value={`${pat.shortest.rows} row${pat.shortest.rows === 1 ? '' : 's'}`}
                sub={`${pat.shortest.color?.name ?? ''} · step ${pat.shortest.firstStep + 1}`}
              />
            )}
          </div>
        </Card>
      )}

      {blocks.length > 0 && (
        <Card title={colored ? 'Time per stripe' : 'Time per step'}>
          <ul className="divide-y divide-edge">
            {blocks.map((b) => (
              <li key={b.firstStep} className="flex items-center gap-3 py-2 text-sm">
                <Swatch color={b.color} size="lg" />
                <div className="min-w-0 flex-1">
                  <div className="truncate">
                    <b className="tabular-nums">{b.rows}</b> rows{b.color ? ` · ${b.color.name}` : b.text ? ` · ${b.text}` : ''}
                  </div>
                  <div className="text-xs text-muted">
                    {b.time.rows < b.rows ? `${b.time.rows} tracked · ` : ''}
                    {b.time.sessions} session{b.time.sessions === 1 ? '' : 's'}
                    {b.time.first &&
                      ` · ${fmtDay(b.time.first)}${b.time.last && fmtDay(b.time.last) !== fmtDay(b.time.first) ? `–${fmtDay(b.time.last)}` : ''}`}
                  </div>
                </div>
                <span className="shrink-0 tabular-nums">{b.time.minutes ? fmtMinutes(b.time.minutes) : '—'}</span>
              </li>
            ))}
          </ul>
        </Card>
      )}

      {(before > 0 || jumped !== 0) && (
        <p className="px-1 text-xs text-muted">
          {before > 0 && `${before} row${before === 1 ? ' was' : 's were'} counted before tracking began. `}
          {jumped !== 0 && `${Math.abs(jumped)} row${Math.abs(jumped) === 1 ? '' : 's'} came from jumps or typed counts. `}
          Those count toward your totals, but not toward daily rows or pace.
        </p>
      )}
    </div>
  );
}
