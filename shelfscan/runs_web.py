"""Authenticated Runs, Flowcharts, Marked books and feedback routes."""
from collections import Counter, defaultdict
from functools import lru_cache
from io import BytesIO
from pathlib import Path

from flask import Blueprint, abort, current_app, render_template, request, send_from_directory, url_for

from . import books, compare, conversations, flowchart, images, repo, reread, version
from .store import Conflict, NotFound

PAGES = Path(version.HERE, 'pages')
bp = Blueprint('runs', __name__, template_folder=str(PAGES))


def store():
    return current_app.config['STORE']


def versions(storage, runs=None):
    known = version.entries()
    labels = compare.label_map(storage, repo.all_runs(storage) if runs is None else runs)
    entries = sorted(known, key=lambda entry: version.label_order(labels[entry['id']]) if entry['id'] in labels else (0, 0))
    return [{k: entry[k] for k in ('id', 'at', 'what', 'changes', 'flowchart')} | {'label': labels[entry['id']]}
            for entry in map(flowchart.presentation, entries) if entry['id'] in labels]


@bp.get('/runs')
def page():
    return render_template('runs/index.html', main_tab=request.path)


@bp.get('/flowcharts')
@bp.get('/marked')
@bp.get('/compare')
def review_page():
    title = {'/flowcharts': 'Flowcharts', '/marked': 'Marked books', '/compare': 'Compare'}[request.path]
    return render_template('marked/index.html', title=title, main_tab=request.path)


@bp.get('/review-assets/<name>')
def assets(name):
    return send_from_directory(PAGES / 'shared', name)


@bp.get('/versions.json')
def version_rows():
    return {'versions': versions(store())}


@bp.get('/flowcharts/counts.json')
def flowchart_counts():
    scope = compare.Scope(store())
    issues = defaultdict(set)
    for cid, runs in scope.by_capture.items():
        for run in runs:
            mapped, _ = scope.placements[run['id']]
            for book in mapped:
                if (cid, book) in scope.records:
                    issues[run['version']].add((cid, book))
    return {'runs': Counter(run['version'] for run in scope.runs),
            'counts': {key: len(books_) for key, books_ in issues.items()}}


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
    return {k: v for k, v in scan.items() if k not in ('reading', 'comps', 'basis', 'assessment_notes')} | {
        'book': book, 'starred': starred}


def _run_stars(storage):
    return {rid: fields for _, rid, fields in storage.tables.rows('stars', 'run')}


@bp.get('/runs.json')
def run_rows():
    storage = store()
    runs = repo.all_runs(storage)
    scope = compare.Scope(storage, include_stars=True, runs=runs)
    captures = scope.captures
    records = scope.records
    starred = _run_stars(storage)
    out = []
    for run in runs:
        cid = run['capture_id']
        if cid not in captures:
            continue
        fields = ('id', 'created', 'status', 'version', 'spines', 'pulls', 'leads', 'commit')
        photos = repo.run_photos(captures[cid], run)
        cats = {p.get('category') for p in photos} | {cat for p in photos for cat in (p.get('overrides') or {}).values()}
        placed, _ = scope.placements.get(run['id'], ({}, set()))
        scans = scope.scans(run) if placed else {}
        feedback = {book: records[(cid, book)] for book in placed if (cid, book) in records}
        marks = {book: row['mark'] for book, row in feedback.items() if row['mark']}
        disagrees = sum(mark['should_pull'] != (scans[placed[book]]['outcome'] in ('pull', 'lead'))
                        for book, mark in marks.items() if 'should_pull' in mark)
        out.append({k: run[k] for k in fields} | dict(capture=cid, photos=len(photos), cats=sorted(c for c in cats if c),
                   marked=len(marks), disagrees=disagrees, starred=run['id'] in starred,
                   books_starred=sum(bool(row['star']) for row in feedback.values())))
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
    records = books.placement_records(storage, cid)
    placed, _ = books.placed(storage, run, records)
    scan_books = {sid: book for book, sid in placed.items()}
    scans = []
    source_scans = books.scans(storage, run)
    for scan in source_scans:
        book = scan_books.get(scan['id'])
        scans.append(_public_scan(scan, book, bool(book and records[(cid, book)]['star'])))
    results = repo.load_results(storage, cid, rid) if repo.readable(run) else None
    names_read = {p['file'] for p in (results or {}).get('photos', [])}
    photos = []
    for i, photo in enumerate(capture['photos'], 1):
        width, height = photo_size(storage, cid, photo['file'])
        photos.append(dict(address=url_for('photo_thumb', cid=cid, size='lg', name=photo['file']),
                           width=width, height=height, name=photo['name'],
                           image=url_for('image_page', cid=cid, n=i, run=rid),
                           read=photo['file'] in names_read))
    paths = None
    if repo.readable(run):
        try:
            paths = storage.get_json(repo.paths_key(cid, rid))[0]
        except NotFound:
            pass
    for scan in scans:
        reason = (paths or {}).get('skipped_reasons', {}).get(scan['id'])
        if reason is not None and run['version'] not in flowchart.revisions():
            scan['reason'] = reason
            scan['reason_worked_out'] = True
    run.update(marked=sum(bool(records[(cid, book)]['mark']) for book in placed),
               starred=rid in _run_stars(storage), books_starred=sum(scan['starred'] for scan in scans))
    order_at, created, run_id = repo._when(run)
    response = {'run': run, 'order': [order_at.isoformat(timespec='microseconds'),
                                     created.isoformat(timespec='microseconds'), run_id],
                'photos': photos, 'spine_scans': scans,
                'paths': {key: value for key, value in paths.items() if key != 'visits'} if paths else paths}
    selected = next((scan for scan in source_scans if scan['id'] == request.args.get('spine')), None)
    if selected is not None and run['version'] in flowchart.revisions():
        filename = capture['photos'][selected['photo'] - 1]['file']
        photo = next((p for p in (results or {}).get('photos', []) if p['file'] == filename), {})
        chart, visits = flowchart.present(run, selected, photo, paths or {})
        response['route'] = {'flowchart': chart['id'], 'visits': visits,
                             'worked_out': selected['id'] not in (paths or {}).get('visits', {})}
    return response


