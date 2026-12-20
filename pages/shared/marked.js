import {agreement, date, decision, discussURL, gapNames, json, markEditor, outcomeDiscussion, pulled, readRun, runURL, versionLink, versionText, versionURL, wireFeedback} from './common.js';
import {escape, renderChanges, renderFlowchart, replayVisits, wireFlowchart} from './flowchart.js';

const view = document.querySelector('#view');
const params = new URLSearchParams(location.search);
const selected = params.get('version');
const drawings = new Map();
async function drawing(key) {
  if (!key) return null;
  if (!drawings.has(key)) {
    drawings.set(key, json('/flowcharts/' + encodeURIComponent(key) + '.json').catch(error => {
      drawings.delete(key);
      throw error;
    }));
  }
  return drawings.get(key);
}

async function catalogue(versions) {
  const all = [...versions.values()].reverse();
  const entry = versions.get(selected) || all[0];
  const {runs, counts} = await json('/flowcharts/counts.json');
  if (!entry) {
    view.innerHTML = '<h1>Flowcharts</h1><p>No flowcharts to show.</p>';
    return;
  }
  const grouped = new Map();
  for (const version of all) {
    const major = version.label.split('.')[0];
    if (!grouped.has(major)) grouped.set(major, []);
    grouped.get(major).push(version);
  }
  const chart = await drawing(entry.flowchart);
  view.innerHTML = `<h1>Flowcharts</h1><div class="split">
    <section class="panel list" aria-label="Versions">${[...grouped].map(([major, group]) => `
      <h2>Flowchart ${escape(major)}</h2>
      ${group.map(v => `<div class="row"><a href="${versionURL(v.id)}"${v.id === entry.id ? ' aria-current="true"' : ''}>
        ${escape(v.label)} · ${escape(v.at.slice(0, 10))}</a></div>`).join('')}`).join('')}</section>
    <section class="panel">
      <h2>Flowchart ${escape(entry.label)}</h2><p>${escape(entry.what)}</p>
      <p><a href="${escape(discussURL('flowchart', entry.id))}">Discuss this flowchart</a></p>
      <p><a href="/runs?version=${encodeURIComponent(entry.id)}">Runs (${runs[entry.id] || 0})</a> ·
      <a href="/marked?version=${encodeURIComponent(entry.id)}">Marked books (${counts[entry.id] || 0})</a></p>
      ${renderChanges(entry.changes, chart)}
      ${renderFlowchart(chart, {changes: entry.changes})}
    </section></div>`;
  wireFlowchart(view);
}

