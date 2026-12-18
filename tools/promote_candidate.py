"""Publish the selected candidate's compatible rereads after a successful release."""
import argparse

from shelfscan import compare, repo, replay, reread, version
from shelfscan.store import Conflict, NotFound


def promote(store, branch):
    with store.mutate():
        _promote(store, branch)


def _promote(store, branch):
    entry = version.current()
    published = replay.about(store, entry['id'])
    inputs = version.inputs(store, entry, verify_bytes=True)
    if not published or published.get('inputs') != inputs:
        raise Conflict('The deployed version has no equivalent published replay')
    free = replay.candidate_key(branch)
    paid = 'rerun:' + free
    for partition in (paid, free):
        raw, etag = replay.publication(store, partition)
        if not raw or raw['version'] != entry['id']:
            continue
        metadata = reread._get(store, partition, 'about') if partition == paid else replay.about(store, partition)
        if partition == free and metadata.get('inputs') != inputs:
            continue
        if partition == paid and metadata.get('inputs') == inputs:
            _promote_reads(store, partition, entry, metadata)
        # Retire the exact pointer before deleting immutable rows from that publication.
        prefixes = (f"{raw['made']}_",)
        if partition == paid:
            jobs = reread.rows(store, partition, metadata)
            prefixes = tuple(f'job_{generation}_' for generation in metadata['generations'])
            prefixes += tuple(f"result_{group['result']}_" for group in jobs.values() if group.get('result'))
        store.tables.delete('compare', partition, 'about', match=etag)
        if metadata.get('drawing'):
            store.delete(metadata['drawing'])
        if partition == paid:
            for group in jobs.values():
                if group.get('new_run'):
                    store.delete_prefix(reread._candidate_prefix(partition, group, group['new_run']) + '/')
        for prefix in prefixes:
            for _, key, _ in list(store.tables.rows('compare', partition, prefix=prefix)):
                store.tables.delete('compare', partition, key)


def _promote_reads(store, partition, entry, metadata):
    groups = reread.rows(store, partition, metadata)
    reserved = {group['new_run'] for group in groups.values() if group.get('new_run')}
    current = reread.targets(compare.Scope(store), exclude=reserved)
    for key, group in groups.items():
        if group['state'] != 'done' or group.get('promoted'):
            continue
        target = current.get(group['target'])
        if not target or any(target.get(field) != group.get(field) for field in ('source_runs', 'settings', 'photos')):
            continue
        cid, rid = group['capture'], group['new_run']
        prefix = reread._candidate_prefix(partition, group, rid)
        try:
            run = repo.load_run(store, cid, rid)
        except NotFound:
            run = None
        if run is None:
            dest = f'captures/{cid}/runs/{rid}'
            for name in store.list(prefix + '/'):
                if name == f'{prefix}/completion.json':
                    continue
                store.put_bytes(dest + name[len(prefix):], store.get_bytes(name))
            run = dict(group['run'], id=rid, capture_id=cid, version=entry['id'],
                       commit=metadata.get('source_commit'), read_on_mac=True)
            repo.save_run(store, run, create=True)
        elif not run['read_on_mac'] or run['version'] != entry['id']:
            continue
        reread._set(store, partition, key, dict(group, promoted=True))


if __name__ == '__main__':
    from shelfscan.store import open_store
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--candidate', required=True)
    parser.add_argument('--local')
    args = parser.parse_args()
    promote(open_store(args.local), args.candidate)
