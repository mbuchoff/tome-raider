"""Resumable rereads for marked captures, with a per-day spending limit."""
from collections import defaultdict
import hashlib
import json
import secrets
import threading

from . import books, compare, credit, flowchart, pipeline, repo, replay, version
from .store import Conflict, NotFound
from .tables import decode, encode

JOB_JSON = ('settings', 'source_runs', 'photos', 'run', 'sources', 'inputs', 'generations')
_job_lock = threading.RLock()


def targets(scope, *, exclude=()):
    """One fresh read per capture/settings pair, using the runs that the marks score on."""
    grouped = defaultdict(dict)
    for (cid, book), record in scope.records.items():
        if not record['mark']:
            continue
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
        capture = scope.captures[cid]
        for signature, target in groups.items():
            suffix = '_' + hashlib.sha256(signature.encode()).hexdigest()[:12]
            target['photos'] = [p['sha256'] for p in capture['photos']]
            target['source_runs'].sort(key=lambda id_: repo._when(scope.by_run[id_]), reverse=True)
            target['source_run'] = target['source_runs'][0]
            target['state'] = 'queued'
            key = f'job_{cid}{suffix}'
            target['target'] = key
            out[key] = target
    return out


def _get(store, partition, key):
    try:
        return decode(store.tables.get('compare', partition, key), JOB_JSON)
    except NotFound:
        return None


def _set(store, partition, key, fields, *, create=False, match=None):
    store.tables.put('compare', partition, key, encode(fields, JOB_JSON), create=create, match=match)


def rows(store, partition, about=None):
    about = _get(store, partition, 'about') if about is None else about
    generations = set((about or {}).get('generations', []))
    return {key: decode(row, JOB_JSON) for _, key, row in store.tables.rows('compare', partition, prefix='job_')
            if key.split('_', 2)[1] in generations}


def completed_results(store, partition, about):
    completed = {key: group for key, group in rows(store, partition, about).items()
                 if group['state'] == 'done' and group.get('result')
                 and group.get('completion', 0) <= about.get('reads_done', 0)}
    results = {}
    for key, group in completed.items():
        prefix = f"result_{group['result']}_"
        values = {row[len(prefix):]: decode(fields, replay.REPLAY_JSON)
                  for _, row, fields in store.tables.rows('compare', partition, prefix=prefix)}
        if len(values) == group['outcome_count']:
            results[key] = values
    return completed, results


def partitions(store):
    return {key: row for key, _, row in store.tables.rows('compare', row_key='about') if key.startswith('rerun:')}


def reservation_ids(store):
    return {row['new_run'] for partition in partitions(store) for row in rows(store, partition).values() if row.get('new_run')}


def _runs_by_capture(runs):
    grouped = defaultdict(list)
    for run in runs:
        grouped[run['capture_id']].append(run)
    return grouped


def _estimate(runs, group, photo_cap):
    recent = next((r for r in runs if r['status'] == 'done' and r['settings'] == group['settings']
                   and (r.get('cost') or {}).get('spent') and not r['cost'].get('cached_calls')), None)
    return recent['cost']['spent'] if recent else len(group['photos']) * photo_cap


def _credit(runs, entry, group):
    return next((run for run in runs if run['version'] == entry['id'] and run['status'] == 'done'
                 and run['settings'] == group['settings']), None)


def _new_groups(store, existing, *, runs=None):
    known = {group['target'] for group in existing.values()}
    return {key: group for key, group in targets(compare.Scope(store, runs=runs)).items() if key not in known}


def _totals(groups):
    captures = {group['capture'] for group in groups.values()}
    pending = {group['capture'] for group in groups.values() if group['state'] != 'done'}
    return dict(total=len(captures), done=len(captures - pending), reads=len(groups),
                reads_done=sum(group['state'] == 'done' for group in groups.values()))


