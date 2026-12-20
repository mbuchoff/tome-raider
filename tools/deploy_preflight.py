"""Check conversation tables and pending work before a Tome Raider deploy."""
import argparse
import os

from shelfscan import repo, reread
from shelfscan.store import Conflict, open_store

CONVERSATION_TABLES = ('conversations', 'messages', 'references')


def missing_tables(store):
    store.tables.verify()
    existing = {row.name for row in store.tables.service.list_tables()}
    return [name for name in CONVERSATION_TABLES if name not in existing]


def check_work(store):
    busy = {'queued', 'running', 'deferred', 'blocked', 'paused'}
    scans = sum(run['status'] in busy for run in repo.all_runs(store))
    paid = sum(row.get('state') == 'running' or str(row.get('state')).startswith('paused:')
               for row in reread.partitions(store).values())
    if scans or paid:
        raise Conflict(f'Wait for pending work before deploying ({scans} scans and {paid} paid rereads).')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=('missing', 'create', 'check-work'))
    args = parser.parse_args()
    if not os.environ.get('AZURE_STORAGE_CONNECTION_STRING'):
        parser.error('Set AZURE_STORAGE_CONNECTION_STRING for the paired store')
    store = open_store()
    try:
        if args.action == 'check-work':
            check_work(store)
        else:
            missing = missing_tables(store)
            if args.action == 'missing':
                print('Missing conversation tables: ' + (', '.join(missing) or 'none'))
            elif missing:
                store.tables.create_named(missing)
    except Conflict as exc:
        parser.exit(1, f'{exc}\n')


if __name__ == '__main__':
    main()
