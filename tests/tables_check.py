"""Exercise run and Book storage against local or Azurite fixtures."""
from concurrent.futures import ThreadPoolExecutor
import os
from pathlib import Path
import tempfile
import unittest

from shelfscan import books, flowchart, repo, version
from shelfscan.store import LocalStore
from tests import emulator


class TableChecks(unittest.TestCase):
    def test_answer_note_and_star_share_a_book_across_runs(self):
        with tempfile.TemporaryDirectory(dir=Path('var').resolve()) as root:
            store = emulator.store() if os.getenv('SHELFSCAN_TEST_AZURITE') == '1' else LocalStore(Path(root, 'store'))
            store.tables.create()
            capture = repo.create_capture(store, [('shelf.jpg', b'photo')], {'category': 'rare'})
            cid = capture['id']
            a = repo.start_run(store, cid, 2)
            b = repo.start_run(store, cid, 2)
            book = {'title': 'The painted door', 'author': 'Ivy Hill', 'pos': 1, 'shelf': 1,
                    'x0': 5, 'y0': 40, 'x1': 33, 'y1': 100}
            for run, readings in [(a, [book]), (b, [dict(book, title='Another book', x0=60, x1=80), book])]:
                results = {'photos': [{'file': 'upload1.jpg', 'readings': readings}]}
                store.put_json(repo.results_key(cid, run['id']), results)
                store.put_json(repo.paths_key(cid, run['id']), flowchart.freeze(
                    capture['photos'], results, version.current()['flowchart']))
                run.update(status='done', finished=repo.now_iso('microseconds'))
                repo.save_run(store, run)

            with ThreadPoolExecutor(2) as pool:
                answer = pool.submit(books.update, store, a, '1-1', mark_fields={'should_pull': False})
                note = pool.submit(books.update, store, a, '1-1', mark_fields={'note': 'Check the jacket'})
                first_id = answer.result()['book']
                self.assertEqual(note.result()['book'], first_id)
            self.assertEqual(books.placed(store, b)[0], {first_id: '1-2'})
            record = books.feedback(store, cid)[(cid, first_id)]
            self.assertEqual(record['mark']['note'], 'Check the jacket')
            self.assertIs(record['mark']['should_pull'], False)
            self.assertEqual(books.update(store, b, '1-2', starred=True)['book'], first_id)
            cleared = books.update(store, b, '1-2', mark_fields={'should_pull': None, 'note': ''})
            self.assertEqual(cleared['book'], first_id)
            self.assertIsNone(books.feedback(store, cid)[(cid, first_id)]['mark'])
            self.assertIsNone(books.update(store, b, '1-2', starred=False)['book'])
            self.assertFalse(books.feedback(store, cid))


if __name__ == '__main__':
    Path('var').mkdir(exist_ok=True)
    unittest.main()
