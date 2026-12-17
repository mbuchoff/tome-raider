import {date, decision, json, markEditor, navigation, pulled, runURL, versionLink, versionText, versionURL, wireFeedback} from './common.js';
import {escape, renderFlowchart, wireFlowchart} from './flowchart.js';

const view = document.querySelector('#view');
const params = new URLSearchParams(location.search);
const selected = params.get('version');
navigation();
const drawings = new Map();
async function drawing(version, versions) {
  const key = versions.get(version)?.flowchart;
  if (!key) return null;
  if (!drawings.has(key)) drawings.set(key, json('/flowcharts/' + encodeURIComponent(key) + '.json'));
  return drawings.get(key);
}

async function catalogue(versions) {
  const all = [...versions.values()].reverse();
  const entry = versions.get(selected) || all[0];
  const [{runs}, {counts}] = await Promise.all([json('/runs.json'), json('/marked.json')]);
  if (!entry) {
    view.innerHTML = '<h1>Flowcharts</h1><p>No flowcharts to show.</p>';
    return;
  }
  const grouped = Map.groupBy ? Map.groupBy(all, v => v.flowchart) : all.reduce((group, v) => {
    if (!group.has(v.flowchart)) group.set(v.flowchart, []);
    group.get(v.flowchart).push(v);
    return group;
  }, new Map());
  view.innerHTML = `<h1>Flowcharts</h1><div class="split">
    <section class="panel list" aria-label="Versions">${[...grouped.values()].map(group => `
      <h2>Flowchart ${escape(group.at(-1).label)}</h2>
      ${group.map(v => `<div class="row"><a href="${versionURL(v.id)}"${v.id === entry.id ? ' aria-current="true"' : ''}>
        ${escape(v.label)} · ${escape(v.at.slice(0, 10))}</a></div>`).join('')}`).join('')}</section>
    <section class="panel">
      <h2>Flowchart ${escape(entry.label)}</h2><p>${escape(entry.what)}</p>
      <p><a href="/runs?version=${encodeURIComponent(entry.id)}">Runs (${runs.filter(r => r.version === entry.id).length})</a> ·
      <a href="/marked?version=${encodeURIComponent(entry.id)}">Marked books (${counts[entry.id] || 0})</a></p>
      ${entry.changes.length ? `<h3>Changes</h3><ul>${entry.changes.map(c => `<li><button type="button" data-jump="${escape(c.step)}">${escape(c.text)}</button></li>`).join('')}</ul>` : ''}
      ${renderFlowchart(await drawing(entry.id, versions), {changes: entry.changes})}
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
    const {paths} = await json('/runs/' + encodeURIComponent(book.run_id) + '.json');
    const chart = await drawing(book.version, versions);
    detail = `<section class="panel">
      <h2>${escape(book.title || 'Unreadable spine')}</h2><p>${escape(book.author)}</p>
      ${markEditor(book.run_id, book.spine_scan, book.mark || {}, book.starred)}
      <div class="pair">
        <section><h3>As it ran · ${versionLink(book.version, versions)}</h3><p>${decision(book.outcome, book.value)}</p>
        <a href="${runURL(book.run_id, book.spine_scan)}">Open spine scan</a>
        ${renderFlowchart(chart, {path: paths?.spine_scans?.[book.spine_scan], workedOut: paths?.worked_out, omitted: paths?.omitted})}</section>
        <section><h3>Now</h3><p>${decision(book.now?.outcome, book.now?.value)}</p>
        ${book.now?.version ? renderFlowchart(await drawing(book.now.version, versions), {path: book.now.path}) : ''}</section>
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
    ${rows.map(book => `<div class="row"><a href="${bookURL(book)}">${escape(book.title || 'Unreadable spine')}</a>
      <small>As it ran, ${escape(versionText(book.version, versions))} · ${decision(book.outcome, book.value)}</small>
      <small>Now · ${decision(book.now?.outcome, book.now?.value)}</small></div>`).join('') || '<p>No books match the filters.</p>'}</section>${detail}</div>`;
  wireFeedback(view);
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
