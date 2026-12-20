import {agreement, date, decision, gapNames, json, readRun, replayWarnings, runURL, versionLink} from './common.js';
import {escape, renderChanges, renderFlowchart, replayVisits, wireFlowchart} from './flowchart.js';

const choices = (sides, selected) => sides.map(side =>
  `<option value="${escape(side.id)}"${side.id === selected ? ' selected' : ''}>${escape(side.label)}</option>`).join('');

const comparisons = new WeakMap();

async function versionFlowcharts(before, after, versions, drawing, drawings, changes) {
  async function load(side) {
    if (side.drawing) return drawings[side.id];
    try {
      return await drawing(side.flowchart || versions.get(side.version)?.flowchart);
    } catch {
      return null;
    }
  }
  const [left, right] = await Promise.all([load(before), load(after)]);
  const heading = (name, side) => `${name} · ${escape(side.label)}`;
  const pane = (name, side, chart) => `<section>
    <h3>${heading(name, side)}</h3>
    ${side.version ? renderFlowchart(chart, {changes}) : '<p>As it ran mixes versions, so it has no single flowchart.</p>'}
  </section>`;
  const shared = left && right && (left === right || JSON.stringify(left) === JSON.stringify(right));
  return `<section class="panel" aria-labelledby="version-flowcharts">
    <h2 id="version-flowcharts">Version flowcharts</h2>
    ${[...new Map([before, after].filter(side => side.candidate && !versions.has(side.started_from))
      .map(side => [side.candidate, side])).values()].map(side =>
        `<p>${escape(side.candidate)}: Starting release unknown.</p>`).join('')}
    ${renderChanges(changes, left, right)}
    ${shared
      ? `<h3>${heading('Before', before)} / ${heading('After', after)}</h3>${renderFlowchart(left, {changes})}`
      : `<div class="pair">${pane('Before', before, left)}${pane('After', after, right)}</div>`}
  </section>`;
}

