import {date, decision, discussURL, json, markEditor, outcomeDiscussion, runURL, versionLink, wireFeedback} from './common.js';
import {escape, renderFlowchart, wireFlowchart} from './flowchart.js';

const view = document.querySelector('#view');
const query = new URLSearchParams(location.search);
const rid = query.get('run');
const labels = {thrift: 'Thrift store', cheap: 'Cheap bookshop', rare: 'Rare bookshop', extreme: 'Extremely rare', signed: 'Signed shelf'};

function options(items) {
  return items.map(([value, label]) => `<option value="${escape(value)}">${escape(label)}</option>`).join('');
}

async function list(versions) {
  const {runs} = await json('/runs.json');
  const allVersions = [...versions.values()].reverse();
  const majorVersions = [...new Set(allVersions.map(v => v.label.split('.')[0]))];
  view.innerHTML = `<h1>Runs</h1><form class="filters">
    <label>Flowchart<select name="version">${options([['', 'All'], ...majorVersions.map(v => [v, `${v} and its rule changes`]),
      ...allVersions.map(v => [v.id, v.label])])}</select></label>
    <label>SME marks<select name="marks">${options([['', 'All'], ['marked', 'Marked'], ['unmarked', 'Unmarked'], ['disagrees', 'App disagrees']])}</select></label>
    <label>Shelf type<select name="category">${options([['', 'All'], ...Object.entries(labels)])}</select></label>
    <label>Status<select name="status">${options([['', 'All'], ...['queued', 'running', 'paused', 'deferred', 'done', 'stopped', 'failed'].map(s => [s, s])])}</select></label>
    <label>From<input name="from" type="date"></label><label>Through<input name="to" type="date"></label>
    <label>Stars<select name="stars">${options([['', 'All'], ['run', 'Starred runs'], ['book', 'Runs with starred books']])}</select></label>
  </form><p id="flow-link"></p><section id="runs" class="panel list" aria-label="Matching runs"></section>`;
  const form = view.querySelector('form');
  for (const name of query.keys()) if (form.elements[name]) form.elements[name].value = query.get(name);
  function render() {
    const filter = Object.fromEntries(new FormData(form));
    const matches = runs.filter(run => {
      const entry = versions.get(run.version);
      const d = run.created?.slice(0, 10);
      return (!filter.version || run.version === filter.version || entry?.label.split('.')[0] === filter.version) &&
        (!filter.category || run.cats.includes(filter.category)) && (!filter.status || run.status === filter.status) &&
        (!filter.from || d >= filter.from) && (!filter.to || d <= filter.to) &&
        (!filter.stars || (filter.stars === 'run' ? run.starred : run.books_starred)) &&
        (!filter.marks || ({marked: run.marked, unmarked: !run.marked, disagrees: run.disagrees})[filter.marks]);
    });
    const exact = versions.get(filter.version) || allVersions.find(v => v.label === filter.version);
    view.querySelector('#flow-link').innerHTML = exact ? versionLink(exact.id, versions) : '<a href="/flowcharts">See flowcharts</a>';
    view.querySelector('#runs').innerHTML = matches.map(run => `<div class="row">
      <a href="${runURL(run.id)}">${escape(date(run.created)) || escape(run.id)}</a>
      ${versionLink(run.version, versions)}
      <span>${escape(run.status)}</span>
      <span class="muted">${run.photos} photos · ${escape(run.cats.map(x => labels[x]).join(', '))}</span>
      <span class="muted">${run.pulls ?? 0} pulls · ${run.leads ?? 0} leads · ${run.marked} marked</span>
      ${run.starred ? '<span>Starred run</span>' : ''}${run.books_starred ? `<span>${run.books_starred} starred books</span>` : ''}
      ${versions.has(run.version) ? `<small>${escape(versions.get(run.version).at.slice(0, 10))}</small>` : ''}
      ${!versions.has(run.version) ? `<small>${escape(run.commit?.slice(0, 7))}</small>` : ''}
    </div>`).join('') || '<p>No runs match the filters.</p>';
  }
  form.addEventListener('input', render);
  render();
}

function photoMarkup(photo, scan, siblings) {
  if (!photo?.width || !photo?.height) return '';
  const scale = (box, i) => (box[i] / (i % 2 ? photo.height : photo.width)) * 100;
  return `<div class="photo"><img src="${escape(photo.address)}" alt="Shelf photo">
    ${siblings.filter(s => s.box.every(Number.isFinite)).map(s => {
      const [x, y, r, b] = s.box.map((_, i) => scale(s.box, i));
      return `<a class="spine ${s.id === scan?.id ? 'selected' : ''}" href="${runURL(rid, s.id)}"
        style="left:${x}%;top:${y}%;width:${r - x}%;height:${b - y}%" tabindex="-1"
        aria-label="${escape(s.title || 'Unreadable spine')}"></a>`;
    }).join('')}
  </div>`;
}

function cropMarkup(photo, scan) {
  if (scan.thumb) return `<img class="spine-crop" alt="Selected spine crop" src="${escape(scan.thumb)}">`;
  if (!photo?.width || !photo?.height || !scan.box.every(Number.isFinite)) return '';
  const [x, y, right, bottom] = scan.box;
  const pad = (right - x) * .28;
  const left = Math.max(0, x - pad);
  const width = Math.min(photo.width, right + pad) - left;
  const height = Math.min(photo.height, bottom) - y;
  if (width <= 0 || height <= 0) return '';
  const scale = Math.min(168 / width, 192 / height, 2);
  return `<div class="crop" style="width:${width * scale}px;height:${height * scale}px">
    <img alt="Selected spine crop" src="${escape(photo.address)}"
      style="width:${photo.width * scale}px;left:${-left * scale}px;top:${-y * scale}px">
  </div>`;
}

