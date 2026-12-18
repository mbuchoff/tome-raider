"""Captures and runs with table metadata and blob files."""
import datetime
import hashlib
import os
import secrets

from . import version
from .store import Conflict, NotFound
from .tables import decode, encode

WAITING = ('queued', 'running', 'deferred')


def readable(run):
    return run['status'] not in (*WAITING, 'paused', 'blocked')


SETTINGS = ('category', 'overrides', 'publishers', 'minimum', 'note', 'second_read')
RUN_FIELDS = ('capture_id', 'version', 'commit', 'created', 'started', 'finished', 'status', 'progress', 'error',
              'reread', 'settings', 'cap', 'cost', 'photos_read', 'spines', 'pulls', 'leads', 'unreadable', 'read_on_mac', 'inputs', 'order_at', 'paid_job')
CAPTURE_FIELDS = ('created', 'photos', 'settings', 'merged_into')
CAPTURE_JSON = ('photos', 'settings')
RUN_JSON = ('settings', 'cost', 'inputs')


# The old keys are read by the first-switch and rollback tools.
def capture_key(cid): return f'captures/{cid}/capture.json'
def marks_key(cid): return f'captures/{cid}/marks.json'
def run_key(cid, rid): return f'captures/{cid}/runs/{rid}/run.json'
ALIASES_KEY = 'captures/aliases.json'
STARS_KEY = 'walkthrough/stars.json'


def photo_key(cid, name): return f'captures/{cid}/photos/{name}'
def results_key(cid, rid): return f'captures/{cid}/runs/{rid}/results.json'
def paths_key(cid, rid): return f'captures/{cid}/runs/{rid}/paths.json'
def run_file_key(cid, rid, name): return f'captures/{cid}/runs/{rid}/files/{name}'


def now_iso(timespec='seconds'):
    return datetime.datetime.now(datetime.timezone.utc).isoformat(timespec=timespec)


def new_run_id(now=None):
    now = now or datetime.datetime.now(datetime.timezone.utc)
    return now.strftime('%Y%m%dT%H%M%SZ') + '-' + secrets.token_hex(2)


def valid_id(s):
    return isinstance(s, str) and s.isascii() and 0 < len(s) <= 40 and all(c.isalnum() or c == '-' for c in s)


def fingerprint(photos):
    return [hashlib.sha256(data).hexdigest() for data in photos]


def settings_from(photos):
    photo = photos[0] if photos else {}
    return {k: photo.get(k) for k in SETTINGS}


def _capture(cid, fields):
    capture = dict(decode(fields, CAPTURE_JSON), id=cid)
    capture['photos'] = [dict(p, **capture.get('settings', {})) for p in capture.get('photos', [])]
    return capture


def captures(store):
    return [_capture(cid, fields) for _, cid, fields in store.tables.rows('captures', 'capture')
            if not fields.get('merged_into')]


def find_capture(store, prints):
    return next((c['id'] for c in captures(store) if [p.get('sha256') for p in c['photos']] == prints), None)


def _capture_fields(capture):
    fields = {k: capture.get(k) for k in CAPTURE_FIELDS}
    fields['photos'] = [{k: p.get(k) for k in ('file', 'name', 'sha256')} for p in capture.get('photos', [])]
    fields['settings'] = capture.get('settings', settings_from(capture.get('photos') or []))
    return encode(fields, CAPTURE_JSON)


def save_capture(store, capture):
    store.tables.put('captures', 'capture', capture['id'], _capture_fields(capture))


def create_capture(store, photos, settings, cid=None, created=None):
    cid = cid or secrets.token_hex(6)
    entries = []
    for i, (name, data) in enumerate(photos, 1):
        file = f'upload{i}{os.path.splitext(name or "")[1].lower() or ".jpg"}'
        entries.append(dict(file=file, name=name or file, sha256=hashlib.sha256(data).hexdigest(), **settings))
    capture = dict(id=cid, created=created or now_iso(), photos=entries, settings=settings)
    fields = _capture_fields(capture)
    for entry, (_, data) in zip(entries, photos):
        store.put_bytes(photo_key(cid, entry['file']), data)
    store.tables.put('captures', 'capture', cid, fields, create=True)
    return capture


def load_capture(store, cid):
    capture = _capture(cid, store.tables.get('captures', 'capture', cid))
    if capture.get('merged_into'):
        raise NotFound(cid)
    return capture


def update_settings(store, cid, settings):
    capture = load_capture(store, cid)
    capture.setdefault('settings', {}).update({k: settings[k] for k in SETTINGS if k in settings})
    save_capture(store, capture)
    return load_capture(store, cid)