async function marked(versions) {
  const filter = params.get('filter') || '';
  const versionQuery = '?' + new URLSearchParams({version: selected || '', filter});
  const majors = [...new Set([...versions.values()].reverse().map(v => v.label.split('.')[0]))];
  const {books} = await json('/marked.json' + versionQuery);
  const selectedBook = books.find(b => b.book === params.get('book') && b.capture === params.get('capture'));
  const rows = books.filter(b => {
    const filter = params.get('filter');
    if (filter === 'starred') return b.starred;
    if (filter === 'disagree') return b.now?.outcome && b.mark?.should_pull !== undefined &&
      b.mark.should_pull !== pulled(b.now.outcome);
    return true;
  });
  const bookURL = book => '/marked?' + new URLSearchParams({
    ...(selected ? {version: selected} : {}), ...(filter ? {filter} : {}), capture: book.capture, book: book.book,
  });
  let detail = '';
  if (selectedBook) {
    const book = selectedBook;
    const {paths, route} = await readRun(book.run_id, book.spine_scan);
    const chart = await drawing(route?.flowchart || versions.get(book.version)?.flowchart);
    const now = book.now;
    const currentRoute = now?.actual && now.run_id && now.spine_scan ? (await readRun(now.run_id, now.spine_scan)).route : null;
    const currentChart = now?.version ? await drawing(currentRoute?.flowchart || now.flowchart || versions.get(now.version)?.flowchart) : null;
    const nowNotes = book.now?.untested_changes || [];
    detail = `<section class="panel">
      <h2>${escape(book.title || 'Unreadable spine')}</h2><p>${escape(book.author)}</p>
      ${markEditor(book.run_id, book.spine_scan, book.mark || {}, book.starred)}
      <div class="pair">
        <section><h3>As it ran · ${versionLink(book.version, versions)}</h3><p>${decision(book.outcome, book.value)} <span data-agreement="as-ran">${escape(agreement(book.mark?.should_pull, book.outcome))}</span></p>
        <div class="controls"><a href="${runURL(book.run_id, book.spine_scan)}">Open spine scan</a>
          <a data-discuss-outcome hidden>Discuss this outcome</a></div>
        ${renderFlowchart(chart, {visits: route?.visits, path: paths?.spine_scans?.[book.spine_scan], answers: paths?.answers?.[book.spine_scan], workedOut: route?.worked_out ?? paths?.worked_out, omitted: paths?.omitted})}</section>
        <section><h3>Now</h3><p>${decision(book.now?.outcome || gapNames[book.now?.gap] || book.now?.gap, book.now?.value)} <span data-agreement="now">${escape(agreement(book.mark?.should_pull, book.now?.outcome))}</span></p>
        ${book.now?.version ? `<p>${escape(book.now.basis)} · ${versionLink(book.now.version, versions)}</p>` : ''}
        ${nowNotes.length ? `<p>Not tested: ${nowNotes.map(change => escape(change.text)).join(', ')}</p>` : ''}
        ${currentChart ? renderFlowchart(currentChart, {visits: currentRoute?.visits || replayVisits(currentChart, now),
          path: now.path, answers: now.answers, workedOut: currentRoute?.worked_out ?? now.worked_out, omitted: now.omitted}) : ''}</section>
      </div></section>`;
  }
  view.innerHTML = `<h1>Marked books</h1>
    <form class="filters" action="/marked">
      <label>Flowchart<select name="version"><option value="">All</option>${majors.map(label =>
        `<option value="${escape(label)}"${label === selected ? ' selected' : ''}>${escape(label)} and its rule changes</option>`).join('')}${[...versions.values()].reverse().map(v =>
        `<option value="${escape(v.id)}"${v.id === selected ? ' selected' : ''}>${escape(v.label)}</option>`).join('')}</select></label>
      <label>Books<select name="filter"><option value="">All</option>
        <option value="starred"${filter === 'starred' ? ' selected' : ''}>Starred</option>
        <option value="disagree"${filter === 'disagree' ? ' selected' : ''}>App disagrees now</option></select></label>
      <button type="submit">Apply filters</button>
    </form>
    <div class="${detail ? 'split' : ''}"><section class="panel list" aria-label="Matching books">
    ${rows.map(book => `<div class="row" data-book="${escape(book.book)}" data-capture="${escape(book.capture)}"><a href="${bookURL(book)}">${escape(book.title || 'Unreadable spine')}</a>
      <small>As it ran, ${escape(versionText(book.version, versions))} · ${decision(book.outcome, book.value)}</small>
      <small>Now · ${decision(book.now?.outcome || gapNames[book.now?.gap] || book.now?.gap, book.now?.value)}</small></div>`).join('') || '<p>No books match the filters.</p>'}</section>${detail}</div>`;
  const outcomeLink = view.querySelector('[data-discuss-outcome]');
  if (selectedBook) outcomeDiscussion(outcomeLink, selectedBook.capture, selectedBook.book, selectedBook.run_id, selectedBook.mark);
  wireFeedback(view, (kind, saved) => {
    if (!selectedBook) return;
    const row = view.querySelector(`[data-book="${CSS.escape(selectedBook.book)}"][data-capture="${CSS.escape(selectedBook.capture)}"]`);
    if (kind === 'mark') {
      selectedBook.mark = saved.book ? saved : null;
      outcomeDiscussion(outcomeLink, selectedBook.capture, saved.book, selectedBook.run_id, selectedBook.mark);
    }
    else selectedBook.starred = saved.starred;
    view.querySelector('[data-agreement="as-ran"]').textContent =
      agreement(selectedBook.mark?.should_pull, selectedBook.outcome);
    view.querySelector('[data-agreement="now"]').textContent =
      agreement(selectedBook.mark?.should_pull, selectedBook.now?.outcome);
    const selection = new URLSearchParams(location.search);
    if (saved.book) {
      selection.set('capture', selectedBook.capture);
      selection.set('book', saved.book);
      if (saved.book !== selectedBook.book) {
        selectedBook.book = saved.book;
        if (row) {
          row.dataset.book = saved.book;
          row.querySelector('a').href = bookURL(selectedBook);
        }
      }
    } else {
      selection.delete('book');
      selection.delete('capture');
    }
    const next = selection.size ? '?' + selection : '';
    if (next !== location.search) history.replaceState(null, '', '/marked' + next);
    if (row) row.hidden = filter === 'starred' ? !selectedBook.starred : !selectedBook.mark?.note &&
      selectedBook.mark?.should_pull == null || filter === 'disagree' &&
      agreement(selectedBook.mark?.should_pull, selectedBook.now?.outcome) !== 'Disagrees with mark';
  });
  wireFlowchart(view);
}

try {
  const {versions: versions_} = await json('/versions.json');
  const versions = new Map(versions_.map(v => [v.id, v]));
  if (location.pathname === '/flowcharts') await catalogue(versions);
  else if (location.pathname === '/marked') await marked(versions);
  else await import('./compare.js').then(module => module.renderCompare(view, versions, drawing));
} catch (error) {
  view.innerHTML = `<p role="alert">${escape(error.message)}</p>`;
}
