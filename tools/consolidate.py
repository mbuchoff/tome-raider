"""Merge captures with the same ordered photos into their oldest capture."""
import argparse
from collections import defaultdict

from shelfscan import books, conversations, repo, reread
from shelfscan.store import CONSOLIDATION, MIGRATING, Conflict, NotFound, open_store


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
    return [sorted(ids, key=lambda cid: (repo._when({'created': captures[cid].get('created'), 'id': cid}),
                                         repo._when(runs[cid][0] if runs[cid] else {}), cid))
            for ids in by_print.values() if len(ids) > 1]


def _date(record):
    return max(repo._when({'created': (row or {}).get('at')}) for row in (record.get('mark'), record.get('star')))


def _plan(store, keep, dup):
    for partition, about in reread.partitions(store).items():
        if about.get('state') == 'invalidated':
            continue
        if any(group['state'] != 'done' and group['capture'] in (keep, dup)
               for group in reread.rows(store, partition, about).values()):
            raise ValueError('Finish pending rereads for both Captures before consolidation')
    books.recover_feedback(store, keep)
    books.recover_feedback(store, dup)
    kept = books.feedback(store, keep, include=books.attached_books(store, keep))
    gone = books.feedback(store, dup, include=books.attached_books(store, dup))
    runs = {run['id']: run for run in repo.all_runs(store)}
    if any(not repo.readable(run) and run['capture_id'] in (keep, dup) for run in runs.values()):
        raise ValueError('Finish pending Runs for both Captures before consolidation')
    old = books.sources(store, keep, kept, runs)
    new = books.sources(store, dup, gone, runs)
    targets = [dict(scan, id=book) for book, (scan, _) in old.items()]
    used, _ = books.match({book: (scan, False) for book, (scan, _) in new.items()}, targets)
    feedback = {}
    for (_, book), record in gone.items():
        target = used.get(book, book)
        existing = kept.get((keep, target), {})
        anchor = max((record, existing), key=_date)
        feedback[book] = dict(target=target, anchor={k: anchor[k] for k in ('run_id', 'spine_scan')})
        for name in ('mark', 'star'):
            feedback[book][name] = max((existing.get(name) or {}, record.get(name) or {}),
                                        key=lambda row: repo._when({'created': row.get('at')}))
    return dict(keep=keep, duplicate=dup, feedback=feedback,
                runs=[run['id'] for run in runs.values() if run['capture_id'] == dup],
                source_photos=repo.load_capture(store, dup)['photos'],
                target_photos=repo.load_capture(store, keep)['photos'])


def _complete(store, plan, log):
    keep, dup = plan['keep'], plan['duplicate']
    for rid in plan['runs']:
        prefix = f'captures/{dup}/runs/{rid}/'
        destination = f'captures/{keep}/runs/{rid}/'
        # Keep legacy copies available for rollback, including their original upload names.
        for name in store.list(prefix):
            if name == repo.run_key(dup, rid):
                continue
            key = destination + name[len(prefix):]
            if not store.exists(key):
                store.put_bytes(key, store.get_bytes(name))
        result = repo.load_results(store, dup, rid)
        if result:
            store.put_json(repo.results_key(keep, rid),
                           repo.rename_result_photos(result, plan['source_photos'], plan['target_photos']))
        run = repo.get_run(store, rid)
        repo.save_run(store, dict(run, capture_id=keep), transfer_from=dup)
        log(f'{dup}: run {rid} moved to {keep}')
    for book, record in plan['feedback'].items():
        store.tables.put('books', keep, record['target'], record['anchor'])
        for name, table, partition in (('mark', 'marks', 'mark'), ('star', 'stars', 'book')):
            if record[name]:
                store.tables.put(table, partition, f"{keep}_{record['target']}", record[name])
    conversations.move_books(store, dup, keep, {book: fields['target'] for book, fields in plan['feedback'].items()})
    for book in plan['feedback']:
        store.tables.delete('marks', 'mark', f'{dup}_{book}')
        store.tables.delete('stars', 'book', f'{dup}_{book}')
        store.tables.delete('books', dup, book)
    for _, cid, fields in list(store.tables.rows('captures', 'capture')):
        if fields.get('merged_into') == dup:
            repo.save_capture(store, {'id': cid, 'created': fields.get('created'), 'merged_into': keep})
    repo.save_capture(store, {'id': dup, 'merged_into': keep})
    store.delete(CONSOLIDATION)
    log(f'{dup}: merged into {keep}')


def _merge(store, keep, dup, log):
    plan = _plan(store, keep, dup)
    store.put_json(CONSOLIDATION, plan, if_none_match=True)
    _complete(store, plan, log)


def _resume(store, log):
    if store.exists(MIGRATING):
        raise Conflict('Finish the rollout or rollback interval before consolidating Captures')
    try:
        plan = store.get_json(CONSOLIDATION)[0]
    except NotFound:
        return
    _complete(store, plan, log)


def merge(store, keep, dup, log=print):
    with store.mutate(maintenance=True):
        _resume(store, log)
        if repo.resolve_alias(store, dup) != keep:
            _merge(store, keep, dup, log)


def consolidate(store, apply=False, log=print):
    if apply:
        with store.mutate(maintenance=True):
            _resume(store, log)
            return _consolidate(store, apply, log)
    return _consolidate(store, apply, log)


def _consolidate(store, apply, log):
    found = groups(store, apply, log)
    for ids in found:
        log(('merging ' if apply else 'would merge ') + ', '.join(ids[1:]) + f' into {ids[0]}')
        if apply:
            for dup in ids[1:]:
                _merge(store, ids[0], dup, log)
    if not found:
        log('no captures share their photos')
    return found


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--apply', action='store_true')
    parser.add_argument('--local')
    args = parser.parse_args()
    consolidate(open_store(args.local), args.apply)
