"""Capture summaries derived from the same table rows used by the Runs page."""
from collections import Counter, defaultdict

from . import repo


def read(store):
    by_capture = defaultdict(list)
    for run in repo.all_runs(store):
        by_capture[run['capture_id']].append(run)
    marks = Counter(row.split('_', 1)[0] for _, row, fields in store.tables.rows('marks', 'mark')
                    if 'should_pull' in fields)
    entries = []
    for capture in repo.captures(store):
        cid = capture['id']
        runs = by_capture[cid]
        newest = runs[0] if runs else None
        photos = capture['photos']
        costs = [r['cost']['spent'] for r in runs if (r.get('cost') or {}).get('spent') is not None]
        entries.append(dict(id=cid, created=capture.get('created'), photos=len(photos), images=photos,
                            category=(newest['settings'] if newest else capture['settings']).get('category'),
                            fingerprint=[p.get('sha256') for p in photos], latest_run=newest, runs=len(runs),
                            total_cost=round(sum(costs), 4) if costs else None, marks=marks[cid]))
    return {'captures': sorted(entries, key=lambda c: c.get('created') or '', reverse=True)}
