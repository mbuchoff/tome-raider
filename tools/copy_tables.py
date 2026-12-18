"""Copy legacy metadata, paths and reference sets into a paired blob and table store."""
import argparse
from collections import Counter
import hashlib
import json
from pathlib import Path
import os

from shelfscan import books, flowchart, refsets, repo, replay, version
from shelfscan.anthologies import Collections
from shelfscan.refdata import DATA
from shelfscan.store import BlobStore, Conflict, LocalStore, NotFound, open_store

CUTOVER = 'migration/table-switch.json'
FINAL_COPY = 'migration/final-copy.json'
BASE_SALES = ('sales_report.xlsx', 'master_list_2022.xlsx')
EXTRA_SALES = ('first_editions.xlsx', 'easton_franklin.xlsx', 'special_editions.csv',
               'specialty_genres.csv', 'paperback_bookclub.csv')
REFERENCE_NAMES = (
    '2026-10-22-sales-master', '2026-10-28-first-editions-easton', '2026-10-29-special-editions',
    '2026-10-29-specialty-genres', '2026-10-29-paperback-bookclub', '2026-11-08-new-first-editions',
)


def _json(store, key, default=None):
    try:
        return store.get_json(key)[0]
    except NotFound:
        return default


def _legacy_captures(source):
    for cid in source.children('captures'):
        cap = _json(source, repo.capture_key(cid)) if repo.valid_id(cid) else None
        if cap:
            yield cid, cap


def _legacy_inventory(source):
    captures, runs, marks = {}, {}, {}
    for cid, capture in _legacy_captures(source):
        captures[cid] = capture
        for photo in capture['photos']:
            if not photo.get('sha256'):
                photo['sha256'] = repo.fingerprint([repo.get_photo(source, cid, photo['file'])])[0]
        for rid in source.children(f'captures/{cid}/runs'):
            old = _json(source, repo.run_key(cid, rid))
            if not old:
                continue
            if rid in runs:
                raise ValueError(f'Legacy Run {rid} belongs to two Captures')
            runs[rid] = dict(capture=cid, run=old)
        for book, mark in (_json(source, repo.marks_key(cid), {}) or {}).items():
            choice = mark.get('verdict')
            note = mark.get('note') or ''
            if choice in ('worth', 'should', 'not') or note:
                marks[f'{cid}_{book}'] = {k: mark[k] for k in ('run_id', 'book', 'at')} | dict(verdict=choice, note=note)
    stars = {rid: {'at': star['at']} for rid, star in _json(source, repo.STARS_KEY, {}).items()}
    return dict(captures=captures, runs=runs, marks=marks, stars=stars)


def _table_star_snapshot(target):
    return {rid: star for _, rid, star in target.tables.rows('stars', 'run')}


def _table_mark_snapshot(target):
    return {f'{cid}_{book}': row for (cid, book), row in books.feedback(target).items() if row.get('mark')}


def snapshot(source, target=None):
    target = target or source
    target.tables.verify()
    inventory = _legacy_inventory(source)
    for rid, record in inventory['runs'].items():
        result = _json(source, repo.results_key(record['capture'], rid), {})
        record['results'] = _digest(result)
    return dict(inventory, source=source.identity, target=target.identity, at=repo.now_iso('microseconds'),
                table_marks=_table_mark_snapshot(target), table_stars=_table_star_snapshot(target))


def _digest(data):
    return hashlib.sha256(json.dumps(data, sort_keys=True, separators=(',', ':')).encode()).hexdigest()


def _copy_files(source, target, prefix, destination=None, *, immutable=False):
    if source.identity == target.identity and (destination is None or destination == prefix):
        return
    for key in source.list(prefix):
        if key.endswith(('/run.json', '/capture.json', '/marks.json', '/paths.json')):
            continue
        out = (destination or prefix) + key[len(prefix):]
        data = source.get_bytes(key)
        if target.exists(out):
            if target.get_bytes(out) == data:
                continue
            if immutable:
                raise Conflict(f'Reference already exists with different bytes: {out}')
        target.put_bytes(out, data)


