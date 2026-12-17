"""Compare independently selects each Book's newest readable result on either side."""
from collections import Counter, defaultdict
from functools import lru_cache

from . import books, repo, replay, version
from .store import NotFound
from .tables import decode

AS_RAN = 'asran'
PULLS = ('pull', 'lead')


@lru_cache(maxsize=256)
def _path_file(store, cid, rid, finished):
    try:
        return store.get_json(repo.paths_key(cid, rid))[0]
    except NotFound:
        return {}


def _observed(store, run, scan):
    paths = _path_file(store, run['capture_id'], run['id'], run.get('finished'))
    return dict(run_id=run['id'], spine_scan=scan['id'], outcome=scan['outcome'], value=scan['value'],
                why=scan['reason'], path=paths.get('spine_scans', {}).get(scan['id'], []),
                worked_out=paths.get('worked_out', False), omitted=paths.get('omitted', []),
                version=run['version'], title=scan['title'])


class Scope:
    def __init__(self, store, *, include_stars=False):
        self.store = store
        self.runs = repo.all_runs(store)
        self.records = {key: row for key, row in books.feedback(store).items() if row['mark'] or include_stars}
        self.by_capture = defaultdict(list)
        self.source = {}
        self.placements = {}
        self._scans = {}
        by_run = {r['id']: r for r in self.runs}
        by_capture_record = defaultdict(dict)
        for key, row in self.records.items():
            by_capture_record[key[0]][key] = row
        for run in self.runs:
            cid = run['capture_id']
            if cid in by_capture_record and run['status'] not in ('queued', 'running'):
                self.by_capture[cid].append(run)
        for cid, records in by_capture_record.items():
            source = books.sources(store, cid, records, by_run)
            self.source[cid] = source
            for run in self.by_capture[cid]:
                self.placements[run['id']] = books.placed(store, run, records, source)

    def scans(self, run):
        if run['id'] not in self._scans:
            self._scans[run['id']] = {scan['id']: scan for scan in books.scans(self.store, run)}
        return self._scans[run['id']]


def _published(store):
    return {partition: decode(row, replay.ABOUT_JSON) for partition, _, row in store.tables.rows('compare', row_key='about')}


def label_map(store, runs):
    versions = version.entries()
    published = _published(store)
    recorded = {id_: row['label'] for id_, row in published.items() if row.get('label')}
    return version.labels(versions, recorded, {run['version'] for run in runs})


def sides(store, runs):
    labels = label_map(store, runs)
    known = {entry['id'] for entry in version.entries()}
    out = [{'id': AS_RAN, 'label': 'As it ran', 'kind': 'as it ran', 'untested': []}]
    for key, row in sorted(_published(store).items(), key=lambda pair: pair[1].get('made') or '', reverse=True):
        if key.startswith('rerun:'):
            target = key.removeprefix('rerun:')
            if target in known or target.startswith('candidate:'):
                name = labels.get(target, row.get('candidate') and f"candidate: {row['candidate']}")
                if name:
                    out.append(dict(id=key, label=f"{name} · rerun ({row.get('done', 0)} of {row.get('total', 0)})",
                                    kind='rerun', done=row.get('done', 0), made=row.get('made'), untested=[],
                                    version=target, flowchart=row.get('flowchart'), drawing=row.get('drawing')))
        elif key in known or (key.startswith('candidate:') and row.get('version') not in known):
            name = f"candidate: {row['candidate']}" if row.get('candidate') else labels.get(key)
            if name and row.get('made'):
                out.append(dict(id=key, label=f'{name} · saved spine scans', kind='replay', made=row['made'],
                                untested=row.get('untested', []), flowchart=row.get('flowchart'),
                                drawing=row.get('drawing'), version=row.get('version', key)))
    return out


class Side:
    def __init__(self, scope, side):
        self.scope, self.side = scope, side
        self.data = {}
        self.is_rerun = side.startswith('rerun:')
        if self.is_rerun:
            partition = list(scope.store.tables.rows('compare', side))
            finished = {key for _, key, row in partition if key.startswith('job_') and row.get('state') == 'done'}
            self.data = {key: decode(row, replay.REPLAY_JSON) for _, key, row in partition
                         if not key.startswith('job_') and key != 'about' and (not row.get('job') or row['job'] in finished)}
            self.metadata = replay.about(scope.store, side) or {}
        elif side != AS_RAN:
            self.metadata, self.data = replay.read(scope.store, side)
        else:
            self.metadata = {}

    def outcome(self, run, scan):
        rid, sid = run['id'], scan['id']
        if self.side == AS_RAN:
            return _observed(self.scope.store, run, scan)
        if (row := self.data.get(f'{rid}_{sid}')) is None:
            return None
        return dict(row, run_id=row.get('new_run', rid), spine_scan=row.get('new_spine', sid),
                    source_run=rid, version=self.metadata.get('version') or self.side,
                    drawing=self.metadata.get('drawing'), flowchart=self.metadata.get('flowchart'))

    def book(self, cid, book):
        missing = None
        for run in self.scope.by_capture[cid]:
            mapped, ambiguous = self.scope.placements[run['id']]
            sid = mapped.get(book)
            if sid:
                outcome = self.outcome(run, self.scope.scans(run)[sid])
                if outcome and outcome['outcome'] not in ('not found', 'ambiguous'):
                    return outcome, None
                if outcome and missing is None:
                    missing = outcome
            elif book in ambiguous and self.side == AS_RAN:
                return None, 'ambiguous'
        if missing:
            return missing, 'ambiguous' if missing['outcome'] == 'ambiguous' else 'missing'
        return None, 'awaiting' if self.side != AS_RAN else 'missing'


