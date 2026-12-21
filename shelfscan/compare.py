"""Compare independently selects each Book's newest readable result on either side."""
from collections import Counter, defaultdict
from functools import lru_cache

from . import books, flowchart, repo, replay, version
from .store import NotFound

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
                answers=paths.get('answers', {}).get(scan['id']), worked_out=paths.get('worked_out', False), omitted=paths.get('omitted', []),
                version=run['version'], title=scan['title'], basis='As it ran', observed_at=run['created'], actual=True)


class Scope:
    def __init__(self, store, *, include_stars=False, runs=None, include_books=()):
        self.store = store
        self.runs = repo.all_runs(store) if runs is None else runs
        anchors = books.placement_records(store)
        self.records = {key: row for key, row in anchors.items()
                        if row['mark'] or (include_stars and row['star']) or key in include_books}
        self.by_run = {run['id']: run for run in self.runs}
        self.captures = {capture['id']: capture for capture in repo.captures(store)}
        self.by_capture = defaultdict(list)
        self.source = {}
        self.placements = {}
        self._scans = {}
        by_capture_record = defaultdict(dict)
        active = {cid for cid, _ in self.records}
        for key, row in anchors.items():
            if key[0] in active:
                by_capture_record[key[0]][key] = row
        for run in self.runs:
            cid = run['capture_id']
            if cid in by_capture_record and repo.readable(run):
                self.by_capture[cid].append(run)
        for cid, records in by_capture_record.items():
            source = books.sources(store, cid, records, self.by_run)
            self.source[cid] = source
            for run in self.by_capture[cid]:
                self.placements[run['id']] = books.placed(store, run, records, source)

    def placed_book(self, cid, book, *, exclude=(), covered=None, has_spine=None):
        for run in self.by_capture[cid]:
            rid = run['id']
            if rid in exclude or (covered is not None and rid not in covered):
                continue
            mapped, ambiguous = self.placements[rid]
            if book in ambiguous:
                return None, None, 'ambiguous'
            sid = mapped.get(book)
            if sid and (has_spine is None or has_spine(rid, sid)):
                return run, self.scans(run)[sid], None
        return None, None, 'missing'

    def scans(self, run):
        if run['id'] not in self._scans:
            self._scans[run['id']] = {scan['id']: scan for scan in books.scans(self.store, run)}
        return self._scans[run['id']]


def _published(store):
    return replay.publications(store)


def label_map(store, runs, published=None):
    published = _published(store) if published is None else published
    recorded = {row['version']: label for _, label, row in store.tables.rows('compare', 'labels')}
    recorded.update({id_: row['label'] for id_, row in published.items() if row.get('label')})
    used = {run['version'] for run in runs}
    visible = used | set(published) | {version.current()['id']}
    labels = version.labels(version.entries(), recorded, used, published=published)
    return {key: label for key, label in labels.items() if key in visible}


def _publication_order(item):
    key, row = item
    made = row.get('made') or ''
    if repo.stamp(made) is None:
        made = made.rsplit('-', 1)[0]
    return repo._when({'created': made, 'id': key})


def sides(store, runs, pinned=None):
    published = _published(store)
    if pinned:
        published.update(pinned)
    labels = label_map(store, runs, published)
    entries = version.entries()
    latest = entries[-1]['id']
    scorable_versions = {entry['id'] for entry in entries[-2:]}
    out = [dict(id=AS_RAN, label='As it ran', kind='as it ran', scorable=True, untested=[])]
    for entry in sorted((entry for entry in entries if entry['id'] in labels),
                        key=lambda entry: version.label_order(labels[entry['id']]), reverse=True):
        key = entry['id']
        row = published.get(key, {})
        scorable = key in scorable_versions
        out.append(dict(id=key, label=labels[key], kind='replay' if scorable else 'version', latest=key == latest,
                        scorable=scorable, made=row.get('made'), untested=row.get('untested', []) if scorable else [],
                        changes=entry['changes'], flowchart=flowchart.presentation(entry)['flowchart'], version=key))
    for key, row in sorted(published.items(), key=_publication_order, reverse=True):
        if key.startswith('rerun:'):
            target = key.removeprefix('rerun:')
            if target == latest or target.startswith('candidate:'):
                name = labels.get(target, row.get('candidate') and f"candidate: {row['candidate']}")
                if name:
                    out.append(dict(id=key, label=f"{name} · rerun ({row.get('done', 0)} of {row.get('total', 0)})",
                                    kind='rerun', scorable=True, done=row.get('done', 0), made=row.get('made'), untested=[],
                                    version=row.get('version') or target, flowchart=row.get('flowchart'),
                                    drawing=row.get('drawing'), changes=row.get('changes', []),
                                    started_from=row.get('started_from'),
                                    candidate=row.get('candidate')))
        elif key.startswith('candidate:') and row.get('candidate') and row.get('made'):
            out.append(dict(id=key, label=f"candidate: {row['candidate']} · saved spine scans",
                            kind='replay', scorable=True, made=row['made'], untested=row.get('untested', []),
                            changes=row.get('changes', []), flowchart=row.get('flowchart'),
                            drawing=row.get('drawing'), version=row.get('version', key),
                            started_from=row.get('started_from'), candidate=row['candidate']))
    return out


