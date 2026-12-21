"""Capture Books are created by feedback; each points to its last marked or starred spine scan."""
from collections import defaultdict
import difflib
from functools import lru_cache
import re
from threading import RLock
import secrets

from azure.core.exceptions import ResourceNotFoundError

from . import flowchart, repo
from .store import NotFound

_locks = [RLock() for _ in range(64)]


def lock(cid):
    return _locks[hash(cid) % len(_locks)]


@lru_cache(maxsize=256)
def _finished_scans(store, cid, rid, finished):
    capture = repo.load_capture(store, cid)
    return tuple(flowchart.spine_scans(capture['photos'], repo.load_results(store, cid, rid)))


def scans(store, run):
    if not repo.readable(run):
        return ()
    return _finished_scans(store, run['capture_id'], run['id'], run.get('finished'))


def _norm(s):
    s = (s or '').lower().replace('’', "'")
    if 'unreadable' in s: return ''
    s = re.sub(r'\(.*?\)|\?|\.\.\.|…', ' ', s)
    return re.sub(r'\s+', ' ', re.sub(r"[^a-z0-9' ]", ' ', s)).strip()


def _similar(a, b):
    """Titles that could be one book read twice; an unread title matches anything."""
    a, b = _norm(a), _norm(b)
    return not a or not b or a in b or b in a or difflib.SequenceMatcher(None, a, b).ratio() >= 0.6


def _overlap(a, b):
    """Shares of the narrower and of the shorter box the two have in common; a box without heights counts as overlapping."""
    ox = min(a['x1'], b['x1']) - max(a['x0'], b['x0'])
    fx = ox / max(1, min(a['x1'] - a['x0'], b['x1'] - b['x0'])) if ox > 0 else 0
    if None in (a.get('y0'), a.get('y1'), b.get('y0'), b.get('y1')): return fx, 1.0
    oy = min(a['y1'], b['y1']) - max(a['y0'], b['y0'])
    return fx, (oy / max(1, min(a['y1'] - a['y0'], b['y1'] - b['y0'])) if oy > 0 else 0)


def match(sources, targets):
    """One spine scan per Book. Exact matches are reserved before comparing boxes in other runs."""
    by_id = {s['id']: s for s in targets}
    assigned = {}
    ambiguous = set()
    taken = set()
    for book, (source, same_run) in sources.items():
        if same_run and source['id'] in by_id:
            if source['id'] in taken:
                ambiguous.add(book)
            else:
                assigned[book] = source['id']
                taken.add(source['id'])
    pairs = []
    for book, (source, same_run) in sources.items():
        if same_run or book in assigned:
            continue
        a = source['reading']
        if a.get('x0') is None or a.get('x1') is None:
            continue
        choices = []
        for target in targets:
            b = target['reading']
            if target['id'] in taken or source['photo'] != target['photo']:
                continue
            if abs(a['shelf'] - b['shelf']) > 1 or not _similar(a.get('title'), b.get('title')):
                continue
            fx, fy = _overlap(a, b)
            if fx >= .5 and fy >= 1 / 3:
                choices.append((fx + fy + (.5 if a['shelf'] == b['shelf'] else 0), target['id']))
        choices.sort(reverse=True)
        if len(choices) > 1 and choices[0][0] == choices[1][0]:
            ambiguous.add(book)
        else:
            pairs.extend((score, book, scan) for score, scan in choices)
    for _, book, scan in sorted(pairs, reverse=True):
        if book not in assigned and scan not in taken:
            assigned[book] = scan
            taken.add(scan)
    return assigned, ambiguous


def _book_references(store, **filters):
    try:
        yield from store.tables.rows('references', columns=(), **filters)
    except ResourceNotFoundError as exc:
        if exc.error_code != 'TableNotFound':
            raise


def referenced_book_keys(store, cid=None):
    prefix = f'book:{cid}:' if cid is not None else 'book:'
    return {tuple(key.split(':')[1:]) for _, key, _ in _book_references(store, prefix=prefix)}


def placement_records(store, cid=None):
    """Active feedback and all Book References that can reserve a spine."""
    return feedback(store, cid, include=referenced_book_keys(store, cid))


def delete_unreferenced_anchor(store, cid, book):
    if next(_book_references(store, row_key=f'book:{cid}:{book}'), None) is None:
        store.tables.delete('books', cid, book)


