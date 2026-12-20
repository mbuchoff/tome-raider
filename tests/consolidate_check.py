"""Merge two captures with distinct Runs and overlapping feedback."""
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from shelfscan import books, conversations, flowchart, repo, version
from shelfscan.store import LocalStore
from tools.consolidate import consolidate
from tests import emulator


class ConsolidateTests(unittest.TestCase):
    def test_merging_captures_with_identical_photos_keeps_both_runs_the_newer_mark_and_the_newer_book_star(self):
        Path('var').mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory(dir='var') as root:
            store = emulator.store() if os.getenv('SHELFSCAN_TEST_AZURITE') == '1' else LocalStore(Path(root) / 'store')
            store.tables.create()
            shared = {'title': 'The Sealed Shelf', 'shelf': 1, 'x0': 1, 'y0': 0, 'x1': 30, 'y1': 95}
            other = dict(shared, title='A Different Shelf', x0=90, x1=120)
            photo = os.urandom(32)
            reports = []
            for created, extension, readings, annotation in (
                ('2026-01-01T00:00:00+00:00', 'jpg', [shared], b'keeper annotation'),
                ('2026-01-02T00:00:00+00:00', 'jpeg', [shared, other], b'moved annotation'),
            ):
                capture = repo.create_capture(store, [(f'shelf.{extension}', photo)], {'category': 'rare'}, created=created)
                cid = capture['id']
                run = repo.start_run(store, cid, 2)
                results = {'photos': [{'file': f'upload1.{extension}', 'readings': readings, 'annotated': 'annotated.jpg'}]}
                paths = flowchart.freeze(capture['photos'], results, version.current()['flowchart'])
                store.put_json(repo.results_key(cid, run['id']), results)
                store.put_json(repo.paths_key(cid, run['id']), paths)
                repo.put_run_file(store, cid, run['id'], 'annotated.jpg', annotation)
                run.update(status='done', finished=repo.now_iso('microseconds'))
                repo.save_run(store, run)
                reports.append((run, results, paths, annotation))

            (keeper, _, _, _), (moved, _, _, _) = reports
            kept, duplicate = keeper['capture_id'], moved['capture_id']
            with patch.object(repo, 'now_iso', return_value='2026-01-03T12:00:00+00:00'):
                original_book = books.update(store, keeper, '1-1', mark_fields={'should_pull': True}, starred=True)['book']
            newer_feedback = '2026-01-04T12:00:00+00:00'
            with patch.object(repo, 'now_iso', return_value=newer_feedback):
                duplicate_book = books.update(store, moved, '1-1', mark_fields={'should_pull': False}, starred=True)['book']
            attached = conversations.start(store, 'Discuss the result', 'A fixture conversation', [
                {'kind': 'book', 'capture': kept, 'book': original_book},
                {'kind': 'book', 'capture': duplicate, 'book': duplicate_book},
            ])
            conversations.change(store, attached, 'status', 'closed')
            other_book = books.update(store, moved, '1-2', mark_fields={'note': 'Different spine'})['book']
            self.assertIn([kept, duplicate], consolidate(store, log=lambda _: None))
            consolidate(store, apply=True, log=lambda _: None)
            self.assertEqual(repo.resolve_alias(store, duplicate), kept)
            self.assertEqual(conversations.references(store, attached), [
                {'kind': 'book', 'capture': kept, 'book': original_book},
            ])
            self.assertEqual(conversations.conversation(store, attached)['status'], 'closed')
            self.assertEqual({run['id'] for run in repo.list_runs(store, kept)}, {keeper['id'], moved['id']})
            for run, results, paths, annotation in reports:
                with self.subTest(run=run['id']):
                    expected = {'photos': [dict(results['photos'][0], file='upload1.jpg')]}
                    self.assertEqual(repo.load_results(store, kept, run['id']), expected)
                    self.assertEqual(store.get_json(repo.paths_key(kept, run['id']))[0], paths)
                    self.assertEqual(repo.get_run_file(store, kept, run['id'], 'annotated.jpg'), annotation)
            feedback = books.feedback(store, kept)
            self.assertEqual(set(feedback), {(kept, original_book), (kept, other_book)})
            winner = feedback[(kept, original_book)]
            self.assertIs(winner['mark']['should_pull'], False)
            self.assertEqual(winner['star']['at'], newer_feedback)
            self.assertEqual(winner['run_id'], moved['id'])
            self.assertEqual(feedback[(kept, other_book)]['mark']['note'], 'Different spine')


if __name__ == '__main__':
    unittest.main()