def own_counts(scope):
    counts = defaultdict(Counter)
    for cid, runs in scope.by_capture.items():
        seen = set()
        for run in runs:
            vid = run['version']
            if vid in seen or not scope.scans(run):
                continue
            seen.add(vid)
            row = counts[vid]
            mapped, _ = scope.placements[run['id']]
            scans = scope.scans(run)
            answered_groups = set()
            for (capture, book), record in scope.records.items():
                if capture != cid:
                    continue
                mark = record['mark']
                scan = scans.get(mapped.get(book))
                if 'should_pull' not in mark:
                    row['note_only'] += bool(scan)
                elif not scan:
                    row['not_found'] += 1
                else:
                    row['agree' if (scan['outcome'] in PULLS) == mark['should_pull'] else 'disagree'] += 1
                    if scan['group']:
                        answered_groups.add(scan['group'])
            groups = {scan['group'] or scan['id'] for scan in scans.values() if scan['outcome'] in PULLS}
            row['unanswered'] += len(groups - answered_groups)
    return {id_: {key: counts[id_][key] for key in ('agree', 'disagree', 'not_found', 'unanswered', 'note_only')}
            for id_ in {r['version'] for r in scope.runs} if id_}


def compare(scope, before, after):
    left, right = Side(scope, before), Side(scope, after)
    score = dict(before=0, after=0, of=0, fixed=0, broken=0, still_right=0, still_wrong=0, unscored=0)
    marked, moved, reached = [], [], []
    apart = {k: [] for k in ('missing', 'new', 'ambiguous', 'awaiting')}
    for (cid, book), record in scope.records.items():
        mark = record['mark']
        first, first_gap = left.book(cid, book)
        second, second_gap = right.book(cid, book)
        scan, _ = scope.source.get(cid, {}).get(book, ({}, None))
        row = dict(capture=cid, book=book, title=scan.get('title'), should_pull=mark.get('should_pull'),
                   note=mark.get('note'), before=first, after=second, read_again=bool(
                       first and second and first['run_id'] != second['run_id']))
        gap = 'ambiguous' if 'ambiguous' in (first_gap, second_gap) else first_gap or second_gap
        if gap:
            apart[gap].append(row)
        marked.append(row)
        if 'should_pull' in mark:
            if gap:
                score['unscored'] += 1
            else:
                x = (first['outcome'] in PULLS) == mark['should_pull']
                y = (second['outcome'] in PULLS) == mark['should_pull']
                score['before'] += x
                score['after'] += y
                score['of'] += 1
                score[{(True, False): 'broken', (False, True): 'fixed',
                       (True, True): 'still_right', (False, False): 'still_wrong'}[x, y]] += 1
        if first and second:
            steps = sorted(set(second.get('untested', [])) - set(first.get('untested', [])))
            if steps:
                reached.append(dict(capture=cid, book=book, title=row['title'], steps=steps))
    for cid, runs in scope.by_capture.items():
        for run in runs:
            rid = run['id']
            mapped, _ = scope.placements[rid]
            marked_ids = set(mapped.values())
            common = False
            for sid, scan in scope.scans(run).items():
                first, second = left.outcome(run, scan), right.outcome(run, scan)
                if not first or not second:
                    continue
                common = True
                if sid in marked_ids:
                    continue
                row = dict(capture=cid, run_id=rid, spine_scan=sid, title=scan['title'], before=first, after=second)
                steps = sorted(set(second.get('untested', [])) - set(first.get('untested', [])))
                if steps:
                    reached.append(dict(capture=cid, run_id=rid, spine_scan=sid, title=scan['title'], steps=steps))
                if first['outcome'] != second['outcome']:
                    if second['outcome'] in ('not found', 'ambiguous'):
                        apart['ambiguous' if second['outcome'] == 'ambiguous' else 'missing'].append(row)
                    else:
                        moved.append(row)
            if common:
                break
    if right.is_rerun:
        apart['new'] = [row for row in right.data.values() if row.get('match_state') == 'new']
    return dict(score=score, marked=marked, moved=moved, apart=apart, counts=own_counts(scope),
                reach=dict(books=len(reached), marked=sum('book' in row for row in reached), list=reached))
