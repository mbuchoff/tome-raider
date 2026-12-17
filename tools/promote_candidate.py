"""Publish compatible candidate rereads as ordinary Runs after a successful deployment."""
from shelfscan import compare, repo, replay, reread, version
from shelfscan.store import NotFound


def promote(store):
    entries = {entry['id']: entry for entry in version.entries()}
    candidates = {
        part: row for part, _, row in store.tables.rows('compare', row_key='about')
        if part.startswith(('candidate:', 'rerun:candidate:')) and row.get('version') in entries
    }
    for partition, row in candidates.items():
        if not partition.startswith('rerun:'):
            continue
        entry = entries[row['version']]
        if all(row.get(key) == entry[key] for key in ('fingerprint', 'flowchart', 'reference')):
            _promote_reads(store, partition, entry)
    for partition in candidates:
        for _, key, _ in list(store.tables.rows('compare', partition)):
            if key != 'about':
                store.tables.delete('compare', partition, key)
        store.tables.delete('compare', partition, 'about')


def _promote_reads(store, partition, entry):
    groups = reread.rows(store, partition)
    reserved = {group['new_run'] for group in groups.values() if group.get('new_run')}
    current = reread.targets(compare.Scope(store), exclude=reserved)
    for key, group in groups.items():
        if group['state'] != 'done' or group.get('promoted'):
            continue
        target = current.get(key)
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
                store.put_bytes(dest + name[len(prefix):], store.get_bytes(name))
            run = dict(group['run'], id=rid, capture_id=cid, version=entry['id'],
                       commit=(version.baseline() or {}).get('sha'), read_on_mac=True)
            repo.save_run(store, run, create=True)
        elif not run['read_on_mac'] or run['version'] != entry['id']:
            continue
        reread._set(store, partition, key, dict(group, promoted=True))


if __name__ == '__main__':
    from shelfscan.store import open_store
    promote(open_store())
