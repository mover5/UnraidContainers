import { Link } from 'react-router-dom';
import { useProjects } from '../hooks/useStore';
import { fmtAgo, fmtMinutes, logStats, progressStats, round1 } from '../lib/stats.ts';
import { EmptyState } from '../components/ui';
import { NoHistory, PaceCard, RowsChart, Tile, WhenCard, Card } from '../components/StatsParts';
import { IconBack } from '../components/icons';

/** Totals across every project. */
export default function AllStats() {
  const projects = useProjects();
  const now = Date.now();
  if (!projects.length) {
    return (
      <EmptyState title="No projects yet">
        <Link to="/" className="btn-ghost">
          Back to projects
        </Link>
      </EmptyState>
    );
  }

  const log = logStats(
    projects.flatMap((p) => p.log),
    now,
  );
  const rows = projects.reduce((n, p) => n + p.rows_done, 0);
  const withStitches = projects.filter((p) => p.stitches);
  const stitches = withStitches.reduce((n, p) => n + p.rows_done * (p.stitches ?? 0), 0);
  const active = projects.filter((p) => p.status === 'active').length;
  const each = projects
    .map((p) => ({ p, log: logStats(p.log, now), prog: progressStats(p, now) }))
    .sort((a, b) => (b.prog.lastKnit ?? 0) - (a.prog.lastKnit ?? 0));

  return (
    <div className="space-y-4">
      <div className="flex items-center gap-2">
        <Link to="/" className="btn-icon -ml-2" aria-label="All projects">
          <IconBack className="h-5 w-5" />
        </Link>
        <div>
          <h1 className="heading text-2xl">All projects</h1>
          <div className="text-sm text-muted">Stats across everything you've knitted here</div>
        </div>
      </div>

      <div className="grid grid-cols-2 gap-2">
        <Tile label="Rows knitted" value={rows.toLocaleString()} sub="all time" />
        <Tile label="Projects" value={projects.length} sub={`${active} in progress · ${projects.length - active} finished`} />
        {withStitches.length > 0 && (
          <Tile
            label="Stitches"
            value={stitches.toLocaleString()}
            sub={withStitches.length < projects.length
                ? `from ${withStitches.length} project${withStitches.length === 1 ? '' : 's'} with a stitch count`
                : 'all time'}
          />
        )}
        <Tile label="Time knitting" value={log.knitMinutes ? fmtMinutes(log.knitMinutes) : '—'} sub="since tracking began" />
      </div>

      {log.firstTap !== null ? (
        <>
          <RowsChart log={log} now={now} />
          <PaceCard log={log} />
          <WhenCard log={log} />
        </>
      ) : (
        <NoHistory />
      )}

      <Card title="By project">
        <ul className="divide-y divide-edge">
          {each.map(({ p, log: l, prog }) => (
            <li key={p.id}>
              <Link to={`/p/${p.id}/stats`} className="flex items-center gap-3 py-2.5 text-sm">
                <div className="min-w-0 flex-1">
                  <div className="truncate font-medium">{p.name || 'Untitled project'}</div>
                  <div className="truncate text-xs text-muted">
                    {prog.lastKnit ? `Last knitted ${fmtAgo(prog.lastKnit, now).toLowerCase()}` : 'Not started'}
                    {l.knitMinutes ? ` · ${fmtMinutes(l.knitMinutes)}` : ''}
                    {l.rowsPerHour ? ` · ${round1(l.rowsPerHour)} rows/hr` : ''}
                  </div>
                </div>
                <span className="shrink-0 text-right tabular-nums">
                  <b>{prog.done}</b>
                  <span className="text-muted">{prog.target ? ` / ${prog.target}` : ' rows'}</span>
                </span>
              </Link>
            </li>
          ))}
        </ul>
      </Card>
    </div>
  );
}
