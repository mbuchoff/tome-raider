"""Re-evaluate saved spine scans with a pinned version and publish a complete replay."""
from collections import Counter
from functools import lru_cache
import hashlib
import json
import re
import secrets

from . import decision_log, flowchart, notes, reader, repo, rules, version
from .sales_data import open_sales_data
from .store import Conflict, NotFound
from .tables import decode, encode

REPLAY_JSON = ('path', 'answers', 'untested', 'omitted', 'visits')
ABOUT_JSON = ('changes', 'untested', 'inputs', 'generations')
_CURRENT = object()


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



def publications(store):
    return {key: decode(row, ABOUT_JSON) for key, _, row in store.tables.rows('compare', row_key='about')}


def released_publications(store, published=None):
    """The free replays stored under their release ids."""
    rows = store.tables.rows('compare', row_key='about') if published is None else (
        (key, 'about', row) for key, row in published.items())
    return {key: decode(row, ABOUT_JSON) if published is None else row
            for key, _, row in rows if key == row.get('version') and row.get('label')}

def paid_changes(entry, chart):
    by_id = {n['id']: n for n in chart['nodes'] if n['kind'] == 'pay'}
    current_nodes = {node['id'] for node in chart['nodes']}
    removed = {change['step'] for change in entry['changes'] if change['step'] not in current_nodes}
    if removed:
        for peer in version.entries():
            if peer['id'] == entry['id']:
                break
            for node in flowchart.read(peer['flowchart'])['nodes']:
                if node['kind'] == 'pay' and node['id'] in removed:
                    by_id.setdefault(node['id'], node)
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


def _reach(readings, category, minimum, reference, chart):
    available = {node['id'] for node in chart['nodes'] if node['kind'] == 'pay'}
    wants = []
    # Some early archived readings have no position. Evaluation only uses it to sort rejected copies.
    prepared = [dict(reading, pos=reading.get('pos', i)) for i, reading in enumerate(readings, 1)]
    pulls, leads, _, _ = rules.evaluate(prepared, category, reference, minimum, wants)
    candidates = pulls + leads
    copies = [copy['book'] for item in candidates for copy in (item, *item['copies'])]
    eligible = {'feet': reader.feet_candidates(copies), 'dates': reader.date_candidates(copies),
                'notes': [item['book'] for item in notes.candidates(candidates)],
                'edition': [book for book, _ in wants],
                'binding': rules.binding_candidates(prepared, category, reference, minimum)[:reader.BINDING_MAX]}
    reached = {step: {id(book) for book in members} for step, members in eligible.items() if step in available}
    records = {node['id']: node['record'] for node in chart['nodes']}
    return [[step for step, members in reached.items() if id(book) in members
             and not flowchart.attempted(book, records[step])
             and not (step == 'notes' and book.get('notes_tried'))] for book in prepared]


def replay_run(store, run, entry, ref, chart):
    capture = repo.load_capture(store, run['capture_id'])
    results = repo.load_results(store, run['capture_id'], run['id']) or {}
    for photo in results.get('photos') or []:
        readings = photo.get('readings') or []
        category, minimum = _settings(photo, run['settings'], ref)
        originals = flowchart.spine_scans(capture['photos'], {'photos': [photo]})
        reached = _reach(readings, category, minimum, ref, chart)
        for scan, reading, missing in zip(originals, readings, reached):
            cat = 'signed' if reading.get('from_note') == 'signed' else category(reading['shelf'])
            log = decision_log.PhotoLog()
            assessment = log.call(decision_log.assess, rules.assess, reading, cat, ref, minimum(cat), phase='replay')
            outcome = assessment['decision']
            if outcome == 'skip':
                outcome = 'skipped'
            trace, choices = flowchart.trace(dict(scan, outcome=outcome), chart, start='rules')
            if trace[-1] != outcome and 'binding' in reading:
                effective = {key: value for key, value in reading.items() if key != 'binding'}
                trace, choices = flowchart.trace(dict(scan, outcome=outcome, reading=effective), chart, start='rules')
            if trace[-1] != outcome:
                raise ValueError('Replay path does not reach its recorded outcome')
            yield scan, dict(outcome=outcome, value=assessment.get('value'), why=assessment.get('reason') or assessment.get('why'),
                             path=trace, answers=flowchart.record_answers(choices), untested=missing,
                             visits=log.routes[id(reading)] + [['final', outcome], [outcome, None]])


