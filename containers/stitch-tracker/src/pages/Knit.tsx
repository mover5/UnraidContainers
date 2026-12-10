import { useEffect, useState } from 'react';
import { Link, useParams } from 'react-router-dom';
import { useProject, useWakeLock } from '../hooks/useStore';
import { setRows, startSession, updateProject } from '../lib/store.ts';
import { currentSession, fmtMinutes } from '../lib/stats.ts';
import { colorById, contrastText, position, stepStarts } from '../lib/pattern.ts';
import type { Project } from '../lib/types.ts';
import { ColorPill, EmptyState, StripeBar, Swatch } from '../components/ui';
import { IconBack, IconChart, IconCheck, IconEdit, IconSun, IconTimer, IconUndo } from '../components/icons';

const WAKE_KEY = 'st.keepAwake';

export default function Knit() {
  const { id } = useParams();
  const project = useProject(id);
  if (!project) {
    return (
      <EmptyState title="Project not found" hint="It may have been deleted on another device.">
        <Link to="/" className="btn-ghost">
          Back to projects
        </Link>
      </EmptyState>
    );
  }
  return <KnitView project={project} />;
}

function KnitView({ project: p }: { project: Project }) {
  const pos = position(p);
  const color = colorById(p.colors, pos.step?.color_id ?? null);
  const prog = pos.progress;
  const doneColor = colorById(p.colors, prog.step?.color_id ?? null);
  const hasPattern = pos.total > 0;

  const [keepAwake, setKeepAwake] = useState(() => {
    try {
      return localStorage.getItem(WAKE_KEY) === '1';
    } catch {
      return false;
    }
  });
  const wake = useWakeLock(keepAwake);
  useEffect(() => {
    try {
      localStorage.setItem(WAKE_KEY, keepAwake ? '1' : '0');
    } catch {
      /* ignore */
    }
  }, [keepAwake]);

  // Brief "pop" on the counter after each tap, so a completed row registers.
  const [bump, setBump] = useState(0);
  const tapRows = (n: number) => setRows(p.id, n, 'tap');
  const jumpTo = (n: number) => setRows(p.id, n, 'set');
  const rowDone = () => {
    tapRows(p.rows_done + 1);
    setBump((b) => b + 1);
    navigator.vibrate?.(12);
  };

  return (
    <div className="space-y-4">
      <div className="flex items-center justify-between gap-2">
        <Link to="/" className="btn-icon -ml-2" aria-label="All projects">
          <IconBack className="h-5 w-5" />
        </Link>
        <h1 className="heading min-w-0 flex-1 truncate text-xl">{p.name || 'Untitled project'}</h1>
        <Link to={`/p/${p.id}/stats`} className="btn-icon" aria-label="Stats">
          <IconChart className="h-5 w-5" />
        </Link>
        <Link to={`/p/${p.id}/edit`} className="btn-ghost !px-3 !py-1.5 text-sm">
          <IconEdit className="h-4 w-4" /> Edit
        </Link>
      </div>

      {/* ---- Now knitting ---- */}
      <section className="card overflow-hidden">
        {doneColor && <div className="h-2" style={{ background: doneColor.hex }} />}
        <div className="space-y-4 p-4">
          {pos.finished ? (
            <Finished project={p} onUndo={() => (p.rows_done === pos.total ? tapRows : jumpTo)(pos.total - 1)} />
          ) : (
            <>
              {/* Completed rows are the headline; the upcoming row sits below it. */}
              <div className="flex items-end justify-between gap-3">
                <div>
                  <div className="text-xs font-medium uppercase tracking-wide text-muted">
                    {!hasPattern
                      ? 'Row counter'
                      : prog.overall
                        ? 'Whole pattern'
                        : `Step ${prog.stepIndex + 1} of ${p.steps.length}`}
                  </div>
                  <div className="mt-1 flex flex-wrap items-baseline gap-x-2 whitespace-nowrap">
                    <span key={bump} className="heading inline-block animate-[pop_.25s_ease-out] text-6xl tabular-nums">
                      {prog.done}
                      {hasPattern && <span className="text-3xl text-muted"> / {prog.of}</span>}
                    </span>
                    <span className="text-lg text-muted">{!hasPattern && prog.done === 1 ? 'row done' : 'rows done'}</span>
                  </div>
                </div>
                {doneColor && <ColorPill color={doneColor} className="mb-1" />}
              </div>

              <NextRow project={p} />

              <button
                onClick={rowDone}
                className="flex h-28 w-full items-center justify-center gap-3 rounded-2xl text-2xl font-semibold shadow-lg transition active:scale-[0.98]"
                style={{
                  background: color?.hex ?? '#f0a77c',
                  color: contrastText(color?.hex ?? '#f0a77c'),
                }}
              >
                <IconCheck className="h-8 w-8" strokeWidth={2.5} />
                Row done
              </button>

              <div className="flex items-center justify-between text-sm">
                <button className="btn-ghost !py-1.5" onClick={() => tapRows(p.rows_done - 1)} disabled={p.rows_done === 0}>
                  <IconUndo className="h-4 w-4" /> Undo row
                </button>
                <span className="tabular-nums text-muted">
                  {hasPattern &&
                    `${prog.overall ? '' : `${p.rows_done} of ${pos.total} rows in all · `}${Math.round((p.rows_done / pos.total) * 100)}%`}
                </span>
              </div>
            </>
          )}
        </div>
      </section>

      {!pos.finished && <SessionBar project={p} />}

      {hasPattern && <StripeBar project={p} height="h-4" />}

      {!hasPattern && (
        <p className="text-center text-sm text-muted">
          No pattern yet — <Link to={`/p/${p.id}/edit`} className="text-wool underline">add one</Link> to track
          stripes, color changes, and per-row instructions.
        </p>
      )}

      {/* ---- Notes ---- */}
      {(p.description || p.notes) && (
        <section className="card space-y-2 p-4">
          {p.description && <p className="text-muted">{p.description}</p>}
          {p.notes && <p className="whitespace-pre-wrap leading-relaxed">{p.notes}</p>}
        </section>
      )}

      {hasPattern && <PatternList project={p} current={pos.finished ? -1 : pos.stepIndex} onJump={jumpTo} />}

      {wake.supported && (
        <label className="flex cursor-pointer items-center justify-center gap-2 py-2 text-sm text-muted">
          <input type="checkbox" className="accent-[#f0a77c]" checked={keepAwake} onChange={(e) => setKeepAwake(e.target.checked)} />
          <IconSun className="h-4 w-4" /> Keep screen on while knitting
        </label>
      )}
    </div>
  );
}

