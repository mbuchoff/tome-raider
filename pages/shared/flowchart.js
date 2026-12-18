export const escape = value => String(value ?? '').replace(/[&<>"']/g, char =>
  ({'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'})[char]);

const outcomes = ['pull', 'lead', 'not pulled', 'skipped'];
const lead = {question: '◇', pay: '$', check: '◆', free: '+'};

export function replayVisits(chart, row) {
  if (!chart?.revision || !outcomes.includes(row.outcome)) return undefined;
  if (row.visits) return row.visits;
  return chart.nodes.filter(node => node.id === 'rules' || node.group === 'rules')
    .map(node => [node.id, node.id === 'rules' ? 'Replay' : 'unknown'])
    .concat([['final', row.outcome], [row.outcome, null]]);
}

export function renderChanges(changes, ...charts) {
  if (!changes.length) return '';
  const steps = new Set(charts.flatMap(chart =>
    [...(chart?.nodes || []), ...(chart?.checks || [])].map(step => step.id)));
  return `<h3>Changes</h3><ul>${changes.map(change => `<li>${steps.has(change.step)
    ? `<button type="button" data-jump="${escape(change.step)}">${escape(change.text)}</button>`
    : escape(change.text)}</li>`).join('')}</ul>`;
}

export function renderFlowchart(chart, {path = [], answers = {}, counts = {}, changes = [], workedOut = false, omitted = [], visits} = {}) {
  if (!chart) return '<p>This flowchart is unavailable.</p>';
  if (chart.revision) return routeDrawing(chart, counts, changes, visits, workedOut);
  const changed = new Set(changes.map(change => change.step));
  const nodes = new Map(chart.nodes.map(node => [node.id, node]));
  const ids = path.map(id => id.split(':', 1)[0]);
  const name = id => nodes.get(id)?.title || nodes.get(id)?.q || id;
  const target = (id, label, hot = false) => {
    if (id === undefined) return '';
    return `<button type="button" class="edge ${hot ? 'active' : ''}" data-jump="${escape(id)}">${escape(label)}</button>`;
  };
  const targetForRun = id => {
    while (omitted.includes(id)) {
      const next = nodes.get(id).next;
      id = typeof next === 'string' ? next : next.no;
    }
    return id;
  };
  const drawing = chart.nodes.filter(node => !omitted.includes(node.id)).map(node => {
    const active = ids.includes(node.id);
    const links = typeof node.next === 'string'
      ? `<span class="stem" title="Continue to ${escape(name(targetForRun(node.next)))}">↓</span>`
      : Object.entries(node.next).map(([answer, raw]) => {
          const next = targetForRun(raw);
          const count = counts[node.id]?.[answer];
          const label = `${answer.toUpperCase()}${count === undefined ? '' : ` · ${count}`} → ${name(next)}`;
          const follows = ids.some((id, i) => id === node.id && ids[i + 1] === next);
          const known = answers?.[node.id];
          const unique = Object.values(node.next).filter(raw => targetForRun(raw) === next).length === 1;
          return target(next, label, follows && (known ? (Array.isArray(known) ? known.includes(answer) : known === answer) : unique));
        }).join('');
    const total = counts[node.id]?.total ?? counts[node.id]?.kept;
    const help = node.record === 'count' ? `${total == null ? '' : total + ' · '}Not recorded per book` : node.who;
    const checks = chart.checks || [];
    return `<div class="node ${escape(node.kind)} ${active ? 'active' : ''} ${changed.has(node.id) ? 'changed' : ''}" data-step="${escape(node.id)}">
      <div class="box" tabindex="-1" title="${escape(help || '')}"><strong>${lead[node.kind] || ''} ${escape(name(node.id))}</strong>
      ${help ? `<br><small>${escape(help)}</small>` : ''}</div>
      ${node.id === 'rules' && checks.length ? `<details ${checks.some(check => changed.has(check.id)) ? 'open' : ''}><summary>Rule checks</summary>
        ${checks.map(check => `<div class="${changed.has(check.id) ? 'changed' : ''}" data-step="${escape(check.id)}"><span class="box" tabindex="-1">◆ ${escape(check.q)}</span></div>`).join('')}</details>` : ''}
      <div class="edges">${links}</div>
    </div>`;
  }).join('');
  const final = outcomes.map(out => `<span class="edge ${ids.at(-1) === out ? 'active' : ''}" data-step="${out}">${out}${counts.outcomes?.[out] == null ? '' : ` · ${counts.outcomes[out]}`}</span>`).join('');
  const visitCounts = new Map();
  const sequence = ids.map((id, index) => {
    const visit = visitCounts.get(id) || 0;
    visitCounts.set(id, visit + 1);
    const known = answers?.[id];
    const answer = Array.isArray(known) ? known[visit] : known;
    const edges = nodes.get(id)?.next;
    const alternatives = edges && typeof edges !== 'string'
      ? Object.keys(edges).filter(key => targetForRun(edges[key]) === ids[index + 1]) : [];
    const taken = answer || (alternatives.length === 1 ? alternatives[0] : null);
    return `<li>${escape(name(id))}${taken ? ` · ${escape(taken)}` : ''}</li>`;
  }).join('');
  return `${workedOut ? '<p class="muted">Worked out from saved results.</p>' : ''}
    ${ids.length ? `<details class="chart-path"><summary>Path taken</summary><ol>${sequence}</ol></details>` : ''}
    <div class="chart-scroll" tabindex="0" role="region" aria-label="Flowchart">
      <div class="chart">${drawing}<div class="outcomes">${final}</div></div>
    </div>`;
}

function routeDrawing(chart, counts, changes, visits, workedOut) {
  const changed = new Set(changes.map(change => change.step));
  const titles = new Map(chart.nodes.map(node => [node.id, node.title || node.q]));
  const name = id => titles.get(id) || id;
  const states = new Map();
  for (const [id, answer] of visits || []) {
    if (!states.has(id)) states.set(id, new Set());
    states.get(id).add(answer);
  }
  const uncertain = answer => ['unknown', 'not applicable', 'not visited'].includes(answer);
  const caption = answer => ({
    unknown: 'Unknown', 'not applicable': 'Not applicable', 'not visited': 'Not visited',
  })[answer] || answer;
  const button = (id, text, mode) => `<button type="button" class="edge ${mode}" data-jump="${escape(id)}">${escape(text)}</button>`;
  const tile = node => {
    const nodeStates = states.get(node.id) || new Set();
    const unknown = nodeStates.has('unknown');
    const active = [...nodeStates].some(answer => !uncertain(answer));
    const edges = typeof node.next === 'string'
      ? button(node.next, '→ ' + name(node.next), '')
      : Object.entries(node.next).map(([answer, id]) =>
          button(id, `${answer} → ${name(id)}`, nodeStates.has(answer) ? 'active' : unknown ? 'unknown' : '')).join('');
    const tags = [node.who, node.unverified && 'Unverified', ...[...nodeStates].filter(uncertain).map(caption)].filter(Boolean);
    return `<div class="node ${escape(node.kind)} ${active ? 'active' : ''} ${changed.has(node.id) ? 'changed' : ''}" data-step="${escape(node.id)}">
      <div class="box" tabindex="-1"><strong>${lead[node.kind]} ${escape(name(node.id))}</strong>
        ${tags.length ? `<br><small>${escape(tags.join(' · '))}</small>` : ''}
        ${node.detail ? `<br><small>${escape(node.detail)}</small>` : ''}</div>
      <div class="edges">${edges}</div></div>`;
  };
  const rules = chart.nodes.filter(node => node.group === 'rules');
  const main = chart.nodes.filter(node => !node.group && !node.annotation);
  const card = chart.nodes.filter(node => node.annotation);
  const sequence = visits?.map(([id, answer]) =>
    `<li>${escape(name(id))}${answer ? ` · ${escape(caption(answer))}` : ''}</li>`).join('');
  const outcome = visits?.at(-1)?.[0];
  return `${workedOut && sequence ? '<p class="muted">Worked out from saved results.</p>' : ''}
    ${sequence ? `<details class="chart-path"><summary>Path taken</summary><ol>${sequence}</ol></details>` : ''}
    <div class="chart-scroll" tabindex="0" role="region" aria-label="Flowchart"><div class="chart">
      ${chart.evidence ? `<p class="muted">${escape(chart.evidence)}</p>` : ''}
      ${main.map(node => tile(node) + (node.id === 'rules'
        ? `<details class="chart-rules"${rules.some(rule => changed.has(rule.id)) ? ' open' : ''}><summary>Rule checks</summary>${rules.map(tile).join('')}</details>`
        : '')).join('')}
      <div class="outcomes">${outcomes.map(id => `<span class="edge ${id === outcome ? 'active' : ''}" data-step="${escape(id)}">
        ${escape(id)}${counts.outcomes?.[id] === undefined ? '' : ' · ' + escape(counts.outcomes[id])}</span>`).join('')}</div>
      ${card.length ? `<details class="chart-rules"><summary>Card annotation</summary>${card.map(tile).join('')}</details>` : ''}
    </div></div>`;
}

export function wireFlowchart(section) {
  section.addEventListener('click', event => {
    const jump = event.target.closest('[data-jump]');
    if (!jump) return;
    const selector = `[data-step="${CSS.escape(jump.dataset.jump)}"]`;
    const node = (jump.closest('.chart') || section).querySelector(selector);
    if (!node) return;
    const group = node.closest('details');
    if (group) group.open = true;
    section.querySelectorAll('.chart [data-step].selected').forEach(elem => elem.classList.remove('selected'));
    node.classList.add('selected');
    node.scrollIntoView({block: 'center', inline: 'nearest'});
    node.querySelector('.box')?.focus({preventScroll: true});
  });
}