def _legacy_book(mark, photos, results):
    anchor = mark['book']
    result_photos = results.get('photos') or []
    try:
        ordinal = int(anchor['photo'])
        if ordinal < 1:
            raise IndexError
        filename = result_photos[ordinal - 1]['file']
        slot = next(i for i, photo in enumerate(photos, 1) if photo['file'] == filename)
    except (KeyError, IndexError, StopIteration, TypeError, ValueError) as exc:
        raise ValueError(f"Legacy mark does not identify a saved photo in {mark['run_id']}") from exc
    matches = [s for s in flowchart.spine_scans(photos, results) if s['photo'] == slot
               and all(s['reading'].get(field) == anchor.get(field) for field in ('shelf', 'x0', 'x1', 'y0', 'y1'))]
    exact = [s for s in matches if (s['title'] or '') == (anchor.get('title') or '') and
             (s['author'] or '') == (anchor.get('author') or '')]
    choices = exact or matches
    if len(choices) != 1:
        raise ValueError(f"legacy mark does not identify one spine scan in {mark['run_id']}")
    return choices[0]['id']


def _references(target, cache):
    for key, extras in zip(REFERENCE_NAMES, (0, 2, 3, 4, 5, 5)):
        filenames = list(BASE_SALES + EXTRA_SALES[:extras])
        if key == REFERENCE_NAMES[-1]:
            filenames[2] = 'first_editions_2026-11-08.xlsx'
        files = [(name, 'supplementary' if name == 'specialty_genres.csv' else 'sales') for name in filenames]
        refsets.write(target, key, [*files, ('collections.json', 'catalogue')], cache, data_dir=DATA)


def _placed_id(target, cid, rid, sid, default):
    run = repo.load_run(target, cid, rid)
    placed, _ = books.placed(target, run)
    return next((book for book, scan_id in placed.items() if scan_id == sid), default)


def _write_mark(target, cid, book, row, rid, sid):
    target.tables.put('books', cid, book, {'run_id': rid, 'spine_scan': sid})
    target.tables.put('marks', 'mark', f'{cid}_{book}', row)


def _json_table(store, name, partition, row):
    try:
        return store.tables.get(name, partition, row)
    except NotFound:
        return None


def _delete_mark(target, cid, book):
    key = f'{cid}_{book}'
    target.tables.delete('marks', 'mark', key)
    if _json_table(target, 'stars', 'book', key) is None:
        target.tables.delete('books', cid, book)


def _matches_snapshot(target, cid, book, previous):
    key = f'{cid}_{book}'
    row = _json_table(target, 'marks', 'mark', key)
    expected = previous['table_marks'].get(key, {})
    anchor = _json_table(target, 'books', cid, book) or {}
    return row == expected.get('mark') and (not row or all(anchor.get(k) == expected.get(k)
                                                           for k in ('run_id', 'spine_scan')))


