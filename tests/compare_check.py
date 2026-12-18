"""Compare across independently covered Runs and replay generations."""
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from shelfscan import books, compare, repo, replay, version
from shelfscan.store import LocalStore


class CompareChecks(unittest.TestCase):
    def test_compare_uses_the_older_run_on_one_side_and_flags_a_tie_between_two_spine_scans_on_the_other(self):
        Path('var').mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory(dir='var') as root:
            store = LocalStore(Path(root) / 'store')
            cid = repo.create_capture(store, [('fixture.jpg', b'made-up image')], {'category': 'rare'})['id']
            spine = {'title': 'Winter Window', 'shelf': 1, 'x0': 40, 'x1': 60, 'y0': 10, 'y1': 140}
            older = self.save_run(store, cid, [spine])
            books.update(store, older, '1-1', mark_fields={'should_pull': False})
            newer = self.save_run(store, cid, [dict(spine, pos=1), dict(spine, pos=2)])
            before, after = version.entries()[-2:]
            first = f"{older['id']}_1-1"
            skipped = {'outcome': 'skipped', 'path': ['rules', 'final', 'skipped'], 'untested': []}
            replay.publish(store, before, {first: skipped})
            replay.publish(store, after, {first: skipped, f"{newer['id']}_1-1": skipped, f"{newer['id']}_1-2": skipped})

            for left, right, covered, ambiguous in (
                (before, after, 'before', 'after'),
                (after, before, 'after', 'before'),
            ):
                with self.subTest(covered=covered, ambiguous=ambiguous):
                    score = compare.compare(compare.Scope(store), left['id'], right['id'])
                    row, = score['marked']
                    self.assertEqual(row[covered]['run_id'], older['id'])
                    self.assertEqual(row[covered]['spine_scan'], '1-1')
                    self.assertIsNone(row[ambiguous])
                    self.assertEqual(row[f'{ambiguous}_gap'], 'ambiguous')
                    self.assertEqual(score['apart']['ambiguous'], [row])
                    self.assertEqual((score['score']['of'], score['score']['unscored']), (0, 1))

    def test_failed_publication_keeps_the_previous_generation_and_label(self):
        Path('var').mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory(dir='var') as root:
            store = LocalStore(Path(root) / 'store')
            entry = version.current()
            first = {'earlier_1-1': {'outcome': 'lead', 'path': ['rules', 'lead']}}
            published = replay.publish(store, entry, first)
            table = store.tables
            write = table.write_batch

            def broken(name, partition, rows):
                write(name, partition, rows[:1])
                raise OSError('fixture interrupted publication')

            with patch.object(table, 'write_batch', side_effect=broken), self.assertRaises(OSError):
                replay.publish(store, entry, {'earlier_1-1': {'outcome': 'skipped', 'path': []}})
            cold = LocalStore(store.root)
            active, rows = replay.read(cold, entry['id'])
            self.assertEqual(active['made'], published['made'])
            self.assertEqual(active['label'], published['label'])
            self.assertEqual(rows, first)

    @staticmethod
    def save_run(store, cid, readings):
        run = repo.start_run(store, cid, 2)
        store.put_json(repo.results_key(cid, run['id']), {'photos': [{'file': 'upload1.jpg', 'readings': readings}]})
        run.update(status='done', finished=repo.now_iso('microseconds'))
        repo.save_run(store, run)
        return run


if __name__ == '__main__':
    unittest.main()
