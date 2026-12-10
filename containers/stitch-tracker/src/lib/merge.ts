import { SYNC_FIELDS, type LogEntry, type Project } from './types.ts';

/**
 * Field-level last-write-wins merge of two copies of the same project. Ties go
 * to `b`. The server runs the same rule (server/merge.js) — keep them in step.
 */
export function mergeProjects(a: Project, b: Project): Project {
  const out = { ...b, stamps: { ...b.stamps } } as Project;
  for (const f of SYNC_FIELDS) {
    const ta = a.stamps?.[f] ?? 0;
    const tb = b.stamps?.[f] ?? 0;
    if (ta > tb) {
      (out as unknown as Record<string, unknown>)[f] = a[f];
      out.stamps[f] = ta;
    }
  }
  out.log = mergeLogs(a.log, b.log);
  out.created_at = Math.min(a.created_at || Infinity, b.created_at || Infinity) || Date.now();
  return out;
}

const logKey = (e: LogEntry) => `${e.t}:${e.by}`;

/** Union of two row logs (an entry is identified by its time + device), oldest first. */
export function mergeLogs(a: LogEntry[] = [], b: LogEntry[] = []): LogEntry[] {
  if (!a.length) return b;
  if (!b.length) return a;
  const m = new Map<string, LogEntry>();
  for (const e of a) m.set(logKey(e), e);
  for (const e of b) m.set(logKey(e), e);
  return m.size === b.length ? b : [...m.values()].sort((x, y) => x.t - y.t);
}

/** Fill fields added after a document was first saved. */
export function normalize(p: Project): Project {
  return {
    ...p,
    stitches: p.stitches ?? null,
    rows_per_inch: p.rows_per_inch ?? null,
    target_length: p.target_length ?? null,
    log: Array.isArray(p.log) ? p.log : [],
  };
}

/** Most recent change to any field. */
export const updatedAt = (p: Project) => Math.max(0, ...SYNC_FIELDS.map((f) => p.stamps?.[f] ?? 0));
