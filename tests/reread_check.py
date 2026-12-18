"""Check resumable Compare rereads without a paid reader."""
import json
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import patch

from shelfscan import books, flowchart, pipeline, refsets, repo, reread, version
from shelfscan.refdata import DATA
from shelfscan.store import Conflict, LocalStore


class RereadTests(unittest.TestCase):
    def test_limit_pauses_before_the_next_capture_and_resume_credits_a_finished_run(self):
        base = Path('var')
        base.mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory(dir=base) as directory:
            home = Path(directory)
            store = LocalStore(home / 'store')
            store.put_bytes('reference/test-sales.csv', b'Title,Sold Price\nSynthetic title,30\n')
            store.put_json('reference/test-catalogue.json', {'works': []})
            refsets.write(store, version.current()['reference'],
                          [('test-sales.csv', 'sales'), ('test-catalogue.json', 'catalogue')], home / 'cache', data_dir=DATA)
            ledger = home / 'spend.jsonl'
            readings = [{'title': 'A sample book', 'author': 'K. Example', 'shelf': 1,
                         'x0': 10, 'y0': 5, 'x1': 30, 'y1': 150}]
            results = {'photos': [{'file': 'upload1.jpg', 'readings': readings}]}

            def finish(storage, cid, rid, *_):
                run = repo.load_run(storage, cid, rid)
                storage.put_json(repo.results_key(cid, rid), results)
                storage.put_json(repo.paths_key(cid, rid), flowchart.freeze(
                    repo.load_capture(storage, cid)['photos'], results, version.current()['flowchart']))
                run.update(status='done', finished=repo.now_iso('microseconds'))
                repo.save_run(storage, run)
                return run

            captures = [repo.create_capture(store, [('shelf.jpg', bytes([i]))], {'category': 'rare'})['id']
                        for i in range(2)]
            for cid in captures:
                run = repo.start_run(store, cid, 2)
                run = finish(store, cid, run['id'])
                run['version'] = version.entries()[-2]['id']
                repo.save_run(store, run)
                books.update(store, run, '1-1', mark_fields={'should_pull': False})

            def charged(storage, cid, rid, *_):
                with ledger.open('a') as file:
                    file.write(json.dumps({'at': time.time(), 'cost': 6}) + '\n')
                return finish(storage, cid, rid)

            ledger.write_text(json.dumps({'at': time.time(), 'cost': 9.90}) + '\n')
            partition = 'rerun:' + version.current()['id']
            selected = reread.status(store, partition, home, 10, 2)['quote']
            ledger.write_text(json.dumps({'at': time.time(), 'cost': 9.80}) + '\n')
            with self.assertRaisesRegex(Conflict, 'quotation changed'):
                reread.start(store, partition, home, 10, 2, quote=selected)
            self.assertFalse(reread.partitions(store))
            ledger.write_text(json.dumps({'at': time.time(), 'cost': 9.90}) + '\n')
            with patch.object(pipeline, 'run_stored', side_effect=charged) as read:
                self.assertTrue(reread.start(store, partition, home, 10, 2,
                                             quote=reread.status(store, partition, home, 10, 2)['quote']))
                reread.work(store, partition, home, 10, 2, None, home / 'work')
                state = reread.status(store, partition, home, 10, 2)
                self.assertEqual((state['state'], state['done'], read.call_count), ('paused: limit', 1, 1))
                ledger.write_text('')
                pending = next(row['capture'] for row in reread.rows(store, partition).values() if row['state'] != 'done')
                run = repo.start_run(store, pending, 2)
                finish(store, pending, run['id'])
                self.assertTrue(reread.start(store, partition, home, 10, 2,
                                             quote=reread.status(store, partition, home, 10, 2)['quote']))
                reread.work(store, partition, home, 10, 2, None, home / 'work')
                state = reread.status(store, partition, home, 10, 2)
                self.assertEqual((state['state'], state['done'], read.call_count), ('done', 2, 1))
                self.assertEqual([row['run_id'] for row in state['credited']], [run['id']])


if __name__ == '__main__':
    unittest.main()
