import {decision, json, runURL, versionLink, wireFeedback} from './common.js';
import {escape, renderFlowchart, wireFlowchart} from './flowchart.js';

const choices = (sides, selected) => sides.map(side =>
  `<option value="${escape(side.id)}"${side.id === selected ? ' selected' : ''}>${escape(side.label)}</option>`).join('');

export async function renderCompare(view, versions, drawing) {
  const query = new URLSearchParams(location.search);
  const {sides} = await json('/compare.json');
  const known = new Map(sides.map(side => [side.id, side]));
  const defaultAfter = sides.find(side => side.kind === 'replay')?.id || 'asran';
  const before = known.has(query.get('before')) ? query.get('before') : 'asran';
  const after = known.has(query.get('after')) ? query.get('after') : defaultAfter;
  const comparison = await json('/compare.json?' + new URLSearchParams({before, after}));
  const {score, marked, moved, counts, reach, apart} = comparison;
  const base = {before, after};
  const anySelected = query.get('book') || query.get('spine');
  const selected = marked.find(row => row.book === query.get('book') && row.capture === query.get('capture')) ||
    moved.find(row => row.run_id === query.get('run') && row.spine_scan === query.get('spine'));
  const rerunSide = known.get(after).kind === 'replay' && !after.startsWith('candidate:') ? after : null;
  let rerun = null;
  if (rerunSide) {
    try {
      rerun = await json('/compare/rerun.json?' + new URLSearchParams({version: rerunSide}));
    } catch {
      // Saved comparisons are still available if the job endpoint is unavailable.
    }
  }

  function title(row) {
    return row.title || 'Unreadable spine';
  }
  function bookLink(row) {
    const id = row.book ? {book: row.book, capture: row.capture} : {run: row.run_id, spine: row.spine_scan};
    return `<a href="/compare?${escape(new URLSearchParams({...base, ...id}).toString())}">${escape(title(row))}</a>`;
  }

  async function half(name, side, row) {
    if (!row) return `<section><h3>${name}</h3><p>Awaiting replay</p></section>`;
    const selectedSide = known.get(side);
    const chart = row.drawing ? await json('/compare/drawing.json?' + new URLSearchParams({side}))
      : row.flowchart ? await json('/flowcharts/' + encodeURIComponent(row.flowchart) + '.json')
        : await drawing(row.version, versions);
    return `<section>
      <h3>${name} · ${escape(selectedSide.label)}</h3>
      <p>${decision(row.outcome, row.value)}</p>
      ${row.why ? `<p>${escape(row.why)}</p>` : ''}
      ${row.run_id && row.spine_scan ? `<a href="${runURL(row.run_id, row.spine_scan)}">Open spine scan</a>` : ''}
      ${renderFlowchart(chart, {path: row.path, omitted: row.omitted, workedOut: row.worked_out})}
    </section>`;
  }
  const extra = selected ? `<section class="panel">
    <h2>${escape(title(selected))}</h2>${selected.read_again ? '<p>Read again on a different run</p>' : ''}
    <div class="pair">${await half('Before', before, selected.before)}${await half('After', after, selected.after)}</div>
  </section>` : anySelected ? '<p>This spine scan is unavailable for the selected sides.</p>' : '';
  const breakdown = [['fixed', 'Fixed'], ['broken', 'Broken'], ['still_wrong', 'Still wrong'], ['still_right', 'Still right'],
    ['unscored', 'Unscored']];
  const context = [known.get(before), known.get(after)].filter((side, index, all) =>
    side.kind === 'replay' && all.findIndex(other => other.id === side.id) === index);
  view.innerHTML = `<h1>Compare</h1>
    <form class="filters" action="/compare">
      <label>Before<select name="before">${choices(sides, before)}</select></label>
      <label>After<select name="after">${choices(sides, after)}</select></label>
    </form>
    ${context.map(side => `<p><strong>${escape(side.label)}</strong> · Rules on saved spine scans
      ${side.untested.length ? ` · Not tested: ${side.untested.map(escape).join(', ')}` : ''}</p>`).join('')}
    ${rerun ? `<section class="panel" aria-label="Paid rerun">
      <h2>Reread marked captures</h2><p>Reread so far: ${rerun.done} of ${rerun.to_read} captures · ${escape(rerun.state)}</p>
      <p>Estimated remaining cost $${Number(rerun.estimate).toFixed(2)} · $${Number(Math.max(0, rerun.limit - rerun.spent_today)).toFixed(2)} left today</p>
      ${rerun.failed ? `<p>${rerun.failed} failed</p>` : ''}
      ${rerun.credited?.length ? `<p>Finished runs credited: ${rerun.credited.map(row => `<a href="${runURL(row.run_id)}">${escape(row.finished)}</a>`).join(', ')}</p>` : ''}
      <button type="button" id="reread"${['running', 'done', 'paused: version'].includes(rerun.state) ? ' disabled' : ''}>${rerun.state === 'not started' ? 'Start paid rerun' : 'Resume paid rerun'}</button>
      <span id="rerun-status" role="status"></span>
    </section>` : ''}
    <h2>Marked books</h2>
    <p>${score.before} → ${score.after} correct out of ${score.of}</p>
    <ul class="stats">${breakdown.map(([key, label]) => `<li>${label} <strong>${score[key]}</strong></li>`).join('')}</ul>
    ${extra}
    <section class="panel list" aria-label="Marked books">${marked.map(row => `<div class="row">${bookLink(row)}
      <small>${decision(row.before?.outcome, row.before?.value)} → ${decision(row.after?.outcome, row.after?.value)}</small>
      ${row.read_again ? '<small>Read again</small>' : ''}</div>`).join('') || '<p>No marked books.</p>'}</section>
    <h2>Unmarked books that moved</h2><section class="panel list">${moved.map(row => `<div class="row">${bookLink(row)}
      <small>${decision(row.before.outcome, row.before.value)} → ${decision(row.after.outcome, row.after.value)}</small></div>`).join('') ||
      '<p>No unmarked moves.</p>'}</section>
    ${reach.books ? `<h2>Newly reached paid steps</h2><p>${reach.books} books (${reach.marked} marked)</p><ul>
      ${reach.list.map(row => `<li>${escape(title(row))} · ${row.steps.map(escape).join(', ')}</li>`).join('')}</ul>` : ''}
    ${Object.entries(apart).filter(([, rows]) => rows.length).map(([key, rows]) => `<details class="panel">
      <summary>${escape(key[0].toUpperCase() + key.slice(1))} (${rows.length})</summary><ul>
      ${rows.map(row => `<li>${escape(title(row))}</li>`).join('')}</ul></details>`).join('')}
    <h2>Scores by flowchart</h2><section class="panel list">
      ${[...versions.values()].reverse().filter(v => counts[v.id]).map(v => {
        const row = counts[v.id];
        return `<div class="row">${versionLink(v.id, versions)}
          <small>${row.agree} agree · ${row.disagree} disagree · ${row.not_found} not found ·
          ${row.unanswered} Unanswered pulls/leads · ${row.note_only} note-only</small></div>`;
    }).join('')}</section>`;
  view.querySelector('form').addEventListener('change', event => event.currentTarget.requestSubmit());
  view.querySelector('#reread')?.addEventListener('click', async event => {
    const button = event.currentTarget;
    button.disabled = true;
    try {
      const job = await json('/compare/rerun', {version: rerunSide});
      view.querySelector('#rerun-status').textContent = job.state;
    } catch (error) {
      view.querySelector('#rerun-status').textContent = error.message;
      button.disabled = false;
    }
  });
  wireFlowchart(view);
  wireFeedback(view);
}