def build(store, entry, *, verify_own=False):
    chart = flowchart.read(entry['flowchart'])
    ref = open_sales_data(store, entry)
    marked = {key.split('_', 1)[0] for _, key, _ in store.tables.rows('marks', 'mark')}
    rows = {}
    checked = Counter()
    for run in repo.all_runs(store):
        if run['status'] in ('queued', 'running', 'paused', 'deferred'):
            continue
        own = run['version'] == entry['id']
        if run['capture_id'] not in marked and not own:
            continue
        if run['status'] == 'done' and (not store.exists(repo.results_key(run['capture_id'], run['id']))
                                        or not store.exists(repo.paths_key(run['capture_id'], run['id']))):
            raise ValueError(f"Finished Run {run['id']} is missing saved results or paths")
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


def digest(data):
    return hashlib.sha256(json.dumps(data, sort_keys=True, separators=(',', ':')).encode()).hexdigest()


def source_signature(store):
    marked = {key.split('_', 1)[0] for _, key, _ in store.tables.rows('marks', 'mark')}
    eligible = [(run['id'], run['capture_id'], run['finished'], run['status'])
                for run in repo.all_runs(store) if run['capture_id'] in marked and repo.readable(run)]
    return digest([sorted(marked), sorted(eligible)])


def coverage(rows):
    return dict(count=len(rows), digest=digest(sorted(rows)))


def verify_published_drawings(store):
    entries = {entry['id']: entry for entry in version.entries()}
    for partition, _, raw in store.tables.rows('compare', row_key='about'):
        if raw.get('candidate') or partition.startswith('rerun:') or partition not in entries:
            continue
        entry = entries[partition]
        pinned = decode(raw, ABOUT_JSON).get('inputs')
        if pinned and (entry['flowchart'] != raw.get('flowchart') or pinned.get('chart') != version.chart_digest(entry)):
            raise Conflict(f'Published flowchart for {partition} has changed')


def publication(store, partition):
    try:
        return store.tables.read('compare', partition, 'about')
    except NotFound:
        return {}, None


def _check_publication(store, key, branch, previous, inputs, candidate_history, selected_candidate):
    ids = tuple(entry['id'] for entry in version.entries())
    if branch and (not candidate_history or ids not in (candidate_history, (*candidate_history, key))):
        raise Conflict('The candidate Version needs its validated release history')
    if not branch and candidate_history is not None:
        raise Conflict('Candidate history requires a candidate branch')
    if branch and selected_candidate:
        raise Conflict('A selected candidate can only be used for a release')
    releases = set(candidate_history if branch else ids)
    active = {partition: decode(row, ABOUT_JSON)
              for partition, _, row in store.tables.rows('compare', row_key='about')
              if row.get('version') == key}
    if branch:
        if previous and previous['version'] != key:
            raise Conflict('A new try must keep the candidate Version id')
        own = candidate_key(branch)
        # A reservation made while releasing this candidate cannot displace its publication.
        reserved = any(row['version'] == key for _, _, row in store.tables.rows('compare', 'labels'))
        if key in releases or key in active or (reserved and own not in active):
            raise Conflict('The candidate Version id belongs to a release')
        if any(partition.startswith('candidate:') and partition != own for partition in active):
            raise Conflict('The Version id belongs to a different candidate')
    else:
        allowed = candidate_key(selected_candidate) if selected_candidate else None
        for partition, row in active.items():
            if partition.startswith('candidate:') and (partition != allowed or inputs is None or row.get('inputs') != inputs):
                raise Conflict('The release Version id belongs to a candidate with different selection or inputs')


