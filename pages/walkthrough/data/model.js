// The tome-raider pipeline as of commit ffa0371 (2026-11-08), read from shelfscan/pipeline.py, reader.py and rules.py.
// Shared by all three variants so they show the same facts in different forms.
window.TR = (() => {
  const ACTORS = {
    you:     { name: 'You',               color: '#8a8f98' },
    app:     { name: 'App / worker',      color: '#5f8b86' },
    sonnet:  { name: 'Sonnet 5.5',        color: '#6b86b8' },
    opus:    { name: 'Opus 5.5',          color: '#8c78b0' },
    haiku:   { name: 'Haiku 5.5',         color: '#b07a93' },
    code:    { name: 'Rules (code)',      color: '#9c7b55' },
    catalog: { name: 'Free catalogs',     color: '#6a9474' },
  };

  // phase: capture | read | assess | output. count: key in a photo's stats. reeval: rules run again after this step
  // when it changed something. since: added after the real sample's baseline (d7c9833).
  const STAGES = [
    { id: 'upload',  phase: 'capture', actor: 'you',    title: 'Take & upload photos',
      detail: 'Pick the shelf category (thrift, cheap, rare, extreme, signed). Optional: per-shelf overrides ("3=signed", "4=Easton Press"), a minimum, a scan note, the second read.',
      file: 'app.py' },
    { id: 'capture', phase: 'capture', actor: 'app',    title: 'Capture + run',
      detail: 'Photos saved to Blob storage; identical photos (SHA-256) add a run to the existing capture. The worker copies them to a temp folder. $2 cap per run, $10 a day.',
      file: 'repo.py, pipeline.run_stored' },
    { id: 'shelves', phase: 'read',    actor: 'sonnet', title: 'Find shelves',
      detail: 'One call on a 1568 px overview returns the shelf bands, plus any sign on a shelf.',
      file: 'reader.find_shelves', count: 'shelves', unit: 'shelves' },
    { id: 'tiles',   phase: 'read',    actor: 'code',   title: 'Cut crops',
      detail: 'Each shelf becomes overlapping full-resolution crops, with red lines marking the part each crop owns and a % ruler on top.',
      file: 'images.tiles', count: 'tiles', unit: 'crops' },
    { id: 'read',    phase: 'read',    actor: 'sonnet', title: 'Read every spine',
      detail: 'Four crops at a time. TSV per spine: position, text, author, title, imprint, format, jacket, look, appearance, marks (plus signed stickers on extreme/signed shelves).',
      file: 'reader.read_photo', count: 'spines', unit: 'spines' },
    { id: 'second',  phase: 'read',    actor: 'opus',   title: 'Second read (optional)',
      detail: 'Rare, extreme and signed shelves with the toggle on: looks only for flat, stacked and hidden books. Only books the first read missed are added.',
      file: 'reader.read_photo (FLAT_PROMPT)', count: 'second', unit: 'added', optional: true },
    { id: 'dedupe',  phase: 'read',    actor: 'code',   title: 'Merge crops',
      detail: 'Books listed by two neighbouring crops are kept once (the crop that owns it wins).',
      file: 'reader.dedupe' },
    { id: 'closeup', phase: 'read',    actor: 'sonnet', title: 'Close-ups of unclear spines',
      detail: 'Up to 3 sheets per photo of the spines read least well, enlarged about 3×, read again (about 2–3¢).',
      file: 'reader.reread', count: 'closeup', unit: 're-read' },
    { id: 'stacked', phase: 'read',    actor: 'code',   title: 'Drop doubles, number spines',
      detail: 'Boxes on top of each other with similar titles are dropped; each shelf is numbered left to right.',
      file: 'reader.drop_stacked' },
    { id: 'hints',   phase: 'assess',  actor: 'code',   title: 'Publisher hints',
      detail: 'Waits until every photo is read (3 at a time). A shelf setting ("4=Easton Press") or a shelf sign gives a publisher to books whose spine names none.',
      file: 'pipeline.publisher_hints' },
    { id: 'note',    phase: 'assess',  actor: 'sonnet', title: 'Apply the scan note',
      detail: 'One text-only call per distinct note, usually one per scan (about 1¢): which books the note covers — signed, not signed, book club, one publisher — by shelf and landmark books.',
      file: 'scan_note.apply', count: 'note', unit: 'covered', optional: true },
    { id: 'catalog', phase: 'assess',  actor: 'catalog', title: 'Look up missing authors',
      detail: 'A book with no author whose title found no sales: Open Library, then the Internet Archive (free, about 1 s a book). Records must agree.',
      file: 'catalogs.add_authors', count: 'catalog', unit: 'found', since: true },
    { id: 'rules',   phase: 'assess',  actor: 'code',   title: 'Apply the rules',
      detail: 'rules.evaluate: each spine through the gates (unreadable → paperback → collection → sign of value → exclusions → shelf category rule). Result: pull, lead, not pulled or skip. Copies of one title are grouped, ranked by value and numbered.',
      file: 'rules.evaluate / assess', count: 'pulls', unit: 'pulls', gate: true },
    { id: 'feet',    phase: 'assess',  actor: 'sonnet', title: 'Read spine feet',
      detail: 'Up to 36 per photo (about 1–2¢): the feet of the pulls and leads, where publishers, reprint series and book clubs put logos. A "bca" drops a book; a collectible imprint adds one.',
      file: 'reader.check_feet', count: 'feet', unit: 'feet', reeval: true },
    { id: 'edition', phase: 'assess',  actor: 'haiku',  title: 'Match leather editions',
      detail: 'Leatherbound copy with no publisher on the spine: compared with up to 5 sale photos of its title (Easton, Franklin first). Valued only from the sales that match; no match makes it one to check.',
      file: 'edition_check.compare', count: 'edition', unit: 'compared', reeval: true, since: true },
    { id: 'dates',   phase: 'assess',  actor: 'sonnet', title: 'Date the copies',
      detail: 'When each candidate was printed, from its whole spine, so it is valued from sales of its own years.',
      file: 'reader.date_copies', count: 'dates', unit: 'dated', reeval: true },
    { id: 'notes',   phase: 'assess',  actor: 'opus',   title: 'Write bibliographic notes',
      detail: 'One text-only call per photo (about 9¢): first edition, issue points, lookalikes, confidence. The notes can name the author, subject, publisher or collection and change a decision.',
      file: 'notes.add_notes', count: 'notes', unit: 'noted', reeval: true },
    { id: 'firsts',  phase: 'assess',  actor: 'haiku',  title: 'Compare with first-edition photos',
      detail: 'Copies valued from first-edition sales: spine vs 3 first-edition photos and a book-club/facsimile photo. Adds a line to the card only; values do not change.',
      file: 'edition_check.compare_first', count: 'firsts', unit: 'compared', since: true },
    { id: 'output',  phase: 'output',  actor: 'app',    title: 'Results page',
      detail: 'Annotated photo: red numbered boxes for pulls, blue for leads, amber "?" for unreadable spines. Spine crops, cards, matching sales, lookup links. results.json keeps every reading for free replays.',
      file: 'pipeline.one_photo, templates/image.html', count: 'leads', unit: 'leads' },
    { id: 'feedback', phase: 'output', actor: 'you',    title: 'Mark & tune',
      detail: '"Worth it", "Not worth it", "Should pull". Marks stay with the capture; /eval scores runs against them for tuning the rules.',
      file: 'marks.py, evaluate.py' },
  ];

  // rules.assess, in the order the code checks. stop: the outcome when the gate catches a book.
  // q: the check as a plain question (yes = passes). help: what it means, for hover and drop-downs.
  const GATES = [
    { id: 'g_identify', q: 'Fill in what the spine lacks', kind: 'step',
      detail: 'Author from the notes (high/medium confidence) or a catalog; imprint from the spine foot or the notes; a year printed on the spine (1935, MCMXXXV) overrides the look.' },
    { id: 'g_unread', q: 'Can the title or author be read?', stop: 'skip', label: 'unreadable',
      help: 'With no readable title or author there is nothing to look up, so the book is skipped (an amber "?" on the results page). Exception: an antique on a rare shelf is "not pulled, check it in person".' },
    { id: 'g_paperback', q: 'Hardcover, or a paperback worth keeping?', stop: 'skip', label: 'paperback',
      help: 'Paperbacks are skipped unless the title is on the paperback whitelist, is on your paperback and book-club list with paperback sales, or is by an always-check author such as King, Bachman, Tolkien or Philip K. Dick.' },
    { id: 'g_collection', q: 'Not a plain collection or anthology?', stop: 'skip', label: 'collection',
      help: 'Story collections, anthologies and omnibuses are skipped unless whitelisted (Collections page). Illustrated and fine-press editions are kept.' },
    { id: 'g_match', q: 'Find matching sales', kind: 'step',
      detail: 'Price file sales by author + title, filtered by era, signed vs unsigned, book club, publisher house, format.' },
    { id: 'g_signal', q: 'Any sign it could be worth something?', stop: 'skip', label: 'no signal', invert: true,
      help: 'It needs at least one: sales of this title in the price file, an author who sells often or is on the watch list, an illustrator, a collectible publisher or mark, a whitelist entry, other editions that sell, an Easton/Franklin leather copy, or an old spine with a cue such as "illustrated" or "press". With none, it is skipped as "no signal". This is the most common reason a book is skipped.' },
    { id: 'g_onlysigned', q: 'Not a title that only sells signed?', stop: 'not pulled', label: 'only signed',
      help: 'If this title only sold for real money when signed, and this copy is not clearly signed, it is not pulled.' },
    { id: 'g_club', q: 'Not a book-club copy?', stop: 'not pulled', label: 'book club',
      help: 'Book-club editions (a "bca" or club logo at the spine foot, club sizes) are worth little, so they are not pulled unless that exact copy sells.' },
    { id: 'g_reprint', q: 'Not a modern reprint?', stop: 'not pulled', label: 'reprint',
      help: 'Modern reprint publishers and series (for example Signet Classic, decorative leather reprints) are not pulled.' },
    { id: 'g_adapt', q: 'Not retold or abridged?', stop: 'not pulled', label: 'retold',
      help: 'Retold, abridged or adapted editions are not pulled unless they have an illustrator, a collectible publisher or a collectible mark.' },
    { id: 'g_falsefriend', q: "Not a common author's ordinary old copy?", stop: 'not pulled', label: 'common author',
      help: 'Some authors (Dickens, Scott and the like) were printed so often that an old-looking copy is usually ordinary. Unless there is evidence for this copy, it is not pulled.' },
    { id: 'g_category', q: 'Worth enough for this shelf type?', stop: 'not pulled', label: 'below minimum', invert: true,
      help: 'This is the "shelf category rule": the last check. It depends on the shelf type picked at upload (thrift, cheap bookshop, rare, extremely rare, signed) and its minimum. A book the scan note puts in a signed section is judged as on a signed shelf. Possible first editions and Easton/Franklin leather whose edition no sale photo matched become leads before the minimum applies.' },
  ];
  // the shelf category rule in plain words, per shelf type (rules.assess, "the category's rule")
  const CATEGORY_RULE = {
    thrift:  { name: 'Thrift store', text: m => `Strictest. When matching sales give a value, it must be at least ${m} (whitelisted paperbacks are exempt). A modern copy with no sales of its title is not pulled unless it has an illustrator, a collectible publisher or mark, or a whitelist entry. A modern copy with only one sale of its title is not pulled unless it has a collectible publisher or mark, a whitelist entry, or is on your paperback and book-club list. Beyond that it needs a whitelist entry, a listed paperback with sales, or an old copy with sales or a collected author plus something more (an illustrator, a collectible publisher or mark, an antique look or a date before 1970), or an old copy with sales by a known author.` },
    cheap:   { name: 'Cheap bookshop', text: m => `When matching sales give a value, it must be at least ${m} (whitelisted paperbacks are exempt). A modern copy with no sales of its title is not pulled unless it has an illustrator, a collectible publisher or mark, or a whitelist entry. A modern copy with only one sale of its title is not pulled unless it has a collectible publisher or mark, a whitelist entry, or is on your paperback and book-club list. Beyond that it needs one of: a whitelist entry, a listed paperback with sales, an old copy with any evidence (sales, a collected author, an illustrator, a collectible publisher), a collectible publisher or mark, or sales of a non-paperback by a known author.` },
    rare:    { name: 'Rare bookshop', text: m => `When matching sales give a value, it must be at least ${m} (whitelisted paperbacks are exempt). A modern copy with no sales of its title and no illustrator, collectible publisher or mark becomes a lead to check, not a drop. Anything else plausible passes, ranked by value, so some pulls have no price.` },
    extreme: { name: 'Extremely rare', text: () => 'No minimum. Every candidate that reaches this check passes and is listed in check order, likeliest value first.' },
    signed:  { name: 'Signed shelf', text: () => 'No minimum. Every candidate passes, valued by its signature, and is listed in check order, likeliest value first.' },
  };
  const OUTCOMES = {
    pull: { name: 'Pull', color: '#a8604f', box: 'red numbered box' },
    lead: { name: 'Lead', color: '#5675a6', box: 'blue numbered box' },
    'not pulled': { name: 'Not pulled', color: '#7d8590', box: 'listed under "not pulled" (Should pull?)' },
    skip: { name: 'Skipped', color: '#a3a9b2', box: 'counted only (amber "?" if unreadable)' },
  };

  function esc(s) { return String(s ?? '').replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c])); }
  function money(v) { return v == null ? '—' : '$' + Number(v).toLocaleString('en-US', { maximumFractionDigits: v < 1 ? 2 : 0 }); }
  function num(v) { return v == null ? '—' : Number(v).toLocaleString('en-US'); }
  function sum(photos, key) { return photos.reduce((a, p) => a + (Number(p[key]) || 0), 0); }

  // Data mode: ?data=fake or the toggle; remembered per browser.
  // Inside the combined page each variant is an iframe: the parent sets window.TR_MODE and
  // sends {trMode} messages; storage and URL updates are best-effort there.
  let current = null;
  function stored() { try { return localStorage.getItem('tr-data'); } catch (e) { return null; } }
  function mode() { return current || window.TR_MODE || new URLSearchParams(location.search).get('data') || stored() || 'real'; }
  function data() { return mode() === 'fake' ? window.TR_FAKE : window.TR_REAL; }
  function toggle(el, onChange) {
    el.innerHTML = ['real', 'fake'].map(m => `<button data-m="${m}" class="${mode() === m ? 'on' : ''}">${m === 'real' ? 'Real data' : 'Fake edge cases'}</button>`).join('');
    const set = (m, fromParent) => {
      if (m === mode() && fromParent) return;
      current = m;
      try { localStorage.setItem('tr-data', m); } catch (e) {}
      if (window.parent === window) { const u = new URL(location); u.searchParams.set('data', m); history.replaceState(null, '', u); }
      else if (!fromParent) window.parent.postMessage({ trMode: m }, '*');
      el.querySelectorAll('button').forEach(b => b.classList.toggle('on', b.dataset.m === m));
      onChange();
    };
    el.onclick = e => { const m = e.target.dataset.m; if (m) set(m, false); };
    window.addEventListener('message', e => { const m = e.data && e.data.trMode; if (m === 'real' || m === 'fake') set(m, true); });
  }
  // how a book's trace maps onto the gates: passed gates up to its stop
  function trace(book) {
    const out = [];
    for (const g of GATES) {
      if (book.stop === g.id) { out.push([g.id, 'stop']); break; }
      out.push([g.id, 'pass']);
    }
    return out;
  }
  return { ACTORS, STAGES, GATES, OUTCOMES, CATEGORY_RULE, esc, money, num, sum, mode, data, toggle, trace };
})();
