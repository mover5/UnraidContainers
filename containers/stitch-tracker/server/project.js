// Project documents: validation and the field-level merge. The client runs the
// same merge (src/lib/merge.ts) — keep the two in step.

export const SYNC_FIELDS = ['name', 'description', 'notes', 'colors', 'steps', 'rows_done', 'status', 'deleted', 'stitches', 'rows_per_inch', 'target_length'];

// Row-counter history; whole documents travel on every sync, so keep it bounded.
export const MAX_LOG = 20000;

const str = (v, max) => (typeof v === 'string' ? v.slice(0, max) : '');
const int = (v, min, max, dflt) => {
  const n = Math.round(Number(v));
  return Number.isFinite(n) ? Math.min(max, Math.max(min, n)) : dflt;
};
/** A positive number within range, else null (blank / unset). */
const optNum = (v, max, digits) => {
  const n = Number(v);
  if (v === null || v === undefined || v === '' || !Number.isFinite(n) || n <= 0) return null;
  const f = 10 ** digits;
  return Math.min(max, Math.round(n * f) / f) || null;
};
const DEVICE = /^[A-Za-z0-9]{1,16}$/;
const ID = /^[A-Za-z0-9-]{1,64}$/;
const HEX = /^#[0-9a-fA-F]{6}$/;

// A device whose clock runs ahead would otherwise win every merge until real
// time catches up. Cap stamps at the server's clock plus a little skew.
export const MAX_CLOCK_SKEW_MS = 10 * 60 * 1000;

export const isValidId = (id) => typeof id === 'string' && ID.test(id);

/** Coerce an incoming document into a well-formed project, or null if unusable. */
export function sanitize(doc, id) {
  if (!doc || typeof doc !== 'object' || !isValidId(id)) return null;
  const colors = (Array.isArray(doc.colors) ? doc.colors : [])
    .slice(0, 200)
    .filter((c) => c && isValidId(c.id))
    .map((c) => ({ id: c.id, name: str(c.name, 80), hex: HEX.test(c.hex) ? c.hex.toLowerCase() : '#888888' }));
  const steps = (Array.isArray(doc.steps) ? doc.steps : [])
    .slice(0, 5000)
    .filter((s) => s && isValidId(s.id))
    .map((s) => ({
      id: s.id,
      rows: int(s.rows, 1, 100000, 1),
      color_id: isValidId(s.color_id) ? s.color_id : null,
      text: str(s.text, 2000),
    }));
  const stamps = {};
  const maxStamp = Date.now() + MAX_CLOCK_SKEW_MS;
  for (const f of SYNC_FIELDS) stamps[f] = int(doc.stamps?.[f], 0, maxStamp, 0);
  const log = (Array.isArray(doc.log) ? doc.log : [])
    // d is 0 only for a Start session marker.
    .filter((e) => e && DEVICE.test(e.by) && Number.isFinite(e.t) && Number.isFinite(e.d) && (e.d !== 0) !== (e.start === true))
    .map((e) => {
      const out = { t: int(e.t, 0, maxStamp, 0), d: int(e.d, -10_000_000, 10_000_000, 0), by: e.by };
      if (e.set === true) out.set = true;
      if (e.start === true) out.start = true;
      return out;
    })
    .sort((a, b) => a.t - b.t)
    .slice(-MAX_LOG);
  return {
    id,
    name: str(doc.name, 200),
    description: str(doc.description, 5000),
    notes: str(doc.notes, 20000),
    colors,
    steps,
    rows_done: int(doc.rows_done, 0, 10_000_000, 0),
    status: doc.status === 'finished' ? 'finished' : 'active',
    deleted: doc.deleted === true,
    stitches: optNum(doc.stitches, 100000, 0),
    rows_per_inch: optNum(doc.rows_per_inch, 1000, 2),
    target_length: optNum(doc.target_length, 100000, 1),
    log,
    created_at: int(doc.created_at, 0, maxStamp, Date.now()),
    stamps,
  };
}

/** Newest value wins per field; ties go to `b`. */
export function merge(a, b) {
  const out = { ...b, stamps: { ...b.stamps } };
  for (const f of SYNC_FIELDS) {
    const ta = a.stamps?.[f] ?? 0;
    const tb = b.stamps?.[f] ?? 0;
    if (ta > tb) {
      out[f] = a[f];
      out.stamps[f] = ta;
    }
  }
  out.log = mergeLogs(a.log, b.log);
  out.created_at = Math.min(a.created_at || Infinity, b.created_at || Infinity) || Date.now();
  return out;
}

/** Union of two row logs, keyed by time + device, oldest first. Capped at MAX_LOG. */
export function mergeLogs(a = [], b = []) {
  if (!a.length) return b;
  if (!b.length) return a;
  const m = new Map();
  for (const e of a) m.set(`${e.t}:${e.by}`, e);
  for (const e of b) m.set(`${e.t}:${e.by}`, e);
  return [...m.values()].sort((x, y) => x.t - y.t).slice(-MAX_LOG);
}

export const updatedAt = (p) => Math.max(0, ...SYNC_FIELDS.map((f) => p.stamps?.[f] ?? 0));
