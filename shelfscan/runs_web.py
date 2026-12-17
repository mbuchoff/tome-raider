"""Authenticated Runs, Flowcharts, Marked books and feedback routes."""
from collections import Counter, defaultdict
from functools import lru_cache
from io import BytesIO
from pathlib import Path

from flask import Blueprint, abort, current_app, request, send_from_directory, url_for

from . import books, flowchart, images, repo, version
from .store import NotFound

bp = Blueprint('runs', __name__)
PAGES = Path(version.HERE, 'pages')


def store():
    return current_app.config['STORE']


def versions(storage, runs=None):
    known = version.entries()
    recorded = {partition: row['label'] for partition, key, row in storage.tables.rows('compare')
                if key == 'about' and row.get('label')}
    labels = version.labels(known, recorded, {r['version'] for r in runs if r.get('version')} if runs is not None
                            else {r['version'] for r in repo.all_runs(storage) if r.get('version')})
    return [{k: entry[k] for k in ('id', 'at', 'what', 'changes', 'flowchart')} | {'label': labels[entry['id']]}
            for entry in known if entry['id'] in labels]


@bp.get('/runs')
def page():
    return send_from_directory(PAGES / 'runs', 'index.html')


@bp.get('/flowcharts')
@bp.get('/marked')
@bp.get('/compare')
def review_page():
    return send_from_directory(PAGES / 'marked', 'index.html')


@bp.get('/review-assets/<name>')
def assets(name):
    return send_from_directory(PAGES / 'shared', name)


@bp.get('/versions.json')
def version_rows():
    return {'versions': versions(store())}


@bp.get('/flowcharts/<chart>.json')
def drawing(chart):
    try:
        return flowchart.read(chart)
    except FileNotFoundError:
        abort(404)


def _get_run(rid):
    if not repo.valid_id(rid):
        abort(404)
    try:
        return repo.get_run(store(), rid)
    except NotFound:
        abort(404)


def _public_scan(scan, book, starred):
    return {k: v for k, v in scan.items() if k != 'reading'} | {'book': book, 'starred': starred}


def _run_stars(storage):
    return {rid: fields for _, rid, fields in storage.tables.rows('stars', 'run')}


@bp.get('/runs.json')
def run_rows():
    storage = store()
    runs = repo.all_runs(storage)
    captures = {capture['id']: capture for capture in repo.captures(storage)}
    records = books.feedback(storage)
    by_capture = defaultdict(dict)
    for (cid, book), record in records.items():
        by_capture[cid][(cid, book)] = record
    by_run = {r['id']: r for r in runs}
    reference = {cid: books.sources(storage, cid, records_, by_run) for cid, records_ in by_capture.items()}
    starred = _run_stars(storage)
    out = []
    for run in runs:
        cid = run['capture_id']
        if cid not in captures:
            continue
        fields = ('id', 'created', 'status', 'version', 'spines', 'pulls', 'leads', 'commit')
        photos = repo.run_photos(captures[cid], run)
        cats = {p.get('category') for p in photos} | {cat for p in photos for cat in (p.get('overrides') or {}).values()}
        placed, _ = books.placed(storage, run, by_capture[cid], reference[cid]) if cid in reference else ({}, set())
        scans = {s['id']: s for s in books.scans(storage, run)} if placed else {}
        marks = {book: records[(cid, book)]['mark'] for book in placed if records[(cid, book)]['mark']}
        disagrees = sum(mark['should_pull'] != (scans[placed[book]]['outcome'] in ('pull', 'lead'))
                        for book, mark in marks.items() if 'should_pull' in mark)
        out.append({k: run[k] for k in fields} | dict(capture=cid, photos=len(photos), cats=sorted(c for c in cats if c),
                   marked=len(marks), disagrees=disagrees, starred=run['id'] in starred,
                   books_starred=sum(bool(records[(cid, book)]['star']) for book in placed)))
    return {'runs': out}


@lru_cache(maxsize=256)
def photo_size(storage, cid, name):
    try:
        return images.load(BytesIO(repo.get_photo(storage, cid, name))).size
    except (OSError, NotFound):
        return None, None


