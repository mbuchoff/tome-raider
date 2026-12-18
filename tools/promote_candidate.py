"""Publish the selected candidate's compatible rereads after a successful release."""
import argparse
import hashlib

from shelfscan import compare, repo, replay, reread, version
from shelfscan.store import Conflict, NotFound


def promote(store, branch):
    free = replay.candidate_key(branch)
    paid = 'rerun:' + free
    with store.mutate(scope=paid), store.mutate(scope='publish:' + free) as publisher:
        _promote(store, paid, free, publisher)


def _promote(store, paid, free, publisher):
    entry = version.current()
    published = replay.about(store, entry['id'])
    inputs = version.inputs(store, entry, verify_bytes=True)
    if not published or published.get('inputs') != inputs:
        raise Conflict('The deployed version has no equivalent published replay')
    for partition in (paid, free):
        replay._clean_retired(store, partition, publisher)
        raw, etag = replay.publication(store, partition)
        if not raw or raw['version'] != entry['id']:
            continue
        metadata = reread._get(store, partition, 'about') if partition == paid else replay.about(store, partition)
        if partition == free and metadata.get('inputs') != inputs:
            continue
        if partition == paid and metadata.get('inputs') == inputs:
            if not _promote_reads(store, partition, entry, metadata):
                continue
            _retire_superseded(store, partition, publisher)
        prefixes, artifacts = (f"{raw['made']}_",), []
        if partition == paid:
            jobs = reread.rows(store, partition, metadata)
            prefixes = tuple(f'job_{generation}_' for generation in metadata['generations'])
            prefixes += tuple(f"result_{group['result']}_" for group in jobs.values() if group.get('result'))
            artifacts = [reread._candidate_prefix(partition, group, group['new_run']) + '/'
                         for group in jobs.values() if group.get('new_run')]
        with store.mutate() as write:
            replay.schedule_cleanup(store, partition, raw['made'], prefixes,
                                    drawing=metadata.get('drawing'), artifacts=artifacts)
            publisher()
            write()
            store.tables.delete('compare', partition, 'about', match=etag)
        replay._clean_retired(store, partition, publisher)


def _paid_cleanup(store, partition, metadata):
    jobs = reread.rows(store, partition, metadata)
    prefixes = tuple(f'job_{generation}_' for generation in metadata['generations'])
    prefixes += tuple(f"result_{group['result']}_" for group in jobs.values() if group.get('result'))
    artifacts = [reread._candidate_prefix(partition, group, group['new_run']) + '/'
                 for group in jobs.values() if group.get('new_run')]
    replay.schedule_cleanup(store, partition, metadata['made'], prefixes,
                            drawing=metadata.get('drawing'), artifacts=artifacts)


def _retire_superseded(store, partition, publisher):
    _, active_etag = replay.publication(store, partition)
    for _, key, _ in list(store.tables.rows('compare', partition, prefix='previous_')):
        metadata = reread._get(store, partition, key)
        with store.mutate() as write:
            if replay.publication(store, partition)[1] != active_etag:
                raise Conflict('Selected candidate changed before its retired revisions were recorded')
            write()
            _paid_cleanup(store, partition, metadata)
            store.tables.delete('compare', partition, key)
    replay._clean_retired(store, partition, publisher)


def _promote_reads(store, partition, entry, metadata):
    groups = reread.rows(store, partition, metadata)
    reserved = {group['new_run'] for group in groups.values() if group.get('new_run')}
    current = reread.targets(compare.Scope(store), exclude=reserved)
    complete = True
    for key, group in groups.items():
        if group['state'] != 'done' or group.get('promoted'):
            continue
        target = current.get(group['target'])
        if not target or any(target.get(field) != group.get(field) for field in ('source_runs', 'settings', 'photos', 'sources')):
            continue
        cid, rid = group['capture'], group['new_run']
        prefix = reread._candidate_prefix(partition, group, rid)
        receipt = group['run'].get('artifacts') or {}
        try:
            result = store.get_json(f'{prefix}/results.json')[0]
            paths = store.get_json(f'{prefix}/paths.json')[0]
            required = {'results.json', 'paths.json'}
            for photo in result['photos']:
                if photo.get('annotated'):
                    required.add(f"files/{photo['annotated']}")
                for row in (photo.get('pulls') or []) + (photo.get('leads') or []):
                    for copy in (row, *(row.get('copies') or [])):
                        if copy.get('thumb'):
                            required.add(f"files/{copy['thumb']}")
            if not required <= receipt.keys() or 'spine_scans' not in paths:
                complete = False
                continue
            for name, expected in receipt.items():
                data = store.get_bytes(f'{prefix}/{name}')
                if hashlib.sha256(data).hexdigest() != expected:
                    raise Conflict('A candidate Run artifact has changed')
                store.put_bytes(f'captures/{cid}/runs/{rid}/{name}', data)
        except (Conflict, NotFound, ValueError, KeyError):
            complete = False
            continue
        with store.mutate() as write:
            fresh = reread.targets(compare.Scope(store), exclude=reserved).get(group['target'])
            if not fresh or any(fresh.get(field) != group.get(field)
                                for field in ('source_runs', 'settings', 'photos', 'sources')):
                continue
            run = dict(group['run'], id=rid, capture_id=cid, version=entry['id'],
                       commit=group['run'].get('commit') or metadata.get('source_commit'), read_on_mac=True)
            write()
            try:
                existing = repo.load_run(store, cid, rid)
            except NotFound:
                repo.save_run(store, run, create=True)
            else:
                if not existing['read_on_mac'] or existing['version'] != entry['id']:
                    complete = False
                    continue
            reread._set(store, partition, key, dict(group, promoted=True))
    return complete


if __name__ == '__main__':
    from shelfscan.store import open_store
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--candidate', required=True)
    parser.add_argument('--local')
    args = parser.parse_args()
    promote(open_store(args.local), args.candidate)
