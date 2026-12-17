"""Resumable rereads for marked captures, with a per-day spending limit."""
from collections import defaultdict
import hashlib
import json
from pathlib import Path
import threading

from . import books, compare, credit, flowchart, pipeline, repo, replay, version
from .store import Conflict, NotFound
from .tables import decode, encode

JOB_JSON = ('settings', 'source_runs', 'photos', 'run', 'sources')
_job_lock = threading.RLock()


def targets(scope, *, exclude=()):
    """One fresh read per capture/settings pair, using the runs that the marks score on."""
    grouped = defaultdict(dict)
    for cid, book in scope.records:
        for run in scope.by_capture[cid]:
            if run['id'] in exclude or book not in scope.placements[run['id']][0]:
                continue
            settings = run['settings']
            signature = json.dumps(settings, sort_keys=True, separators=(',', ':'))
            item = grouped[cid].setdefault(signature, dict(capture=cid, settings=settings, source_runs=[], sources={}))
            if run['id'] not in item['source_runs']:
                item['source_runs'].append(run['id'])
            item['sources'][book] = run['id']
            break
    out = {}
    for cid, groups in grouped.items():
        capture = repo.load_capture(scope.store, cid)
        for signature, target in groups.items():
            suffix = '_' + hashlib.sha256(signature.encode()).hexdigest()[:12] if len(groups) > 1 else ''
            target['photos'] = [p['sha256'] for p in capture['photos']]
            target['source_runs'].sort(key=lambda id_: repo._when(repo.get_run(scope.store, id_)), reverse=True)
            target['source_run'] = target['source_runs'][0]
            target['state'] = 'queued'
            out[f'job_{cid}{suffix}'] = target
    return out


def _get(store, partition, key):
    try:
        return decode(store.tables.get('compare', partition, key), JOB_JSON)
    except NotFound:
        return None


def _set(store, partition, key, fields, *, create=False):
    store.tables.put('compare', partition, key, encode(fields, JOB_JSON), create=create)


def rows(store, partition):
    return {key: decode(row, JOB_JSON) for _, key, row in store.tables.rows('compare', partition, prefix='job_')}


def partitions(store):
    return {key: row for key, _, row in store.tables.rows('compare', row_key='about') if key.startswith('rerun:')}


def reservation_ids(store):
    return {row['new_run'] for partition in partitions(store) for row in rows(store, partition).values() if row.get('new_run')}


def _estimate(store, group, photo_cap):
    runs = repo.list_runs(store, group['capture'])
    recent = next((r for r in runs if r['status'] == 'done' and r['settings'] == group['settings']
                   and (r.get('cost') or {}).get('spent') and not r['cost'].get('cached_calls')), None)
    return recent['cost']['spent'] if recent else len(group['photos']) * photo_cap


def _credit(store, entry, group):
    return repo.matching_run(store, group['capture'], entry['id'], settings=group['settings'])


def status(store, partition, home, limit, photo_cap):
    about = _get(store, partition, 'about')
    entry = version.current()
    groups = rows(store, partition) if about else targets(compare.Scope(store))
    candidates = partition.startswith('rerun:candidate:')
    credited, pending = [], []
    done = 0
    for group in groups.values():
        if group['state'] == 'done':
            done += 1
            if group.get('credited'):
                credited.append(dict(run_id=group['new_run'], finished=group.get('finished')))
        elif not candidates and (run := _credit(store, entry, group)):
            credited.append(dict(run_id=run['id'], finished=run['finished']))
        else:
            pending.append(group)
    try:
        spent = credit.strict_daily_spend(home)
        blocked = False
    except ValueError:
        spent, blocked = limit, True
    state = about['state'] if about else 'not started'
    if not candidates and partition != f"rerun:{entry['id']}":
        state = 'paused: version'
    if blocked and state not in ('paused: version', 'done'):
        state = 'paused: ledger'
    return dict(version=about['version'] if about else partition.removeprefix('rerun:'), state=state,
                steps=[n['title'] for n in flowchart.read(entry['flowchart'])['nodes'] if n['kind'] == 'pay'],
                to_read=len(groups), done=done, failed=sum(group['state'] == 'failed' for group in groups.values()),
                credited=credited, estimate=round(sum(_estimate(store, g, photo_cap) for g in pending), 2),
                spent_today=spent, limit=limit)


def start(store, partition, home, limit, photo_cap, *, branch=None):
    entry = version.current()
    with _job_lock:
        existing = _get(store, partition, 'about')
        if existing and existing['state'] == 'running':
            raise Conflict('A reread is already running')
        if not branch and any(row.get('state') == 'running' and row.get('version') == entry['id']
                              for key, row in partitions(store).items() if key != partition and not key.startswith('rerun:candidate:')):
            raise Conflict('A reread is already running')
        if existing and existing['state'] == 'done':
            return False
        spent = credit.strict_daily_spend(home)
        if spent >= limit:
            raise OverflowError('Daily spending limit reached')
        groups = rows(store, partition) if existing else targets(compare.Scope(store))
        if not existing:
            for key, group in groups.items():
                _set(store, partition, key, group)
        about = existing or dict(version=entry['id'], started=repo.now_iso('microseconds'),
                                 made=repo.now_iso('microseconds'), candidate=branch, total=len(groups), done=0,
                                 fingerprint=entry['fingerprint'], flowchart=entry['flowchart'], reference=entry['reference'])
        if branch and not about.get('drawing'):
            path = f'candidates/{replay.candidate_key(branch)}/flowchart.json'
            store.put_json(path, flowchart.read(entry['flowchart']))
            about['drawing'] = path
        about['state'] = 'running'
        _set(store, partition, 'about', about, create=not existing)
        return True