def flowchart_changes(before, after):
    if before['id'] == after['id']:
        return []
    entries = version.entries()
    positions = {entry['id']: i for i, entry in enumerate(entries)}

    def is_candidate(side):
        return side['id'].startswith(('candidate:', 'rerun:candidate:'))

    sides = (before, after)
    known = (side.get('started_from') if is_candidate(side) else side.get('version') for side in sides)
    selected = sorted({positions[key] for key in known if key in positions})
    if len(selected) == 2:
        earlier, later = selected
        changes = [change for entry in entries[earlier + 1:later + 1] for change in entry['changes']]
    else:
        changes = []
    for side, other in ((before, after), (after, before)):
        index = positions.get(side.get('version'))
        version_changes = entries[index]['changes'] if index is not None else []
        if is_candidate(side):
            changes.extend(change for change in side['changes']
                           if other['id'] == AS_RAN or change not in version_changes)
        elif other['id'] == AS_RAN:
            changes.extend(version_changes)
    return list({(change['step'], change['text']): change for change in changes}.values())


def drawings_only(scope, before, after):
    drawings = {}
    for side in (before, after):
        if side['id'] not in drawings and side.get('drawing'):
            try:
                drawings[side['id']] = scope.store.get_json(side['drawing'])[0]
            except NotFound:
                # A candidate may be republished while this request holds its previous drawing path.
                continue
    return dict(counts=own_counts(scope), drawings=drawings, changes=flowchart_changes(before, after))


class Side:
    def __init__(self, scope, side, *, draw=False):
        self.scope, self.side = scope, side
        self.data = {}
        self.is_rerun = side.startswith('rerun:')
        self.assignments = {}
        self.new_spines = []
        if self.is_rerun:
            from . import reread
            while True:
                metadata = replay.about(scope.store, side)
                if not metadata:
                    self.metadata, groups, results = {}, {}, {}
                    break
                groups, results = reread.completed_results(scope.store, side, metadata)
                try:
                    chart = scope.store.get_json(metadata['drawing'])[0] if draw and metadata.get('drawing') else None
                except NotFound:
                    if replay.about(scope.store, side) != metadata:
                        continue
                    raise
                if replay.about(scope.store, side) == metadata:
                    self.metadata = dict(metadata, chart=chart) if chart else metadata
                    break
            ordered = sorted(results, key=lambda key: repo._when({
                'created': groups[key].get('finished'), 'id': groups[key].get('new_run', '')
            }))
            for key in ordered:
                values, group = results[key], groups[key]
                self.data.update({row: value for row, value in values.items() if not row.startswith('book_')})
                self.new_spines.extend(value for value in values.values() if value.get('match_state') == 'new')
                for book, rid in group['sources'].items():
                    self.assignments[(group['capture'], book)] = (rid, group['new_run'], group.get('observed_at'), values)
        elif side != AS_RAN:
            self.metadata, self.data = replay.read(scope.store, side, draw=draw)
        else:
            self.metadata = {}
        self.covered_runs = {key.split('_', 1)[0] for key in self.data}

    def outcome(self, run, scan):
        if self.side == AS_RAN:
            return _observed(self.scope.store, run, scan)
        rid, sid = run['id'], scan['id']
        return self._result(self.data.get(f'{rid}_{sid}'), rid, sid)

    def _result(self, row, rid, sid):
        if row is None:
            return None
        run_id = row.get('new_run', rid)
        spine_scan = row.get('new_spine') if self.is_rerun else sid
        ordinary = self.scope.by_run.get(run_id, {})
        source = self.scope.by_run.get(rid, {})
        observed_at = ordinary.get('created') or row.get('observed_at') or (None if self.is_rerun else source.get('created'))
        origin = ('mac' if self.side.startswith('rerun:candidate:') else 'run') if self.is_rerun else None
        revision = flowchart.revisions().get(self.metadata.get('version') or self.side)
        drawing = self.metadata.get('flowchart') if self.metadata.get('drawing') or not revision else revision['flowchart']
        return dict(row, observed_at=observed_at, observation_id=run_id if self.is_rerun else None, observation_origin=origin,
                    source_at=source.get('created'), run_id=run_id if run_id in self.scope.by_run and spine_scan and not _gap(row) else None,
                    spine_scan=spine_scan, source_run=rid, version=self.metadata.get('version') or self.side,
                    drawing=self.metadata.get('drawing'), flowchart=drawing, actual=self.is_rerun and not self.metadata.get('drawing'),
                    basis='Reread' if self.is_rerun else 'Saved spine scan',
                    untested_changes=[item for item in self.metadata.get('changes', [])
                                      if item['step'] in self.metadata.get('untested', [])])

    def book(self, cid, book):
        assignment = self.assignments.get((cid, book))
        if assignment:
            rid, new_run, observed_at, outcomes = assignment
            saved = outcomes.get(f'book_{book}')
            if saved:
                row = self._result(saved, rid, saved.get('new_spine'))
                return row, _gap(row)
            mapped, ambiguous = self.scope.placements.get(rid, ({}, set()))
            sid = mapped.get(book)
            outcome = 'ambiguous' if book in ambiguous else 'not found'
            saved = outcomes.get(f'{rid}_{sid}') if sid else None
            row = self._result(saved or dict(outcome=outcome, new_run=new_run, observed_at=observed_at), rid, sid)
            return row, _gap(row)
        covered = None if self.side == AS_RAN else self.covered_runs
        has_spine = None if covered is None else lambda rid, sid: f'{rid}_{sid}' in self.data
        run, scan, gap = self.scope.placed_book(cid, book, covered=covered, has_spine=has_spine)
        if run:
            outcome = self.outcome(run, scan)
            if outcome:
                return outcome, _gap(outcome)
        return None, 'ambiguous' if gap == 'ambiguous' else ('awaiting' if self.side != AS_RAN else 'missing')