@bp.get('/runs/stars.json')
def get_run_stars():
    return {'stars': _run_stars(store())}


def _body(required, optional=()):
    data = request.get_json(silent=True)
    if not isinstance(data, dict) or not set(required) <= data.keys() or data.keys() - set((*required, *optional)):
        abort(400)
    return data


def _run_star(rid, starred):
    if not isinstance(starred, bool):
        abort(400)
    storage = store()
    with storage.mutate():
        rid = _get_run(rid)['id']
        if starred:
            try:
                storage.tables.put('stars', 'run', rid, {'at': repo.now_iso('microseconds')}, create=True)
            except Conflict:
                pass
        else:
            storage.tables.delete('stars', 'run', rid)
    return {'ok': True, 'stars': _run_stars(storage)}


@bp.route('/runs/<rid>/star', methods=('PUT', 'DELETE'))
def run_star(rid):
    return _run_star(rid, request.method == 'PUT')


# Keep the three older feedback requests until the next deploy for pages already open.
@bp.post('/runs/stars')
def set_run_star():
    data = _body(('run_id', 'starred'))
    return _run_star(data['run_id'], data['starred'])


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
        storage = store()
        with storage.mutate():
            return dict(books.update(storage, _get_run(data['run_id']), sid, **changes), ok=True)
    except NotFound:
        abort(404)


def _mark(rid, sid, changes):
    if not changes or (changes.get('should_pull') is not None and not isinstance(changes['should_pull'], bool)):
        abort(400)
    if 'note' in changes:
        if not isinstance(changes['note'], str) or len(changes['note']) > 500:
            abort(400)
        changes['note'] = changes['note'].strip()
    result = _book_change({'run_id': rid, 'spine_scan': sid}, mark_fields=changes)
    result.pop('starred')
    return result


@bp.patch('/runs/<rid>/spine-scans/<sid>/mark')
def mark(rid, sid):
    return _mark(rid, sid, _body((), ('should_pull', 'note')))


@bp.post('/marks')
def set_mark():
    data = _body(('run_id', 'spine_scan'), ('should_pull', 'note'))
    return _mark(data.pop('run_id'), data.pop('spine_scan'), data)


def _book_star(rid, sid, starred):
    if not isinstance(starred, bool):
        abort(400)
    result = _book_change({'run_id': rid, 'spine_scan': sid}, starred=starred)
    return {k: result[k] for k in ('ok', 'book', 'starred')}


@bp.route('/runs/<rid>/spine-scans/<sid>/star', methods=('PUT', 'DELETE'))
def book_star(rid, sid):
    return _book_star(rid, sid, request.method == 'PUT')


@bp.post('/books/stars')
def set_book_star():
    data = _body(('run_id', 'spine_scan', 'starred'))
    return _book_star(data['run_id'], data['spine_scan'], data['starred'])