@bp.get('/runs/<rid>.json')
def run_view(rid):
    storage = store()
    run = _get_run(rid)
    cid = run['capture_id']
    capture = repo.load_capture(storage, cid)
    records = books.feedback(storage, cid)
    placed, _ = books.placed(storage, run, records)
    scan_books = {sid: book for book, sid in placed.items()}
    scans = []
    for scan in books.scans(storage, run):
        book = scan_books.get(scan['id'])
        scans.append(_public_scan(scan, book, bool(book and records[(cid, book)]['star'])))
    results = repo.load_results(storage, cid, rid) if run['status'] not in ('queued', 'running') else None
    names_read = {p['file'] for p in (results or {}).get('photos', [])}
    photos = []
    for i, photo in enumerate(capture['photos'], 1):
        width, height = photo_size(storage, cid, photo['file'])
        photos.append(dict(address=url_for('photo_thumb', cid=cid, size='lg', name=photo['file']),
                           width=width, height=height, name=photo['name'],
                           image=url_for('image_page', cid=cid, n=i, run=rid),
                           read=photo['file'] in names_read))
    paths = None
    if run['status'] not in ('queued', 'running'):
        try:
            paths = storage.get_json(repo.paths_key(cid, rid))[0]
        except NotFound:
            pass
    run.update(marked=sum(bool(records[(cid, book)]['mark']) for book in placed),
               starred=rid in _run_stars(storage), books_starred=sum(scan['starred'] for scan in scans))
    return {'run': run, 'photos': photos, 'spine_scans': scans, 'paths': paths}


@bp.get('/runs/stars.json')
def get_run_stars():
    return {'stars': _run_stars(store())}


def _body(required, optional=()):
    data = request.get_json(silent=True)
    if not isinstance(data, dict) or not set(required) <= data.keys() or data.keys() - set((*required, *optional)):
        abort(400)
    return data


@bp.post('/runs/stars')
def set_run_star():
    data = _body(('run_id', 'starred'))
    if not isinstance(data['starred'], bool):
        abort(400)
    rid = _get_run(data['run_id'])['id']
    storage = store()
    if data['starred']:
        storage.tables.put('stars', 'run', rid, {'at': repo.now_iso('microseconds')})
    else:
        storage.tables.delete('stars', 'run', rid)
    return {'ok': True, 'stars': _run_stars(storage)}


@bp.get('/marks.json')
def feedback_rows():
    marks, stars = [], []
    for (capture, book), record in books.feedback(store()).items():
        if record['mark']:
            marks.append(dict(record['mark'], capture=capture, book=book,
                              run_id=record['run_id'], spine_scan=record['spine_scan']))
        if record['star']:
            stars.append(dict(record['star'], capture=capture, book=book))
    return {'marks': marks, 'stars': stars}


def _book_change(data, **changes):
    sid = data['spine_scan']
    if not isinstance(sid, str) or not sid.isascii() or len(sid) > 24 or sid.count('-') != 1 or not all(
            part.isdigit() and int(part) for part in sid.split('-')):
        abort(400)
    try:
        return dict(books.update(store(), _get_run(data['run_id']), sid, **changes), ok=True)
    except NotFound:
        abort(404)


@bp.post('/marks')
def set_mark():
    data = _body(('run_id', 'spine_scan'), ('should_pull', 'note'))
    changes = {k: data[k] for k in ('should_pull', 'note') if k in data}
    if not changes or (changes.get('should_pull') is not None and not isinstance(changes['should_pull'], bool)):
        abort(400)
    if 'note' in changes:
        if not isinstance(changes['note'], str) or len(changes['note']) > 500:
            abort(400)
        changes['note'] = changes['note'].strip()
    result = _book_change(data, mark_fields=changes)
    result.pop('starred')
    return result


@bp.post('/books/stars')
def set_book_star():
    data = _body(('run_id', 'spine_scan', 'starred'))
    if not isinstance(data['starred'], bool):
        abort(400)
    result = _book_change(data, starred=data['starred'])
    return {k: result[k] for k in ('ok', 'book', 'starred')}


@bp.get('/marked.json')
def marked_books():
    storage = store()
    records = books.feedback(storage)
    runs = repo.all_runs(storage)
    run_lookup = {r['id']: r for r in runs}
    by_capture = defaultdict(list)
    for run in runs:
        by_capture[run['capture_id']].append(run)
    selected = request.args.get('version')
    out = []
    counts = Counter()
    for cid in {capture for capture, _ in records}:
        reference = books.sources(storage, cid, records, run_lookup)
        seen = defaultdict(dict)
        for run in by_capture[cid]:
            mapped, _ = books.placed(storage, run, records, reference)
            if not mapped:
                continue
            scans = {s['id']: s for s in books.scans(storage, run)}
            for book, sid in mapped.items():
                seen[book].setdefault(run['version'], (run, scans[sid]))
                seen[book].setdefault(None, (run, scans[sid]))
        for book, (source, source_rid) in reference.items():
            record = records[(cid, book)]
            for vid in seen[book]:
                if vid and record['mark']:
                    counts[vid] += 1
            run_scan = seen[book].get(selected)
            if not run_scan:
                continue
            run, scan = run_scan
            out.append(dict(capture=cid, book=book, run_id=run['id'], version=run['version'], spine_scan=scan['id'],
                            title=scan['title'] or source['title'], author=scan['author'], mark=record['mark'],
                            starred=bool(record['star']), outcome=scan['outcome'], value=scan['value'],
                            now=None, source_run=source_rid))
    return {'books': sorted(out, key=lambda b: (b['mark'] or {}).get('at', ''), reverse=True), 'counts': counts}
