"""Resumable rereads for marked captures, with a per-day spending limit."""
from collections import defaultdict
import hashlib
import json
import math
import secrets
import threading
from contextlib import contextmanager

from . import books, compare, credit, flowchart, pipeline, repo, replay, version
from .store import Conflict, NotFound
from .tables import decode, encode

JOB_JSON = ('settings', 'source_runs', 'photos', 'sources', 'inputs', 'generations', 'changes')
_job_lock = threading.RLock()


def targets(scope, *, exclude=()):
    """One fresh read per capture/settings pair, using the runs that the marks score on."""
    grouped = defaultdict(dict)
    for (cid, book), record in scope.records.items():
        if not record['mark']:
            continue
        run, _, gap = scope.placed_book(cid, book, exclude=exclude)
        if gap:
            continue
        settings = run['settings']
        signature = json.dumps(settings, sort_keys=True, separators=(',', ':'))
        item = grouped[cid].setdefault(signature, dict(capture=cid, settings=settings, source_runs=[], sources={}))
        if run['id'] not in item['source_runs']:
            item['source_runs'].append(run['id'])
        item['sources'][book] = run['id']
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


def partitions(store, *, state=None):
    field = ('state', state) if state else None
    return {key: decode(row, JOB_JSON) for key, _, row in store.tables.rows(
        'compare', row_key='about', field=field, partition_prefix='rerun:')}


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


def _validate_caps(limit, photo_cap):
    if not math.isfinite(limit) or limit <= 0 or not math.isfinite(photo_cap) or round(photo_cap, 2) <= 0:
        raise ValueError('Paid rereads require a finite positive daily limit and a photo cap of at least one cent')


def _quote(groups, credited, inputs, limit, photo_cap, estimates, spent):
    active = {key: group for key, group in groups.items() if group['state'] != 'done'}
    return replay.digest([active, sorted(credited, key=lambda row: row['run_id']), inputs, limit, photo_cap, estimates, spent])


def _pricing(groups, runs, entry, photo_cap, *, credit_runs):
    by_capture = _runs_by_capture(runs)
    credited, estimates = [], []
    for group in groups.values():
        candidates = by_capture.get(group['capture'], ())
        if group['state'] == 'done':
            if group.get('credited'):
                credited.append(dict(run_id=group['new_run'], finished=group.get('finished')))
        elif credit_runs and (run := _credit(candidates, entry, group)):
            credited.append(dict(run_id=run['id'], finished=run['finished']))
        else:
            estimates.append((group['target'], _estimate(candidates, group, photo_cap)))
    return credited, sorted(estimates)


def status(store, partition, home, limit, photo_cap):
    _validate_caps(limit, photo_cap)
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

    credited, estimates = _pricing(groups, runs, entry, photo_cap, credit_runs=not candidate and deployable)
    if not deployable or state == 'invalidated':
        estimates = []
    try:
        spent = credit.strict_daily_spend(home)
        if state == 'paused: ledger':
            state = 'ready' if spent < limit else 'paused: limit'
    except ValueError:
        spent = limit
        if state not in ('paused: version', 'done', 'invalidated'):
            state = 'paused: ledger'
    total = _totals(groups)
    quote = None
    if state == 'not started' and groups:
        try:
            quote = _quote(groups, credited, version.inputs(store, entry), limit, photo_cap, estimates, spent)
        except (NotFound, ValueError):
            state = 'paused: inputs'
    return dict(version=about['version'] if about else partition.removeprefix('rerun:'), state=state,
                steps=[n['title'] for n in flowchart.read(entry['flowchart'])['nodes'] if n['kind'] == 'pay'] if deployable else [],
                to_read=total['total'], done=total['done'], reads=total['reads'], reads_done=total['reads_done'],
                failed=sum(group['state'] == 'failed' for group in groups.values()), credited=credited,
                estimate=round(sum(amount for _, amount in estimates), 2),
                spent_today=spent, limit=limit, deployable=deployable, quote=quote, error=(about or {}).get('error'))


def _pricing_basis(store):
    anchors = sorted((key, row['run_id'], row['spine_scan'], bool(row['mark']))
                     for key, row in books.feedback(store).items())
    return replay.digest([anchors, replay.source_signature(store)])


