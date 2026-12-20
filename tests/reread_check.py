"""Check resumable Compare rereads without a paid reader."""
import json
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import patch

from shelfscan import books, flowchart, pipeline, sale_files, replay, repo, reread, version
from shelfscan.sale_prices import DATA
from shelfscan.store import Conflict, LocalStore
from tests.candidate_fixture import publish_candidate
from tools import deploy_preflight
from tools.promote_candidate import promote


class RereadTests(unittest.TestCase):
    def setUp(self):
        base = Path('var')
        base.mkdir(exist_ok=True)
        directory = tempfile.TemporaryDirectory(dir=base)
        self.addCleanup(directory.cleanup)
        self.home = Path(directory.name)
        self.store = LocalStore(self.home / 'store')
        self.ledger = self.home / 'spend.jsonl'
        self.partition = 'rerun:' + version.current()['id']
        self.store.put_bytes('sales-data/test-sales.csv', b'Title,Sold Price\nSynthetic title,30\n')
        self.store.put_json('sales-data/test-catalogue.json', {'works': []})
        sale_files.write(self.store, version.sales_data_id(version.current()),
                      [('test-sales.csv', 'sales'), ('test-catalogue.json', 'catalogue')], self.home / 'cache', data_dir=DATA)
        self.readings = [{'title': 'A sample book', 'author': 'K. Example', 'shelf': 1,
                          'x0': 10, 'y0': 5, 'x1': 30, 'y1': 150}]
        self.add_marked_capture(b'first shelf')
        self.add_marked_capture(b'second shelf')
        self.record_spend(9.90)

    def record_spend(self, amount):
        self.ledger.write_text(json.dumps({'at': time.time(), 'cost': amount}) + '\n')

    def add_marked_capture(self, photo):
        capture = repo.create_capture(self.store, [('shelf.jpg', photo)], {'category': 'rare'})
        cid = capture['id']
        run = self.finish(self.store, cid, repo.start_run(self.store, cid, 2)['id'])
        run['version'] = version.entries()[-2]['id']
        repo.save_run(self.store, run)
        books.update(self.store, run, '1-1', mark_fields={'should_pull': False})
        return cid

    def finish(self, storage, cid, rid, *, readings=None):
        run = repo.load_run(storage, cid, rid)
        results = {'photos': [{'file': 'upload1.jpg', 'readings': self.readings if readings is None else readings}]}
        storage.put_json(repo.results_key(cid, rid), results)
        storage.put_json(repo.paths_key(cid, rid), flowchart.freeze(
            repo.load_capture(storage, cid)['photos'], results, version.current()['flowchart']))
        run.update(status='done', finished=repo.now_iso('microseconds'))
        repo.save_run(storage, run)
        return run

    def status(self):
        return reread.status(self.store, self.partition, self.home, 10, 2)

    def start(self, quote):
        return reread.start(self.store, self.partition, self.home, 10, 2, quote=quote)

    def test_paid_rereads_record_the_starting_release_only_from_a_candidate_replay_with_matching_inputs(self):
        release = version.current()

        def read(storage, capture, run, _client, _work, _write_bytes, write_json):
            results = {'photos': [{'file': capture['photos'][0]['file'], 'readings': self.readings}]}
            write_json('results.json', results)
            write_json('paths.json', flowchart.freeze(capture['photos'], results, release['flowchart']))
            return {'status': 'done', 'finished': repo.now_iso('microseconds')}

        for branch, matches in (('matching-paid', True), ('changed-paid', False)):
            entry = dict(release, id=branch)
            with self.subTest(branch=branch), patch.object(version, 'current', return_value=entry):
                actual = version.inputs(self.store, entry, verify_bytes=True)
                inputs = actual if matches else dict(actual, logic='changed')
                expected = release['id'] if matches else None
                publish_candidate(self.store, entry, {}, branch=branch, inputs=inputs, started_from=release['id'])
                partition = 'rerun:' + replay.candidate_key(branch)
                quote = reread.status(self.store, partition, self.home, 10, 2)['quote']
                self.assertTrue(reread.start(self.store, partition, self.home, 10, 2, branch=branch, quote=quote))
                self.assertEqual(reread.partitions(self.store)[partition].get('started_from'), expected)
                with patch.object(pipeline, 'read_capture', side_effect=read) as reader:
                    reread.work(self.store, partition, self.home, 10, 2, None, self.home / 'work')
                self.assertEqual(reader.call_count, 2)
                saved = reread.partitions(self.store)[partition]
                self.assertEqual((saved['state'], saved.get('started_from')), ('done', expected))

    def test_marking_a_book_in_another_capture_requires_a_new_quote_before_starting_paid_rereads(self):
        initial = self.status()
        self.assertEqual(initial['to_read'], 2)
        self.add_marked_capture(b'third shelf')
        runs_before = repo.all_runs(self.store)
        spend_before = self.ledger.read_text()
        with self.assertRaisesRegex(Conflict, 'quotation changed'):
            self.start(initial['quote'])
        refreshed = self.status()
        self.assertEqual(refreshed['to_read'], 3)
        self.assertNotEqual(refreshed['quote'], initial['quote'])
        self.assertFalse(reread.partitions(self.store))
        self.assertEqual(repo.all_runs(self.store), runs_before)
        self.assertEqual(self.ledger.read_text(), spend_before)

    def test_retiring_a_paid_reread_that_cannot_resume_unblocks_rollout_and_keeps_its_finished_results(self):
        def charged(storage, cid, rid, *_):
            self.record_spend(10)
            return self.finish(storage, cid, rid)

        self.start(self.status()['quote'])
        with patch.object(pipeline, 'run_stored', side_effect=charged):
            reread.work(self.store, self.partition, self.home, 10, 2, None, self.home / 'work')
        [unfinished] = [row for row in reread.rows(self.store, self.partition).values() if row['state'] != 'done']
        with self.assertRaisesRegex(Conflict, 'valid work'):
            reread.retire_invalid(self.store, self.partition)
        with self.assertRaisesRegex(Conflict, self.partition):
            deploy_preflight.check_work(self.store)
        before = reread.completed_results(self.store, self.partition, reread.partitions(self.store)[self.partition])
        self.store.tables.delete('runs', 'run', unfinished['source_run'])
        reread.retire_invalid(self.store, self.partition)
        final = reread.partitions(self.store)[self.partition]
        self.assertEqual(final['state'], 'invalidated')
        self.assertEqual(reread.completed_results(self.store, self.partition, final), before)
        deploy_preflight.check_work(self.store)

    def test_resumed_paid_rereads_count_finished_runs_with_the_quoted_settings_toward_completion(self):
        initial = self.status()
        self.record_spend(9.80)
        with self.assertRaisesRegex(Conflict, 'quotation changed'):
            self.start(initial['quote'])
        self.assertFalse(reread.partitions(self.store))
        self.record_spend(9.90)

        def charged(storage, cid, rid, *_):
            with self.ledger.open('a') as file:
                file.write(json.dumps({'at': time.time(), 'cost': 6}) + '\n')
            return self.finish(storage, cid, rid)

        with patch.object(pipeline, 'run_stored', side_effect=charged) as read:
            self.assertTrue(self.start(self.status()['quote']))
            reread.work(self.store, self.partition, self.home, 10, 2, None, self.home / 'work')
            paused = self.status()
            self.assertEqual((paused['state'], paused['done'], read.call_count), ('paused: limit', 1, 1))

            self.ledger.write_text('')
            with self.assertRaisesRegex(Conflict, 'originally approved spending caps'):
                reread.start(self.store, self.partition, self.home, 8, 1.25)
            key, waiting = next((key, row) for key, row in reread.rows(self.store, self.partition).items() if row['state'] != 'done')
            pending = waiting['capture']
            reservation = repo.start_run(self.store, pending, 2, reread=True, paid_job=self.partition)
            reread._set(self.store, self.partition, key, dict(waiting, state='running', new_run=reservation['id']))
            matching = self.finish(self.store, pending, repo.start_run(self.store, pending, 2)['id'])
            newer = repo.start_run(self.store, pending, 2, settings={'category': 'signed'})
            other_spine = dict(self.readings[0], title='Different title', x0=100, x1=120)
            self.finish(self.store, pending, newer['id'], readings=[other_spine])
            unfinished = repo.start_run(self.store, pending, 2)
            self.assertEqual([run['id'] for run in repo.list_runs(self.store, pending)[:3]],
                             [unfinished['id'], newer['id'], matching['id']])

            self.assertTrue(self.start(self.status()['quote']))
            reread.work(self.store, self.partition, self.home, 10, 2, None, self.home / 'work')
            finished = self.status()
            self.assertEqual((finished['state'], finished['done'], read.call_count), ('done', 2, 1))
            self.assertEqual([row['run_id'] for row in finished['credited']], [matching['id']])
            self.assertEqual(repo.load_run(self.store, pending, reservation['id'])['status'], 'stopped')
            self.assertEqual(self.ledger.read_text(), '')

    def test_newly_marked_captures_can_be_reread_under_new_caps_after_a_completed_batch(self):
        self.record_spend(0)

        def read(storage, cid, rid, *_):
            return self.finish(storage, cid, rid)

        with patch.object(pipeline, 'run_stored', side_effect=read) as reader:
            self.assertTrue(self.start(self.status()['quote']))
            reread.work(self.store, self.partition, self.home, 10, 2, None, self.home / 'work')
            self.assertEqual(self.status()['state'], 'done')
            cid = self.add_marked_capture(b'newly marked shelf')
            quoted = reread.status(self.store, self.partition, self.home, 8, 1.25)
            self.assertEqual((quoted['to_read'], quoted['done'], quoted['estimate']), (3, 2, 1.25))
            self.assertTrue(reread.start(self.store, self.partition, self.home, 8, 1.25, quote=quoted['quote']))
            self.record_spend(8)
            reread.work(self.store, self.partition, self.home, 10, 2, None, self.home / 'work')
            self.assertEqual(self.status()['state'], 'paused: limit')
            self.assertEqual(reader.call_count, 2)
            self.record_spend(0)
            self.assertTrue(reread.start(self.store, self.partition, self.home, 8, 1.25))
            reread.work(self.store, self.partition, self.home, 10, 2, None, self.home / 'work')
            self.assertEqual((self.status()['state'], reader.call_count), ('done', 3))
            self.assertEqual(repo.list_runs(self.store, cid)[0]['cap'], 1.25)

    def test_retrying_promotion_deletes_temporary_files_and_results_for_two_500_read_candidate_batches(self):
        branch = 'cleanup-fixture'
        partition = 'rerun:' + replay.candidate_key(branch)
        entry = version.current()
        inputs = version.inputs(self.store, entry, verify_bytes=True)
        replay.publish(self.store, entry, {}, inputs=inputs)
        inventories = {}
        for made, pointer in (('old', 'previous_old'), ('current', 'about')):
            reread._set(self.store, partition, pointer, dict(made=made, state='ready', version=entry['id'],
                        inputs=inputs, generations=[made], drawing=f'candidates/{made}/drawing.json'))
            self.store.put_json(f'candidates/{made}/drawing.json', {})
            artifacts = []
            offset = 1000 if made == 'current' else 0
            for number in range(500):
                cid = f'{number:012x}'
                rid = f'20261217T120000Z-{offset + number:04x}'
                group = dict(capture=cid, state='running', new_run=rid, result=f'{made}-{number}')
                reread._set(self.store, partition, f'job_{made}_{number}', group)
                self.store.tables.put('compare', partition, f'result_{made}-{number}_1', {'outcome': 'skipped'})
                prefix = f'candidates/candidate:{branch}/{cid}/{rid}/'
                self.store.put_bytes(prefix + 'sample.jpg', b'fixture')
                artifacts.append(prefix)
            inventories[made] = artifacts

        delete = self.store.tables.delete
        delete_prefix = self.store.delete_prefix
        current_journal = replay.digest([partition, 'current'])
        fail_journal_deletion = False

        def verify_before_retirement(table, part, key, **options):
            if fail_journal_deletion and (table, part, key) == ('compare', 'reclamation', current_journal):
                raise InterruptedError('Stopped after removing the cleanup manifest')
            if (table, part) == ('compare', partition) and key in ('previous_old', 'about'):
                made = 'old' if key == 'previous_old' else 'current'
                journal, = [record for _, _, record in self.store.tables.rows('compare', 'reclamation',
                            field=('partition', partition)) if record['made'] == made]
                manifest = self.store.get_json(journal['manifest'])[0]
                self.assertEqual(set(manifest['artifacts']), set(inventories[made]))
                self.assertEqual(set(manifest['prefixes']), {f'job_{made}_',
                                 *(f'result_{made}-{number}_' for number in range(500))})
            delete(table, part, key, **options)

        with patch.object(self.store.tables, 'delete', side_effect=verify_before_retirement):
            for made, pointer in (('old', 'previous_old'), ('current', 'about')):
                last = inventories[made][-1]

                def interrupted(prefix):
                    if prefix == last:
                        raise InterruptedError('Stopped during candidate artifact cleanup')
                    delete_prefix(prefix)

                with patch.object(self.store, 'delete_prefix', side_effect=interrupted):
                    with self.assertRaises(InterruptedError):
                        promote(self.store, branch)
                self.assertIsNone(reread._get(self.store, partition, pointer))
                self.assertTrue(self.store.exists(last + 'sample.jpg'))
            fail_journal_deletion = True
            with self.assertRaises(InterruptedError):
                promote(self.store, branch)
            journal = self.store.tables.get('compare', 'reclamation', current_journal)
            self.assertFalse(self.store.exists(journal['manifest']))
            fail_journal_deletion = False
            promote(self.store, branch)
            promote(self.store, branch)

        self.assertEqual(list(self.store.tables.rows('compare', partition)), [])
        self.assertEqual(list(self.store.tables.rows('compare', 'reclamation', field=('partition', partition))), [])
        for made in ('old', 'current'):
            self.assertFalse(self.store.exists(f'reclamation/{replay.digest([partition, made])}.json'))
        self.assertEqual(self.store.list('candidates/'), [])


if __name__ == '__main__':
    unittest.main()
