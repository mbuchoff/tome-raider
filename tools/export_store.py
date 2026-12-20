"""Export replay data to a new, private folder outside the source checkout."""
import argparse
from collections import Counter
from contextlib import contextmanager
import json
import os
from pathlib import Path
import tempfile

from azure.core.exceptions import ResourceNotFoundError

from shelfscan import books, repo, version
from shelfscan.store import LocalStore, NotFound, open_store
from shelfscan.tables import CONVERSATION_TABLES, LEGACY_SALES_TABLE, NAMES


@contextmanager
def _private_files():
    previous = os.umask(0o077)
    try:
        yield
    finally:
        os.umask(previous)


def export(source, folder):
    folder = Path(folder).resolve()
    checkout = Path(version.HERE).resolve()
    if folder.is_relative_to(checkout) or any((p / '.git').exists() for p in folder.parents):
        raise ValueError('Choose a private export folder outside any Git checkout')
    if folder.exists():
        raise ValueError('Choose a new export folder')
    counts = Counter()
    keys = set(source.list('reference/')) | set(source.list('sales-data/'))
    with _private_files(), tempfile.TemporaryDirectory(dir=folder.parent) as scratch:
        staging = Path(scratch, 'export')
        target = LocalStore(staging / 'store')
        for table in (*NAMES, LEGACY_SALES_TABLE):
            try:
                for partition, row, fields in source.tables.rows(table):
                    target.tables.put(table, partition, row, fields)
                    counts[table] += 1
                    if table == 'compare':
                        if fields.get('drawing'):
                            keys.add(fields['drawing'])
                        if partition == 'reclamation' and fields.get('manifest') and not fields.get('reclaimed'):
                            keys.add(fields['manifest'])
            except ResourceNotFoundError:
                if counts[table] or table not in ('salesdata', LEGACY_SALES_TABLE, *CONVERSATION_TABLES):
                    raise
        for run in repo.all_runs(target):
            cid, rid = run['capture_id'], run['id']
            for key in (repo.results_key(cid, rid), repo.paths_key(cid, rid)):
                if source.exists(key):
                    keys.add(key)
        for key in sorted(keys):
            # Drawings and scan data can be replayed without copying the photos.
            target.put_bytes(key, source.get_bytes(key))
        counts['files'] = len(keys)
        _verify_feedback(source, target)
        staging.rename(folder)
    return dict(counts)


def _verify_feedback(source, target):
    for table in ('books', 'marks', 'stars'):
        captured = {(partition, row): fields for partition, row, fields in target.tables.rows(table)}
        current = {(partition, row): fields for partition, row, fields in source.tables.rows(table)}
        if captured != current:
            raise ValueError('Feedback changed during export. Retry when the store is quiet.')
    anchors = {f'{cid}_{bid}': (cid, row) for cid, bid, row in target.tables.rows('books')}
    feedback = set()
    for table, partition in (('marks', 'mark'), ('stars', 'book')):
        feedback.update(key for _, key, _ in target.tables.rows(table, partition, columns=()))
    if feedback - anchors.keys():
        raise ValueError('Feedback was missing a Book anchor during export. Retry when the store is quiet.')
    if source.list('feedback/changes/'):
        raise ValueError('Feedback was being updated during export. Retry when the store is quiet.')
    scans_by_run = {}
    for key in feedback:
        cid, anchor = anchors[key]
        run_key = cid, anchor['run_id']
        if run_key not in scans_by_run:
            try:
                run = repo.load_run(target, *run_key)
                scans_by_run[run_key] = {scan['id'] for scan in books.scans(target, run)}
            except (NotFound, KeyError):
                scans_by_run[run_key] = set()
        if anchor['spine_scan'] not in scans_by_run[run_key]:
            raise ValueError('Feedback was missing its readable Run or saved spine scan during export. '
                             'Retry when the store is quiet.')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('folder', type=Path)
    parser.add_argument('--local', help='Read an existing local store instead of the configured Azure store')
    args = parser.parse_args()
    if not args.local and not os.environ.get('AZURE_STORAGE_CONNECTION_STRING'):
        parser.error('Set AZURE_STORAGE_CONNECTION_STRING or specify --local')
    try:
        counts = export(open_store(args.local), args.folder)
    except ValueError as exc:
        parser.exit(1, f'{exc}\n')
    print(json.dumps(counts, sort_keys=True))


if __name__ == '__main__':
    main()