def copy(source, target, cache, *, previous=None, references=True, final=False):
    rolling = previous is not None
    target.tables.verify()
    if rolling and (previous.get('source'), previous.get('target')) != (source.identity, target.identity):
        raise ValueError('The rollback inventory belongs to different storage')
    if not rolling and target.exists(CUTOVER):
        raise ValueError('The store has switched to tables. A full legacy copy would overwrite newer feedback.')
    src = _legacy_inventory(source)
    entries = version.entries()
    versions = {entry['id']: entry for entry in entries}
    active = [rid for rid, fields in src['runs'].items() if fields['run'].get('status') in ('queued', 'running')]
    if final and active:
        raise ValueError(f'Legacy writers must be paused and drained. Active Runs: {", ".join(active)}')
    catalogue = Collections(None, [], catalogue=_json(source, 'reference/collections.json', {}))
    by_capture = {cid: [] for cid in src['captures']}
    for rid, record in src['runs'].items():
        by_capture[record['capture']].append((rid, record['run']))
    source_captures = {}
    for cap in repo.captures(target):
        source_captures.setdefault(tuple(p.get('sha256') for p in cap['photos']), cap)
    destination = {}
    for cid, capture in src['captures'].items():
        fingerprints = tuple(p['sha256'] for p in capture['photos'])
        cap = source_captures.get(fingerprints) if rolling else None
        destination[cid] = cap or dict(capture, id=cid)
        if rolling:
            source_captures.setdefault(fingerprints, destination[cid])
    existing_runs = {row['id']: row for row in repo.all_runs(target)}
    for rid, record in src['runs'].items():
        if rid in existing_runs and existing_runs[rid]['capture_id'] != destination[record['capture']]['id']:
            raise ValueError(f'Run {rid} already belongs to another Capture in the destination')

    if references:
        _copy_files(source, target, 'reference/', immutable=True)
        _references(target, cache)
    counts = Counter()
    want_marks = set()
    for cid, capture in src['captures'].items():
        cap_photos = capture['photos']
        dest = destination[cid]
        target_cid = dest['id']
        existing = _json_table(target, 'captures', 'capture', target_cid)
        if not existing or not rolling or capture != previous['captures'].get(cid):
            if not existing or not rolling:
                _copy_files(source, target, f'captures/{cid}/photos/', f'captures/{target_cid}/photos/')
            settings = repo.settings_from(cap_photos)
            repo.save_capture(target, dict(dest, settings=settings))
        if target_cid != cid:
            repo.save_capture(target, {'id': cid, 'created': capture['created'], 'merged_into': target_cid})
        counts['captures scanned'] += 1
        converted = {}
        for rid, old in by_capture[cid]:
            results = _json(source, repo.results_key(cid, rid), {})
            converted[rid] = results
            earlier = previous['runs'].get(rid) if rolling else None
            if rid in existing_runs and earlier and earlier['run'] == old and earlier['results'] == _digest(results):
                counts['runs unchanged'] += 1
                continue
            if old.get('status') in ('queued', 'running'):
                counts['runs still active'] += 1
                continue
            entry = versions[version.historical(old, results, entries)]
            commit = (old.get('baseline') or {}).get('sha')
            omitted = ('firsts?', 'firsts') if entry['id'] == 'author-and-edition-lookup' and commit and not version._ancestor(
                'ffa0371', commit) else ()
            paths = flowchart.freeze(cap_photos, results, entry['flowchart'], worked_out=True, omitted=omitted, collections=catalogue)
            run = dict(old, id=rid, capture_id=target_cid, version=entry['id'], commit=commit,
                       settings=repo.settings_from(old.get('photos') or cap_photos))
            if not earlier and rolling and rid in existing_runs and any(
                    run.get(field) != existing_runs[rid].get(field) for field in ('commit', 'version', 'created', 'status', 'settings')):
                raise ValueError(f'Run {rid} has no matching legacy ownership at rollback')
            if results and run.get('photos_read') is None:
                run['photos_read'] = len(results.get('photos', []))
            _copy_files(source, target, f'captures/{cid}/runs/{rid}/', f'captures/{target_cid}/runs/{rid}/')
            if results and [p['file'] for p in cap_photos] != [p['file'] for p in dest['photos']]:
                target.put_json(repo.results_key(target_cid, rid), repo.rename_result_photos(results, cap_photos, dest['photos']))
            target.put_json(repo.paths_key(target_cid, rid), paths)
            repo.save_run(target, run)
            counts['runs copied'] += 1
        old_marks = previous['marks'] if rolling else {}
        for key in src['marks'].keys() | old_marks.keys():
            if not key.startswith(f'{cid}_'):
                continue
            mark, prior = src['marks'].get(key), old_marks.get(key)
            if mark == prior:
                continue
            book = key.split('_', 1)[1]
            rid = (mark or prior)['run_id']
            if rid not in converted or not converted[rid]:
                raise ValueError(f'Legacy feedback refers to a missing result in Run {rid}')
            sid = _legacy_book(mark or prior, cap_photos, converted[rid])
            if rolling:
                book = _placed_id(target, target_cid, rid, sid, book)
                if not _matches_snapshot(target, target_cid, book, previous):
                    counts['marks preserved'] += 1
                    continue
            if not mark:
                _delete_mark(target, target_cid, book)
                counts['marks cleared'] += 1
                continue
            choice = mark['verdict']
            row = {'note': mark['note'], 'at': mark['at']}
            if choice in ('worth', 'should', 'not'):
                row['should_pull'] = choice != 'not'
            _write_mark(target, target_cid, book, row, rid, sid)
            want_marks.add(f'{target_cid}_{book}')
            counts['marks copied'] += 1
    if not rolling:
        for _, key, _ in list(target.tables.rows('marks', 'mark')):
            if key not in want_marks:
                _delete_mark(target, *key.split('_', 1))
        for _, rid, _ in list(target.tables.rows('stars', 'run')):
            if rid not in src['stars']:
                target.tables.delete('stars', 'run', rid)
        for cid, keep in (_json(source, repo.ALIASES_KEY, {}) or {}).items():
            repo.save_capture(target, {'id': cid, 'merged_into': keep})
    old_stars = previous['stars'] if rolling else {}
    for rid in src['stars'].keys() | old_stars.keys():
        row = src['stars'].get(rid)
        if rolling:
            if row == old_stars.get(rid):
                continue
            if _json_table(target, 'stars', 'run', rid) != previous['table_stars'].get(rid):
                counts['stars preserved'] += 1
                continue
        if row:
            target.tables.put('stars', 'run', rid, row)
            counts['stars copied'] += 1
        elif _json_table(target, 'stars', 'run', rid):
            target.tables.delete('stars', 'run', rid)
            counts['stars cleared'] += 1
    return counts