def _gap(row):
    return {'not found': 'missing', 'ambiguous': 'ambiguous'}.get(row.get('outcome')) if row else None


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
                if capture != cid or not record['mark']:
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


def marked_comparison(scope, left, right):
    score = dict(before=0, after=0, of=0, fixed=0, broken=0, still_right=0, still_wrong=0, unscored=0)
    marked, reached = [], []
    apart = {k: [] for k in ('missing', 'new', 'ambiguous', 'awaiting')}
    for (cid, book), record in scope.records.items():
        mark = record['mark']
        if not mark:
            continue
        first, first_gap = left.book(cid, book)
        second, second_gap = right.book(cid, book)
        scan, _ = scope.source.get(cid, {}).get(book, ({}, None))
        row = dict(capture=cid, book=book, title=scan.get('title'), should_pull=mark.get('should_pull'),
                   note=mark.get('note'), before=first, after=second, before_gap=first_gap, after_gap=second_gap,
                   read_again=bool(first and second and not first_gap and not second_gap
                                   and (first.get('new_run') or first['run_id']) != (second.get('new_run') or second['run_id'])))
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
        if first and second and not first_gap and not second_gap:
            steps = sorted(set(second.get('untested', [])) - set(first.get('untested', [])))
            if steps:
                reached.append(dict(capture=cid, book=book, title=row['title'], steps=steps))
    return score, marked, apart, reached


def compare(scope, before, after):
    left = Side(scope, before, draw=True)
    right = left if before == after else Side(scope, after, draw=True)
    score, marked, apart, reached = marked_comparison(scope, left, right)
    moved = []
    for cid, runs in scope.by_capture.items():
        covered_photos = set()
        for run in runs:
            rid = run['id']
            mapped, _ = scope.placements[rid]
            marked_ids = {sid for book, sid in mapped.items() if scope.records.get((cid, book), {}).get('mark')}
            common = set()
            for sid, scan in scope.scans(run).items():
                if scan['photo'] in covered_photos:
                    continue
                first, second = left.outcome(run, scan), right.outcome(run, scan)
                if not first or not second:
                    continue
                if not _gap(first) and not _gap(second):
                    common.add(scan['photo'])
                if sid in marked_ids:
                    continue
                row = dict(capture=cid, run_id=rid, spine_scan=sid, title=scan['title'], before=first, after=second)
                steps = [] if _gap(first) or _gap(second) else sorted(set(second.get('untested', [])) - set(first.get('untested', [])))
                if steps:
                    reached.append(dict(capture=cid, run_id=rid, spine_scan=sid, title=scan['title'], steps=steps))
                gap = _gap(first) or _gap(second)
                if gap:
                    apart[gap].append(row)
                elif first['outcome'] != second['outcome']:
                    moved.append(row)
            covered_photos.update(common)
    if left is not right:
        for side, other, label in ((left, right, 'before'), (right, left, 'after')):
            if not side.is_rerun:
                continue
            for row in side.new_spines:
                rid, sid = row.get('new_run'), row.get('new_spine')
                if row.get('capture') not in scope.source or f'{rid}_{sid}' in other.data or (
                        other.side == AS_RAN and rid in scope.by_run and sid in scope.scans(scope.by_run[rid])):
                    continue
                mapped, _ = scope.placements.get(rid, ({}, set()))
                run = scope.by_run.get(rid)
                if run and any(value == sid and scope.records.get((run['capture_id'], book), {}).get('mark')
                               for book, value in mapped.items()):
                    continue
                apart['new'].append(dict(side._result(row, rid, sid), side=label))
    pinned = {side.side: side.metadata for side in (left, right) if side.metadata}
    drawings = {key: meta['chart'] for key, meta in pinned.items() if meta.get('chart')}
    choices = sides(scope.store, scope.runs, pinned)
    by_id = {side['id']: side for side in choices}
    changes = flowchart_changes(by_id[before], by_id[after]) if before in by_id and after in by_id else []
    return dict(score=score, marked=marked, moved=moved, apart=apart, counts=own_counts(scope),
                sides=choices, drawings=drawings, changes=changes,
                reach=dict(books=len(reached), marked=sum('book' in row for row in reached), list=reached))
