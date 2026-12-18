"""Stable spine scan identifiers and the decision paths saved with a run."""
from collections import Counter, defaultdict, deque
from functools import lru_cache
import json
from pathlib import Path
import re

DATA = Path(__file__).resolve().parents[1] / 'data' / 'flowcharts'
OUTCOMES = ('pull', 'lead', 'not pulled', 'skipped')
BOX = ('x0', 'y0', 'x1', 'y1')
EDITION_COMPARISONS = ('edition_check', 'first_photos')


@lru_cache(maxsize=32)
def read(chart_id):
    if not re.fullmatch(r'[a-z0-9][a-z0-9-]*', chart_id):
        raise FileNotFoundError(chart_id)
    return json.loads((DATA / f'{chart_id}.json').read_text())


@lru_cache(maxsize=1)
def revisions():
    return json.loads((DATA.parent / 'flowchart-revisions.json').read_text())


def presentation(entry, commit=None):
    revision = revisions().get(entry['id'])
    if revision is None:
        return entry
    chart = revision.get('baseline_flowcharts', {}).get(commit, revision['flowchart'])
    return dict(entry, flowchart=chart)


def display_route(scan, photo, chart, omitted=()):
    """Only use unconditional visits, recorded answers and the saved outcome."""
    reading = scan['reading']
    not_visited = set()
    source = (reading.get('source') or '').lower()
    known = {step: None for step in ('shelves', 'read', 'dedupe', 'dedupe_after')}
    if source:
        known['usable_shelf?'] = 'yes'
        if 'second read' in source:
            known.update({'second?': 'yes', 'second': None, 'second_add?': 'yes'})
        if 'close-up' in source:
            known.update({'closeup?': 'yes', 'closeup': 'accepted'})
    shelves = {s['shelf']: s for s in photo.get('shelves', [])}
    shelf = shelves.get(reading.get('shelf'), {})
    if 'second_read' in photo and ('category' in shelf or not photo['second_read']):
        known['second?'] = 'yes' if photo['second_read'] and shelf['category'] in ('rare', 'extreme', 'signed') else 'no'
        if known['second?'] == 'yes':
            known['second'] = None
        else:
            not_visited.add('second')
    if 'note' in photo:
        known['note?'] = 'yes' if (photo['note'] or '').strip() else 'no'
        if known['note?'] == 'no':
            not_visited.add('note')
    if reading.get('from_note'):
        known.update({'note?': 'yes', 'note': reading['from_note']})
    hint = reading.get('publisher_hint') or {}
    origin = hint.get('from') or ''
    if origin == "the scan's note":
        known.update({'note?': 'yes', 'note': 'publisher'})
    elif origin == 'the shelf setting' or origin.startswith("the shelf's sign"):
        known['publisher'] = 'shelf setting' if origin == 'the shelf setting' else 'shelf sign'
    lookup = reading.get('lookup')
    if lookup:
        known['catalog?'] = 'yes'
        if lookup.get('source') == 'another copy on this photo':
            known['catalog_copy?'] = 'yes'
            not_visited.update(('catalog_sales?', 'catalog', 'catalog_ia'))
        elif lookup.get('source') in ('Open Library', 'Internet Archive') or lookup.get('tried'):
            known.update({'catalog_copy?': 'no', 'catalog_sales?': 'no'})
            if lookup.get('source') == 'Open Library':
                known['catalog'] = 'yes'
                not_visited.add('catalog_ia')
            elif lookup.get('source') == 'Internet Archive':
                known['catalog_ia'] = 'yes'
            else:
                known.update({'catalog': 'no', 'catalog_ia': 'no'})
    if 'foot' in reading:
        known.update({'candidate?': 'yes', 'feet?': 'yes', 'feet': 'answer', 'feet_rerun?': 'yes'})
    if 'binding' in reading:
        answer = (reading['binding'] or {}).get('binding') or 'no answer'
        known.update({'binding?': 'yes', 'binding': answer})
        if answer == 'hardcover':
            known['binding_rerun?'] = 'yes'
    comparison = reading.get('edition_check')
    if comparison is not None:
        known.update({'edition?': 'yes', 'edition_rerun?': 'yes'})
        if comparison.get('compared'):
            known['edition_photos?'] = 'yes'
            known['edition'] = 'matched' if comparison.get('matched') else 'no match'
        else:
            known['edition_photos?'] = 'no'
    if 'printed' in reading:
        known.update({'dates?': 'yes', 'dates': 'date range' if reading['printed'] else 'no date'})
        if reading['printed']:
            known['dates_rerun?'] = 'yes'
    if reading.get('notes') or scan.get('assessment_notes'):
        known.update({'notes?': 'yes', 'notes': 'answer'})
    elif reading.get('notes_tried'):
        known['notes?'] = 'yes'
    if 'first_photos' in reading:
        known['firsts?'] = 'yes'
        known['firsts'] = 'comparison saved' if reading['first_photos'].get('compared') else 'no photos'
    known.update({'final': scan['outcome']})
    # A kept comparable can establish that the final title lookup used the wider pool.
    if scan.get('basis') == 'sales of this title' and any(
            sale.get('file') == 'specialty_genres.csv' for sale in scan.get('comps', ())):
        known.update({'g_main_match?': 'no', 'g_title_retry': None})
    def answer(step):
        if step in omitted:
            return 'not applicable'
        return known.get(step, 'not visited' if step in not_visited else 'unknown')

    return [[node['id'], answer(node['id'])]
            for node in chart['nodes']] + [[scan['outcome'], None]]


def present(run, scan, photo, paths):
    from . import version

    entry = version.entry(run['version'])
    commit = run.get('commit')
    chart = read(presentation(entry, commit)['flowchart'])
    visits = paths.get('visits', {}).get(scan['id'])
    if visits is None:
        baseline_omissions = revisions().get(entry['id'], {}).get('baseline_omissions', {})
        omitted = set(paths.get('omitted') or ()) | set(baseline_omissions.get(commit, ()))
        visits = display_route(scan, photo, chart, omitted)
    return chart, visits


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
                              thumb=thumb, group=group, reading=reading, basis=assessment.get('basis'),
                              comps=assessment.get('comps') or (), assessment_notes=bool(assessment.get('notes'))))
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
    paths, answers, visits = {}, {}, {}
    counts = defaultdict(Counter)
    outcomes = Counter()
    photo_results = (results or {}).get('photos', [])
    numbers = {photo['file']: i for i, photo in enumerate(photos, 1)}
    recorded = {f"{numbers[photo['file']]}-{i}": route
                for photo in photo_results for i, route in enumerate(photo.get('decision_visits', []), 1)}
    for scan in spine_scans(photos, results):
        path, choices = trace(scan, chart)
        paths[scan['id']] = path
        if scan['id'] in recorded:
            outcome = scan['outcome']
            visits[scan['id']] = recorded[scan['id']] + [['final', outcome], [outcome, None]]
        if not worked_out:
            answers[scan['id']] = record_answers(choices)
        for node, answer in choices:
            counts[node][answer] += 1
        outcomes[scan['outcome']] += 1
    counts['shelves']['total'] = sum(len(photo.get('shelves') or []) for photo in photo_results)
    counts['dedupe']['kept'] = len(paths)
    reasons = _skipped_reasons(photos, photo_results, chart, collections)
    return dict(counts={**counts, 'outcomes': outcomes}, spine_scans=paths, worked_out=worked_out,
                skipped_reasons=reasons, **({'answers': answers} if answers else {}),
                **({'omitted': list(omitted)} if omitted else {}), **({'visits': visits} if visits else {}))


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
