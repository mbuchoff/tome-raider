import {chartModel, outcomes, positionChart, status} from './flowchart-graph.js';

export const escape = value => String(value ?? '').replace(/[&<>"']/g, char =>
  ({'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'})[char]);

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
  const drawing = {chart, path, answers, counts, changes, workedOut, omitted, visits};
  return `<tome-flowchart data-drawing="${escape(JSON.stringify(drawing))}"></tome-flowchart>`;
}

const wired = new WeakSet();
export function wireFlowchart(section) {
  if (wired.has(section)) return;
  wired.add(section);
  section.addEventListener('click', event => {
    const jump = event.target.closest('[data-jump]');
    if (!jump) return;
    const scope = jump.closest('.panel') || section;
    let focused = false;
    for (const chart of scope.querySelectorAll('tome-flowchart')) {
      if (chart.focusStep(jump.dataset.jump, !focused)) focused = true;
    }
  });
}

const markers = {
  '': ['route', '#647973'],
  active: ['taken', '#186644'],
  unknown: ['unknown', '#647973'],
  return: ['return', '#765688'],
};
let chartCount = 0;

function arrow(edge, chartId) {
  const mode = edge.mode || (edge.returns ? 'return' : '');
  const [marker] = markers[mode];
  const path = edge.points.map(({x, y}, i) => `${i ? 'L' : 'M'}${x.toFixed(1)} ${y.toFixed(1)}`).join(' ');
  return `<g class="chart-arrow ${edge.mode}${edge.returns ? ' return' : ''}" data-from="${escape(edge.from)}" data-to="${escape(edge.to)}">
    <path d="${path}" marker-end="url(#${chartId}-${marker})"></path>
    ${edge.lines.length ? `<text x="${edge.x}" y="${edge.y - (edge.lines.length - 1) * 8}">${edge.lines.map((line, i) =>
      `<tspan x="${edge.x}" dy="${i ? 16 : 0}">${escape(line)}</tspan>`).join('')}</text>` : ''}
  </g>`;
}

function tile(node, expanded, hasRules, rulesChanged, rulesActive) {
  const rules = node.id === 'rules' && hasRules;
  const name = rules && !expanded ? 'Apply the rules' : node.name;
  const tags = [...node.tags];
  if (rules && !expanded && rulesChanged) tags.push('Contains changes');
  const position = `left:${node.x - node.width / 2}px;top:${node.y - node.height / 2}px;width:${node.width}px;height:${node.height}px`;
  return `<div class="node ${escape(node.kind)}${rules ? ' rules' : ''}${node.active || (rules && !expanded && rulesActive) ? ' active' : ''}
    ${node.changed || (rules && !expanded && rulesChanged) ? 'changed' : ''}" data-step="${escape(node.id)}" style="${position}">
    <button type="button" class="box"${node.detail ? ` title="${escape(node.detail)}"` : ''}
      ${rules ? `aria-expanded="${expanded}"` : ''}><span class="box-copy">
      <strong>${escape(name)}${rules ? ` <span aria-hidden="true">${expanded ? '−' : '+'}</span>` : ''}</strong>
      ${tags.length ? `<small>${tags.map(escape).join(' · ')}</small>` : ''}
    </span></button>
  </div>`;
}

class TomeFlowchart extends HTMLElement {
  connectedCallback() {
    if (!this.model) this.mount();
    this.resize = new ResizeObserver(() => {
      if (this.zoomMode !== 'manual') this.scale();
    });
    this.resize.observe(this.port);
  }

  disconnectedCallback() {
    this.resize?.disconnect();
  }

  mount() {
    const {chart, workedOut, ...options} = JSON.parse(this.dataset.drawing);
    delete this.dataset.drawing;
    this.model = chartModel(chart, options);
    this.byId = new Map(this.model.nodes.map(node => [node.id, node]));
    this.expanded = this.model.expandRules;
    this.chartId = 'chart-' + (++chartCount);
    this.zoomMode = 'auto';
    const sequence = this.model.sequence.map(([id, answer]) => `<li>${escape(this.byId.get(id)?.name || id)}${answer
      ? ' · ' + escape(status.get(answer) || answer) : ''}</li>`).join('');
    this.innerHTML = `
      ${workedOut && sequence ? '<p class="muted">Worked out from saved results.</p>' : ''}
      ${sequence ? `<details class="chart-path"><summary>Path taken</summary><ol>${sequence}</ol></details>` : ''}
      <div class="chart-controls controls" role="group" aria-label="Flowchart zoom">
        <button type="button" data-zoom="out" aria-label="Zoom out">−</button>
        <span class="chart-zoom-level"></span>
        <button type="button" data-zoom="in" aria-label="Zoom in">+</button>
        <button type="button" data-zoom="fit">Fit to width</button>
      </div>
      <div class="chart-scroll" tabindex="0" role="region" aria-label="Flowchart">
        ${chart.evidence ? `<p class="chart-evidence muted">${escape(chart.evidence)}</p>` : ''}
        <div class="chart-size"><div class="chart"></div></div>
      </div>
      <div class="legacy-checks" hidden></div>
      <p class="chart-detail muted" hidden></p>`;
    this.port = this.querySelector('.chart-scroll');
    this.sizer = this.querySelector('.chart-size');
    this.canvas = this.querySelector('.chart');
    this.zoomLevel = this.querySelector('.chart-zoom-level');
    this.detail = this.querySelector('.chart-detail');
    this.legacyChecks = this.querySelector('.legacy-checks');
    this.paint();
    const start = this.step(chart.start);
    if (start) this.panTo(start);
    this.addEventListener('click', event => {
      const zoom = event.target.closest('[data-zoom]')?.dataset.zoom;
      if (zoom) {
        this.zoomMode = zoom === 'fit' ? 'fit' : 'manual';
        this.scale(zoom === 'in' ? 1.25 : zoom === 'out' ? .8 : 1);
        return;
      }
      const id = event.target.closest('.box')?.closest('[data-step]')?.dataset.step;
      if (!id) return;
      if (id === 'rules' && this.model.ruleIds.size) {
        this.expanded = !this.expanded;
        this.paint();
      }
      this.focusStep(id, true);
    });
  }