/**
 * The session in progress, and an optional button to start a new one. Without
 * it, sessions are inferred from gaps between taps (marked ~ as an estimate).
 */
function SessionBar({ project: p }: { project: Project }) {
  const [, tick] = useState(0);
  useEffect(() => {
    const t = setInterval(() => tick((n) => n + 1), 30_000);
    return () => clearInterval(t);
  }, []);
  const now = Date.now();
  const cur = currentSession(p.log, now);
  return (
    <div className="flex items-center justify-between gap-3 rounded-xl border border-edge px-3 py-1.5 text-sm">
      <span className="flex min-w-0 items-center gap-2 text-muted">
        <IconTimer className="h-4 w-4 shrink-0" />
        {cur ? (
          <span className="truncate tabular-nums">
            This session · <b className="text-cream">{cur.rows}</b> row{cur.rows === 1 ? '' : 's'} ·{' '}
            {cur.marked ? '' : '~'}
            {fmtMinutes((now - cur.start) / 60_000)}
          </span>
        ) : (
          <span className="truncate">Sitting down to knit?</span>
        )}
      </span>
      <button className="btn-ghost shrink-0 !px-3 !py-1 text-xs" onClick={() => startSession(p.id)}>
        {cur ? 'New session' : 'Start session'}
      </button>
    </div>
  );
}

/** The row about to be knitted: loud when it needs a new color, quiet otherwise. */
function NextRow({ project: p }: { project: Project }) {
  const pos = position(p);
  const color = colorById(p.colors, pos.step?.color_id ?? null);
  const after = colorById(p.colors, pos.next?.color_id ?? null);
  const row = !pos.step
    ? `row ${pos.row}`
    : pos.progress.overall
      ? `row ${pos.row} of ${pos.total}`
      : `row ${pos.rowInStep} of ${pos.step.rows}`;
  const switching = pos.justChangedColor && color;

  return (
    <div className={`overflow-hidden rounded-xl bg-panel2 ${switching ? 'ring-2 ring-cream/70' : ''}`}>
      {switching && (
        <div
          className="flex items-center gap-2 px-3 py-2.5 text-lg font-semibold"
          style={{ background: color.hex, color: contrastText(color.hex) }}
        >
          <span>🧶</span>
          <span>Switch to {color.name}</span>
        </div>
      )}
      <div className="space-y-1 px-3 py-2.5">
        <div className="flex items-center gap-2 text-sm text-muted">
          {color && !switching && <Swatch color={color} />}
          <span className="tabular-nums">
            Next: {row}
            {color && ` · ${color.name}`}
          </span>
        </div>
        {pos.step?.text && <div className="text-lg leading-snug">{pos.step.text}</div>}
        {pos.colorChangeAfterThisRow && after && (
          <div className="flex items-center gap-2 text-sm text-warn">
            <Swatch color={after} />
            <span>
              Last {color?.name ?? ''} row, then <b>{after.name}</b>
            </span>
          </div>
        )}
      </div>
    </div>
  );
}