def status(store, partition, home, limit, photo_cap):
    about = _get(store, partition, 'about')
    entry = version.current()
    candidate = partition.startswith('rerun:candidate:')
    deployable = candidate or partition == f"rerun:{entry['id']}"
    if candidate and about and about['version'] != entry['id']:
        about = None
    groups = rows(store, partition, about) if about else {}
    state = 'paused: version' if not deployable else (about['state'] if about else 'not started')
    runs = repo.all_runs(store) if deployable else []
    if deployable and state in ('not started', 'done'):
        new = _new_groups(store, groups, runs=runs)
        if new:
            groups.update(new)
            state = 'not started'

    credited, pending = [], []
    leases = _runs_by_capture(runs) if groups else {}
    for group in groups.values():
        runs = leases.get(group['capture'], ())
        if group['state'] == 'done':
            if group.get('credited'):
                credited.append(dict(run_id=group['new_run'], finished=group.get('finished')))
        elif not candidate and deployable and (run := _credit(runs, entry, group)):
            credited.append(dict(run_id=run['id'], finished=run['finished']))
        elif deployable:
            pending.append(group)
    try:
        spent = credit.strict_daily_spend(home)
    except ValueError:
        spent = limit
        if state not in ('paused: version', 'done'):
            state = 'paused: ledger'
    total = _totals(groups)
    return dict(version=about['version'] if about else partition.removeprefix('rerun:'), state=state,
                steps=[n['title'] for n in flowchart.read(entry['flowchart'])['nodes'] if n['kind'] == 'pay'] if deployable else [],
                to_read=total['total'], done=total['done'], reads=total['reads'], reads_done=total['reads_done'],
                failed=sum(group['state'] == 'failed' for group in groups.values()), credited=credited,
                estimate=round(sum(_estimate(leases.get(g['capture'], ()), g, photo_cap) for g in pending), 2),
                spent_today=spent, limit=limit, deployable=deployable, error=(about or {}).get('error'))


def start(store, partition, home, limit, photo_cap, *, branch=None):
    entry = version.current()
    with _job_lock:
        raw, etag = replay.publication(store, partition)
        existing = decode(raw, JOB_JSON) if raw else None
        revised = bool(branch and existing and existing['version'] != entry['id'])
        if existing and existing['state'] == 'running' and not revised:
            raise Conflict('A reread is already running')
        if not branch and any(row.get('state') == 'running' and row.get('version') == entry['id']
                              for key, row in partitions(store).items() if key != partition and not key.startswith('rerun:candidate:')):
            raise Conflict('A reread is already running')
        if credit.strict_daily_spend(home) >= limit:
            raise OverflowError('Daily spending limit reached')
        inputs = version.inputs(store, entry, verify_bytes=True)
        if revised:
            _set(store, partition, f"previous_{existing['made']}", existing)
            existing = None
        groups = rows(store, partition, existing) if existing else {}
        if existing and existing.get('inputs') != inputs:
            raise Conflict('The reread was priced with another version or different effective inputs')
        about = existing or dict(version=entry['id'], started=repo.now_iso('microseconds'),
                                 made=repo.now_iso('microseconds'), candidate=branch, generations=[],
                                 fingerprint=entry['fingerprint'], flowchart=entry['flowchart'],
                                 reference=entry['reference'], inputs=inputs,
                                 source_commit=(version.baseline() or {}).get('sha'))
        if not existing or existing['state'] == 'done':
            additions = _new_groups(store, groups)
            if not additions:
                return False
            generation = secrets.token_hex(8)
            for key, group in additions.items():
                member = f'job_{generation}_{key.removeprefix("job_")}'
                _set(store, partition, member, group, create=True)
                groups[member] = group
            about['generations'].append(generation)
        if branch and not about.get('drawing'):
            path = f'candidates/{replay.candidate_key(branch)}/{secrets.token_hex(8)}/flowchart.json'
            store.put_json(path, flowchart.read(entry['flowchart']))
            about['drawing'] = path
        about.update(_totals(groups), state='running', error=None)
        _set(store, partition, 'about', about, create=etag is None, match=etag)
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
    try:
        completed = store.get_json(f'{prefix}/completion.json')[0]
    except NotFound:
        completed = None
    if completed:
        return completed
    info = pipeline.read_capture(store, capture, run, claude, work_root,
                                 lambda name, data: store.put_bytes(f'{prefix}/files/{name}', data),
                                 lambda name, data: store.put_json(f'{prefix}/{name}', data))
    completed = dict(run, **info)
    if completed['status'] == 'done':
        store.put_json(f'{prefix}/completion.json', completed, if_none_match=True)
    return completed


def _save_progress(store, partition, about, groups, state):
    _set(store, partition, 'about', dict(about, **_totals(groups), state=state))