def inventory(target):
    data = dict(captures=repo.captures(target), runs=repo.all_runs(target),
                marks=_table_mark_snapshot(target), stars=_table_star_snapshot(target))
    counts = {name: len(rows) for name, rows in data.items()}
    counts['books'] = len(books.feedback(target))
    counts['paths'] = sum(key.endswith('/paths.json') for key in target.list('captures/'))
    return dict(digest=_digest(data), counts=counts)


def activate(target):
    receipt = _json(target, FINAL_COPY)
    if not receipt or receipt['target'] != target.identity or receipt['inventory'] != inventory(target):
        raise ValueError('Run the drained final copy before activating tables')
    for entry in version.entries()[-2:]:
        about, rows = replay.read(target, entry['id'])
        inputs = version.inputs(target, entry, verify_bytes=True)
        if about.get('inputs') != inputs or about.get('cutover') != receipt['token'] or about.get('row_count') != len(rows):
            raise ValueError(f"Publish and read back the final replay for {entry['id']} before activating")
    existing = _json(target, CUTOVER)
    if existing and existing['token'] == receipt['token']:
        return
    target.put_json(CUTOVER, {'at': repo.now_iso(), 'token': receipt['token']})

def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--source', type=Path, help='Directory containing the old files')
    target = parser.add_mutually_exclusive_group(required=True)
    target.add_argument('--local', help='Local destination for blobs and tables')
    target.add_argument('--azure', action='store_true', help='Use the paired connection in AZURE_STORAGE_CONNECTION_STRING')
    parser.add_argument('--cache', type=Path, default=Path('var/reference'))
    parser.add_argument('--create', action='store_true', help='Create missing tables before copying')
    parser.add_argument('--snapshot', type=Path, help='Save an inventory of legacy feedback before rollback')
    parser.add_argument('--since', type=Path, help='Reconcile feedback changed since this private inventory')
    parser.add_argument('--final-copy', action='store_true', help='Require drained legacy writers and stage cutover verification')
    parser.add_argument('--activate', action='store_true', help='Verify both launch replays and record the completed switch')
    args = parser.parse_args()
    if args.azure and not os.environ.get('AZURE_STORAGE_CONNECTION_STRING'):
        parser.error('--azure requires AZURE_STORAGE_CONNECTION_STRING')
    destination = open_store(args.local)
    source = LocalStore(args.source) if args.source else destination
    if args.create:
        if isinstance(destination, BlobStore) and not destination.container.exists():
            raise ValueError('The destination blob container must already exist')
        destination.tables.create()
    with destination.mutate():
        if args.snapshot:
            args.snapshot.write_text(json.dumps(snapshot(source, destination)))
            return
        if args.activate:
            if args.final_copy or args.since:
                parser.error('--activate must follow --final-copy and both replay publications')
            activate(destination)
            print('Tables activated')
            return
        previous = json.loads(args.since.read_text()) if args.since else None
        counts = copy(source, destination, args.cache, previous=previous, final=args.final_copy)
        saved = inventory(destination) if args.final_copy else {'counts': {'captures': len(repo.captures(destination))}}
        if args.final_copy:
            destination.put_json(FINAL_COPY, dict(target=destination.identity, inventory=saved,
                                                 token=repo.now_iso('microseconds')))
        print(f'Copied: {dict(counts)}; destination: {saved["counts"]}')


if __name__ == '__main__':
    main()