def reusable_run(runs, entry, settings):
    return next((run for run in runs if run['version'] == entry and run['settings'] == settings
                 and run['status'] in ('done', *WAITING)), None)


def run_photos(capture, run):
    settings = (run or {}).get('settings') or capture.get('settings') or settings_from(capture.get('photos') or [])
    return [dict(p, **settings) for p in capture['photos']]


def resolve_alias(store, cid):
    try:
        return store.tables.get('captures', 'capture', cid).get('merged_into')
    except NotFound:
        return None


def capture_ids(store):
    return [c['id'] for c in captures(store)]


def get_photo(store, cid, name):
    return store.get_bytes(photo_key(cid, name))


def start_run(store, cid, photo_cap, reread=False, settings=None, rid=None, order_at=None, paid_job=None):
    capture = load_capture(store, cid)
    cap = round(photo_cap * len(capture['photos']), 2)
    run = dict(id=rid or new_run_id(), capture_id=cid, created=now_iso('microseconds'), order_at=order_at, paid_job=paid_job, status='queued',
               progress='waiting to start', cap=cap, commit=(version.baseline() or {}).get('sha'), version=version.current()['id'],
               reread=reread, settings=settings if settings is not None else capture['settings'])
    save_run(store, run, create=True)
    return run


def _run(rid, fields):
    return {k: None for k in RUN_FIELDS} | decode(fields, RUN_JSON) | {'id': rid}


def get_run(store, rid):
    return _run(rid, store.tables.get('runs', 'run', rid))


def load_run(store, cid, rid):
    run = get_run(store, rid)
    if run['capture_id'] != cid:
        raise NotFound(rid)
    return run


def save_run(store, run, *, create=False, transfer_from=None):
    fields = {k: run.get(k) for k in RUN_FIELDS}
    if fields['cost']:
        fields['cost'] = {k: v for k, v in fields['cost'].items() if k != 'cap'}
    match = None
    if not create:
        try:
            existing, match = store.tables.read('runs', 'run', run['id'])
        except NotFound:
            create = True
        else:
            if existing['capture_id'] not in (run['capture_id'], transfer_from):
                raise Conflict(f"Run {run['id']} belongs to another Capture")
    store.tables.put('runs', 'run', run['id'], encode(fields, RUN_JSON), create=create, match=match)


def all_runs(store):
    return sorted((_run(rid, fields) for _, rid, fields in store.tables.rows('runs', 'run')), key=_when, reverse=True)


def list_runs(store, cid):
    return sorted((_run(rid, fields) for _, rid, fields in store.tables.rows('runs', 'run', field=('capture_id', cid))),
                  key=_when, reverse=True)


def stamp(value):
    if value:
        try:
            instant = datetime.datetime.fromisoformat(value)
        except ValueError:
            try:
                instant = datetime.datetime.strptime(value.split('-')[0], '%Y%m%dT%H%M%SZ')
            except ValueError:
                return None
        return instant.replace(tzinfo=instant.tzinfo or datetime.timezone.utc).astimezone(datetime.timezone.utc)
    return None


def _when(run):
    rid = run.get('id', '')
    instant = stamp(run.get('created')) or stamp(rid) or datetime.datetime.min.replace(tzinfo=datetime.timezone.utc)
    return stamp(run.get('order_at')) or instant, instant, rid


def latest_run(store, cid, done_only=False):
    return next((r for r in list_runs(store, cid) if not done_only or r['status'] not in ('queued', 'running')), None)


def rename_result_photos(results, source_photos, target_photos):
    names = {old['file']: new['file'] for old, new in zip(source_photos, target_photos)}
    return dict(results, photos=[dict(photo, file=names.get(photo['file'], photo['file']))
                                 for photo in results.get('photos', [])])


def load_results(store, cid, rid):
    try:
        return store.get_json(results_key(cid, rid))[0]
    except NotFound:
        return None


def photos_read(run, capture, results=None):
    if run.get('photos_read') is not None:
        return run['photos_read']
    if results is not None:
        return len(results.get('photos') or [])
    return len(capture['photos']) if run.get('status') == 'done' else None


def put_run_file(store, cid, rid, name, data):
    store.put_bytes(run_file_key(cid, rid, name), data)


def get_run_file(store, cid, rid, name):
    return store.get_bytes(run_file_key(cid, rid, name))


def run_counts(results):
    photos = results.get('photos') or []
    return dict(photos_read=len(photos), pulls=sum(len(p.get('pulls') or []) for p in photos),
                leads=sum(len(p.get('leads') or []) for p in photos), spines=sum(p.get('books') or 0 for p in photos),
                unreadable=sum(p.get('unreadable') or 0 for p in photos))
