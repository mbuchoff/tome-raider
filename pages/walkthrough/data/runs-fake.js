// Round 3 fake runs: same shape as data/runs-real.js (window.TR3_REAL), generated to hit edge cases. Nothing here is real.
// Rows are arrays in FIELDS order. mask bits: closeup 1, second 2, note 4, catalog 8, feet 16, edition 32, dates 64, notes 128, firsts 256.
window.TR3_FAKE = (() => {
  const FIELDS = ['p', 'shelf', 'pos', 'of', 'x0', 'y0', 'x1', 'y1', 'label', 'spine', 'leg', 'out', 'stop', 'reason', 'n', 'copy', 'mask', 'tile',
    'guess', 'value', 'basis', 'why'];
  const B = { closeup: 1, second: 2, note: 4, catalog: 8, feet: 16, edition: 32, dates: 64, notes: 128, firsts: 256 };
  const O = { pull: 0, lead: 1, 'not pulled': 2, skip: 3 };
  const G = { unread: 1, paperback: 2, collection: 3, signal: 5, onlysigned: 6, club: 7, reprint: 8, adapt: 9, falsefriend: 10, category: 11 };
  const row = o => FIELDS.map(k => o[k] === undefined ? (k === 'stop' ? -1 : ['copy', 'mask', 'guess'].includes(k) ? 0 : null) : o[k]);
  const box = (shelf, pos, of, W = 4000, top = 120, h = 190) => { const w = W / Math.max(of, 1), x = (pos - 1) * w, y = top + (shelf - 1) * (h + 15);
    return { x0: x | 0, y0: y, x1: (x + Math.max(w, 2)) | 0, y1: y + h }; };
  const cand = (masks, i) => masks.reduce((m, [bit, cap]) => m | (i < cap ? bit : 0), 0);

  // ---- run 1: the edge-case shelf (newer code, so the catalog, leather and first-edition steps exist) ----
  const r1 = [];
  const edge = [
    { label: 'Ὀδύσσεια, Ὅμηρος', spine: 'ΟΔΥΣΣΕΙΑ · ΟΜΗΡΟΣ', leg: 'p', out: 'pull', mask: B.closeup | B.feet | B.dates | B.notes, value: 420, basis: 'Greek-language first printings', why: 'scholarly edition; sales of this printing $380–$460' },
    { label: 'ألف ليلة وليلة', spine: 'ألف ليلة وليلة', leg: 'c', out: 'lead', mask: B.feet | B.notes, value: null, basis: '', why: 'old spine with a lead cue (gilt Arabic title); no matching sales' },
    { label: '📚 The Emoji Book 🐉🏳️‍🌈, A. Nonymous', spine: '📚 THE EMOJI BOOK 🐉', leg: 'c', out: 'pull', mask: B.feet | B.dates | B.notes, value: 150, basis: 'signed copies', why: 'signed on the title page per the spine sticker' },
    { label: '<img src=x onerror=alert(1)>, Script Kiddie', spine: '"><script>alert(1)</script>', leg: 'c', out: 'not pulled', stop: G.category, reason: 'below minimum ($12 median < $100)' },
    { label: 'A'.repeat(1) + ' Very Long Title '.repeat(17).trim() + ', Someone With An Extraordinarily Long Name', spine: 'A VERY LONG TITLE…', leg: 'c', out: 'skip', stop: G.signal, reason: 'no signal', guess: 1 },
    { label: 'Gone with the Wind, Margaret Mitchell', spine: 'GONE WITH THE WIND · MITCHELL · bca', leg: 'c', out: 'not pulled', stop: G.club, reason: 'book club (bca on the spine foot; was a pull before the feet were read)', mask: B.feet },
    { label: 'Moby-Dick, Herman Melville', spine: 'MOBY-DICK (leather, gilt)', leg: 'c', out: 'pull', mask: B.feet | B.edition | B.dates | B.notes | B.firsts, value: 95, basis: 'Easton Press sales that match the spine photo', why: 'leatherbound, no publisher on the spine; matched 2 of 5 Easton sale photos' },
    { label: 'The Hidden Author, Jane Q. Catalog', spine: 'THE HIDDEN AUTHOR', leg: 'c', out: 'pull', mask: B.catalog | B.feet | B.dates | B.notes, value: 210, basis: 'sales by the author found in Open Library', why: 'no author on the spine; Open Library and the Internet Archive agree' },
    { label: 'Flat book on top, Unknown', spine: 'FLAT BOOK (lying on top)', leg: 'p', out: 'lead', mask: B.second | B.feet, why: 'found only by the second read' },
    { label: 'The Great Gatsby, F. Scott Fitzgerald', spine: 'THE GREAT GATSBY · SCRIBNERS', leg: 'c', out: 'pull', mask: B.feet | B.dates | B.notes | B.firsts, value: 1250000, basis: 'signed first editions', why: 'looks printed 1925 (Scribner green cloth); first-edition photos: looks like the first' },
    { label: 'Signed per your note, R. Author', spine: 'SIGNED PER YOUR NOTE', leg: 'c', out: 'pull', mask: B.note | B.feet | B.dates | B.notes, value: 300, basis: 'signed copies', why: "signed, as the scan's note says" },
    { label: '', spine: '', leg: 'u', out: 'skip', stop: G.unread, reason: 'unreadable', mask: B.closeup, guess: 1 },
    { label: 'Null everything', spine: null, leg: null, out: 'pull', n: null, value: null, basis: null, why: null, shelf: null },
  ];
  let n = 0;
  edge.forEach((e, i) => {
    const shelf = e.shelf === null ? null : 1, b = shelf ? box(1, i + 1, 30) : { x0: 0, y0: 0, x1: 0, y1: 0 };
    const isCand = e.out === 'pull' || e.out === 'lead';
    r1.push(row(Object.assign({ p: 1, shelf, pos: shelf ? i + 1 : null, of: shelf ? 30 : null, tile: shelf ? 1 : null,
      out: O[e.out], stop: e.stop ?? -1, reason: e.reason || '', n: isCand && e.n !== null ? ++n : null }, b, e, { out: O[e.out] })));
  });
  const hob = ++n;
  for (let k = 0; k < 4; k++) r1.push(row(Object.assign({ p: 1, shelf: 1, pos: 14 + k, of: 30, tile: 1, label: 'The Hobbit, J.R.R. Tolkien', spine: 'THE HOBBIT · TOLKIEN',
    leg: 'c', out: O.pull, n: hob, copy: k ? 1 : 0, mask: B.feet | (k ? 0 : B.dates | B.notes), value: 45, basis: 'later printings', why: '4 copies on the shelf, folded into one entry' }, box(1, 14 + k, 30))));
  // 9,999 spines on photo 2: 812 pulls, 85 paperbacks, the rest unreadable; the per-photo caps (36 feet, 40 dates, 40 notes) cut in
  const have = r1.length, per = 715, already = r1.filter(r => r[11] <= 1).length;
  for (let i = have; i < 9999; i++) {
    const shelf = 1 + Math.floor(i / per), pos = 1 + (i % per), j = i - have;
    const kind = j < 812 ? 'pull' : j < 897 ? 'paperback' : 'unreadable', ci = already + j;
    r1.push(row(Object.assign({ p: 1, shelf, pos, of: per, tile: 1 + Math.floor(pos / 60) + (shelf - 1) * 12,
      label: kind === 'unreadable' ? '' : kind === 'pull' ? `Signed copy #${(j + 1).toLocaleString('en-US')} (generated)` : `Paperback #${j - 811} (generated)`,
      spine: kind === 'unreadable' ? '' : kind === 'pull' ? `SIGNED COPY ${j + 1}` : `PAPERBACK ${j - 811}`, leg: kind === 'unreadable' ? 'u' : 'c',
      out: kind === 'pull' ? O.pull : O.skip, stop: kind === 'pull' ? -1 : kind === 'paperback' ? G.paperback : G.unread,
      reason: kind === 'pull' ? '' : kind === 'paperback' ? 'paperback not on the whitelist' : 'unreadable', guess: kind === 'pull' ? 0 : 1,
      n: kind === 'pull' ? ++n : null, value: kind === 'pull' ? 100 + j : null, basis: kind === 'pull' ? 'signed copies' : '',
      mask: kind === 'pull' ? cand([[B.feet, 36], [B.dates, 40], [B.notes, 40]], ci) : kind === 'unreadable' && j < 897 + 24 ? B.closeup : 0 }, box(shelf, pos, per, 4000, 120, 190))));
  }
  const run1 = { id: 'fake-20261231T235959Z-edge', capture: 'fake-edge-ΩΩ', created: '2026-12-31T23:59:59.900+00:00', started: '2026-12-31T23:59:59+00:00',
    finished: '2027-01-01T00:07:12+00:00', status: 'failed', error: 'photo 3: UnidentifiedImageError: cannot identify image file (broken.heic)', cap: 2, spent: 1.97, calls: 61,
    cached: 3, seconds: 433.2, baseline: 'f00dfee', baseline_at: '2026-12-01T09:00:00-08:00', reread: false,
    photos: [
      { name: 'empty-shelf.jpg', key: 'fake/empty', category: 'rare', shelves: 0, books: 0, unreadable: 0, tiles: 0, second_read: true, note: false, skipped: {}, spent: 0.01, calls: 1, w: 4000, h: 3000 },
      { name: '巨大な棚 — 9,999 spines (generated).jpg', key: 'fake/huge', category: 'signed', shelves: 14, books: 9999, unreadable: 9999 - 812 - 85 - 20, tiles: 168, second_read: true, note: true, note_applied: true,
        skipped: {}, spent: 1.95, calls: 58, w: 4000, h: 3200 },
    ], missing: ['broken.heic'], fields: FIELDS, rows: r1 };

  // ---- run 2: five photos, so photos 4 and 5 wait for a free slot (3 at a time) ----
  const r2 = [], titles = ['Dune, Frank Herbert', 'Neuromancer, William Gibson', 'Kindred, Octavia E. Butler', 'Solaris, Stanisław Lem', 'Ficciones, Jorge Luis Borges',
    'Beloved, Toni Morrison', 'Ubik, Philip K. Dick', 'Carrie, Stephen King', 'The Road, Cormac McCarthy', 'Middlemarch, George Eliot'];
  const longName = 'IMG_' + 'very_long_photo_name_'.repeat(14) + '.jpg';
  const photos2 = [];
  for (let p = 0; p < 5; p++) {
    const of = 18 + p * 3; let k = 0;
    for (let pos = 1; pos <= of; pos++) {
      const t = titles[(pos + p) % titles.length], r = (pos * 7 + p) % 10;
      const out = r < 3 ? 'pull' : r < 4 ? 'lead' : r < 6 ? 'not pulled' : 'skip';
      const stop = out === 'not pulled' ? (r === 4 ? G.club : G.category) : out === 'skip' ? (r === 9 ? G.unread : G.signal) : -1;
      const isC = out === 'pull' || out === 'lead' || r === 4;
      r2.push(row(Object.assign({ p, shelf: 1 + (pos > of / 2 ? 1 : 0), pos, of, tile: 1 + Math.floor(pos / 5), label: r === 9 ? '' : t, spine: r === 9 ? '' : t.toUpperCase(),
        leg: r === 9 ? 'u' : 'c', out: O[out], stop, reason: out === 'not pulled' ? (r === 4 ? 'book club (bca on the spine foot)' : 'below minimum') : out === 'skip' ? (r === 9 ? 'unreadable' : 'no signal') : '',
        guess: out === 'skip' ? 1 : 0, n: out === 'pull' || out === 'lead' ? ++k : null, mask: isC ? B.feet | (out !== 'not pulled' ? B.dates | B.notes : 0) : 0,
        value: out === 'pull' ? 60 + pos * 11 : null, basis: out === 'pull' ? 'matching sales' : '' }, box(1 + (pos > of / 2 ? 1 : 0), pos, of, 3000))));
    }
    photos2.push({ name: p === 4 ? longName : `shelf-${p + 1}.jpg`, key: `fake/five-${p}`, category: ['rare', 'cheap', 'thrift', 'extreme', 'signed'][p], shelves: 2, books: of,
      unreadable: 1, tiles: 4, second_read: p === 0, note: false, skipped: {}, spent: 0.2 + p / 20, calls: 6 + p, w: 3000, h: 700 });
  }
  const run2 = { id: 'fake-20261107T080000Z-five', capture: 'fake-five', created: '2026-11-07T08:00:00+00:00', started: '2026-11-07T08:00:01+00:00', finished: '2026-11-07T08:06:40+00:00',
    status: 'done', error: null, cap: 6, spent: 1.5, calls: 40, cached: 0, seconds: 399.4, baseline: 'd7c9833', baseline_at: '2026-11-08T10:43:01-08:00', reread: false,
    photos: photos2, missing: [], fields: FIELDS, rows: r2 };
  // a second run of the same capture, created the same second, with nothing stored about cost or time
  const run2b = Object.assign({}, run2, { id: 'fake-20261107T080000Z-five-again', spent: null, calls: null, cached: null, seconds: null, started: null, finished: null, reread: true });

  // ---- run 3: stopped at the cap after photo 1 ----
  const r3 = r2.filter(r => r[0] === 0).map(r => r.slice());
  const run3 = { id: 'fake-20261105T120000Z-cap', capture: 'fake-cap', created: '2026-11-05T12:00:00+00:00', started: '2026-11-05T12:00:00+00:00', finished: '2026-11-05T12:01:30+00:00',
    status: 'stopped', error: 'photo 2: stopped before a call that could take this job past its $2.00 cap (spent $1.99)', cap: 2, spent: 1.99, calls: 30, cached: 0, seconds: 90,
    baseline: 'c079c6b', baseline_at: '2026-10-29T16:24:54-07:00', reread: false, photos: [photos2[0]], missing: ['cap-2.jpg', 'cap-3.jpg'], fields: FIELDS, rows: r3 };

  // ---- run 4: failed before any photo was read ----
  const run4 = { id: 'fake-20261101T000000Z-fail', capture: 'fake-fail', created: '2026-11-01T00:00:00+00:00', started: null, finished: null, status: 'failed',
    error: 'photo 1: JSONDecodeError: Extra data: line 2 column 1 (char 167)', cap: 2, spent: 0, calls: 0, cached: 0, seconds: null, baseline: null, baseline_at: null,
    reread: false, photos: [], missing: ['a.jpg', 'b.jpg'], fields: FIELDS, rows: [] };

  // ---- run 5: decisions re-assessed with today's rules (as replay_data.py writes them): one pull now skipped, and one book
  // the run dropped at its first rules pass (no paid checks) now a pull ----
  const THEN0 = ['out', 'stop', 'reason', 'n', 'value', 'basis', 'why', 'guess', 'copy', 'label'];
  const F5 = FIELDS.concat(THEN0.map(k => k + '0')), at = k => F5.indexOf(k);
  const r5 = r2.filter(r => r[0] === 0).map(r => r.concat(THEN0.map(k => r[FIELDS.indexOf(k)])));
  const set = (row, o) => { for (const k in o) row[at(k)] = o[k]; };
  const wasPull = r5.find(r => r[at('out')] === O.pull && !r[at('copy')]);
  const wasSkip = r5.find(r => r[at('out')] === O.skip && !r[at('mask')] && r[at('label')]);
  set(wasPull, { out: O.skip, stop: G.signal, reason: 'no signal', n: null, value: null, basis: '', why: '', guess: 0 });
  set(wasSkip, { out: O.pull, stop: -1, reason: '', n: 90, value: 120, basis: 'sales of this title by this author', why: '3 sales of this title by this author, median $120', guess: 0 });
  const run5 = Object.assign({}, run3, { id: 'fake-20261106T090000Z-replayed', capture: 'fake-replayed', created: '2026-11-06T09:00:00+00:00', status: 'done', error: null,
    missing: [], fields: F5, rows: r5, rules: 'ffa0371', changed: 2 });
  // ---- run 6: run 5 with a new run (newrun_data.py): the binding close-up turned two skipped spines into hardcovers, one now a pull and one a
  // lead, left one a paperback and got no answer for one; every other book decides as in the old run. The two that change
  // are books the fake marks cover, so the SME's verdicts give a +1 and a -1.
  const NK = ['out', 'stop', 'reason', 'n', 'value', 'basis', 'why', 'guess', 'copy', 'label', 'mask'];
  const skips = r5.map((r, i) => i).filter(i => r5[i][at('out')] === O.skip && r5[i][at('label')] && r5[i] !== wasPull && r5[i] !== wasSkip);
  const marked = [1, 4, 7, 10, 13, 16], [hA, hB] = skips.filter(i => marked.includes(i)), [pC, uD] = skips.filter(i => i !== hA && i !== hB);
  const nrow = (i, o) => NK.map(k => k in o ? o[k] : r5[i][at(k)]);
  const run6 = Object.assign({}, run5, { id: 'fake-20261106T100000Z-newrun', capture: 'fake-newrun', created: '2026-11-06T10:00:00+00:00' });
  run6.next = { fields: NK, asked: 4, changed: 2, spent: 0.031, rows: {
      [hA]: nrow(hA, { out: O.pull, stop: -1, reason: '', n: 91, value: 240, basis: 'sales of this title', why: '2 sales of this title by this author, median $240', guess: 0, mask: B.feet | B.dates | B.notes | B.firsts }),
      [hB]: nrow(hB, { out: O.lead, stop: -1, reason: '', n: 92, value: null, basis: '', why: 'frequent author in the sales', guess: 0, mask: B.feet | B.dates | B.notes }) },
    binding: { [hA]: ['hardcover', 'no', 'board edges proud of the pages, printed boards'], [hB]: ['hardcover', 'yes', 'a jacket over the boards'],
      [pC]: ['paperback', 'no', 'creased card cover'], [uD]: ['', '', ''] },
    photos: { 0: { asked: 4, hardcovers: 2, calls: 6, spent: 0.031 } } };

  // ---- run 7: run 6 without candidates (the baseline's flowchart alone); run 6 itself gets them (cand_data.py's shape):
  // a skipped book that every candidate pulls, one only B, C and D pull, a pull that D drops, a value D changes a lot, a huge and
  // a tiny price, hostile and very long listings, a book whose sales are never looked up ----
  const run7 = Object.assign({}, run6, { id: 'fake-20261106T110000Z-nocand', capture: 'fake-nocand', created: '2026-11-06T11:00:00+00:00' });
  const now = i => run6.next.rows[i] || NK.map(k => r5[i][at(k)]), crow = (i, o) => NK.map((k, j) => k in o ? o[k] : now(i)[j]);
  const free = r5.map((r, i) => i).filter(i => ![hA, hB, pC, uD].includes(i)), outOf = i => now(i)[0];
  const cS = free.filter(i => outOf(i) >= O['not pulled'] && r5[i][at('label')]), cP = free.filter(i => outOf(i) === O.pull);
  const [every, few] = cS, [drop, worth] = cP, noLook = free.find(i => !r5[i][at('label')]);
  const pulled = (n, v) => ({ out: O.pull, stop: -1, reason: '', n, value: v, basis: 'sales of this title by this author', why: '2 sales of this title by this author', guess: 0 });
  const look = {}; r5.forEach((r, i) => { if (i !== noLook) look[i] = [9, 7, 0, 16]; });
  look[every] = [1, 0, 2, 2 + 4 + 8 + 16]; look[few] = [1, 1, 3, 4 + 8 + 16]; look[drop] = [4, 4, 12, 16]; look[worth] = [3, 3, 1, 16];
  const none = free.find(i => ![every, few, drop, worth, noLook].includes(i)); look[none] = [0, 0, 1, 31];
  const two = { [every]: crow(every, pulled(93, 152.5)) }, three = Object.assign({}, two, { [few]: crow(few, pulled(94, 1234567)) });
  run6.cand = { look, rows: { A: two, B: three, C: three,
      D: Object.assign({}, three, { [drop]: crow(drop, { out: O['not pulled'], stop: G.category, reason: 'matching sales median $0.50, under the $100 minimum', n: null, value: 0.5 }), [worth]: crow(worth, { value: 0.25 }) }) },
    sales: { [every]: [[180, 1924, 'The Souls of Nobody, 1924, 14 ed.'], [125, 1937, '<img src=x onerror=alert(1)> "quoted" & 1937']], [few]: [[1234567, null, 'W'.repeat(110)], [0.01, 1455, 'ألف ليلة وليلة · Ὀδύσσεια · 📚'], [12, null, '']],
      [drop]: [...Array(8)].map((_, k) => [0.5 + k, null, 'Job lot ' + k]), [worth]: [[0.25, 2020, 'A worn reading copy']] } };

  return { source: 'generated fake runs (edge cases)', runs: [run1, run2, run2b, run3, run4, run5, run6, run7], fields: FIELDS };
})();
