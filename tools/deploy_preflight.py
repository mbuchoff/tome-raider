"""Check conversation tables and pending work before a Tome Raider deploy."""
import argparse
import os
import re

from shelfscan import repo, reread
from shelfscan.store import Conflict, MIGRATING, NotFound, open_store, require_no_consolidation, rollout_owner
from shelfscan.tables import CONVERSATION_TABLES


def missing_tables(store):
    store.tables.verify()
    existing = {row.name for row in store.tables.service.list_tables()}
    return [name for name in CONVERSATION_TABLES if name not in existing]


def check_work(store):
    busy = {'queued', 'running', 'deferred', 'blocked', 'paused'}
    scans = sum(run['status'] in busy for run in repo.all_runs(store))
    paid = sorted(partition for partition, row in reread.partitions(store).items()
                  if row.get('state') in ('running', 'ready') or str(row.get('state')).startswith('paused:'))
    if scans or paid:
        details = ' Blocking rereads: ' + ', '.join(paid) if paid else ''
        raise Conflict(f'Wait for pending work before deploying ({scans} scans and {len(paid)} paid rereads).{details}')


def _marker(store):
    try:
        return store.get_json(MIGRATING)[0]
    except NotFound:
        return None


def _validate_owner(owner):
    if not isinstance(owner, str) or not re.fullmatch(r'[a-f0-9]{32}', owner):
        raise ValueError('Use the deployment’s 32-character rollout owner')


def begin_rollout(store, owner, *, resume=None):
    _validate_owner(owner)
    if resume is not None:
        _validate_owner(resume)
        if resume == owner:
            raise Conflict('A resumed deployment must receive a new rollout owner')
    with store.mutate(maintenance=True) as write:
        require_no_consolidation(store)
        marker = _marker(store)
        current = rollout_owner(store, marker)
        if marker is not None and current not in (owner, resume):
            raise Conflict('Another deployment owns the rollout')
        if marker is not None and current is None:
            raise Conflict('Finish the current migration before deploying')
        if resume is not None and current != resume:
            raise Conflict('The supplied deployment no longer owns the rollout')
        check_work(store)
        if current != owner:
            write()
            store.put_json(MIGRATING, {'rollout': store.identity, 'owner': owner},
                           if_none_match=marker is None)


def require_rollout(store, owner):
    _validate_owner(owner)
    require_no_consolidation(store)
    if rollout_owner(store, _marker(store)) != owner:
        raise Conflict('This deployment no longer owns the rollout')


def finish_rollout(store, owner):
    with store.mutate(maintenance=True) as write:
        require_rollout(store, owner)
        write()
        store.delete(MIGRATING)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=('missing', 'create', 'check-work', 'begin-rollout',
                                           'require-rollout', 'finish-rollout', 'retire-invalid-reread'))
    parser.add_argument('target', nargs='?', help='The rollout owner or paid reread partition')
    parser.add_argument('--resume-rollout', help='Replace the owner of a stopped deployment')
    args = parser.parse_args()
    requires_target = args.action in ('begin-rollout', 'require-rollout', 'finish-rollout', 'retire-invalid-reread')
    if requires_target != bool(args.target) or (args.resume_rollout and args.action != 'begin-rollout'):
        parser.error('Use an owner for rollout commands, or a partition for retire-invalid-reread')
    if not os.environ.get('AZURE_STORAGE_CONNECTION_STRING'):
        parser.error('Set AZURE_STORAGE_CONNECTION_STRING for the paired store')
    store = open_store()
    try:
        if args.action == 'check-work':
            check_work(store)
        elif args.action == 'begin-rollout':
            begin_rollout(store, args.target, resume=args.resume_rollout)
        elif args.action == 'require-rollout':
            require_rollout(store, args.target)
        elif args.action == 'finish-rollout':
            finish_rollout(store, args.target)
        elif args.action == 'retire-invalid-reread':
            reread.retire_invalid(store, args.target)
        else:
            missing = missing_tables(store)
            if args.action == 'missing':
                print('Missing conversation tables: ' + (', '.join(missing) or 'none'))
            elif missing:
                store.tables.create_named(missing)
    except (Conflict, NotFound, ValueError) as exc:
        parser.exit(1, f'{exc}\n')


if __name__ == '__main__':
    main()
