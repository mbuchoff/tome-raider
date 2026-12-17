"""Copy legacy metadata, paths and reference sets into a paired blob and table store."""
import argparse
from collections import Counter
import json
from pathlib import Path
import os

from shelfscan import books, flowchart, refsets, repo, version
from shelfscan.anthologies import Collections
from shelfscan.refdata import DATA
from shelfscan.store import BlobStore, LocalStore, NotFound, open_store

CUTOVER = 'migration/table-switch.json'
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


def snapshot(source):
    return dict(marks={f'{cid}_{book}': mark for cid, _ in _legacy_captures(source)
                       for book, mark in (_json(source, repo.marks_key(cid), {}) or {}).items()},
                stars=_json(source, repo.STARS_KEY, {}))


def _copy_files(source, target, prefix, destination=None):
    if source is target and destination is None:
        return
    for key in source.list(prefix):
        if key.endswith(('/run.json', '/capture.json', '/marks.json')) or key.endswith('/paths.json'):
            continue
        out = (destination or prefix) + key[len(prefix):]
        if not target.exists(out):
            target.put_bytes(out, source.get_bytes(key))


def _legacy_book(mark, photos, results):
    anchor = mark['book']
    matches = [s for s in flowchart.spine_scans(photos, results) if s['photo'] == anchor['photo']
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


def _write_mark(target, cid, book, row, rid, sid, *, rolling=False):
    key = f'{cid}_{book}'
    if rolling:
        existing = _json_table(target, 'marks', 'mark', key)
        if existing and existing.get('at', '') >= row.get('at', ''):
            return
    target.tables.put('books', cid, book, {'run_id': rid, 'spine_scan': sid})
    target.tables.put('marks', 'mark', key, row)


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


def copy(source, target, cache, *, previous=None, references=True):
    rolling = previous is not None
    if not rolling and target.exists(CUTOVER):
        raise ValueError('The store has switched to tables. A full legacy copy would overwrite newer feedback.')
    source_inventory = snapshot(source)
    entries = version.entries()
    versions = {entry['id']: entry for entry in entries}
    counts = Counter()
    catalogue = Collections(None, [], catalogue=_json(source, 'reference/collections.json', {}))
    want_marks = set()
    for cid, capture in _legacy_captures(source):
        # An upload made during a rollback can have an older or a second capture id.
        target_cid = repo.find_capture(target, [p.get('sha256') for p in capture['photos']]) if rolling else None
        target_cid = target_cid or cid
        for p in capture['photos']:
            if not p.get('sha256'):
                p['sha256'] = repo.fingerprint([repo.get_photo(source, cid, p['file'])])[0]
        if not rolling or not _json_table(target, 'captures', 'capture', target_cid):
            _copy_files(source, target, f'captures/{cid}/photos/', f'captures/{target_cid}/photos/')
            repo.save_capture(target, dict(capture, id=target_cid))
        if target_cid != cid:
            repo.save_capture(target, {'id': cid, 'created': capture['created'], 'merged_into': target_cid})
        counts['captures'] += 1
        converted = {}
        for rid in source.children(f'captures/{cid}/runs'):
            old = _json(source, repo.run_key(cid, rid))
            if not old:
                continue
            results = _json(source, repo.results_key(cid, rid), {})
            converted[rid] = results
            if rolling and _json_table(target, 'runs', 'run', rid):
                continue
            entry = versions[version.historical(old, results, entries)]
            cap_photos = capture['photos']
            commit = (old.get('baseline') or {}).get('sha')
            omitted = ('firsts?', 'firsts') if entry['id'] == 'author-and-edition-lookup' and commit and not version._ancestor(
                'ffa0371', commit) else ()
            paths = flowchart.freeze(cap_photos, results, entry['flowchart'], worked_out=True, omitted=omitted, collections=catalogue)
            _copy_files(source, target, f'captures/{cid}/runs/{rid}/', f'captures/{target_cid}/runs/{rid}/')
            key = repo.paths_key(target_cid, rid)
            target.put_json(key, paths)
            run = dict(old, id=rid, capture_id=target_cid, version=entry['id'],
                       commit=(old.get('baseline') or {}).get('sha'),
                       settings=repo.settings_from(old.get('photos') or cap_photos))
            if results and run.get('photos_read') is None:
                run['photos_read'] = len(results.get('photos', []))
            repo.save_run(target, run)
            counts.update(('runs', 'paths'))
        for book, mark in (_json(source, repo.marks_key(cid), {}) or {}).items():
            key = f'{cid}_{book}'
            if rolling and mark == previous['marks'].get(key):
                continue
            choice = mark.get('verdict')
            if not choice and not mark.get('note'):
                continue
            rid = mark['run_id']
            sid = _legacy_book(mark, capture['photos'], converted[rid])
            row = {'note': mark.get('note') or '', 'at': mark['at']}
            if choice in ('worth', 'should', 'not'):
                row['should_pull'] = choice != 'not'
            if rolling:
                book = _placed_id(target, target_cid, rid, sid, book)
            _write_mark(target, target_cid, book, row, rid, sid, rolling=rolling)
            want_marks.add(f'{target_cid}_{book}')
            counts.update(('marks', 'books'))
    if rolling:
        for key in previous['marks'].keys() - source_inventory['marks'].keys():
            cid, book = key.split('_', 1)
            old = previous['marks'][key]
            target_cid = repo.resolve_alias(target, cid) or cid
            rid = old['run_id']
            results = repo.load_results(target, target_cid, rid)
            if results:
                sid = _legacy_book(old, repo.load_capture(target, target_cid)['photos'], results)
                book = _placed_id(target, target_cid, rid, sid, book)
            current = _json_table(target, 'marks', 'mark', f'{target_cid}_{book}')
            if not current or current.get('at', '') <= old['at']:
                _delete_mark(target, target_cid, book)
        for rid in previous['stars'].keys() - source_inventory['stars'].keys():
            current = _json_table(target, 'stars', 'run', rid)
            if not current or current.get('at', '') <= previous['stars'][rid]['at']:
                target.tables.delete('stars', 'run', rid)
    else:
        for _, key, _ in list(target.tables.rows('marks', 'mark')):
            if key not in want_marks:
                _delete_mark(target, *key.split('_', 1))
        for _, rid, _ in list(target.tables.rows('stars', 'run')):
            if rid not in source_inventory['stars']:
                target.tables.delete('stars', 'run', rid)
        for cid, keep in (_json(source, repo.ALIASES_KEY, {}) or {}).items():
            repo.save_capture(target, {'id': cid, 'merged_into': keep})
    for rid, row in source_inventory['stars'].items():
        current = _json_table(target, 'stars', 'run', rid) if rolling else None
        if not current or current.get('at', '') < row['at']:
            target.tables.put('stars', 'run', rid, {'at': row['at']})
        counts['run stars'] += 1
    if references:
        _copy_files(source, target, 'reference/')
        _references(target, cache)
    return counts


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
    parser.add_argument('--activate', action='store_true', help='Record the completed switch after copying')
    args = parser.parse_args()
    if args.azure and not os.environ.get('AZURE_STORAGE_CONNECTION_STRING'):
        parser.error('--azure requires AZURE_STORAGE_CONNECTION_STRING')
    destination = open_store(args.local)
    source = LocalStore(args.source) if args.source else destination
    if args.snapshot:
        args.snapshot.write_text(json.dumps(snapshot(source)))
        return
    if args.create:
        destination.tables.create()
        if isinstance(destination, BlobStore) and not destination.container.exists():
            raise ValueError('The destination blob container must already exist')
    previous = json.loads(args.since.read_text()) if args.since else None
    counts = copy(source, destination, args.cache, previous=previous)
    if args.activate:
        destination.put_json(CUTOVER, {'at': repo.now_iso()}, if_none_match=True)
    print(f'{args.source.name if args.source else "paired store"}: {dict(counts)}')


if __name__ == '__main__':
    main()
