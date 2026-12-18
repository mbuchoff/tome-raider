"""Merge two captures with distinct Runs and overlapping feedback."""
import os
from pathlib import Path
import tempfile
import unittest

from shelfscan import books, repo
from shelfscan.store import LocalStore
from tools.consolidate import consolidate
from tests import emulator


class ConsolidateTests(unittest.TestCase):
    def test_match_books_and_keep_each_runs_files(self):
        Path('var').mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory(dir='var') as root:
            store = emulator.store() if os.getenv('SHELFSCAN_TEST_AZURITE') == '1' else LocalStore(Path(root) / 'store')
            store.tables.create()
            spine = {'title': 'The Sealed Shelf', 'shelf': 1, 'x0': 1, 'y0': 0, 'x1': 30, 'y1': 95}
            results = {'photos': [{'file': 'upload1.jpg', 'readings': [spine, dict(spine, title='A Different Shelf', x0=90, x1=120)]}]}
            photo = os.urandom(32)
            captures, runs = [], []
            for created in ('2026-01-01T00:00:00+00:00', '2026-01-02T00:00:00+00:00'):
                capture = repo.create_capture(store, [('shelf.jpg', photo)], {'category': 'rare'}, created=created)
                run = repo.start_run(store, capture['id'], 2)
                store.put_json(repo.results_key(capture['id'], run['id']), results)
                run.update(status='done', finished=repo.now_iso('microseconds'))
                repo.save_run(store, run)
                captures.append(capture['id'])
                runs.append(run)
            kept, duplicate = captures
            books.update(store, runs[0], '1-1', mark_fields={'should_pull': True})
            books.update(store, runs[1], '1-1', mark_fields={'should_pull': False})
            books.update(store, runs[1], '1-1', starred=True)
            books.update(store, runs[1], '1-2', mark_fields={'note': 'Different spine'})
            self.assertIn(captures, consolidate(store, log=lambda _: None))
            consolidate(store, apply=True, log=lambda _: None)
            self.assertEqual(repo.resolve_alias(store, duplicate), kept)
            self.assertEqual(len(repo.list_runs(store, kept)), 2)
            feedback = list(books.feedback(store, kept).values())
            self.assertEqual(len(feedback), 2)
            answer = next(record for record in feedback if record['star'])
            self.assertFalse(answer['mark']['should_pull'])
            self.assertTrue(repo.load_results(store, kept, runs[1]['id']))


if __name__ == '__main__':
    unittest.main()