def work(store, partition, home, limit, photo_cap, claude, work_root):
    about = _get(store, partition, 'about')
    if not about or about['state'] != 'running':
        return
    groups = rows(store, partition, about)
    try:
        _work(store, partition, home, limit, photo_cap, claude, work_root, about, groups)
    except Exception as exc:
        groups = rows(store, partition, about)
        state = 'done' if all(group['state'] == 'done' for group in groups.values()) else 'ready'
        _save_progress(store, partition, dict(about, error=str(exc)), groups, state)
        raise


def _work(store, partition, home, limit, photo_cap, claude, work_root, about, groups):
    entry = version.current()
    candidate = partition.startswith('rerun:candidate:')
    runs = {run['id']: run for run in repo.all_runs(store)}
    if about['version'] != entry['id'] or about['inputs'] != version.inputs(store, entry, verify_bytes=True):
        if not candidate:
            for group in groups.values():
                reserved = runs.get(group.get('new_run'))
                if reserved and reserved['status'] in ('queued', 'running'):
                    repo.save_run(store, dict(reserved, status='paused', progress='Awaiting the reserved version'))
        _save_progress(store, partition, about, groups, 'paused: version')
        return
    by_capture = _runs_by_capture(runs.values())
    capture_rows = {row['id']: row for row in repo.captures(store)}
    sorted_groups = sorted(groups.items(), key=lambda pair: repo._when(runs.get(pair[1]['source_run'], {})))
    for key, group in sorted_groups:
        if group['state'] == 'done':
            continue
        cid = group['capture']
        capture = capture_rows.get(cid)
        if not capture or group['photos'] != [p['sha256'] for p in capture['photos']] or any(
                (runs.get(rid) or {}).get('capture_id') != cid for rid in group['source_runs']):
            groups[key] = dict(group, state='failed', error='The priced capture or source runs changed')
            _set(store, partition, key, groups[key])
            continue
        run = runs.get(group.get('new_run'))
        if not run or run['status'] != 'done':
            run = _credit(by_capture[cid], entry, group) if not candidate else None
        credited = bool(run and group.get('new_run') != run['id'])
        if not run:
            try:
                spent = credit.strict_daily_spend(home)
            except ValueError:
                _save_progress(store, partition, about, groups, 'paused: ledger')
                return
            terminal = (runs.get(group.get('new_run')) or {}).get('status') in ('failed', 'stopped')
            if spent >= limit and (group['state'] != 'running' or terminal):
                _save_progress(store, partition, about, groups, 'paused: limit')
                return
            if group['state'] != 'running' or not group.get('new_run') or terminal:
                group.update(new_run=repo.new_run_id(), created=repo.now_iso('microseconds'), state='running')
                _set(store, partition, key, group)
            rid = group['new_run']
            if candidate:
                cap = round(photo_cap * len(group['photos']), 2)
                run = _candidate_run(store, partition, group, dict(id=rid, created=group['created'],
                    cap=cap, settings=group['settings'], reread=True, commit=about.get('source_commit')), claude, work_root)
            else:
                run = runs.get(rid) or repo.start_run(store, cid, photo_cap, reread=True, settings=group['settings'], rid=rid)
                run = pipeline.run_stored(store, cid, rid, claude, work_root)
        if run['status'] != 'done':
            groups[key] = dict(group, state='failed', error=run.get('error'))
            _set(store, partition, key, groups[key])
            continue
        if candidate:
            prefix = _candidate_prefix(partition, group, run['id'])
            result = store.get_json(f'{prefix}/results.json')[0]
            scans = flowchart.spine_scans(capture['photos'], result)
            paths = store.get_json(f'{prefix}/paths.json')[0]
        else:
            scans = books.scans(store, run)
            paths = compare._path_file(store, cid, run['id'], run.get('finished'))
        result = secrets.token_hex(8)
        outcomes = _outcomes(store, group, run, scans, paths, key)
        store.tables.write_batch('compare', partition, [(f'result_{result}_{row}', value) for row, value in outcomes])
        groups[key] = dict(group, state='done', new_run=run['id'], credited=credited, result=result,
                           completion=1 + sum(row['state'] == 'done' for row in groups.values()),
                           outcome_count=len(outcomes), finished=run.get('finished'), run=run if candidate else None)
        _set(store, partition, key, groups[key])
        _save_progress(store, partition, about, groups, 'running')
    done = all(group['state'] == 'done' for group in groups.values())
    _save_progress(store, partition, about, groups, 'done' if done else 'ready')