function Finished({ project: p, onUndo }: { project: Project; onUndo: () => void }) {
  return (
    <div className="space-y-3 py-4 text-center">
      <div className="text-4xl">🎉</div>
      <div className="heading text-2xl">Pattern complete!</div>
      <p className="text-sm text-muted">All {p.rows_done} rows knitted. Time to bind off and weave in those ends.</p>
      <div className="flex flex-wrap justify-center gap-2 whitespace-nowrap pt-1">
        <button className="btn-ghost" onClick={onUndo}>
          <IconUndo className="h-4 w-4" /> Undo last row
        </button>
        {p.status !== 'finished' && (
          <button className="btn-primary" onClick={() => updateProject(p.id, { status: 'finished' })}>
            Mark project finished
          </button>
        )}
      </div>
    </div>
  );
}

function PatternList({ project: p, current, onJump }: { project: Project; current: number; onJump: (rows: number) => void }) {
  const starts = stepStarts(p.steps);
  const [expanded, setExpanded] = useState(false);

  // Show a window around the current step unless expanded.
  const WINDOW = 6;
  const focus = current < 0 ? p.steps.length - 1 : current;
  const from = expanded ? 0 : Math.max(0, focus - 2);
  const to = expanded ? p.steps.length : Math.min(p.steps.length, from + WINDOW);
  const hidden = p.steps.length - (to - from);

  const jump = (i: number) => {
    const s = p.steps[i];
    const label = colorById(p.colors, s.color_id)?.name ?? s.text ?? '';
    if (confirm(`Jump to the start of step ${i + 1}${label ? ` (${label})` : ''}? Rows done will be set to ${starts[i]}.`)) {
      onJump(starts[i]);
    }
  };

  return (
    <section className="card p-2">
      <div className="flex items-center justify-between px-2 pb-1 pt-2">
        <h2 className="heading">Pattern</h2>
        <span className="text-xs text-muted">Tap a step to jump there</span>
      </div>
      <ol>
        {p.steps.slice(from, to).map((s, k) => {
          const i = from + k;
          const c = colorById(p.colors, s.color_id);
          const done = current < 0 || i < current;
          const isCur = i === current;
          const knitted = isCur ? p.rows_done - starts[i] : 0;
          return (
            <li key={s.id}>
              <button
                onClick={() => jump(i)}
                className={`flex w-full items-center gap-3 rounded-xl px-2 py-2 text-left transition hover:bg-panel2 ${
                  isCur ? 'bg-panel2 ring-1 ring-wool/50' : ''
                } ${done ? 'opacity-50' : ''}`}
              >
                <span className="w-6 shrink-0 text-right text-xs tabular-nums text-muted">{i + 1}</span>
                <Swatch color={c} size="lg" />
                <span className="min-w-0 flex-1">
                  <span className="block truncate">
                    <b className="tabular-nums">{s.rows}</b> {s.rows === 1 ? 'row' : 'rows'}
                    {c && <span> · {c.name}</span>}
                  </span>
                  {s.text && <span className="block truncate text-sm text-muted">{s.text}</span>}
                </span>
                <span className="shrink-0 text-xs tabular-nums text-muted">
                  {done ? '✓' : isCur ? (knitted ? `${knitted}/${s.rows} done` : 'next') : `row ${starts[i] + 1}`}
                </span>
              </button>
            </li>
          );
        })}
      </ol>
      {(hidden > 0 || expanded) && (
        <button className="w-full py-2 text-sm text-wool" onClick={() => setExpanded((v) => !v)}>
          {expanded ? 'Show less' : `Show all ${p.steps.length} steps`}
        </button>
      )}
    </section>
  );
}