export async function renderCompare(view, versions, drawing) {
  const revision = (comparisons.get(view) || 0) + 1;
  comparisons.set(view, revision);
  const isCurrent = () => comparisons.get(view) === revision;
  const query = new URLSearchParams(location.search);
  let {sides} = await json('/compare.json');
  let known = new Map(sides.map(side => [side.id, side]));
  const defaultAfter = sides.find(side => side.latest)?.id || 'asran';
  const before = known.has(query.get('before')) ? query.get('before') : 'asran';
  const after = known.has(query.get('after')) ? query.get('after') : defaultAfter;
  const comparison = await json('/compare.json?' + new URLSearchParams({before, after}));
  const {score, marked = [], moved = [], counts, reach, apart, drawings, changes} = comparison;
  sides = comparison.sides;
  known = new Map(sides.map(side => [side.id, side]));
  const first = known.get(before);
  const second = known.get(after);
  const base = {before, after};
  const anySelected = query.get('book') || query.get('spine');
  const selected = marked.find(row => row.book === query.get('book') && row.capture === query.get('capture')) ||
    moved.find(row => row.run_id === query.get('run') && row.spine_scan === query.get('spine'));
  const rerunSide = score && second.latest && second.made ? after : null;
  let rerun = null;
  const statusURL = '/compare/rerun.json?' + new URLSearchParams({version: rerunSide});
  if (rerunSide) {
    try {
      rerun = await json(statusURL);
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

  const sideDecision = (row, gap) => decision(gapNames[gap] || row?.outcome, row?.value);
  async function half(name, side, row, gap, shouldPull) {
    const shownRun = row?.observation_id || row?.run_id || row?.source_run;
    const origin = row?.observation_origin === 'mac' ? 'Mac read' : (row?.observation_id || row?.run_id ? 'Run' : 'Source Run');
    const provenance = shownRun ? `<p>${origin} ${escape(shownRun)}
      ${row.observed_at ? ` · ${escape(date(row.observed_at))}` : ''}</p>
      ${row.new_run && row.source_run && row.new_run !== row.source_run ? `<p>Source Run ${escape(row.source_run)}
        ${row.source_at ? ` · ${escape(date(row.source_at))}` : ''}</p>` : ''}` : '';
    if (!row || gap) return `<section><h3>${name}</h3><p>${sideDecision(row, gap)}</p>${provenance}</section>`;
    const selectedSide = known.get(side);
    const route = row.actual && row.run_id && row.spine_scan ? (await readRun(row.run_id, row.spine_scan)).route : null;
    const chart = row.drawing ? drawings[side]
      : await drawing(route?.flowchart || row.flowchart || versions.get(row.version)?.flowchart);
    return `<section>
      <h3>${name} · ${escape(selectedSide.label)}</h3>
      <p>${decision(row.outcome, row.value)} ${escape(agreement(shouldPull, row.outcome))}</p>
      ${provenance}
      ${row.why ? `<p>${escape(row.why)}</p>` : ''}
      ${row.run_id && row.spine_scan ? `<a href="${runURL(row.run_id, row.spine_scan)}">Open spine scan</a>` : ''}
      ${renderFlowchart(chart, {visits: route?.visits || replayVisits(chart, row), path: row.path,
        answers: row.answers, omitted: row.omitted, workedOut: route?.worked_out ?? row.worked_out})}
    </section>`;
  }
  const extra = selected ? `<section class="panel">
    <h2>${escape(title(selected))}</h2>${selected.read_again ? '<p>Read again on a different run</p>' : ''}
    <div class="pair">${await half('Before', before, selected.before, selected.before_gap, selected.should_pull)}${await half('After', after, selected.after, selected.after_gap, selected.should_pull)}</div>
  </section>` : anySelected ? '<p>This spine scan is unavailable for the selected sides.</p>' : '';
  const overview = await versionFlowcharts(first, second, versions, drawing, drawings, changes);
  const breakdown = [['fixed', 'Fixed'], ['broken', 'Broken'], ['still_wrong', 'Still wrong'], ['still_right', 'Still right'],
    ['unscored', 'Unscored']];
  const selectedSides = before === after ? [first] : [first, second];
  if (!isCurrent()) return;
  if (!view.querySelector('#compare-results')) {
    view.innerHTML = `<h1>Compare</h1>
      <p>Compare scores two ways of deciding which books to pull against the SME’s marks.</p>
      <p class="muted" id="compare-hint">As it ran shows what the app decided at the time. The latest version, the one before it and candidates replay their rules for free on saved spine scans. A paid reread reads the photos again.</p>
      <form class="filters" action="/compare">
        <label>Before<select name="before" aria-describedby="compare-hint">${choices(sides, before)}</select></label>
        <label>After<select name="after" aria-describedby="compare-hint">${choices(sides, after)}</select></label>
      </form>
      <p id="compare-status" class="muted" role="status"></p>
      <div id="compare-results"></div>`;
    const form = view.querySelector('form');
    function choose(event) {
      event.preventDefault();
      const selection = new URLSearchParams(location.search);
      for (const [key, value] of new FormData(form)) selection.set(key, value);
      history.replaceState(null, '', '/compare?' + selection);
      const outgoing = view.querySelector('#reread');
      if (outgoing) outgoing.disabled = true;
      const scorePanel = view.querySelector('#comparison-score');
      if (scorePanel && ['before', 'after'].some(name => known.get(selection.get(name))?.scorable === false)) {
        scorePanel.hidden = true;
      }
      view.querySelector('#compare-status').textContent = 'Updating comparison…';
      const request = renderCompare(view, versions, drawing);
      const requestedRevision = comparisons.get(view);
      request.catch(error => {
        if (comparisons.get(view) === requestedRevision) view.querySelector('#compare-status').textContent = error.message;
      });
    }
    form.addEventListener('change', choose);
    form.addEventListener('submit', choose);
    wireFlowchart(view);
  } else {
    view.querySelector('#compare-status').textContent = score
      ? `Comparison updated. Before ${score.before}, after ${score.after}, out of ${score.of}.`
      : 'Comparison updated. Flowcharts only.';
  }
  const results = view.querySelector('#compare-results');
  results.innerHTML = `
    ${score ? selectedSides.filter(side => side.untested.length).map(side => `<p><strong>${escape(side.label)}</strong>
      · Not tested: ${replayWarnings(side.changes, side.untested).map(escape).join(', ')}</p>`).join('') : ''}
    ${rerun ? `<section class="panel" aria-label="Paid rerun">
      <h2>Reread marked captures</h2><p id="rerun-progress" aria-live="polite">Reread so far: ${rerun.done} of ${rerun.to_read} captures · ${escape(rerun.state)}</p>
      <p id="rerun-reads" hidden></p>
      <p id="rerun-estimate" hidden></p>
      <p id="rerun-failures" hidden></p>
      <p id="rerun-credits" hidden></p>
      <button type="button" id="reread" hidden>Start paid rerun</button>
      <span id="rerun-status" role="status"></span>
    </section>` : ''}
    ${overview}
    ${score ? `<div id="comparison-score"><h2>Marked books</h2>
    <p>${score.before} → ${score.after} correct out of ${score.of}</p>
    <ul class="stats">${breakdown.map(([key, label]) => `<li>${label} <strong>${score[key]}</strong></li>`).join('')}</ul>
    ${extra}
    <section class="panel list" aria-label="Marked books">${marked.map(row => `<div class="row">${bookLink(row)}
      <small>${sideDecision(row.before, row.before_gap)} → ${sideDecision(row.after, row.after_gap)}</small>
      ${row.read_again ? '<small>Read again</small>' : ''}</div>`).join('') || '<p>No marked books.</p>'}</section>
    <h2>Unmarked books that moved</h2><section class="panel list">${moved.map(row => `<div class="row">${bookLink(row)}
      <small>${decision(row.before.outcome, row.before.value)} → ${decision(row.after.outcome, row.after.value)}</small></div>`).join('') ||
      '<p>No unmarked moves.</p>'}</section>
    ${reach.books ? `<h2>Newly reached paid steps</h2><p>${reach.books} books (${reach.marked} marked)</p><ul>
      ${reach.list.map(row => `<li>${escape(title(row))} · ${row.steps.map(escape).join(', ')}</li>`).join('')}</ul>` : ''}
    ${Object.entries(apart).filter(([, rows]) => rows.length).map(([key, rows]) => `<details class="panel">
      <summary>${escape(key[0].toUpperCase() + key.slice(1))} (${rows.length})</summary><ul>
      ${rows.map(row => `<li>${escape(title(row))}</li>`).join('')}</ul></details>`).join('')}</div>`
      : selectedSides.filter(side => !side.scorable).map(side => `<p>${escape(side.label)} can't be scored: only the latest version, the one before it and candidates are replayed.</p>`).join('')}
    <h2>Scores by flowchart</h2><section class="panel list">
      ${[...versions.values()].reverse().filter(v => counts[v.id]).map(v => {
        const row = counts[v.id];
        return `<div class="row">${versionLink(v.id, versions)}
          <small>${row.agree} agree · ${row.disagree} disagree · ${row.not_found} not found ·
          ${row.unanswered} Unanswered pulls/leads · ${row.note_only} note-only</small></div>`;
    }).join('')}</section>`;
  const rereadButton = view.querySelector('#reread');
  const statusMessage = view.querySelector('#rerun-status');
  let timer;
  let progress;
  let currentQuote;
  function update(job) {
    if (!isCurrent()) return;
    currentQuote = job.quote;
    view.querySelector('#rerun-progress').textContent = `Reread so far: ${job.done} of ${job.to_read} captures · ${job.state}`;
    const settings = view.querySelector('#rerun-reads');
    settings.hidden = job.reads === job.to_read;
    settings.textContent = `${job.reads_done} of ${job.reads} settings reads complete`;
    const estimate = view.querySelector('#rerun-estimate');
    estimate.hidden = !job.deployable;
    estimate.textContent = `Estimated remaining cost $${Number(job.estimate).toFixed(2)} · $${Math.max(0, job.limit - job.spent_today).toFixed(2)} left today`;
    const credits = view.querySelector('#rerun-credits');
    credits.hidden = !job.credited.length;
    credits.innerHTML = 'Finished runs credited: ' + job.credited.map(row =>
      `<a href="${runURL(row.run_id)}">${escape(row.finished)}</a>`).join(', ');
    const failures = view.querySelector('#rerun-failures');
    failures.textContent = `${job.failed} failed`;
    failures.hidden = !job.failed;
    rereadButton.textContent = job.state === 'not started' ? 'Start paid rerun' : 'Resume paid rerun';
    rereadButton.hidden = !job.deployable;
    rereadButton.disabled = ['running', 'done', 'invalidated', 'paused: version', 'paused: ledger'].includes(job.state);
    clearTimeout(timer);
    if (['running', 'paused: ledger'].includes(job.state)) timer = setTimeout(refresh, 1800);
    const next = `${job.state}/${job.done}/${job.to_read}`;
    if (progress && progress !== next) {
      json('/compare.json').then(({sides}) => {
        if (!isCurrent()) return;
        for (const select of view.querySelectorAll('form select')) {
          if (select !== document.activeElement) select.innerHTML = choices(sides, select.value);
        }
      }).catch(error => { statusMessage.textContent = error.message; });
    }
    progress = next;
  }
  async function refresh() {
    if (!isCurrent()) return;
    try {
      update(await json(statusURL));
    } catch (error) {
      statusMessage.textContent = error.message;
      timer = setTimeout(refresh, 4500);
    }
  }
  rereadButton?.addEventListener('click', async () => {
    const selection = new FormData(view.querySelector('form'));
    if (!isCurrent() || selection.get('before') !== before || selection.get('after') !== after) return;
    rereadButton.disabled = true;
    statusMessage.textContent = '';
    try {
      update(await json('/compare/rerun', {version: rerunSide, quote: currentQuote}));
    } catch (error) {
      statusMessage.textContent = error.message;
      await refresh();
    }
  });
  if (rerun) update(rerun);
}
