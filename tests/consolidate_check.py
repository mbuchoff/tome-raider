"""Merge two captures with distinct Runs and overlapping feedback."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
import os
from pathlib import Path
import tempfile
from threading import Event
import unittest
from unittest.mock import patch

from shelfscan import books, conversations, flowchart, repo, reread, version
from shelfscan.store import CONSOLIDATION, MIGRATING, Conflict, LocalStore
from tools import deploy_preflight, talk
from tools.consolidate import consolidate, merge
from tests import emulator
from tests.browser_fixture import seed_run, shelf_picture


class ConsolidateTests(unittest.TestCase):
    def test_a_book_attached_while_a_merge_waits_keeps_its_reference_under_the_retained_capture(self):
        Path('var').mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory(dir='var') as root:
            store = emulator.store() if os.getenv('SHELFSCAN_TEST_AZURITE') == '1' else LocalStore(Path(root) / 'store')
            store.tables.create()
            photo = shelf_picture('#e3d6cc')
            first = repo.create_capture(store, [('first.jpg', photo)], {'category': 'rare'}, created='2026-01-01T00:00:00+00:00')
            duplicate = repo.create_capture(store, [('second.jpeg', photo)], {'category': 'rare'}, created='2026-01-02T00:00:00+00:00')
            kept = seed_run(store, '#e3d6cc', capture=first)
            moved = seed_run(store, '#e3d6cc', capture=duplicate)
            kept_book = books.update(store, kept, '1-1', mark_fields={'should_pull': True})['book']
            moved_book = books.update(store, moved, '1-1', mark_fields={'should_pull': True})['book']
            cid = conversations.start(store, 'Discuss the copy', 'Does this outcome match?', [])
            selected = {'kind': 'book', 'capture': duplicate['id'], 'book': moved_book}
            validated, merge_requested = Event(), Event()
            original_validate, original_mutate = conversations._sme_reference, store.mutate

            def hold_attachment(*args, **options):
                original_validate(*args, **options)
                validated.set()
                if not merge_requested.wait(timeout=5):
                    raise AssertionError('The merge never reached the shared write lock')

            @contextmanager
            def observe_merge(*args, **options):
                if options.get('maintenance'):
                    merge_requested.set()
                with original_mutate(*args, **options) as guard:
                    yield guard

            with (patch.object(conversations, '_sme_reference', side_effect=hold_attachment),
                  patch.object(store, 'mutate', side_effect=observe_merge), ThreadPoolExecutor(max_workers=2) as workers):
                attachment = workers.submit(conversations.change_reference, store, cid, selected, adding=True)
                self.assertTrue(validated.wait(timeout=5))
                consolidation = workers.submit(merge, store, first['id'], duplicate['id'], log=lambda _: None)
                self.assertEqual(attachment.result(timeout=10), [selected])
                consolidation.result(timeout=10)

            self.assertEqual(conversations.references(store, cid), [
                {'kind': 'book', 'capture': first['id'], 'book': kept_book},
            ])

    def test_consolidating_captures_moves_an_unmarked_book_reference_and_keeps_retired_paid_reread_results(self):
        Path('var').mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory(dir='var') as root:
            store = emulator.store() if os.getenv('SHELFSCAN_TEST_AZURITE') == '1' else LocalStore(Path(root) / 'store')
            if os.getenv('SHELFSCAN_TEST_AZURITE') == '1' and not store.container.exists():
                store.container.create_container()
            store.tables.create()
            original = seed_run(store, '#b9d9f2')
            duplicate = seed_run(store, '#b9d9f2')
            kept, moved = original['capture_id'], duplicate['capture_id']
            book = books.update(store, duplicate, '1-1', mark_fields={'note': 'Synthetic note'})['book']
            thread = conversations.start(store, 'A retired read', 'Fixture question', [
                {'kind': 'book', 'capture': moved, 'book': book}])
            books.update(store, duplicate, '1-1', mark_fields={'note': ''})
            self.assertNotIn((moved, book), books.feedback(store, moved))
            partition = 'rerun:candidate:retired-' + moved
            group = {'state': 'invalidated', 'capture': moved}
            about = {'state': 'ready', 'generations': ['fixture'], 'reads_done': 1}
            reread._set(store, partition, 'job_fixture_unfinished', group)
            reread._set(store, partition, 'job_fixture_finished', {
                'state': 'done', 'capture': moved, 'result': 'saved', 'outcome_count': 1, 'completion': 1,
            })
            store.tables.put('compare', partition, 'result_saved_book', {'outcome': 'pull'})
            reread._set(store, partition, 'about', about)
            with self.assertRaisesRegex(ValueError, 'pending rereads'):
                merge(store, kept, moved, log=lambda _: None)
            about['state'] = 'invalidated'
            reread._set(store, partition, 'about', about)
            paid = reread.completed_results(store, partition, about)
            merge(store, kept, moved, log=lambda _: None)
            refs = conversations.references(store, thread)
            self.assertEqual(refs, [{'kind': 'book', 'capture': kept, 'book': book}])
            self.assertEqual(store.tables.get('books', kept, book)['run_id'], duplicate['id'])
            self.assertIsNone(talk.describe_books(store, refs)[0]['mark'])
            self.assertEqual(reread.completed_results(store, partition, about), paid)
            self.assertNotIn((kept, book), books.feedback(store, kept))

    def test_capture_consolidation_and_rollout_each_refuse_to_begin_while_the_other_is_in_progress(self):
        Path('var').mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory(dir='var') as root:
            store = emulator.store() if os.getenv('SHELFSCAN_TEST_AZURITE') == '1' else LocalStore(Path(root) / 'store')
            if os.getenv('SHELFSCAN_TEST_AZURITE') == '1' and not store.container.exists():
                store.container.create_container()
            store.tables.create()
            owner = 'c' * 32
            deploy_preflight.begin_rollout(store, owner)
            with self.assertRaisesRegex(Conflict, 'rollout or rollback'):
                consolidate(store, apply=True, log=lambda _: None)
            deploy_preflight.finish_rollout(store, owner)
            first = seed_run(store, '#adc9ec')
            duplicate = seed_run(store, '#adc9ec')
            with patch('tools.consolidate._complete', side_effect=InterruptedError):
                with self.assertRaises(InterruptedError):
                    merge(store, first['capture_id'], duplicate['capture_id'], log=lambda _: None)
            with self.assertRaisesRegex(Conflict, 'Finish Capture consolidation'):
                deploy_preflight.begin_rollout(store, owner)
            self.assertFalse(store.exists(MIGRATING))
            self.assertTrue(store.exists(CONSOLIDATION))
            merge(store, first['capture_id'], duplicate['capture_id'], log=lambda _: None)
            self.assertFalse(store.exists(CONSOLIDATION))
            self.assertTrue(conversations.start(store, 'Writes restored', 'Fixture question', []))

    def test_retrying_capture_consolidation_keeps_both_runs_the_newer_mark_and_the_moved_book_reference(self):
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
            open_conversation = conversations.start(store, 'Another outcome', 'A fixture conversation', [])
            other_book = books.update(store, moved, '1-2', mark_fields={'note': 'Different spine'})['book']
            self.assertIn([kept, duplicate], consolidate(store, log=lambda _: None))
            delete = store.tables.delete
            def interrupt(table, partition, key, **options):
                if table == 'references' and key.startswith(f'book:{duplicate}:'):
                    raise OSError('Interrupted at the book reference transfer')
                return delete(table, partition, key, **options)
            with patch.object(store.tables, 'delete', side_effect=interrupt):
                with self.assertRaises(OSError):
                    consolidate(store, apply=True, log=lambda _: None)
            with self.assertRaisesRegex(Conflict, 'undergoing maintenance'):
                conversations.change_reference(store, open_conversation, {'kind': 'book', 'capture': duplicate, 'book': duplicate_book},
                                                adding=True)
            consolidate(store, apply=True, log=lambda _: None)
            self.assertEqual(repo.resolve_alias(store, duplicate), kept)
            self.assertEqual(conversations.references(store, attached), [
                {'kind': 'book', 'capture': kept, 'book': original_book},
            ])
            self.assertEqual(conversations.conversation(store, attached)['status'], 'closed')
            self.assertEqual(conversations.references(store, open_conversation), [])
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
