"""Merge captures with the same ordered photos into their oldest capture."""
import argparse
from collections import defaultdict

from shelfscan import books, repo
from shelfscan.store import open_store


def backfill(store, write=True, log=print):
    out = {}
    for capture in repo.captures(store):
        cid = capture['id']
        photos = capture['photos']
        if not all(p.get('sha256') for p in photos):
            prints = repo.fingerprint([repo.get_photo(store, cid, p['file']) for p in photos])
            for photo, fingerprint in zip(photos, prints):
                photo['sha256'] = fingerprint
            if write:
                repo.save_capture(store, capture)
            log(f'{cid}: fingerprinted {len(prints)} photo(s)' + ('' if write else ' (dry run)'))
        out[cid] = [p['sha256'] for p in photos]
    return out


def groups(store, write=True, log=print):
    by_print = defaultdict(list)
    captures = {c['id']: c for c in repo.captures(store)}
    runs = defaultdict(list)
    for run in reversed(repo.all_runs(store)):
        runs[run['capture_id']].append(run)
    for cid, prints in backfill(store, write, log).items():
        if prints:
            by_print[tuple(prints)].append(cid)
    return [sorted(ids, key=lambda cid: (captures[cid].get('created') or '',
                                         repo._when(runs[cid][0]) if runs[cid] else ('', ''), cid))
            for ids in by_print.values() if len(ids) > 1]


def _date(record):
    return max((row or {}).get('at', '') for row in (record.get('mark'), record.get('star')))


def _copy_feedback(store, keep, dup, kept, gone, used):
    for (_, book), record in gone.items():
        target = used.get(book, book)
        existing = kept.get((keep, target), {})
        if existing and _date(existing) > _date(record):
            anchor = existing
        else:
            anchor = record
        store.tables.put('books', keep, target, {k: anchor[k] for k in ('run_id', 'spine_scan')})
        for name, table, partition in (('mark', 'marks', 'mark'), ('star', 'stars', 'book')):
            winning = max((existing.get(name) or {}, record.get(name) or {}), key=lambda row: row.get('at', ''))
            if winning:
                store.tables.put(table, partition, f'{keep}_{target}', winning)
            store.tables.delete(table, partition, f'{dup}_{book}')
        store.tables.delete('books', dup, book)


def merge(store, keep, dup, log=print):
    """Move run files before changing their location, then reconcile feedback on overlapping spines."""
    first, second = sorted((keep, dup))
    with books.lock(first), books.lock(second):
        kept, gone = books.feedback(store, keep), books.feedback(store, dup)
        run_lookup = {run['id']: run for run in repo.all_runs(store)}
        old = books.sources(store, keep, kept, run_lookup)
        new = books.sources(store, dup, gone, run_lookup)
        # The photos are identical, so the same matching used to place a Book in a run applies.
        targets = [dict(scan, id=book) for book, (scan, _) in old.items()]
        used, _ = books.match({book: (scan, False) for book, (scan, _) in new.items()}, targets)
        for run in repo.list_runs(store, dup):
            rid = run['id']
            prefix = f'captures/{dup}/runs/{rid}/'
            destination = f'captures/{keep}/runs/{rid}/'
            for name in store.list(prefix):
                key = destination + name[len(prefix):]
                if not store.exists(key):
                    store.put_bytes(key, store.get_bytes(name))
            repo.save_run(store, dict(run, capture_id=keep))
            log(f'{dup}: run {rid} moved to {keep}')
        _copy_feedback(store, keep, dup, kept, gone, used)
        for _, cid, fields in list(store.tables.rows('captures', 'capture')):
            if fields.get('merged_into') == dup:
                repo.save_capture(store, {'id': cid, 'created': fields.get('created'), 'merged_into': keep})
        repo.save_capture(store, {'id': dup, 'merged_into': keep})
        log(f'{dup}: merged into {keep}')


def consolidate(store, apply=False, log=print):
    found = groups(store, apply, log)
    for ids in found:
        log(('merging ' if apply else 'would merge ') + ', '.join(ids[1:]) + f' into {ids[0]}')
        if apply:
            for dup in ids[1:]:
                merge(store, ids[0], dup, log)
    if not found:
        log('no captures share their photos')
    return found


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--apply', action='store_true')
    parser.add_argument('--local')
    args = parser.parse_args()
    consolidate(open_store(args.local), args.apply)
