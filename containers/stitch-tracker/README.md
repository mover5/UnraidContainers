# Stitch Tracker

A mobile-first knitting tracker. Add a project, paste in the pattern, and tap
**Row done** as you knit — it counts the rows you've finished, shows what the
next row is, and tells you when to change colors.

## Features

- **Projects** with a name, description, and free-form notes/instructions
  (cast on, stitch, gauge…).
- **Yarn colors** — a palette per project. Common color words (purple, camel,
  mustard, rust, heather grey…) get a sensible swatch automatically; tap a
  swatch to fine-tune it.
- **Patterns as steps** — each step is a run of rows with an optional color and
  instruction. Edit, reorder, duplicate, or delete steps.
- **Paste import** — paste a pattern from your notes app and it's parsed into
  steps and colors. Understands `8 Purple`, `12 rows in Rust`, `Purple: 8`,
  `12 Rust - slip first st`, `Row 5: k2, p2`, `Rows 6-9: knit`. Lines it can't
  read (title, "Cast on 60") are listed and can be copied into the name/notes
  in one tap.
- **Knitting view** — big thumb-sized **Row done** button tinted with the
  next row's yarn, and undo. The headline number is rows **completed** (4 / 8
  means four are done); the next row sits below it with its instruction, a
  "Switch to Camel" alert when it changes color, and a heads-up one row ahead.
  Plus a stripe bar of the whole pattern, and a step list you can tap to
  jump to. Optional keep-screen-on (needs HTTPS).
- **Plain row counter** for projects without a pattern.
- **Size & gauge** (optional) — stitches per row, rows per inch, and a target
  length. Offers the cast-on count from your notes in one tap. With no
  pattern, length × rows per inch becomes the row goal.
- **Stats** — the chart button on a project (or on the project list, for all
  projects together) opens a separate page, so the knitting view stays clean:
  - *Progress:* rows done / left, % complete, estimated finish date (recent
    pace, falling back to the overall average), last knitted, rows/day since
    the project started.
  - *Rows per day:* a 30-day or 12-week bar chart (tap a bar for its value),
    plus averages per knitting day, per calendar day, and per week.
  - *Pace:* time spent knitting, sessions (inferred from gaps between taps,
    or started explicitly with the optional **Start session** button on the
    knitting view, which also shows the session in progress), rows per hour / minutes per row,
    stitches per minute, best day, current and longest streak.
  - *When you knit:* rows by weekday and by part of the day.
  - *Size:* stitches knitted, length so far and to go.
  - *Pattern:* rows and time per color (roughly how the yarn splits), color
    changes, ends to weave in, longest/shortest stripe, time per stripe.
- **Offline-first** — every edit and row tap is saved on the device
  (localStorage) and synced to the server when it's reachable: on load, when
  the browser comes back online, when you reopen the app, and every 30s while
  anything is pending. Installable as a PWA so the app itself loads offline.

## How sync works

Each project is a JSON document. Every field (name, notes, colors, steps,
rows done, status, deleted) carries its own last-modified timestamp, and the
server and client both merge **per field, newest wins**. So counting rows on
your phone offline won't clobber a notes edit made on your laptop, and vice
versa. Deletes are tombstones so they propagate too.

Stats come from a **row log** stored in each project: every Row done / Undo
tap is recorded with its time and a random per-device id. Jumps and typed
row counts are logged too, but flagged so they don't count toward pace.
The log merges as a union (an entry is identified by time + device), so taps
from two devices never overwrite each other. Rows counted before the log
existed are shown as "before tracking". Taps less than ~30 minutes apart
(3× your typical row time, if that's longer) count as one session; a
session's time is its span plus one typical row (the first row is knitted
before its tap). The optional **Start session** button under the knitting
card overrides that: it logs a marker that starts a new session even after a
short break, and times the session's first row from the marker. A marker
older than the session gap when the next row is tapped is ignored. The server keeps the newest 20,000 entries. There's no login — like
the other containers here, it assumes trusted LAN/Tailscale access.

> **Offline app shell needs HTTPS.** Browsers only run service workers on
> HTTPS (or localhost). Serve it through Caddy (e.g. `stitches.<domain>`) so the
> app opens with no connection. Over plain HTTP your data still saves locally,
> but the page itself needs the server to load.

## Run

| Env | Default | Purpose |
|---|---|---|
| `PORT` | `8080` | HTTP port |
| `DB_PATH` | `/data/stitch.db` | SQLite database file |

Map `/data` to `/mnt/user/appdata/stitch-tracker` on Unraid.

```bash
docker compose up --build        # http://localhost:8080
```

## Develop

```bash
npm install && (cd server && npm install)
npm test                         # parser/pattern/merge + server API tests
(cd server && DB_PATH=./data/dev.db PUBLIC_DIR=../dist npm start)   # API on :8080
VITE_API_URL=/api npm run dev    # UI with /api proxied to :8080
npm run dev                      # UI only, local-only mode (no server)
node scripts/make-icons.cjs      # re-render PNG icons from public/favicon.svg
```

Layout: `src/lib/` holds the data model (`types.ts`), pattern math
(`pattern.ts`), paste parser (`parse.ts`), local store (`store.ts`), and sync
engine (`sync.ts`). `server/project.js` mirrors the merge rule from
`src/lib/merge.ts` — change both together. Stats are pure functions in
`src/lib/stats.ts`, with the pages in `src/pages/Stats.tsx` and
`src/pages/AllStats.tsx`.

## Future ideas

- **Yarn:** yards per skein and skeins per color, for yarn used per color
  and a warning before a color runs out.
- **Editable start / finish dates**, for projects begun before the app.
- **Notes or photo log** pinned to a date or row.
- **Per-step stitch counts**, for shaped patterns where the count changes
  (stitches per row is one number per project today).
