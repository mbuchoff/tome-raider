"""Exercise a drained final copy and effective legacy feedback reconciliation with synthetic data."""
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from shelfscan import replay, repo, version
from shelfscan.store import LocalStore
from tools import copy_tables


class CutoverChecks(unittest.TestCase):
    def test_final_copy_activation_and_rollback_delta(self):
        base = Path('var')
        base.mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory(dir=base) as folder:
            root = Path(folder)
            legacy, current = LocalStore(root / 'legacy'), LocalStore(root / 'current')
            cid, rid = 'sample', 'run-sample'
            at = '2026-12-01T12:00:00+00:00'
            photos = [{'file': 'upload1.jpg', 'name': 'First'}, {'file': 'upload2.jpg', 'name': 'Second'}]
            for photo in photos:
                legacy.put_bytes(repo.photo_key(cid, photo['file']), photo['name'].encode())
            legacy.put_json(repo.capture_key(cid), {'photos': photos, 'created': at})
            run = {'created': at, 'version': version.current()['id'], 'status': 'queued'}
            legacy.put_json(repo.run_key(cid, rid), run)
            with self.assertRaisesRegex(ValueError, 'drained'):
                copy_tables.copy(legacy, current, root / 'cache', references=False, final=True)
            self.assertEqual(repo.all_runs(current), [])

            book = {'shelf': 1, 'x0': 5, 'x1': 10, 'y0': 2, 'y1': 30, 'title': 'Sample Title'}
            mark = {'run_id': rid, 'book': dict(book, photo=1), 'verdict': 'worth', 'at': at}
            legacy.put_json(repo.results_key(cid, rid), {'photos': [{'file': 'upload2.jpg', 'readings': [book]}]})
            legacy.put_json(repo.run_key(cid, rid), dict(run, status='done'))
            legacy.put_json(repo.marks_key(cid), {'sample-book': mark})
            legacy.put_json(repo.STARS_KEY, {rid: {'at': at}})
            copy_tables.copy(legacy, current, root / 'cache', references=False, final=True)
            anchor = current.tables.get('books', cid, 'sample-book')
            self.assertEqual(anchor['spine_scan'], '2-1')

            # The activation receipt fails before both corresponding generations are present.
            token = 'synthetic-cutover'
            current.put_json(copy_tables.FINAL_COPY, {'target': current.identity,
                             'inventory': copy_tables.inventory(current), 'token': token})
            effective = {'logic': 'fixture'}
            with patch.object(version, 'inputs', return_value=effective):
                with self.assertRaisesRegex(ValueError, 'final replay'):
                    copy_tables.activate(current)
                for entry in version.entries()[-2:]:
                    replay.publish(current, entry, {}, inputs=effective, cutover=token)
                copy_tables.activate(current)
                copy_tables.activate(current)

            current.tables.delete('stars', 'run', rid)
            current.tables.put('marks', 'mark', f'{cid}_sample-book', {'should_pull': True, 'note': 'Newer table answer',
                                                                      'at': '2026-12-02T12:00:00+00:00'})
            current.tables.put('stars', 'book', f'{cid}_sample-book', {'at': at})
            snapshot = copy_tables.snapshot(legacy, current)
            legacy.put_json(repo.marks_key(cid), {'sample-book': dict(mark, verdict=None, tags=['checked'])})
            for _ in range(2):
                copy_tables.copy(legacy, current, root / 'cache', previous=snapshot, references=False)
            self.assertEqual(list(current.tables.rows('marks', 'mark')), [])
            self.assertEqual(list(current.tables.rows('stars', 'run')), [])
            self.assertEqual(current.tables.get('books', cid, 'sample-book'), anchor)
            wrong = LocalStore(root / 'another')
            with self.assertRaisesRegex(ValueError, 'different storage'):
                copy_tables.copy(legacy, wrong, root / 'cache', previous=snapshot, references=False)


if __name__ == '__main__':
    unittest.main()
