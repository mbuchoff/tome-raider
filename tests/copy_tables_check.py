"""Exercise a drained final copy and effective legacy feedback reconciliation with synthetic data."""
from io import BytesIO
import os
import shutil
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
from zipfile import ZipFile

from shelfscan import books, conversations, replay, repo, version
from shelfscan.store import CONSOLIDATION, Conflict, LocalStore, MIGRATING, NotFound
from shelfscan.tables import LEGACY_SALES_TABLE
from tools import copy_tables, deploy_preflight, release_check, talk
from tests import emulator
from tests.deploy_check import DeployChecks


class CutoverChecks(unittest.TestCase):
    def test_a_note_saved_during_rollback_survives_the_return_to_tables_after_an_interrupted_mark_save(self):
        Path('var').mkdir(exist_ok=True)
        for failure_point in ('mark', 'journal removal'):
            with self.subTest(failure_point=failure_point), tempfile.TemporaryDirectory(dir='var') as folder:
                root = Path(folder)
                legacy, current = LocalStore(root / 'legacy'), LocalStore(root / 'current')
                cid, first, second = 'sample', 'first', 'second'
                at = '2026-12-01T12:00:00+00:00'
                spine = dict(shelf=1, x0=5, x1=10, y0=2, y1=30, title='Sample Title')
                other = dict(spine, x0=20, x1=30, title='Another Title')
                legacy.put_bytes(repo.photo_key(cid, 'upload1.jpg'), b'sample')
                legacy.put_json(repo.capture_key(cid), {'photos': [{'file': 'upload1.jpg'}], 'created': at})
                for rid in (first, second):
                    legacy.put_json(repo.run_key(cid, rid), {'created': at, 'version': version.current()['id'], 'status': 'done'})
                    legacy.put_json(repo.results_key(cid, rid), {'photos': [{'file': 'upload1.jpg', 'readings': [spine, other]}]})
                mark = {'run_id': first, 'book': dict(spine, photo=1), 'verdict': 'worth', 'at': at, 'note': 'Original'}
                legacy.put_json(repo.marks_key(cid), {'sample-book': mark})
                copy_tables.copy(legacy, current, root / 'cache', sales_data=False)
                later = repo.load_run(current, cid, second)
                put, remove = current.tables.put, current.delete

                def put_mark(table, partition, key, row, **options):
                    if table == 'marks':
                        raise InterruptedError('Mark write interrupted')
                    put(table, partition, key, row, **options)

                def remove_intent(key):
                    if key.startswith('feedback/changes/'):
                        raise InterruptedError('Journal removal interrupted')
                    remove(key)

                fault = (patch.object(current.tables, 'put', side_effect=put_mark) if failure_point == 'mark'
                         else patch.object(current, 'delete', side_effect=remove_intent))
                with fault, patch.object(repo, 'now_iso', return_value='2026-12-02T12:00:00+00:00'):
                    with self.assertRaises(InterruptedError):
                        books.update(current, later, '1-1', mark_fields={'should_pull': False})
                with current.mutate(maintenance=True):
                    snapshot = copy_tables.snapshot(legacy, current)
                saved = snapshot['table_marks'][f'{cid}_sample-book']
                self.assertEqual((saved['run_id'], saved['mark']['should_pull']), (second, False))

                legacy.put_json(repo.marks_key(cid), {'sample-book': dict(mark, note='New legacy note',
                                at='2026-12-03T12:00:00+00:00')})
                copy_tables.copy(legacy, current, root / 'cache', previous=snapshot, sales_data=False)
                other_book = books.update(current, later, '1-2', starred=True)['book']
                self.assertNotEqual(other_book, 'sample-book')
                saved = books.feedback(current, cid)[(cid, 'sample-book')]
                self.assertEqual((saved['run_id'], saved['spine_scan'], saved['mark']['should_pull'], saved['mark']['note']),
                                 (first, '1-1', True, 'New legacy note'))

    @unittest.skipUnless(os.getenv('SHELFSCAN_CUTOVER_AZURITE') == '1', 'requires a disposable cutover account')
    def test_rollback_and_return_to_azure_tables_keep_the_marked_book_in_the_latest_release_replay(self):
        store = emulator.store()
        if store.container.exists():
            self.fail('The cutover fixture must use a fresh container')
        store.container.create_container()
        csv = b'Title,Sold Price\nAn unrelated title,80\n'
        workbook = BytesIO()
        with ZipFile(workbook, 'w') as book:
            book.writestr('xl/workbook.xml', '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheets/></workbook>')
            book.writestr('xl/_rels/workbook.xml.rels', '<Relationships/>')
        for name in (*copy_tables.BASE_SALES, *copy_tables.EXTRA_SALES, 'first_editions_2026-11-08.xlsx'):
            store.put_bytes(f'reference/{name}', csv if name.endswith('.csv') else workbook.getvalue())
        store.put_json('reference/collections.json', {'works': []})
        cid, rid = 'fixture-capture', 'fixture-run'
        at = '2026-12-01T12:00:00+00:00'
        scan = dict(shelf=1, pos=1, title='Plain paperback', author='Example Author', format='paperback',
                    x0=1, x1=10, y0=1, y1=70)
        photos = [{'file': 'upload1.jpg', 'name': 'fixture', 'category': 'rare'}]
        store.put_bytes(repo.photo_key(cid, photos[0]['file']), b'synthetic photo')
        store.put_json(repo.capture_key(cid), {'photos': photos, 'created': at})
        store.put_json(repo.run_key(cid, rid), {'created': at, 'version': 'binding-closeup', 'status': 'done'})
        store.put_json(repo.results_key(cid, rid), {'photos': [{'file': photos[0]['file'], 'category': 'rare', 'readings': [scan]}]})
        mark = {'run_id': rid, 'book': dict(scan, photo=1), 'verdict': 'not', 'at': at}
        store.put_json(repo.marks_key(cid), {'fixture-book': mark})

        def cli(module, *args, expected_failure=None):
            finished = subprocess.run([sys.executable, '-m', module, '--azure', *args],
                                      env=environment, timeout=90, text=True, capture_output=True)
            if expected_failure:
                self.assertNotEqual(finished.returncode, 0)
                self.assertIn(expected_failure, finished.stderr)
            else:
                self.assertEqual(finished.returncode, 0, finished.stdout + finished.stderr)

        def activate():
            cli('tools.replay')
            cli('tools.copy_tables', '--activate')

        with tempfile.TemporaryDirectory(dir=Path('var').resolve()) as folder:
            data = Path(folder, 'assets')
            data.mkdir()
            for name in ('rules.json', 'given-names.txt', 'frequent-authors.tsv', 'watchlist.txt'):
                shutil.copyfile(Path(version.HERE, 'data', name), data / name)
            environment = dict(os.environ, SHELFSCAN_DATA=str(data), SHELFSCAN_HOME=folder)
            saved = str(Path(folder, 'inventory.json'))
            cli('tools.copy_tables', '--create')
            cli('tools.copy_tables', '--final-copy')
            activate()
            store.tables.service.delete_table('references')
            self.assertEqual(books.placed(store, repo.load_run(store, cid, rid))[0], {'fixture-book': '1-1'})
            store.tables.create_named(('references',))
            store.put_json(CONSOLIDATION, {'keep': 'simulated-interrupted-consolidation'})
            cli('tools.copy_tables', '--snapshot', saved, expected_failure='Finish Capture consolidation')
            self.assertFalse(store.exists(MIGRATING))
            self.assertFalse(Path(saved).exists())
            store.delete(CONSOLIDATION)
            store.tables.create_named((LEGACY_SALES_TABLE,))
            store.tables.service.delete_table(LEGACY_SALES_TABLE)
            settings = {key: environment[key] for key in ('AZURE_STORAGE_CONNECTION_STRING', 'SHELFSCAN_CONTAINER')}
            connection = settings['AZURE_STORAGE_CONNECTION_STRING']
            container = settings['SHELFSCAN_CONTAINER']
            with DeployChecks().fixture() as deploy:
                (deploy.base / 'azure-storage.md').write_text(f'AZURE_STORAGE_CONNECTION_STRING={connection}\n')
                variables = dict(TEST_REAL_ROLLOUT='1', AZURE_STORAGE_CONNECTION_STRING=connection,
                                 SHELFSCAN_CANDIDATE='')
                failed = deploy.deploy('wrong-health', container=container, **variables)
                self.assertNotEqual(failed.returncode, 0, failed.stdout + failed.stderr)
                self.assertIn('not answering from the expected build', failed.stderr)
                marker, _ = store.get_json(MIGRATING)
                owner = marker['owner']
                self.assertIn(f'Rollout owner: {owner}', failed.stdout)
                refused = deploy.deploy(container=container, **variables)
                self.assertNotEqual(refused.returncode, 0)
                self.assertNotIn('az webapp deploy', deploy.trace.read_text())
                cli('tools.copy_tables', '--snapshot', saved, expected_failure='maintenance interval')
                cli('tools.copy_tables', '--snapshot', saved, '--from-rollout', owner)
                inventory = copy_tables._json(LocalStore(folder), 'inventory.json')
                release_check.verify(settings, connection, container, rollback=inventory)
                with self.assertRaises(Conflict):
                    deploy_preflight.finish_rollout(store, owner)
                with self.assertRaises(Conflict), store.mutate():
                    self.fail('Converting the gate must preserve the write pause')
                rolled_back = deploy.deploy(container=container, args=('--rollback', saved), **variables)
                self.assertEqual(rolled_back.returncode, 0, rolled_back.stdout + rolled_back.stderr)
                self.assertIn('az webapp deploy', deploy.trace.read_text())
                self.assertTrue(store.exists(MIGRATING))
            cli('tools.copy_tables', '--activate', expected_failure='matching completed final copy')
            legacy_rid = 'rollback-fixture-run'
            store.put_json(repo.run_key(cid, legacy_rid), {'created': '2026-12-02T12:00:00+00:00', 'status': 'done',
                           'baseline': {'sha': '7ed136200708c814609c15ec70cfdf6d3b784bbf'}})
            store.put_json(repo.results_key(cid, legacy_rid), store.get_json(repo.results_key(cid, rid))[0])
            store.put_json(repo.marks_key(cid), {'fixture-book': dict(mark, note='Recheck', at='2026-12-02T12:00:00+00:00')})
            cli('tools.copy_tables', '--since', saved, '--final-copy')
            activate()
            self.assertEqual(store.tables.get('marks', 'mark', f'{cid}_fixture-book')['note'], 'Recheck')
            self.assertEqual(repo.load_run(store, cid, legacy_rid)['version'], 'specialty-genres-always')
            restored_paths = store.get_json(repo.paths_key(cid, legacy_rid))[0]['spine_scans']['1-1']
            self.assertIn('binding?', restored_paths)
            self.assertEqual(restored_paths[-1], 'skipped')
            self.assertEqual(set(replay.read(store, version.current()['id'])[1]), {f'{rid}_1-1', f'{legacy_rid}_1-1'})
            another = str(Path(folder, 'next-inventory.json'))
            cli('tools.copy_tables', '--snapshot', another)
            cli('tools.copy_tables', '--since', saved, '--final-copy', expected_failure='open rollback interval')
            cli('tools.copy_tables', '--activate', expected_failure='matching completed final copy')

    def test_returning_to_tables_requires_the_latest_replay_and_retains_an_unmarked_book_reference(self):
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
                copy_tables.copy(legacy, current, root / 'cache', sales_data=False, final=True)
            self.assertEqual(repo.all_runs(current), [])

            book = {'shelf': 1, 'x0': 5, 'x1': 10, 'y0': 2, 'y1': 30, 'title': 'Sample Title'}
            mark = {'run_id': rid, 'book': dict(book, photo=1), 'verdict': 'worth', 'at': at}
            retained = dict(book, title='Keep reference', x0=20, x1=25)
            unreferenced = dict(book, title='Remove anchor', x0=30, x1=35)
            retained_mark = dict(mark, book=dict(retained, photo=1))
            legacy.put_json(repo.results_key(cid, rid), {'photos': [{'file': 'upload2.jpg',
                                                                   'readings': [book, retained, unreferenced]}]})
            legacy.put_json(repo.run_key(cid, rid), dict(run, status='done'))
            legacy.put_json(repo.marks_key(cid), {'sample-book': mark, 'referenced': retained_mark,
                                                 'unreferenced': dict(mark, book=dict(unreferenced, photo=1))})
            legacy.put_json(repo.STARS_KEY, {rid: {'at': at}})
            copy_tables.copy(legacy, current, root / 'cache', sales_data=False, final=True)
            anchor = current.tables.get('books', cid, 'sample-book')
            self.assertEqual(anchor['spine_scan'], '2-1')

            # A replay of an older release cannot activate a new release.
            token = 'synthetic-cutover'
            current.put_json(copy_tables.MIGRATING, {'interval': token})
            current.put_json(copy_tables.FINAL_COPY, {'target': current.identity, 'interval': token,
                             'inventory': copy_tables.inventory(current), 'token': token})
            effective = {'logic': 'fixture'}
            with patch.object(version, 'inputs', return_value=effective):
                with self.assertRaisesRegex(ValueError, 'final replay'):
                    copy_tables.activate(current)
                previous, current_entry = version.entries()[-2:]
                rows = {f'{rid}_2-{i}': {'outcome': 'skipped'} for i in range(1, 4)}
                replay.publish(current, previous, rows, inputs=effective, cutover=token)
                with self.assertRaisesRegex(ValueError, f'final replay for {current_entry["id"]}'):
                    copy_tables.activate(current)
                replay.publish(current, current_entry, rows, inputs=effective, cutover=token)
                paths_key = repo.paths_key(cid, rid)
                original = current.get_json(paths_key)[0]
                current.put_json(paths_key, dict(original, spine_scans={}))
                with self.assertRaisesRegex(ValueError, 'saved paths that disagree'):
                    copy_tables.activate(current)
                current.put_json(paths_key, original)
                copy_tables.activate(current)
                copy_tables.activate(current)

            current.tables.put('marks', 'mark', f'{cid}_sample-book', {'should_pull': True, 'note': 'Newer table answer',
                                                                      'at': '2026-12-02T12:00:00+00:00'})
            current.tables.put('stars', 'book', f'{cid}_sample-book', {'at': at})
            ref = {'kind': 'book', 'capture': cid, 'book': 'referenced'}
            thread = conversations.start(current, 'Discuss the retained copy', 'Fixture message', [ref])
            snapshot = copy_tables.snapshot(legacy, current)
            self.assertEqual(snapshot['stars'][rid], snapshot['table_stars'][rid])
            legacy.put_json(repo.STARS_KEY, {})
            legacy.put_json(repo.marks_key(cid), {'sample-book': dict(mark, verdict=None, tags=['checked'])})
            for _ in range(2):
                copy_tables.copy(legacy, current, root / 'cache', previous=snapshot, sales_data=False)
            self.assertEqual(list(current.tables.rows('marks', 'mark')), [])
            self.assertEqual(list(current.tables.rows('stars', 'run')), [])
            self.assertEqual(current.tables.get('books', cid, 'sample-book'), anchor)
            with self.assertRaises(NotFound):
                current.tables.get('books', cid, 'unreferenced')
            self.assertEqual(conversations.references(current, thread), [ref])
            [book_ref] = talk.describe_books(current, [ref])
            self.assertIsNone(book_ref['mark'])
            self.assertEqual((book_ref['latest_outcome']['run'], book_ref['latest_outcome']['scan']), (rid, '2-2'))

            snapshot = copy_tables.snapshot(legacy, current)
            legacy.put_json(repo.marks_key(cid), {'returning-id': dict(retained_mark, note='Check again',
                                                                     at='2026-12-03T12:00:00+00:00')})
            copy_tables.copy(legacy, current, root / 'cache', previous=snapshot, sales_data=False)
            self.assertEqual(current.tables.get('marks', 'mark', f'{cid}_referenced')['note'], 'Check again')
            with self.assertRaises(NotFound):
                current.tables.get('books', cid, 'returning-id')
            self.assertEqual(conversations.references(current, thread), [ref])
            wrong = LocalStore(root / 'another')
            with self.assertRaisesRegex(ValueError, 'different storage'):
                copy_tables.copy(legacy, wrong, root / 'cache', previous=snapshot, sales_data=False)


if __name__ == '__main__':
    unittest.main()
