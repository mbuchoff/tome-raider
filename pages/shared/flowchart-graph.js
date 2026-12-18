import {Graph, layout} from './dagre.esm.js';

export const outcomes = ['pull', 'lead', 'not pulled', 'skipped'];
export const status = new Map([
  ['unknown', 'Unknown'], ['not applicable', 'Not applicable'], ['not visited', 'Not visited'],
]);

export const title = node => node.title || node.q || node.id;
const options = node => typeof node.next === 'string' ? [[null, node.next]] : Object.entries(node.next || {});

export function chartModel(chart, {path, answers, counts, changes, omitted, visits}) {
  const skip = new Set(chart.revision ? [] : omitted);
  const byId = new Map(chart.nodes.map(node => [node.id, node]));
  const resolve = id => {
    while (skip.has(id)) {
      const next = byId.get(id).next;
      id = typeof next === 'string' ? next : next.no;
    }
    return id;
  };

  const steps = chart.nodes.filter(node => !skip.has(node.id));
  const ids = path.map(id => id.split(':', 1)[0]);
  const previous = new Map();
  const sequence = visits ?? ids.map((id, i) => {
    const index = previous.get(id) || 0;
    previous.set(id, index + 1);
    const known = answers[id];
    const taken = options(byId.get(id) || {}).filter(([, target]) => resolve(target) === ids[i + 1]);
    return [id, (Array.isArray(known) ? known[index] : known) ?? (taken.length === 1 ? taken[0][0] : null)];
  });

  const states = new Map();
  for (const [id, answer] of sequence) {
    if (!states.has(id)) states.set(id, new Set());
    states.get(id).add(answer);
  }
  const active = id => [...(states.get(id) || [])].some(answer => !status.has(answer));
  const rulesIndex = steps.findIndex(step => step.id === 'rules');
  const edges = steps.flatMap((node, index) => options(node).map(([answer, raw]) => {
    const to = resolve(raw);
    const recorded = answer === null ? (visits ? active(node.id)
      : ids.some((id, i) => id === node.id && ids[i + 1] === to)) : states.get(node.id)?.has(answer);
    const count = counts[node.id]?.[answer];
    const label = answer && (answer === 'yes' ? 'Yes' : answer === 'no' ? 'No' : answer);
    let outside;
    if (to === 'rules' && rulesIndex >= 0 && index > rulesIndex) outside = 'rerun';
    if (to === 'g_decision' && node.id !== 'g_shelf_evidence') outside = 'decision';
    if (node.id === 'g_assessed' && answer !== 'initial') outside = 'resume';
    if (node.id === 'usable_shelf?' && to === 'skipped') outside = 'skip';
    return {from: node.id, to, label: label && count != null ? label + ' · ' + count : label,
      fork: answer === 'yes' || answer === 'no',
      mode: recorded ? 'active' : answer !== null && states.get(node.id)?.has('unknown') ? 'unknown' : '',
      outside, returns: outside === 'rerun'};
  }));

  const checks = (chart.checks || []).map(node => ({...node, kind: 'check', group: 'rules'}));
  const nodes = [...steps, ...outcomes.map(id => ({id, kind: 'outcome'})), ...checks];
  const ruleIds = new Set(nodes.filter(node => node.group === 'rules').map(node => node.id));
  const changed = new Set(changes.map(change => change.step));
  const rulesChanged = [...ruleIds].some(id => changed.has(id));
  const expandRules = [...ruleIds].some(id => active(id) || states.get(id)?.has('unknown'));

  return {
    nodes: nodes.map(node => {
      const total = counts[node.id]?.total ?? counts[node.id]?.kept;
      const outcome = counts.outcomes?.[node.id];
      const who = node.record === 'count'
        ? [total, 'Not recorded per book'].filter(value => value != null).join(' · ') : node.who;
      return {...node, name: title(node), active: active(node.id), changed: changed.has(node.id),
        tags: [who, node.unverified && 'Unverified', outcome == null ? null : String(outcome),
          ...[...(states.get(node.id) || [])].filter(answer => status.has(answer)).map(answer => status.get(answer))].filter(Boolean)};
    }),
    edges, checks, ruleIds, rulesChanged, expandRules, sequence,
  };
}

const MARGIN = 24;
const LABEL_HEIGHT = 16;

function labelLines(labels) {
  const lines = [];
  let current = '';
  for (const label of labels) {
    const appended = current ? current + ' / ' + label : label;
    if (current && appended.length > 23) {
      lines.push(current);
      current = label;
    } else current = appended;
  }
  if (current) lines.push(current);
  return lines;
}

