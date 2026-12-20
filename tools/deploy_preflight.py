"""Check conversation tables and pending work before a Tome Raider deploy."""
import argparse
import os

from shelfscan import repo, reread
from shelfscan.store import Conflict, MIGRATING, NotFound, open_store
from shelfscan.tables import CONVERSATION_TABLES


def missing_tables(store):
    store.tables.verify()
    existing = {row.name for row in store.tables.service.list_tables()}
    return [name for name in CONVERSATION_TABLES if name not in existing]


def check_work(store):
    busy = {'queued', 'running', 'deferred', 'blocked', 'paused'}
    scans = sum(run['status'] in busy for run in repo.all_runs(store))
    paid = sum(row.get('state') in ('running', 'ready') or str(row.get('state')).startswith('paused:')
               for row in reread.partitions(store).values())
    if scans or paid:
        raise Conflict(f'Wait for pending work before deploying ({scans} scans and {paid} paid rereads).')


def begin_rollout(store):
    with store.mutate(maintenance=True):
        try:
            marker = store.get_json(MIGRATING)[0]
        except NotFound:
            marker = None
        if marker is not None and marker != {'rollout': store.identity}:
            raise Conflict('Finish the current migration before deploying')
        check_work(store)
        if marker is None:
            store.put_json(MIGRATING, {'rollout': store.identity}, if_none_match=True)


def finish_rollout(store):
    with store.mutate(maintenance=True):
        marker, etag = store.get_json(MIGRATING)
        if marker != {'rollout': store.identity}:
            raise Conflict('The open maintenance interval is not this store’s rollout')
        store.delete(MIGRATING, if_match=etag)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=('missing', 'create', 'check-work', 'begin-rollout', 'finish-rollout'))
    args = parser.parse_args()
    if not os.environ.get('AZURE_STORAGE_CONNECTION_STRING'):
        parser.error('Set AZURE_STORAGE_CONNECTION_STRING for the paired store')
    store = open_store()
    try:
        if args.action == 'check-work':
            check_work(store)
        elif args.action == 'begin-rollout':
            begin_rollout(store)
        elif args.action == 'finish-rollout':
            finish_rollout(store)
        else:
            missing = missing_tables(store)
            if args.action == 'missing':
                print('Missing conversation tables: ' + (', '.join(missing) or 'none'))
            elif missing:
                store.tables.create_named(missing)
    except (Conflict, NotFound) as exc:
        parser.exit(1, f'{exc}\n')


if __name__ == '__main__':
    main()