def start(store, partition, home, limit, photo_cap, *, branch=None, quote=None):
    _validate_caps(limit, photo_cap)
    entry = version.current()
    with _job_lock:
        raw, etag = replay.publication(store, partition)
        existing = decode(raw, JOB_JSON) if raw else None
        revised = bool(branch and existing and existing['version'] != entry['id'])
        if existing and existing['state'] == 'invalidated' and not revised:
            raise Conflict('This paid reread was closed because its priced sources changed')
        if existing and existing['state'] == 'running' and not revised:
            raise Conflict('A reread is already running')
        if not branch and any(row.get('state') == 'running' and row.get('version') == entry['id']
                              for key, row in partitions(store).items() if key != partition and not key.startswith('rerun:candidate:')):
            raise Conflict('A reread is already running')
        spent = credit.strict_daily_spend(home)
        if spent >= limit:
            raise OverflowError('Daily spending limit reached')
        inputs = version.inputs(store, entry, verify_bytes=True)
        prior = existing if revised else None
        if revised:
            existing = None
        new_scope = not existing or existing['state'] == 'done'
        if not new_scope and (existing.get('photo_cap', photo_cap), existing.get('limit', limit)) != (photo_cap, limit):
            raise Conflict('Resume with the originally approved spending caps')
        groups = rows(store, partition, existing) if existing else {}
        if existing and existing.get('inputs') != inputs:
            raise Conflict('The reread was priced with another version or different effective inputs')
        about = existing or dict(version=entry['id'], started=repo.now_iso('microseconds'),
                                 made=repo.now_iso('microseconds'), candidate=branch, generations=[],
                                 fingerprint=entry['fingerprint'], flowchart=entry['flowchart'],
                                 changes=entry['changes'],
                                 sales_data=version.sales_data_id(entry), inputs=inputs,
                                 source_commit=(version.baseline() or {}).get('sha'), photo_cap=photo_cap, limit=limit)
        if branch and not existing:
            publication = replay.about(store, replay.candidate_key(branch))
            if publication and publication.get('version') == entry['id'] and publication.get('inputs') == inputs:
                about['started_from'] = publication.get('started_from')
        if new_scope:
            basis = _pricing_basis(store)
            runs = repo.all_runs(store)
            additions = _new_groups(store, groups, runs=runs)
            if not additions:
                return False
            priced = groups | additions
            credits, estimates = _pricing(priced, runs, entry, photo_cap, credit_runs=not branch)
            if quote != _quote(priced, credits, inputs, limit, photo_cap, estimates, spent):
                raise Conflict('The paid quotation changed. Review the refreshed estimate before starting')
            generation = secrets.token_hex(8)
            for key, group in additions.items():
                member = f'job_{generation}_{key.removeprefix("job_")}'
                _set(store, partition, member, group, create=True)
                groups[member] = group
            about['generations'].append(generation)
            about.update(limit=limit, photo_cap=photo_cap)
        if branch and not about.get('drawing'):
            path = f'candidates/{replay.candidate_key(branch)}/{secrets.token_hex(8)}/flowchart.json'
            store.put_json(path, flowchart.read(entry['flowchart']))
            about['drawing'] = path
        about.update(_totals(groups), state='running', error=None)
        with store.mutate() as write:
            if new_scope and (basis != _pricing_basis(store) or spent != credit.strict_daily_spend(home)):
                raise Conflict('Marked Books or their source Runs changed during pricing')
            write()
            if prior:
                _set(store, partition, f"previous_{prior['made']}", prior)
            _set(store, partition, 'about', about, create=etag is None, match=etag)
        return True


