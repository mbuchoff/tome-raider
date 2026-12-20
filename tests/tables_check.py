"""Exercise run and Book storage against local or Azurite fixtures."""
from concurrent.futures import ThreadPoolExecutor
import os
import secrets
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from shelfscan import books, flowchart, sale_files, repo, version
from shelfscan.store import Conflict, LocalStore
from tests import emulator


class TableChecks(unittest.TestCase):
    def test_sales_data_set_names_cannot_contain_path_separators_or_reserved_characters(self):
        with tempfile.TemporaryDirectory(dir=Path('var').resolve()) as root:
            store = emulator.store() if os.getenv('SHELFSCAN_TEST_AZURITE') == '1' else LocalStore(Path(root, 'store'))
            store.tables.create()
            for key in ('../runs', 'nested/set', '.', 'invalid?', 'invalid\\name'):
                with self.subTest(key=key), self.assertRaises(ValueError):
                    store.tables.create_partition('salesdata', key, {'valid': {'order': 0}})

    def test_a_note_reuses_the_book_when_a_saved_mark_loses_its_acknowledgement(self):
        with tempfile.TemporaryDirectory(dir=Path('var').resolve()) as root:
            store = LocalStore(Path(root, 'store'))
            cap = repo.create_capture(store, [('sample.jpg', b'image')], {'category': 'rare'})
            cid = cap['id']
            run = repo.start_run(store, cid, 2)
            run.update(status='done', finished=repo.now_iso())
            repo.save_run(store, run)
            scan = {'title': 'Fiction', 'shelf': 1, 'x0': 10, 'x1': 25, 'y0': 10, 'y1': 90}
            store.put_json(repo.results_key(cid, run['id']), {'photos': [{'file': 'upload1.jpg', 'readings': [scan]}]})
            put = store.tables.put

            def lose_reply(table, partition, key, row, **options):
                put(table, partition, key, row, **options)
                if table == 'marks':
                    raise OSError('response lost')

            with patch.object(store.tables, 'put', side_effect=lose_reply), self.assertRaises(OSError):
                books.update(store, run, '1-1', mark_fields={'should_pull': True})
            (_, book), = books.feedback(store, cid)
            saved = books.update(store, run, '1-1', mark_fields={'note': 'Inspect the jacket'})
            self.assertEqual(saved['book'], book)
            self.assertIs(saved['should_pull'], True)
            self.assertEqual(saved['note'], 'Inspect the jacket')
            self.assertEqual(len(list(store.tables.rows('marks', 'mark'))), 1)

    def test_starring_a_different_book_finishes_saving_the_interrupted_mark(self):
        with tempfile.TemporaryDirectory(dir=Path('var').resolve()) as root:
            store = LocalStore(Path(root, 'store'))
            cap = repo.create_capture(store, [('sample.jpg', b'image')], {'category': 'rare'})
            cid = cap['id']
            scan = {'title': 'Fiction', 'shelf': 1, 'x0': 10, 'x1': 25, 'y0': 10, 'y1': 90}

            def finished(readings):
                run = repo.start_run(store, cid, 2)
                store.put_json(repo.results_key(cid, run['id']), {'photos': [{'file': 'upload1.jpg', 'readings': readings}]})
                run.update(status='done', finished=repo.now_iso())
                repo.save_run(store, run)
                return run

            earlier = finished([scan])
            later = finished([dict(scan, title='Other', x0=40, x1=60), scan])
            book = books.update(store, earlier, '1-1', mark_fields={'should_pull': True, 'note': 'Check jacket'},
                                starred=True)['book']
            put = store.tables.put

            def fail_anchor(table, partition, key, row, **options):
                if table == 'books' and row['run_id'] == later['id']:
                    raise OSError('anchor storage unavailable')
                put(table, partition, key, row, **options)

            with patch.object(store.tables, 'put', side_effect=fail_anchor), self.assertRaises(OSError):
                books.update(store, later, '1-2', mark_fields={'should_pull': False})
            other = books.update(store, later, '1-1', starred=True)['book']
            self.assertNotEqual(other, book)
            saved = books.feedback(store, cid)[(cid, book)]
            self.assertEqual(saved['run_id'], later['id'])
            self.assertEqual((saved['mark']['should_pull'], saved['mark']['note'], saved['spine_scan']),
                             (False, 'Check jacket', '1-2'))
            self.assertIsNotNone(saved['star'])

    @unittest.skipUnless(os.getenv('SHELFSCAN_TEST_AZURITE') == '1', 'requires Azurite')
    def test_concurrent_sales_data_registrations_with_one_name_save_one_file_list_and_refuse_the_other(self):
        storage = emulator.store()
        key = 'fixture-' + secrets.token_hex(5)
        rows = [[dict(name=f'{prefix}-sales.csv', order=0, kind='sales', sha256='sample'),
                 dict(name=f'{prefix}-catalogue.json', order=1, kind='catalogue', sha256='sample')]
                for prefix in ('east', 'west')]
        with ThreadPoolExecutor(2) as workers:
            attempts = [workers.submit(sale_files.register, emulator.store(), key, files) for files in rows]
        self.assertEqual(sum(isinstance(attempt.exception(), Conflict) for attempt in attempts), 1)
        self.assertIn(sale_files.read(storage, key), rows)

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
