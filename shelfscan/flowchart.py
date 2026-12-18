"""Stable spine scan identifiers and the decision paths saved with a run."""
from collections import Counter, defaultdict, deque
import json
from pathlib import Path
import re

DATA = Path(__file__).resolve().parents[1] / 'data' / 'flowcharts'
OUTCOMES = ('pull', 'lead', 'not pulled', 'skipped')
BOX = ('x0', 'y0', 'x1', 'y1')
EDITION_COMPARISONS = ('edition_check', 'first_photos')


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
            for n, item in enumerate(photo.get(group) or [], 1):
                for copy in (item, *(item.get('copies') or [])):
                    decisions[_identity(copy['book'])].append((outcome, copy.get('assessment') or {}, copy.get('thumb'), f'{number}:{group}:{n}'))
        for i, reading in enumerate(photo.get('readings') or [], 1):
            matched = decisions[_identity(reading)]
            outcome, assessment, thumb, group = matched.popleft() if matched else ('skipped', {}, None, None)
            lookup = reading.get('lookup')
            scans.append(dict(id=f'{number}-{i}', photo=number, title=reading.get('title'), author=reading.get('author'),
                              lookup=lookup, shelf=reading.get('shelf'), box=[reading.get(k) for k in BOX],
                              outcome=outcome, reason=assessment.get('reason'), value=assessment.get('value'),
                              thumb=thumb, group=group, reading=reading))
    return scans


def attempted(reading, record):
    if record == 'from_note':
        origin = (reading.get('publisher_hint') or {}).get('from', '')
        return bool(reading.get('from_note')) or origin.startswith("the scan's note")
    if record in EDITION_COMPARISONS:
        attempt = reading.get('edition_attempts', {}).get(record)
        return attempt['attempted'] if attempt is not None else record in reading
    if 'attempted' in reading and record in ('second', 'closeup', 'foot', 'printed', 'notes'):
        return record in reading['attempted']
    if record in ('second', 'closeup'):
        token = 'second read' if record == 'second' else 'close-up'
        return token in (reading.get('source') or '').lower()
    return record in reading


def _answer(node, scan, trace):
    record = node['record']
    reading = scan['reading']
    if record == 'outcome':
        return scan['outcome']
    if record == 'binding_result':
        return (reading.get('binding') or {}).get('binding') or 'no answer'
    if record == 'binding':
        return 'yes' if record in reading and 'binding' not in trace else 'no'
    if record == 'candidate':
        candidate = scan['outcome'] in ('pull', 'lead') or any(
            reading.get(field) or field in reading.get('attempted', []) for field in ('foot', 'printed', 'notes')
        ) or any(attempted(reading, field) for field in EDITION_COMPARISONS
                 if field in reading.get('edition_attempts', {}) or reading.get(field))
        return 'yes' if candidate else 'no'
    return 'yes' if attempted(reading, record) else 'no'


def record_answers(choices):
    answers = defaultdict(list)
    for step, answer in choices:
        answers[step].append(answer)
    return {step: visits[0] if len(visits) == 1 else visits for step, visits in answers.items()}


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


def without_nodes(chart, omitted):
    if not omitted:
        return chart
    # A card-only box was added within one version. Preserve its early runs without copying the drawing.
    nodes = {node['id']: node for node in chart['nodes']}

    def target(key):
        while key in omitted:
            edge = nodes[key]['next']
            key = edge['no'] if isinstance(edge, dict) else edge
        return key

    return dict(chart, nodes=[
        dict(node, next={answer: target(key) for answer, key in node['next'].items()}
             if isinstance(node['next'], dict) else target(node['next']))
        for node in chart['nodes'] if node['id'] not in omitted
    ])


def freeze(photos, results, chart_id, *, worked_out=False, omitted=(), collections=None):
    chart = without_nodes(read(chart_id), omitted)
    paths, answers = {}, {}
    counts = defaultdict(Counter)
    outcomes = Counter()
    for scan in spine_scans(photos, results):
        path, choices = trace(scan, chart)
        paths[scan['id']] = path
        if not worked_out:
            answers[scan['id']] = record_answers(choices)
        for node, answer in choices:
            counts[node][answer] += 1
        outcomes[scan['outcome']] += 1
    photo_results = (results or {}).get('photos', [])
    counts['shelves']['total'] = sum(len(photo.get('shelves') or []) for photo in photo_results)
    counts['dedupe']['kept'] = len(paths)
    reasons = _skipped_reasons(photos, photo_results, chart, collections)
    return dict(counts={**counts, 'outcomes': outcomes}, spine_scans=paths, worked_out=worked_out,
                skipped_reasons=reasons, **({'answers': answers} if answers else {}), **({'omitted': list(omitted)} if omitted else {}))


def _skipped_reasons(photos, photo_results, chart, collections):
    """Use a photo's skipped explanations only when the reconstructed totals agree."""
    from .rules import unreadable

    collection_check = any(check['id'] == 'g_collection' for check in chart.get('checks', []))
    reasons = {}
    for photo in photo_results:
        expected = +Counter(photo.get('skipped') or {})
        if not expected:
            continue
        photo_reasons = {}
        for scan in spine_scans(photos, {'photos': [photo]}):
            if scan['outcome'] != 'skipped':
                continue
            reading = scan['reading']
            if unreadable(reading):
                reason = 'unreadable'
            elif (reading.get('format') or '').lower() == 'paperback':
                reason = 'paperback not on the whitelist'
            elif collection_check and collections and collections.kind(reading)[0]:
                reason = 'collection or anthology not on the whitelist'
            else:
                reason = 'no signal'
            photo_reasons[scan['id']] = reason
        if Counter(photo_reasons.values()) == expected:
            reasons.update(photo_reasons)
    return reasons