@bp.get('/marked.json')
def marked_books():
    storage = store()
    thread = request.args.get('conversation')
    attached = set()
    if thread:
        try:
            conversations.conversation(storage, thread)
        except NotFound:
            abort(404)
        attached = {(ref['capture'], ref['book']) for ref in conversations.references(storage, thread)
                    if ref['kind'] == 'book'}
    scope = compare.Scope(storage, include_stars=True, include_books=attached)
    records, runs = scope.records, scope.runs
    selected = request.args.get('version') or None
    labels = compare.label_map(storage, runs)
    selected_group = {key for key, label in labels.items() if label.split('.')[0] == selected}
    only_marked = request.args.get('filter') != 'starred'
    out = []
    counts = Counter()
    current = version.current()['id']
    now = compare.Side(scope, current)
    reread = compare.Side(scope, f'rerun:{current}')
    for cid in {capture for capture, _ in records}:
        reference = scope.source[cid]
        seen = defaultdict(dict)
        finished = {}
        for run in scope.by_capture[cid]:
            mapped, _ = scope.placements[run['id']]
            if not mapped:
                continue
            scans = scope.scans(run)
            for book, sid in mapped.items():
                seen[book].setdefault(run['version'], (run, scans[sid]))
                seen[book].setdefault(None, (run, scans[sid]))
                if run['version'] == current and run['status'] == 'done':
                    finished.setdefault(book, (run, scans[sid]))
        for book, (source, source_rid) in reference.items():
            record = records.get((cid, book))
            if record is None:
                continue
            for vid in seen[book]:
                if vid and record['mark']:
                    counts[vid] += 1
            candidates = [pair for key, pair in seen[book].items() if key in selected_group]
            run_scan = max(candidates, key=lambda pair: repo._when(pair[0]), default=None) if selected_group else seen[book].get(selected)
            if not run_scan or (only_marked and not record['mark'] and (cid, book) not in attached):
                continue
            run, scan = run_scan
            current_run, current_scan = finished.get(book, (None, None))
            actual = compare._observed(storage, current_run, current_scan) if current_run else None
            paid, paid_gap = reread.book(cid, book) if reread.metadata else (None, None)
            paid_run = scope.by_run.get((paid or {}).get('new_run'), {})
            if actual and (not paid or repo._when(current_run) >= repo._when(paid_run)):
                now_row = actual
            elif paid:
                now_row = paid if not paid_gap else dict(gap=paid_gap)
            else:
                now_row, gap = now.book(cid, book)
                if not now_row or gap:
                    now_row = dict(gap=gap or 'awaiting')
            out.append(dict(capture=cid, book=book, run_id=run['id'], version=run['version'], spine_scan=scan['id'],
                            title=scan['title'] or source['title'], author=scan['author'], mark=record['mark'],
                            starred=bool(record['star']), outcome=scan['outcome'], value=scan['value'],
                            now=now_row, source_run=source_rid))
    return {'books': sorted(out, key=lambda b: repo._when({'id': b['book'], 'created': (b['mark'] or {}).get('at')}), reverse=True), 'counts': counts}


@bp.get('/compare.json')
def comparison():
    storage = store()
    runs = repo.all_runs(storage)
    sides = compare.sides(storage, runs)
    result = {'sides': sides}
    before, after = request.args.get('before'), request.args.get('after')
    if before is None and after is None:
        return result
    choices = {side['id']: side for side in sides}
    if before not in choices or after not in choices:
        abort(400)
    scope = compare.Scope(storage, runs=runs)
    first, second = choices[before], choices[after]
    if first['scorable'] and second['scorable']:
        result.update(compare.compare(scope, before, after))
    else:
        result.update(compare.drawings_only(scope, first, second))
    return result


@bp.get('/compare/drawing.json')
def comparison_drawing():
    storage = store()
    side = next((row for row in compare.sides(storage, repo.all_runs(storage))
                 if row['id'] == request.args.get('side')), None)
    if not side or not side.get('drawing'):
        abort(404)
    try:
        return storage.get_json(side['drawing'])[0]
    except NotFound:
        abort(404)


@bp.get('/compare/rerun.json')
def reread_status():
    key = request.args.get('version')
    if key not in {entry['id'] for entry in version.entries()}:
        abort(404)
    config = current_app.config
    return reread.status(store(), f'rerun:{key}', config['SCAN_HOME'], config['DAILY_CAP'], config['PHOTO_CAP'])


@bp.post('/compare/rerun')
def reread_start():
    data = _body(('version',), ('quote',))
    key = data['version']
    if key != version.current()['id']:
        abort(409)
    config = current_app.config
    partition = f'rerun:{key}'
    try:
        storage = store()
        queued = reread.start(storage, partition, config['SCAN_HOME'], config['DAILY_CAP'], config['PHOTO_CAP'],
                              quote=data.get('quote'))
    except OverflowError as exc:
        return {'error': str(exc)}, 429
    except (Conflict, NotFound, ValueError) as exc:
        return {'error': str(exc)}, 409
    if queued:
        config['QUEUE_REREAD'](partition)
    return reread.status(store(), partition, config['SCAN_HOME'], config['DAILY_CAP'], config['PHOTO_CAP'])
