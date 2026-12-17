"""Re-evaluate saved spine scans with a pinned version and publish a complete replay."""
from collections import Counter
from functools import lru_cache
import re
import secrets

from . import flowchart, repo, rules, version
from .reference import open_reference
from .store import Conflict, NotFound
from .tables import decode, encode

REPLAY_JSON = ('path', 'untested')
ABOUT_JSON = ('changes', 'untested')


def candidate_key(branch):
    if not re.fullmatch(r'[a-zA-Z0-9][a-zA-Z0-9._/-]{0,160}', branch) or '..' in branch:
        raise ValueError('Invalid candidate branch name')
    return 'candidate:' + branch.replace('/', '~')


def about(store, partition):
    try:
        row = store.tables.get('compare', partition, 'about')
    except NotFound:
        return None
    return decode(row, ABOUT_JSON)


def paid_changes(entry, chart):
    by_id = {n['id']: n for n in chart['nodes'] if n['kind'] == 'pay'}
    return list(dict.fromkeys(change['step'] for change in entry['changes']
                              if change['step'] in by_id and change['type'] != 'card'))


def _settings(photo, settings, reference):
    by_shelf = {shelf['shelf']: shelf for shelf in photo.get('shelves', [])}
    overrides = settings.get('overrides') or {}
    default_category = settings.get('category') or photo['category']

    def category(shelf):
        return by_shelf.get(shelf, {}).get('category') or overrides.get(str(shelf), default_category)

    def minimum(cat):
        return settings.get('minimum') or reference.rules['minimum_value'][cat]

    return category, minimum


def _reach(reading, assessment, chart, binding):
    available = {node['id']: node for node in chart['nodes'] if node['kind'] == 'pay'}
    if assessment.get('decision') in ('pull', 'lead'):
        reached = {'notes'}
        if 'flat' not in (reading.get('marks') or '').lower():
            reached.update(('feet', 'dates'))
        if assessment.get('edition_candidates'):
            reached.add('edition')
    else:
        reached = set()
    if binding:
        reached.add('binding')
    return [id_ for id_, node in available.items()
            if id_ in reached and node['record'] not in reading and (id_ != 'notes' or not reading.get('notes_tried'))]


def replay_run(store, run, entry, ref, chart):
    capture = repo.load_capture(store, run['capture_id'])
    results = repo.load_results(store, run['capture_id'], run['id']) or {}
    for photo in results.get('photos') or []:
        readings = photo.get('readings') or []
        category, minimum = _settings(photo, run['settings'], ref)
        originals = flowchart.spine_scans(capture['photos'], {'photos': [photo]})
        available = {node['id'] for node in chart['nodes']}
        binding = {id(b) for b in rules.binding_candidates(readings, category, ref, minimum)} if 'binding' in available else set()
        for scan, reading in zip(originals, readings):
            cat = 'signed' if reading.get('from_note') == 'signed' else category(reading['shelf'])
            assessment = rules.assess(reading, cat, ref, minimum(cat))
            outcome = assessment['decision']
            if outcome == 'skip':
                outcome = 'skipped'
            trace, _ = flowchart.trace(dict(scan, outcome=outcome), chart, start='rules')
            missing = _reach(reading, assessment, chart, id(reading) in binding)
            yield scan, dict(outcome=outcome, value=assessment.get('value'), why=assessment.get('reason') or assessment.get('why'),
                             path=trace, untested=missing)


def build(store, entry, *, verify_own=False):
    chart = flowchart.read(entry['flowchart'])
    ref = open_reference(store, entry)
    marked = {key.split('_', 1)[0] for _, key, _ in store.tables.rows('marks', 'mark')}
    rows = {}
    checked = Counter()
    for run in repo.all_runs(store):
        if run['status'] in ('queued', 'running'):
            continue
        own = run['version'] == entry['id']
        if run['capture_id'] not in marked and not (own and verify_own):
            continue
        if own:
            checked['runs'] += 1
        for scan, row in replay_run(store, run, entry, ref, chart):
            if own:
                checked['spines'] += 1
                # Skipped spines lack a stored assessed value.
                if row['outcome'] != scan['outcome'] or (scan['outcome'] != 'skipped' and row['value'] != scan['value']):
                    checked['differences'] += 1
            if run['capture_id'] in marked:
                rows[f"{run['id']}_{scan['id']}"] = row
    if checked['differences'] or (verify_own and not checked['spines']):
        raise ValueError(f"Replay does not reproduce its own stored runs: {dict(checked)}")
    return rows, checked


def publish(store, entry, rows, *, branch=None, by='replay tool'):
    partition = candidate_key(branch) if branch else entry['id']
    chart = flowchart.read(entry['flowchart'])
    try:
        previous, etag = store.tables.read('compare', partition, 'about')
    except NotFound:
        previous, etag = {}, None
    for name in ('fingerprint', 'flowchart', 'reference'):
        if not branch and previous.get(name, entry[name]) != entry[name]:
            raise Conflict(f'Published version {partition} has a different {name}')
    made = repo.now_iso('microseconds').replace(':', '') + '-' + secrets.token_hex(4)
    # Azure keys allow UTC offsets and underscores; generation prefixes never include underscores.
    fields = dict(version=entry['id'], candidate=branch, commit=((version.baseline() or {}).get('sha') or '')[:7],
                  made=made, by=by, flowchart=entry['flowchart'], reference=entry['reference'],
                  fingerprint=entry['fingerprint'], changes=entry['changes'], untested=paid_changes(entry, chart))
    if branch:
        fields['drawing'] = f'compare/{partition}/{made}/flowchart.json'
        store.put_json(fields['drawing'], chart, if_none_match=True)
    if not branch:
        fields['label'] = previous.get('label') or reserve_label(store, entry)
    store.tables.write_batch('compare', partition, [(f'{made}_{key}', encode(row, REPLAY_JSON)) for key, row in rows.items()])
    store.tables.put('compare', partition, 'about', encode(fields, ABOUT_JSON), create=etag is None, match=etag)
    old = previous.get('made')
    if old:
        for _, key, _ in list(store.tables.rows('compare', partition, prefix=f'{old}_')):
            store.tables.delete('compare', partition, key)
        if previous.get('drawing'):
            store.delete(previous['drawing'])
    return fields


def reserve_label(store, entry):
    # The label itself is the unique row key, so concurrent publishers cannot reserve the same label.
    while True:
        recorded = {fields['version']: label for _, label, fields in store.tables.rows('compare', 'labels')}
        if entry['id'] in recorded:
            return recorded[entry['id']]
        existing = version.entries()
        used = {r['version'] for r in repo.all_runs(store)}
        selected = version.labels(existing, recorded, used | {entry['id']})
        label = selected[entry['id']]
        try:
            store.tables.put('compare', 'labels', label, {'version': entry['id']}, create=True)
            return label
        except Conflict:
            continue


@lru_cache(maxsize=5)
def _rows(store, partition, made):
    return {key.split('_', 1)[1]: decode(row, REPLAY_JSON)
            for _, key, row in store.tables.rows('compare', partition, prefix=f'{made}_')}


def read(store, partition):
    while True:
        first = about(store, partition)
        if first is None:
            return {}, {}
        rows = _rows(store, partition, first['made'])
        if about(store, partition) == first:
            return first, rows