  paint() {
    const {nodes, edges, width, height} = positionChart(this.model, this.expanded);
    this.width = width;
    this.height = height;
    const markerDefs = Object.values(markers).map(([id, color]) => `<marker id="${this.chartId}-${id}"
      viewBox="0 0 8 8" refX="8" refY="4" markerWidth="6" markerHeight="6" orient="auto">
      <path fill="${color}" d="M0 0 L8 4 L0 8 Z"></path></marker>`).join('');
    const {ruleIds, rulesChanged, expandRules, checks} = this.model;
    this.canvas.innerHTML = `<svg class="chart-arrows" width="${width}" height="${height}" aria-hidden="true">
      <defs>${markerDefs}</defs>${edges.map(edge => arrow(edge, this.chartId)).join('')}
      </svg>${nodes.map(node => tile(node, this.expanded, ruleIds.size, rulesChanged, expandRules)).join('')}`;
    this.legacyChecks.hidden = !this.expanded || !checks.length;
    this.legacyChecks.innerHTML = this.legacyChecks.hidden ? '' : `<h4>Rule checks</h4><ul>${checks.map(check =>
      `<li data-step="${escape(check.id)}"${this.byId.get(check.id).changed ? ' class="changed"' : ''}>
        <button class="box" type="button">${escape(check.q)}</button></li>`).join('')}</ul>`;
    this.canvas.style.width = width + 'px';
    this.canvas.style.height = height + 'px';
    this.scale();
  }

  scale(factor = 1) {
    const old = this.zoom || 1;
    const fit = Math.min(1, (this.port.clientWidth || this.width) / this.width);
    if (this.zoomMode === 'manual') this.zoom = Math.min(2.5, Math.max(.1, old * factor));
    else this.zoom = this.zoomMode === 'fit' ? fit : Math.max(.85, fit);
    this.sizer.style.width = this.width * this.zoom + 'px';
    this.sizer.style.height = this.height * this.zoom + 'px';
    this.canvas.style.transform = `scale(${this.zoom})`;
    this.zoomLevel.textContent = Math.round(this.zoom * 100) + '%';
    if (this.zoomMode === 'manual' && factor !== 1) {
      const {scrollLeft, scrollTop, clientWidth, clientHeight} = this.port;
      this.port.scrollTo((scrollLeft + clientWidth / 2) * this.zoom / old - clientWidth / 2,
        (scrollTop + clientHeight / 2) * this.zoom / old - clientHeight / 2);
    }
  }

  step(id) {
    return this.querySelector(`[data-step="${CSS.escape(id)}"]`);
  }

  panTo(node) {
    const box = node.getBoundingClientRect();
    const view = this.port.getBoundingClientRect();
    this.port.scrollBy(box.x + box.width / 2 - view.x - view.width / 2,
      box.y + box.height / 2 - view.y - view.height / 2);
  }

  focusStep(id, focus) {
    if (!this.byId.has(id)) return false;
    if (this.model.ruleIds.has(id) && !this.expanded) {
      this.expanded = true;
      this.paint();
    }
    const node = this.step(id);
    if (!node) return false;
    this.querySelector('[data-step].selected')?.classList.remove('selected');
    node.classList.add('selected');
    const detail = this.byId.get(id).detail;
    this.detail.hidden = !detail;
    this.detail.textContent = detail || '';
    if (this.canvas.contains(node)) this.panTo(node);
    if (focus) {
      const button = node.querySelector('.box');
      button.focus({preventScroll: true});
      (this.canvas.contains(node) ? this.port : button).scrollIntoView({block: 'nearest', inline: 'nearest'});
    }
    return true;
  }
}
customElements.define('tome-flowchart', TomeFlowchart);
