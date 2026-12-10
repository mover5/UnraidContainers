// A yarn color in a project's palette.
export interface YarnColor {
  id: string;
  name: string;
  hex: string; // "#rrggbb"
}

// One block of the pattern: N rows worked the same way, optionally in a color
// and/or with an instruction ("8 Purple", "Row 5: k2, p2 across").
export interface Step {
  id: string;
  rows: number; // >= 1
  color_id: string | null;
  text: string; // per-row instruction; may be empty
}

// One change to the row counter, kept for stats. `set` marks a jump or a typed
// count (not knitting, so it doesn't count toward pace). The log syncs as a
// grow-only set keyed by (t, by), so taps from every device are kept.
export interface LogEntry {
  t: number; // ms epoch (the device's monotonic stamp)
  d: number; // change to rows_done
  by: string; // device id
  set?: true;
  /** A Start session tap (d is 0): begins a session and times its first row. */
  start?: true;
}

export type ProjectStatus = 'active' | 'finished';

// The fields that sync independently. Each has its own last-modified stamp, so
// counting rows on the phone offline doesn't clobber an edit to the notes made
// on another device (and vice versa) — the newest write wins per field.
export const SYNC_FIELDS = ['name', 'description', 'notes', 'colors', 'steps', 'rows_done', 'status', 'deleted', 'stitches', 'rows_per_inch', 'target_length'] as const;
export type SyncField = (typeof SYNC_FIELDS)[number];

export interface Project {
  id: string;
  name: string;
  description: string;
  notes: string; // basic notes / instructions (cast on, stitch, gauge…)
  colors: YarnColor[];
  steps: Step[];
  rows_done: number; // rows completed across the whole pattern
  stitches: number | null; // stitches per row (cast-on count)
  rows_per_inch: number | null; // gauge
  target_length: number | null; // inches
  log: LogEntry[]; // row-counter history, oldest first (not stamped: merged as a union)
  status: ProjectStatus;
  deleted: boolean; // tombstone so deletes sync too
  created_at: number; // ms epoch
  stamps: Record<SyncField, number>; // ms epoch per field
}
