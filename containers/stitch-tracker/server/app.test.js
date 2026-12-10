import { test } from 'node:test';
import assert from 'node:assert/strict';
import { createApp, openDb } from './app.js';

async function withServer(fn) {
  const server = createApp(openDb(':memory:'), null).listen(0);
  const base = `http://127.0.0.1:${server.address().port}/api`;
  try {
    await fn(base);
  } finally {
    server.close();
  }
}

const stamps = (t) => Object.fromEntries(['name', 'description', 'notes', 'colors', 'steps', 'rows_done', 'status', 'deleted'].map((f) => [f, t]));
const put = (base, doc) =>
  fetch(`${base}/projects/${doc.id}`, { method: 'PUT', headers: { 'content-type': 'application/json' }, body: JSON.stringify(doc) });

test('PUT stores, merges per field, and GET returns it', async () => {
  await withServer(async (base) => {
    const doc = {
      id: 'p1', name: 'Scarf', description: '', notes: '', status: 'active', deleted: false, created_at: 1,
      colors: [{ id: 'c1', name: 'Purple', hex: '#6E3F8F' }],
      steps: [{ id: 's1', rows: 8, color_id: 'c1', text: '' }],
      rows_done: 0, stamps: stamps(10),
    };
    assert.equal((await put(base, doc)).status, 200);

    // Phone (offline) counted rows at t=30; laptop edited notes at t=20 but synced later.
    await put(base, { ...doc, rows_done: 5, stamps: { ...stamps(10), rows_done: 30 } });
    const res = await put(base, { ...doc, notes: '5mm needles', stamps: { ...stamps(10), notes: 20 } });
    const merged = await res.json();
    assert.equal(merged.rows_done, 5);
    assert.equal(merged.notes, '5mm needles');
    assert.equal(merged.colors[0].hex, '#6e3f8f');

    const all = await (await fetch(`${base}/projects`)).json();
    assert.equal(all.length, 1);
    assert.equal(all[0].rows_done, 5);
  });
});

test('rejects bad ids and junk; unknown API paths 404', async () => {
  await withServer(async (base) => {
    assert.equal((await put(base, { id: 'bad id!' })).status, 400);
    assert.equal((await fetch(`${base}/projects/x`, { method: 'PUT', headers: { 'content-type': 'application/json' }, body: '"nope"' })).status, 400);
    assert.equal((await fetch(`${base}/nope`)).status, 404);
  });
});

test('caps timestamps from a device whose clock is far ahead', async () => {
  await withServer(async (base) => {
    const future = Date.now() + 365 * 24 * 3600 * 1000;
    const doc = { id: 'p2', name: 'Hat', stamps: stamps(future) };
    const saved = await (await put(base, doc)).json();
    for (const t of Object.values(saved.stamps)) assert.ok(t <= Date.now() + 10 * 60 * 1000);
    assert.ok(saved.created_at <= Date.now() + 10 * 60 * 1000);
  });
});

test('row logs from different devices merge as a union; a client without a log keeps it', async () => {
  await withServer(async (base) => {
    const doc = { id: 'p3', name: 'Scarf', rows_done: 2, stamps: { rows_done: 10 } };
    await put(base, { ...doc, log: [{ t: 1, d: 1, by: 'phone' }, { t: 2, d: 1, by: 'phone' }] });
    await put(base, { ...doc, log: [{ t: 2, d: 1, by: 'laptop' }, { t: 3, d: 9, by: 'laptop', set: true }, { t: 4, d: 1, by: 'bad id!' }] });
    // An older app version that knows nothing about logs or gauge.
    const saved = await (await put(base, { ...doc, notes: 'hi', stamps: { notes: 20 } })).json();
    assert.deepEqual(
      saved.log.map((e) => `${e.t}${e.by}${e.set ? '*' : ''}`),
      ['1phone', '2phone', '2laptop', '3laptop*'],
    );
    assert.equal(saved.notes, 'hi');
  });
});

test('stitches, gauge and length are optional positive numbers', async () => {
  await withServer(async (base) => {
    const t = { stitches: 5, rows_per_inch: 5, target_length: 5 };
    const a = await (await put(base, { id: 'p4', stitches: 60.4, rows_per_inch: 5.555, target_length: -3, stamps: t })).json();
    assert.deepEqual([a.stitches, a.rows_per_inch, a.target_length], [60, 5.56, null]);
    const b = await (await put(base, { id: 'p5', stitches: '', stamps: t })).json();
    assert.equal(b.stitches, null);
  });
});

test('Start session markers are the only zero-row log entries', async () => {
  await withServer(async (base) => {
    const saved = await (
      await put(base, { id: 'p6', log: [{ t: 1, d: 0, by: 'phone', start: true }, { t: 2, d: 0, by: 'phone' }, { t: 3, d: 1, by: 'phone', start: true }] })
    ).json();
    assert.deepEqual(saved.log, [{ t: 1, d: 0, by: 'phone', start: true }]);
  });
});