async function detail(versions) {
  const [{run, photos, spine_scans: scans, paths, route}, feedback] = await Promise.all([
    json('/runs/' + encodeURIComponent(rid) + '.json?' + new URLSearchParams({spine: query.get('spine_scan') || ''})),
    json('/marks.json'),
  ]);
  const entry = versions.get(run.version);
  const chart = entry ? await json('/flowcharts/' + encodeURIComponent(route?.flowchart || entry.flowchart) + '.json') : null;
  const scan = scans.find(row => row.id === query.get('spine_scan'));
  const mark = feedback.marks.find(m => m.capture === run.capture_id && m.book === scan?.book);
  const photoNum = Number(scan?.photo || query.get('photo')) || 1;
  const photo = photos[photoNum - 1];
  const list = scans.filter(row => row.photo === photoNum);
  const crop = scan ? cropMarkup(photo, {...scan, thumb: scan.thumb &&
    `/captures/${encodeURIComponent(run.capture_id)}/runs/${encodeURIComponent(rid)}/files/${encodeURIComponent(scan.thumb)}`}) : '';
  view.innerHTML = `<p><a href="/runs">← Runs</a></p><h1>Run of ${escape(date(run.created))}</h1>
    <div class="controls">${versionLink(run.version, versions)} · ${escape(run.status)}${run.read_on_mac ? ' · Read on the Mac' : ''}
      ${!entry ? escape(run.commit?.slice(0, 7)) : ''}
      <a href="/captures/${encodeURIComponent(run.capture_id)}?run=${encodeURIComponent(rid)}">Capture</a>
      <a href="${escape(discussURL('run', rid))}">Discuss this run</a>
      <button type="button" id="run-star" aria-pressed="${run.starred}">${run.starred ? 'Unstar run' : 'Star run'}</button>
      <span id="star-status" role="status"></span></div>
    ${run.error ? `<p class="error">${escape(run.error)}</p>` : ''}
    ${run.progress ? `<p>${escape(run.progress)}</p>` : ''}
    ${run.cost?.spent != null ? `<p>Run cost · $${Number(run.cost.spent).toFixed(2)}${run.cost.calls ? ` · ${run.cost.calls} paid calls` : ''}</p>` : ''}
    <p>${photos.map((p, i) => `<a href="${runURL(rid)}&photo=${i + 1}">Photo ${i + 1}</a>${p.read ? '' : ' (not read)'}`).join(' · ')}</p>
    <div class="split">
      <section class="panel stack" aria-label="Spine scans">
        ${photo?.image ? `<a href="${escape(photo.image)}">Open image page</a>` : ''}
        ${photoMarkup(photo, scan, list)}
        <div class="list scrollable">${list.map(row => `<div class="row"><a href="${runURL(rid, row.id)}"${row.id === scan?.id ? ' aria-current="true"' : ''}>
          ${escape(row.title || 'Unreadable spine')}</a><small>${decision(row.outcome, row.value)}<span data-starred="${escape(row.id)}">${row.starred ? ' · Starred' : ''}</span></small></div>`).join('') || '<p>No spines read on this photo.</p>'}</div>
      </section>
      <section class="panel">
        ${scan ? `<h2>${escape(scan.title || 'Unreadable spine')}</h2>
          <p>${escape(scan.author)} · ${decision(scan.outcome, scan.value)}</p>
          <p><a data-discuss-outcome hidden>Discuss this outcome</a></p>
          ${scan.lookup ? `<p>Author lookup · ${escape(scan.lookup.author)} · ${escape(scan.lookup.source)}</p>` : ''}
          ${scan.reason ? `<p>${escape(scan.reason)}${scan.reason_worked_out ? ' · Worked out' : ''}</p>` : ''}
          ${crop}
          ${markEditor(rid, scan.id, mark, scan.starred)}` : ''}
        <h2>As it ran · ${versionLink(run.version, versions)}</h2>
        ${renderFlowchart(chart, {visits: route?.visits, path: paths?.spine_scans?.[scan?.id], counts: scan ? {} : paths?.counts, answers: paths?.answers?.[scan?.id], workedOut: route?.worked_out ?? paths?.worked_out, omitted: paths?.omitted})}
      </section>
    </div>`;
  const outcomeLink = view.querySelector('[data-discuss-outcome]');
  outcomeDiscussion(outcomeLink, run.capture_id, scan?.book, rid, mark);
  wireFeedback(view, (kind, saved) => {
    if (kind === 'mark') outcomeDiscussion(outcomeLink, run.capture_id, saved.book, rid, saved);
    if (kind === 'star' && scan) {
      const label = view.querySelector(`[data-starred="${CSS.escape(scan.id)}"]`);
      if (label) label.textContent = saved.starred ? ' · Starred' : '';
    }
  });
  wireFlowchart(view);
  const star = view.querySelector('#run-star');
  star.addEventListener('click', async () => {
    const starred = star.getAttribute('aria-pressed') !== 'true';
    try {
      star.disabled = true;
      await json('/runs/' + encodeURIComponent(rid) + '/star', undefined, starred ? 'PUT' : 'DELETE');
      star.setAttribute('aria-pressed', String(starred));
      star.textContent = starred ? 'Unstar run' : 'Star run';
      view.querySelector('#star-status').textContent = 'Saved';
    } catch (error) { view.querySelector('#star-status').textContent = error.message; }
    finally { star.disabled = false; }
  });
}

try {
  const {versions: versions_} = await json('/versions.json');
  const versions = new Map(versions_.map(v => [v.id, v]));
  if (rid) await detail(versions);
  else await list(versions);
} catch (error) {
  view.innerHTML = `<p role="alert">${escape(error.message)}</p>`;
}
