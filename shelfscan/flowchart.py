"""Stable spine scan identifiers and the decision paths saved with a run."""
from collections import Counter, defaultdict, deque
import json
from pathlib import Path
import re

DATA = Path(__file__).resolve().parents[1] / 'data' / 'flowcharts'
OUTCOMES = ('pull', 'lead', 'not pulled', 'skipped')
BOX = ('x0', 'y0', 'x1', 'y1')


def read(chart_id):
    if not re.fullmatch(r'[a-z0-9][a-z0-9-]*', chart_id):
        raise FileNotFoundError(chart_id)
    return json.loads((DATA / f'{chart_id}.json').read_text())


def _identity(book):
    return tuple(book.get(k) for k in ('shelf', 'pos', 'title', 'author', *BOX))


def spine_scans(photos, results):
    """Join the final assessment to each reading. Photo numbers come from the capture."""
    photo_numbers = {p['file']: i for i, p in enumerate(photos, 1)}
    scans = []
    for photo in (results or {}).get('photos', []):
        number = photo_numbers[photo['file']]
        decisions = defaultdict(deque)
        for group, outcome in (('pulls', 'pull'), ('leads', 'lead'), ('not_pulled', 'not pulled')):
            for item in photo.get(group) or []:
                for copy in (item, *(item.get('copies') or [])):
                    decisions[_identity(copy['book'])].append((outcome, copy.get('assessment') or {}, copy.get('thumb')))
        for i, reading in enumerate(photo.get('readings') or [], 1):
            matched = decisions[_identity(reading)]
            outcome, assessment, thumb = matched.popleft() if matched else ('skipped', {}, None)
            lookup = reading.get('lookup')
            scans.append(dict(id=f'{number}-{i}', photo=number, title=reading.get('title'), author=reading.get('author'),
                              lookup=lookup, shelf=reading.get('shelf'), box=[reading.get(k) for k in BOX],
                              outcome=outcome, reason=assessment.get('reason'), value=assessment.get('value'),
                              thumb=thumb, reading=reading))
    return scans


def _answer(node, scan, trace):
    record = node['record']
    if record == 'outcome':
        return scan['outcome']
    if record == 'binding_result':
        return 'hardcover' if (scan['reading'].get('binding') or {}).get('binding') == 'hardcover' else 'paperback'
    if record == 'binding':
        return 'yes' if scan['reading'].get(record) and 'binding' not in trace else 'no'
    if record == 'candidate':
        return 'yes' if scan['outcome'] in ('pull', 'lead') or any(
            scan['reading'].get(field) for field in ('foot', 'edition_check', 'printed', 'notes', 'first_photos')) else 'no'
    reading = scan['reading']
    if record in ('second', 'closeup'):
        token = 'opus' if record == 'second' else 'close-up'
        return 'yes' if token in (reading.get('source') or '').lower() else 'no'
    return 'yes' if record in reading else 'no'


def trace(scan, chart, start=None):
    nodes = {n['id']: n for n in chart['nodes']}
    path = []
    choices = []
    node_id = start or chart['start']
    while node_id not in OUTCOMES:
        if len(path) >= len(nodes) * 2:
            raise ValueError(f"cycle in {chart['id']} at {node_id}")
        node = nodes[node_id]
        edge = node['next']
        if isinstance(edge, dict):
            answer = _answer(node, scan, path)
            choices.append((node_id, answer))
            edge = edge[answer]
        path.append(node_id)
        node_id = edge
    return path + [node_id], choices


def freeze(photos, results, chart_id, *, worked_out=False):
    chart = read(chart_id)
    paths = {}
    counts = defaultdict(Counter)
    outcomes = Counter()
    for scan in spine_scans(photos, results):
        path, choices = trace(scan, chart)
        paths[scan['id']] = path
        for node, answer in choices:
            counts[node][answer] += 1
        outcomes[scan['outcome']] += 1
    return dict(counts={**counts, 'outcomes': outcomes}, spine_scans=paths, worked_out=worked_out)