def _outcomes(store, group, new_run, new_scans, paths, job_key):
    """Save outcomes for the source spine scans, plus independently found new spines."""
    cid = group['capture']
    by_new = {s['id']: s for s in new_scans}
    reference = books.sources(store, cid, books.placement_records(store, cid))
    placed, ambiguous_books = books.match(
        {book: (scan, rid == new_run['id']) for book, (scan, rid) in reference.items()}, new_scans)
    out, used = {}, set(placed.values())

    def outcome(new):
        sid = new['id']
        return dict(outcome=new['outcome'], why=new['reason'], value=new['value'], new_spine=sid,
                    path=paths.get('spine_scans', {}).get(sid, []), answers=paths.get('answers', {}).get(sid),
                    worked_out=paths.get('worked_out', False), omitted=paths.get('omitted', []), match_state='matched',
                    observed_at=new_run.get('created'))

    def gap(ambiguous):
        state = 'ambiguous' if ambiguous else 'not found'
        return dict(outcome=state, match_state=state, path=[], observed_at=new_run.get('created'))

    for book, rid in group['sources'].items():
        row = outcome(by_new[placed[book]]) if book in placed else gap(book in ambiguous_books)
        out[f'book_{book}'] = dict(row, new_run=new_run['id'], source_run=rid, job=job_key, capture=cid)
    for rid in group['source_runs']:
        source = repo.load_run(store, cid, rid)
        scans = {s['id']: s for s in books.scans(store, source)}
        old_books, old_ambiguity = books.placed(store, source, reference=reference)
        old_by_scan = {sid: book for book, sid in old_books.items()}
        free = {sid: (scan, rid == new_run['id']) for sid, scan in scans.items() if sid not in old_by_scan}
        mapped, ambiguous = books.match(free, [scan for sid, scan in by_new.items() if sid not in placed.values()])
        for sid in scans:
            book = old_by_scan.get(sid)
            new = by_new.get(placed.get(book) if book else mapped.get(sid))
            if new:
                used.add(new['id'])
            fields = outcome(new) if new else gap(sid in ambiguous or book in ambiguous_books or book in old_ambiguity)
            out[f'{rid}_{sid}'] = dict(fields, new_run=new_run['id'], source_run=rid, job=job_key, capture=cid)
    for sid, scan in by_new.items():
        out[f"{new_run['id']}_{sid}"] = dict(outcome(scan), new_run=new_run['id'], title=scan['title'], capture=cid,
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
    artifacts = {}

    def write_bytes(name, data):
        store.put_bytes(f'{prefix}/{name}', data)
        artifacts[name] = hashlib.sha256(data).hexdigest()

    def write_json(name, data):
        write_bytes(name, json.dumps(data, indent=1, default=str).encode())

    info = pipeline.read_capture(store, capture, run, claude, work_root,
                                 lambda name, data: write_bytes(f'files/{name}', data), write_json)
    completed = dict(run, **info)
    if completed['status'] == 'done':
        completed['artifacts'] = artifacts
        store.put_json(f'{prefix}/completion.json', completed, if_none_match=True)
    return completed


def _save_progress(store, partition, about, groups, state, write):
    with write():
        raw, etag = replay.publication(store, partition)
        if raw.get('made') != about['made'] or raw.get('state') != 'running':
            raise Conflict('The paid job changed during this read')
        _set(store, partition, 'about', dict(about, **_totals(groups), state=state), match=etag)


def work(store, partition, home, limit, photo_cap, claude, work_root):
    with store.mutate(scope=partition) as job_guard:
        original = getattr(claude, 'before_charge', None)

        def guard():
            job_guard()
            if original:
                original()

        @contextmanager
        def write():
            with store.mutate() as mutation:
                guard()
                mutation()
                yield

        if claude is not None:
            claude.before_charge = guard
        try:
            about = _get(store, partition, 'about')
            if not about or about['state'] != 'running':
                return
            groups = rows(store, partition, about)
            _work(store, partition, home, limit, photo_cap, claude, work_root, about, groups, write, guard)
        finally:
            if claude is not None:
                claude.before_charge = original


def _sources_match(group, captures, runs):
    cid = group['capture']
    capture = captures.get(cid)
    return (capture and group['photos'] == [photo['sha256'] for photo in capture['photos']]
            and all((runs.get(rid) or {}).get('capture_id') == cid for rid in group['source_runs']))


def retire_invalid(store, partition):
    if not partition.startswith('rerun:'):
        raise ValueError('Choose a paid reread partition')
    with store.mutate(scope=partition), store.mutate() as write:
        raw, etag = replay.publication(store, partition)
        if not raw:
            raise NotFound('Paid reread is unavailable')
        about = decode(raw, JOB_JSON)
        if about['state'] == 'invalidated':
            return
        if about['state'] == 'running':
            raise Conflict('Stop and settle the running reread before closing it')
        groups = rows(store, partition, about)
        unfinished = {key: group for key, group in groups.items() if group['state'] != 'done'}
        runs = {run['id']: run for run in repo.all_runs(store)}
        captures = {capture['id']: capture for capture in repo.captures(store)}
        if not unfinished or any(_sources_match(group, captures, runs) for group in unfinished.values()):
            raise Conflict('The reread still has valid work or has already finished')
        reason = 'The priced captures or source runs changed'
        for key, group in unfinished.items():
            run = runs.get(group.get('new_run'))
            if (run and run.get('paid_job') == partition
                    and run['status'] in (*repo.WAITING, 'running', 'paused', 'blocked')):
                write()
                repo.save_run(store, dict(run, status='stopped', finished=repo.now_iso(), progress=reason))
            groups[key] = dict(group, state='invalidated', error=reason)
            write()
            _set(store, partition, key, groups[key])
        write()
        _set(store, partition, 'about', dict(about, **_totals(groups), state='invalidated', error=reason), match=etag)


def _work(store, partition, home, limit, photo_cap, claude, work_root, about, groups, write, guard):
    entry = version.current()
    candidate = partition.startswith('rerun:candidate:')
    runs = {run['id']: run for run in repo.all_runs(store)}
    try:
        effective = version.inputs(store, entry, verify_bytes=True) if about['version'] == entry['id'] else None
    except (NotFound, ValueError) as exc:
        if not candidate:
            for group in groups.values():
                reserved = runs.get(group.get('new_run'))
                if reserved and reserved['status'] in repo.WAITING:
                    with write():
                        repo.save_run(store, dict(reserved, status='blocked', progress='', error=str(exc)))
        _save_progress(store, partition, dict(about, error=str(exc)), groups, 'paused: inputs', write)
        return
    if about['version'] != entry['id'] or about['inputs'] != effective:
        if not candidate:
            for group in groups.values():
                reserved = runs.get(group.get('new_run'))
                if reserved and reserved['status'] in ('queued', 'running'):
                    with write():
                        repo.save_run(store, dict(reserved, status='paused', progress='Awaiting the reserved version'))
        _save_progress(store, partition, about, groups, 'paused: version', write)
        return
    limit, photo_cap = about.get('limit', limit), about.get('photo_cap', photo_cap)
    by_capture = _runs_by_capture(runs.values())
    capture_rows = {row['id']: row for row in repo.captures(store)}
    sorted_groups = sorted(groups.items(), key=lambda pair: repo._when(runs.get(pair[1]['source_run'], {})))
    for key, group in sorted_groups:
        if group['state'] == 'done':
            continue
        cid = group['capture']
        capture = capture_rows.get(cid)
        if not _sources_match(group, capture_rows, runs):
            groups[key] = dict(group, state='failed', error='The priced capture or source runs changed')
            with write():
                _set(store, partition, key, groups[key])
            continue
        run = runs.get(group.get('new_run'))
        if not run or run['status'] != 'done':
            run = _credit(by_capture[cid], entry, group) if not candidate else None
        credited = bool(run and group.get('new_run') != run['id'])
        if credited and group.get('new_run') in runs:
            original = runs[group['new_run']]
            if original['status'] in (*repo.WAITING, 'paused', 'blocked'):
                with write():
                    repo.save_run(store, dict(original, status='stopped', finished=repo.now_iso(),
                                              progress='Superseded by a finished Run'))
            group['retired_run'] = original['id']
        if not run:
            try:
                spent = credit.strict_daily_spend(home)
            except ValueError:
                _save_progress(store, partition, about, groups, 'paused: ledger', write)
                return
            terminal = (runs.get(group.get('new_run')) or {}).get('status') in ('failed', 'stopped')
            if spent >= limit and (group['state'] != 'running' or terminal):
                _save_progress(store, partition, about, groups, 'paused: limit', write)
                return
            if group['state'] != 'running' or not group.get('new_run') or terminal:
                order_at = group.get('order_at') or group.get('created') or repo.now_iso('microseconds')
                group.update(new_run=repo.new_run_id(), created=repo.now_iso('microseconds'), order_at=order_at, state='running')
                with write():
                    _set(store, partition, key, group)
            rid = group['new_run']
            if candidate:
                cap = round(photo_cap * len(group['photos']), 2)
                run = _candidate_run(store, partition, group, dict(id=rid, created=group['created'], order_at=group.get('order_at'),
                    cap=cap, settings=group['settings'], reread=True, commit=(version.baseline() or {}).get('sha')), claude, work_root)
            else:
                with write():
                    try:
                        run = repo.load_run(store, cid, rid)
                    except NotFound:
                        run = repo.start_run(store, cid, photo_cap, reread=True, settings=group['settings'], rid=rid,
                                             order_at=group.get('order_at'), paid_job=partition)
                run = pipeline.run_stored(store, cid, rid, claude, work_root)
        if run['status'] != 'done':
            groups[key] = dict(group, state='failed', error=run.get('error'))
            with write():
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
        guard()
        store.tables.write_batch('compare', partition, [(f'result_{result}_{row}', value) for row, value in outcomes])
        groups[key] = dict(group, state='done', new_run=run['id'], credited=credited, result=result,
                           completion=1 + sum(row['state'] == 'done' for row in groups.values()),
                           outcome_count=len(outcomes), finished=run.get('finished'), observed_at=run.get('created'),
                           receipt=replay.digest(run) if candidate else None)
        with write():
            _set(store, partition, key, groups[key])
        _save_progress(store, partition, about, groups, 'running', write)
    done = all(group['state'] == 'done' for group in groups.values())
    _save_progress(store, partition, about, groups, 'done' if done else 'ready', write)