def feedback(store, cid=None, *, include=()):
    prefix = f'{cid}_' if cid else None
    marks_by_key = {row: fields for _, row, fields in store.tables.rows('marks', 'mark', prefix=prefix)}
    stars_by_key = {row: fields for _, row, fields in store.tables.rows('stars', 'book', prefix=prefix)}
    records = {}
    for capture, book, fields in store.tables.rows('books', cid):
        key = f'{capture}_{book}'
        mark, star = marks_by_key.get(key), stars_by_key.get(key)
        if mark or star or (capture, book) in include:
            records[(capture, book)] = dict(fields, mark=mark, star=star)
    return records


def sources(store, cid, records, runs=None):
    by_run = defaultdict(dict)
    for (capture, book), record in records.items():
        if capture == cid:
            by_run[record['run_id']][record['spine_scan']] = book
    found = {}
    for rid, wanted in by_run.items():
        try:
            run = runs.get(rid) if runs is not None else repo.load_run(store, cid, rid)
        except NotFound:
            continue
        for scan in scans(store, run) if run else ():
            if scan['id'] in wanted:
                found[wanted[scan['id']]] = (scan, rid)
    return found


def placed(store, run, records=None, reference=None):
    cid = run['capture_id']
    if reference is None:
        if records is None:
            records = placement_records(store, cid)
        reference = sources(store, cid, records)
    mapped, ambiguous = match({book: (s, rid == run['id']) for book, (s, rid) in reference.items()}, scans(store, run))
    return mapped, ambiguous


def recover_feedback(store, cid):
    key = f'feedback/changes/{cid}.json'
    try:
        pending = store.get_json(key)[0]
    except NotFound:
        return
    book = pending['book']
    row = f'{cid}_{book}'
    for table, partition, field in (('marks', 'mark', 'mark'), ('stars', 'book', 'star')):
        if field not in pending:
            continue
        if pending[field]:
            store.tables.put(table, partition, row, pending[field])
        else:
            store.tables.delete(table, partition, row)
    store.tables.put('books', cid, book, pending['anchor'])
    store.delete(key)


def update(store, run, spine_id, *, mark_fields=None, starred=None):
    cid = run['capture_id']
    with lock(cid):
        recover_feedback(store, cid)
        return _update(store, run, spine_id, mark_fields, starred)


def _update(store, run, spine_id, mark_fields, starred):
    cid, rid = run['capture_id'], run['id']
    if not any(s['id'] == spine_id for s in scans(store, run)):
        raise NotFound(spine_id)
    records = placement_records(store, cid)
    matched, _ = placed(store, run, records)
    book = next((book for book, scan in matched.items() if scan == spine_id), None)
    record = records.get((cid, book), {})
    old_mark = record.get('mark')
    mark = dict(old_mark or {})
    star = record.get('star')
    now = repo.now_iso('microseconds')
    if mark_fields is not None:
        mark.update(mark_fields)
        if mark.get('should_pull') is None:
            mark.pop('should_pull', None)
        if 'should_pull' in mark or mark.get('note'):
            mark.update(at=now, note=mark.get('note', ''))
        else:
            mark = {}
    if starred is not None:
        star = {'at': now} if starred else None
    if mark or star:
        book = book or secrets.token_hex(6)
    if book:
        key = f'{cid}_{book}'
        anchor = None
        if mark or star:
            anchor = dict(run_id=rid, spine_scan=spine_id)
            if not record:
                store.tables.put('books', cid, book, anchor)
            elif any(record.get(field) != anchor[field] for field in anchor):
                pending = dict(book=book, anchor=anchor)
                if mark_fields is not None:
                    pending['mark'] = mark
                if starred is not None:
                    pending['star'] = star
                store.put_json(f'feedback/changes/{cid}.json', pending, if_none_match=True)
                recover_feedback(store, cid)
                return dict(book=book, should_pull=mark.get('should_pull'), note=mark.get('note', ''),
                            at=mark.get('at'), starred=bool(star))
        try:
            if mark_fields is not None:
                if mark:
                    store.tables.put('marks', 'mark', key, mark)
                else:
                    store.tables.delete('marks', 'mark', key)
            if starred is not None:
                if star:
                    store.tables.put('stars', 'book', key, star)
                else:
                    store.tables.delete('stars', 'book', key)
        except Exception:
            if not record:
                try:
                    saved = feedback(store, cid).get((cid, book))
                except Exception:
                    # Keep the anchor when we cannot confirm the child's write failed.
                    saved = True
                if not saved:
                    store.tables.delete('books', cid, book)
            raise
        if anchor and record:
            store.tables.put('books', cid, book, anchor)
        if not anchor:
            delete_unreferenced_anchor(store, cid, book)
    return dict(book=book if mark or star else None, should_pull=mark.get('should_pull'), note=mark.get('note', ''),
                at=mark.get('at'), starred=bool(star))