def _outcomes(store, group, new_run, new_scans, paths, job_key):
    """Save outcomes for the source spine scans, plus independently found new spines."""
    by_new = {s['id']: s for s in new_scans}
    out = {}
    used = set()
    for rid in group['source_runs']:
        source = repo.load_run(store, group['capture'], rid)
        scans = {s['id']: s for s in books.scans(store, source)}
        mapped, ambiguous = books.match({sid: (scan, rid == new_run['id']) for sid, scan in scans.items()}, new_scans)
        for sid in scans:
            new = by_new.get(mapped.get(sid))
            if new:
                used.add(new['id'])
                fields = dict(outcome=new['outcome'], why=new['reason'], value=new['value'], new_spine=new['id'],
                              path=paths.get('spine_scans', {}).get(new['id'], []), match_state='matched')
            else:
                state = 'ambiguous' if sid in ambiguous else 'not found'
                fields = dict(outcome=state, match_state=state, path=[])
            out[f'{rid}_{sid}'] = dict(fields, new_run=new_run['id'], source_run=rid, job=job_key)
    for sid, scan in by_new.items():
        out[f"{new_run['id']}_{sid}"] = dict(outcome=scan['outcome'], why=scan['reason'], value=scan['value'],
                                           path=paths.get('spine_scans', {}).get(sid, []), new_spine=sid,
                                           new_run=new_run['id'], title=scan['title'],
                                           match_state='matched' if sid in used else 'new', job=job_key)
    return [(key, encode(fields, replay.REPLAY_JSON)) for key, fields in out.items()]


def _candidate_prefix(partition, group, rid):
    return f"candidates/{partition.removeprefix('rerun:')}/{group['capture']}/{rid}"


def _candidate_run(store, partition, group, run, claude, work_root):
    prefix = _candidate_prefix(partition, group, run['id'])
    capture = repo.load_capture(store, group['capture'])
    info = pipeline.read_capture(store, capture, run, claude, work_root,
                                 lambda name, data: store.put_bytes(f'{prefix}/files/{name}', data),
                                 lambda name, data: store.put_json(f'{prefix}/{name}', data))
    return dict(run, **info)


def work(store, partition, home, limit, photo_cap, claude, work_root):
    about = _get(store, partition, 'about')
    entry = version.current()
    if not about or about['state'] != 'running':
        return
    if about['version'] != entry['id'] or about['fingerprint'] != entry['fingerprint']:
        _set(store, partition, 'about', dict(about, state='paused: version'))
        return
    candidate = partition.startswith('rerun:candidate:')
    groups = rows(store, partition)
    sorted_groups = sorted(groups.items(), key=lambda pair: repo._when(repo.get_run(store, pair[1]['source_run'])))
    for key, group in sorted_groups:
        if group['state'] == 'done':
            continue
        credit_run = _credit(store, entry, group) if not candidate else None
        if not credit_run:
            try:
                spent = credit.strict_daily_spend(home)
            except ValueError:
                _set(store, partition, 'about', dict(about, state='paused: ledger'))
                return
            if spent >= limit and group['state'] != 'running':
                _set(store, partition, 'about', dict(about, state='paused: limit'))
                return
        cid = group['capture']
        if credit_run is not None:
            run = credit_run
            credited = group.get('new_run') != run['id']
        else:
            if group['state'] != 'running' or not group.get('new_run'):
                group.update(new_run=repo.new_run_id(), created=repo.now_iso('microseconds'), state='running')
                _set(store, partition, key, group)
            rid = group['new_run']
            credited = False
            if candidate:
                cap = round(photo_cap * len(group['photos']), 2)
                run = _candidate_run(store, partition, group, dict(id=rid, created=group['created'],
                    cap=cap, settings=group['settings'], reread=True), claude, work_root)
            else:
                try:
                    run = repo.load_run(store, cid, rid)
                except NotFound:
                    run = repo.start_run(store, cid, photo_cap, reread=True, settings=group['settings'], rid=rid)
                if run['status'] != 'done':
                    run = pipeline.run_stored(store, cid, rid, claude, work_root)
        if run['status'] != 'done':
            _set(store, partition, key, dict(group, state='failed', error=run.get('error')))
            continue
        if candidate:
            prefix = _candidate_prefix(partition, group, run['id'])
            capture = repo.load_capture(store, cid)
            result = store.get_json(f'{prefix}/results.json')[0]
            scans = flowchart.spine_scans(capture['photos'], result)
            paths = store.get_json(f'{prefix}/paths.json')[0]
        else:
            scans = books.scans(store, run)
            paths = compare._path_file(store, cid, run['id'], run.get('finished'))
        store.tables.write_batch('compare', partition, _outcomes(store, group, run, scans, paths, key))
        _set(store, partition, key, dict(group, state='done', new_run=run['id'], credited=credited,
                                        finished=run.get('finished'), run=run if candidate else None))
        about['done'] = sum(row['state'] == 'done' for row in rows(store, partition).values())
        _set(store, partition, 'about', about)
    about['state'] = 'done' if about['done'] == about['total'] else 'ready'
    _set(store, partition, 'about', about)