function drawnEdges(edges, group) {
  const shared = new Map();
  for (const [index, edge] of edges.entries()) {
    const from = group(edge.from), to = group(edge.to);
    if (from === to) continue;
    const key = edge.fork ? index : JSON.stringify([from, to, edge.mode, edge.outside]);
    if (!shared.has(key)) shared.set(key, {...edge, from, to, labels: []});
    if (edge.label) shared.get(key).labels.push(edge.label);
  }
  return [...shared.values()].map(edge => ({...edge, lines: labelLines(edge.labels)}));
}

function tip(node, toward, diamond) {
  const dx = toward.x - node.x, dy = toward.y - node.y;
  const xRatio = Math.abs(dx) / (node.width / 2), yRatio = Math.abs(dy) / (node.height / 2);
  const factor = diamond ? xRatio + yRatio : Math.max(xRatio, yRatio);
  return {x: node.x + dx / factor, y: node.y + dy / factor};
}

export function positionChart(model, expanded) {
  const legacy = new Set(model.checks.map(check => check.id));
  const nodes = model.nodes.filter(node => !legacy.has(node.id) && (expanded || !model.ruleIds.has(node.id)));
  const kind = new Map(nodes.map(node => [node.id, node.kind]));
  const edges = drawnEdges(model.edges, id => !expanded && model.ruleIds.has(id) ? 'rules' : id);
  const graph = new Graph({multigraph: true});
  const gutter = model.edges.some(edge => edge.outside) ? 52 : MARGIN;
  graph.setGraph({rankdir: 'TB', nodesep: 18, edgesep: 12, ranksep: 38, marginx: gutter, marginy: MARGIN});
  for (const node of nodes) {
    const question = node.kind === 'question';
    graph.setNode(node.id, {width: question ? 214 : node.kind === 'outcome' ? 104 : 174,
      height: question ? 124 : node.kind === 'outcome' ? 42 : node.tags.length > 1 ? 82 : 68});
  }

  // Route reruns and shared exits around the ranks, leaving room for local Yes/No forks.
  for (const [index, edge] of edges.entries()) {
    if (edge.outside) continue;
    const width = Math.max(0, ...edge.lines.map(line => line.length * 6 + 10));
    graph.setEdge(edge.from, edge.to, {width, height: edge.lines.length * LABEL_HEIGHT,
      labelpos: 'c'}, String(index));
  }
  layout(graph);

  const {width, height} = graph.graph();
  const rails = {skip: 13, resume: 36, decision: width - 36, rerun: width - 13};
  const rowBottom = new Map();
  for (const id of graph.nodes()) {
    const {y, height} = graph.node(id);
    rowBottom.set(y, Math.max(rowBottom.get(y) || 0, y + height / 2));
  }
  const branches = new Map();
  const placed = edges.map((edge, index) => {
    const from = graph.node(edge.from), to = graph.node(edge.to);
    if (edge.outside) {
      const rail = rails[edge.outside];
      const right = rail > width / 2;
      const branch = branches.get(edge.from) || 0;
      branches.set(edge.from, branch + 1);
      const y = rowBottom.get(from.y) + 10 + branch * 7;
      const turn = {x: from.x + (right ? 22 : -22) - branch * 12, y};
      const end = {x: to.x + (right ? to.width / 2 : -to.width / 2), y: to.y};
      const resume = edge.outside === 'resume';
      return {...edge, points: [tip(from, turn, kind.get(edge.from) === 'question'), turn,
        {x: rail, y}, {x: rail, y: to.y}, end],
      x: resume ? (rail + end.x) / 2 : turn.x + (right ? 27 : -27),
      y: resume ? to.y : y + 5};
    }
    const {points, x, y} = graph.edge(edge.from, edge.to, String(index));
    points[0] = tip(from, points[1], kind.get(edge.from) === 'question');
    points[points.length - 1] = tip(to, points.at(-2), kind.get(edge.to) === 'question');
    if (edge.fork && points.length > 3) {
      const first = points[0], next = points[1];
      return {...edge, points, x: (first.x + next.x) / 2, y: (first.y + next.y) / 2};
    }
    return {...edge, points, x, y};
  });
  const drawOrder = {'': 0, unknown: 1, active: 2};
  placed.sort((a, b) => drawOrder[a.mode] - drawOrder[b.mode]);
  return {nodes: nodes.map(node => ({...node, ...graph.node(node.id)})), edges: placed,
    width, height};
}