def publish(store, entry, rows, *, branch=None, by='replay tool', inputs=None, expected=_CURRENT,
            cutover=None, source=None, started_from=None, candidate_history=None, selected_candidate=None):
    if not version.valid_id(entry['id']):
        raise ValueError('Unsupported or reserved Version ID')
    partition = candidate_key(branch) if branch else entry['id']
    with (store.mutate(scope='replay-publication', maintenance=True),
          store.mutate(scope='publish:' + partition, maintenance=True) as publisher):
        _clean_retired(store, partition, publisher)
        chart = flowchart.read(entry['flowchart'])
        presentation = flowchart.presentation(entry)
        previous, etag = publication(store, partition)
        _check_publication(store, entry['id'], branch, previous, inputs, candidate_history, selected_candidate)
        if branch and started_from is not None and started_from not in candidate_history:
            raise Conflict('The candidate must start from a release in its validated history')
        if expected is not _CURRENT and expected != etag:
            raise Conflict('The replay changed after this publication was prepared')
        if not branch and previous.get('inputs') and decode(previous, ABOUT_JSON)['inputs'] != inputs:
            raise Conflict(f'Published version {partition} has different effective inputs')
        if not branch and previous:
            if previous['flowchart'] != entry['flowchart']:
                raise Conflict(f'Published version {partition} has a different flowchart')
            if version.sales_data_id(previous) != version.sales_data_id(entry):
                raise Conflict(f'Published version {partition} has different Sales data')
        made = repo.now_iso('microseconds').replace(':', '') + '-' + secrets.token_hex(4)
        fields = dict(version=entry['id'], candidate=branch, commit=(version.baseline() or {}).get('sha'),
                      made=made, by=by, flowchart=entry['flowchart'], sales_data=version.sales_data_id(entry),
                      fingerprint=entry['fingerprint'], inputs=inputs, cutover=cutover, row_count=len(rows),
                      changes=entry['changes'], untested=paid_changes(entry, chart))
        if branch:
            fields['drawing'] = f'compare/{partition}/{made}/flowchart.json'
            fields['flowchart'] = presentation['flowchart']
            fields['started_from'] = started_from
        schedule_cleanup(store, partition, made, (f'{made}_',), drawing=fields.get('drawing'))
        if branch:
            store.put_json(fields['drawing'], flowchart.read(presentation['flowchart']), if_none_match=True)
        if not branch:
            fields['label'] = previous.get('label') or reserve_label(store, entry)
        store.tables.write_batch('compare', partition, [(f'{made}_{key}', encode(row, REPLAY_JSON)) for key, row in rows.items()])
        with store.mutate(maintenance=True) as writer:
            if source is not None and source != source_signature(store):
                raise Conflict('The marked Captures or their eligible Runs changed during replay')
            if previous.get('made'):
                schedule_cleanup(store, partition, previous['made'], (f"{previous['made']}_",),
                                 drawing=previous.get('drawing'))
            publisher()
            writer()
            store.tables.put('compare', partition, 'about', encode(fields, ABOUT_JSON), create=etag is None, match=etag)
        _clean_retired(store, partition, publisher)
        return fields


def schedule_cleanup(store, partition, made, prefixes, *, drawing=None, artifacts=()):
    key = digest([partition, made])
    inventory = dict(prefixes=prefixes, drawing=drawing, artifacts=artifacts)
    manifest = f'reclamation/{key}.json'
    store.put_json(manifest, inventory)
    cleanup = dict(partition=partition, made=made, manifest=manifest, digest=digest(inventory))
    store.tables.put('compare', 'reclamation', key, encode(cleanup))


def _clean_retired(store, partition, guard):
    for _, key, cleanup in list(store.tables.rows('compare', 'reclamation', field=('partition', partition))):
        current, _ = publication(store, partition)
        if current.get('made') == cleanup['made']:
            continue
        guard()
        manifest = cleanup.get('manifest')
        if not cleanup.get('reclaimed'):
            if manifest:
                inventory = store.get_json(manifest)[0]
                if digest(inventory) != cleanup['digest']:
                    raise Conflict('The replay cleanup inventory has changed')
            else:
                inventory = dict(prefixes=json.loads(cleanup['prefixes']), drawing=cleanup.get('drawing'),
                                 artifacts=json.loads(cleanup['artifacts']))
            for prefix in inventory['prefixes']:
                keys = [row for _, row, _ in store.tables.rows('compare', partition, prefix=prefix)]
                store.tables.delete_batch('compare', partition, keys)
            if inventory['drawing']:
                store.delete(inventory['drawing'])
            for prefix in inventory['artifacts']:
                store.delete_prefix(prefix)
            if manifest:
                store.tables.put('compare', 'reclamation', key, dict(cleanup, reclaimed=True))
        if manifest:
            store.delete(manifest)
        store.tables.delete('compare', 'reclamation', key)


def reserve_label(store, entry):
    # The label itself is the unique row key, so concurrent publishers cannot reserve the same label.
    while True:
        recorded = {fields['version']: label for _, label, fields in store.tables.rows('compare', 'labels')}
        if entry['id'] in recorded:
            return recorded[entry['id']]
        existing = version.entries()
        used = {r['version'] for r in repo.all_runs(store)}
        selected = version.labels(existing, recorded, used, published={entry['id']})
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


def read(store, partition, *, draw=False):
    while True:
        first = about(store, partition)
        if first is None:
            return {}, {}
        rows = _rows(store, partition, first['made'])
        if draw and first.get('drawing'):
            try:
                drawing = store.get_json(first['drawing'])[0]
            except NotFound:
                if about(store, partition) != first:
                    continue
                raise
        else:
            drawing = None
        if about(store, partition) == first:
            return (dict(first, chart=drawing) if drawing else first), rows
