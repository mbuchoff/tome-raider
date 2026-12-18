"""Plan checks on made-up Runs: Unanswered pulls/leads, Awaiting replay, newly reached paid steps,
a deploy that adds a box, and the Flowcharts counts and links."""
from importlib.util import module_from_spec, spec_from_file_location
import os
from pathlib import Path
import tempfile
from threading import Thread
import unittest
from unittest.mock import patch
from urllib.parse import urlencode

from shelfscan import books, compare, flowchart, replay, repo, reread, version


def spine(title, *, x0, pos, y0=10, y1=140, shelf=1, **extra):
    return dict(title=title, author='Made-up Author', shelf=shelf, pos=pos, x0=x0, x1=x0 + 20, y0=y0, y1=y1, **extra)


def pull(book, *copies):
    assessment = {'decision': 'pull', 'value': 120, 'reason': 'made-up sale'}
    return {'book': book, 'assessment': assessment, 'copies': [{'book': copy, 'assessment': assessment} for copy in copies]}


class DoneWhen(unittest.TestCase):
    def setUp(self):
        Path('var').mkdir(exist_ok=True)
        home = tempfile.TemporaryDirectory(dir='var')
        self.addCleanup(home.cleanup)
        env = patch.dict(os.environ, {'SHELFSCAN_HOME': str(Path(home.name).resolve()),
                                      'SHELFSCAN_PASSCODE': 'fixture', 'SHELFSCAN_INSECURE_COOKIE': '1'})
        env.start()
        self.addCleanup(env.stop)
        for name in ('AZURE_STORAGE_CONNECTION_STRING', 'ANTHROPIC_API_KEY', 'ANTHROPIC_ADMIN_KEY'):
            os.environ.pop(name, None)
        spec = spec_from_file_location('app', Path(__file__).resolve().parents[1] / 'app.py')
        app = module_from_spec(spec)
        with patch.object(Thread, 'start'):
            spec.loader.exec_module(app)
        self.store = app.store
        self.client = app.app.test_client()
        self.client.post('/login', data={'passcode': 'fixture'})

    def capture(self):
        return repo.create_capture(self.store, [('fixture.jpg', b'made-up image')], {'category': 'rare'})

    def made_run(self, capture, entry, readings, pulls=()):
        cid = capture['id']
        run = repo.start_run(self.store, cid, 2)
        result = {'photos': [{'file': capture['photos'][0]['file'], 'readings': readings, 'books': len(readings),
                              'unreadable': 0, 'shelves': [], 'pulls': list(pulls), 'leads': [], 'not_pulled': [],
                              'skipped': {}}]}
        self.store.put_json(repo.results_key(cid, run['id']), result)
        self.store.put_json(repo.paths_key(cid, run['id']), flowchart.freeze(capture['photos'], result, entry['flowchart']))
        run.update(version=entry['id'], status='done', finished=repo.now_iso('microseconds'), **repo.run_counts(result))
        repo.save_run(self.store, run)
        return run

    def get(self, path, **query):
        response = self.client.get(path + ('?' + urlencode(query) if query else ''))
        self.assertEqual(response.status_code, 200, response.get_data(as_text=True)[:300])
        return response.get_json()

    def counts(self, vid):
        # Each request builds a new scope, as a reload of the page does.
        return self.get('/compare.json', before='asran', after='asran')['counts'][vid]

    def marked(self, title, **query):
        return [row for row in self.get('/marked.json', **query)['books'] if row['title'] == title]

    def test_unanswered_pulls_count_each_group_once_with_note_only_marks_apart(self):
        entry = version.current()
        upper = spine('Stacked Upper', x0=10, pos=1, y1=60)
        lower = spine('Stacked Lower', x0=10, pos=2, y0=70)
        first, second = spine('Twin Copy', x0=40, pos=3), spine('Twin Copy', x0=70, pos=4)
        capture = self.capture()
        run = self.made_run(capture, entry, [upper, lower, first, second], [pull(upper), pull(lower), pull(first, second)])

        books.update(self.store, run, '1-2', mark_fields={'note': 'Two groups share this left edge'})
        self.assertEqual(self.counts(entry['id']), dict(agree=0, disagree=0, not_found=0, unanswered=3, note_only=1))
        books.update(self.store, run, '1-4', mark_fields={'should_pull': True, 'note': 'Second copy'})
        self.assertEqual(self.counts(entry['id']), dict(agree=1, disagree=0, not_found=0, unanswered=2, note_only=1))
        books.update(self.store, run, '1-4', mark_fields={'should_pull': None})
        self.assertEqual(self.counts(entry['id']), dict(agree=0, disagree=0, not_found=0, unanswered=3, note_only=2))
        mark = books.feedback(self.store, capture['id'])
        self.assertIn('Second copy', [row['mark'].get('note') for row in mark.values() if row['mark']])

    def test_a_note_only_mark_is_carried_through_two_versions_then_answered_and_cleared(self):
        older, newer = version.entries()[-2:]
        book = spine('Carried Note', x0=20, pos=1)
        capture = self.capture()
        first = self.made_run(capture, older, [book])
        self.made_run(capture, newer, [dict(book)])
        zero = dict(agree=0, disagree=0, not_found=0, unanswered=0)
        steps = (({'note': 'Check the jacket'}, dict(zero, note_only=1)),
                 ({'should_pull': False}, dict(zero, agree=1, note_only=0)),
                 ({'should_pull': None}, dict(zero, note_only=1)),
                 ({'note': ''}, dict(zero, note_only=0)))
        for fields, expected in steps:
            with self.subTest(fields=fields):
                books.update(self.store, first, '1-1', mark_fields=fields)
                for entry in (older, newer):
                    self.assertEqual(self.counts(entry['id']), expected)

    def test_a_book_marked_on_a_run_without_a_replay_row_awaits_replay_and_is_left_out_of_the_score(self):
        older, current = version.entries()[-2:]
        replayed = self.capture()
        replayed_run = self.made_run(replayed, older, [spine('Replayed Book', x0=20, pos=1)])
        books.update(self.store, replayed_run, '1-1', mark_fields={'should_pull': False})
        skipped = dict(outcome='skipped', path=['rules', 'final', 'skipped'], untested=[])
        replay.publish(self.store, current, {f"{replayed_run['id']}_1-1": skipped})

        waiting = self.capture()
        late = self.made_run(waiting, older, [spine('Late Book', x0=20, pos=1)])
        books.update(self.store, late, '1-1', mark_fields={'should_pull': True})
        row, = self.marked('Late Book')
        self.assertEqual(row['now'], {'gap': 'awaiting'})
        report = self.get('/compare.json', before='asran', after=current['id'])
        awaiting, = [item for item in report['marked'] if item['title'] == 'Late Book']
        self.assertEqual((awaiting['after'], awaiting['after_gap']), (None, 'awaiting'))
        self.assertEqual([item['title'] for item in report['apart']['awaiting']], ['Late Book'])
        self.assertEqual((report['score']['of'], report['score']['unscored']), (1, 1))

        replay.publish(self.store, current, {f"{replayed_run['id']}_1-1": skipped, f"{late['id']}_1-1": skipped})
        row, = self.marked('Late Book')
        self.assertEqual((row['now']['outcome'], row['now']['basis']), ('skipped', 'Saved spine scan'))
        report = self.get('/compare.json', before='asran', after=current['id'])
        self.assertEqual((report['score']['of'], report['score']['unscored']), (2, 0))
        self.assertEqual(report['apart']['awaiting'], [])

    def test_marked_books_shows_a_newer_run_once_it_finishes_without_an_app_restart(self):
        entry = version.current()
        book = spine('Read Again', x0=20, pos=1)
        capture = self.capture()
        older = self.made_run(capture, entry, [book])
        books.update(self.store, older, '1-1', mark_fields={'should_pull': True, 'note': 'Kept as marked'})

        def shown():
            [row] = self.marked('Read Again')
            self.assertEqual((row['mark']['should_pull'], row['mark']['note']), (True, 'Kept as marked'))
            self.assertEqual(row['source_run'], older['id'])
            return row['run_id'], row['now']['run_id'], row['now']['outcome']

        self.assertEqual(shown(), (older['id'], older['id'], 'skipped'))
        newer = self.made_run(capture, entry, [dict(book)], [pull(book)])
        finished = newer['finished']
        for status in ('queued', 'running'):
            repo.save_run(self.store, dict(newer, status=status, finished=None))
            self.assertEqual(shown(), (older['id'], older['id'], 'skipped'))
        repo.save_run(self.store, dict(newer, status='done', finished=finished))
        self.assertEqual(shown(), (newer['id'], newer['id'], 'pull'))

    def test_compare_flags_books_newly_reaching_a_paid_step_apart_from_the_score(self):
        before, after = version.entries()[-2:]
        capture = self.capture()
        readings = [spine('Newly Bound', x0=10, pos=1), spine('Quiet Shelfmate', x0=40, pos=2),
                    spine('Already Bound', x0=70, pos=3)]
        run = self.made_run(capture, before, readings)
        books.update(self.store, run, '1-1', mark_fields={'should_pull': True})
        rid = run['id']

        def row(untested):
            return dict(outcome='skipped', path=['rules', 'final', 'skipped'], untested=untested)
        replay.publish(self.store, before, {f'{rid}_1-1': row([]), f'{rid}_1-2': row([]), f'{rid}_1-3': row(['binding'])})
        replay.publish(self.store, after, {f'{rid}_1-1': row(['binding']), f'{rid}_1-2': row(['binding']),
                                           f'{rid}_1-3': row(['binding'])})
        report = self.get('/compare.json', before=before['id'], after=after['id'])
        self.assertEqual((report['reach']['books'], report['reach']['marked']), (2, 1))
        self.assertEqual(sorted((item['title'], item['steps']) for item in report['reach']['list']),
                         [('Newly Bound', ['binding']), ('Quiet Shelfmate', ['binding'])])
        self.assertEqual((report['score']['of'], report['score']['before'], report['score']['after']), (1, 0, 0))
        marked, = report['marked']
        self.assertEqual(marked['after']['untested'], ['binding'])
        self.assertNotIn('binding', marked['after']['path'])

    def test_after_a_box_is_added_now_shows_the_untested_replay_until_each_capture_is_reread(self):
        current = version.current()
        change = {'step': 'binding', 'type': 'new', 'text': 'Made-up box: read the binding close-up'}
        added = {key: value for key, value in current.items() if key != 'history'}
        added.update(id='fixture-binding-box', kind='minor', changes=[change],
                     fingerprint=version.expected_fingerprint(current))
        captures, runs = [], []
        for title in ('First Boxed', 'Second Boxed'):
            capture = self.capture()
            run = self.made_run(capture, current, [spine(title, x0=20, pos=1)])
            books.update(self.store, run, '1-1', mark_fields={'should_pull': True})
            captures.append(capture)
            runs.append(run)
        released = version.entries
        with patch.object(version, 'entries', lambda: [*released(), added]):
            skipped = dict(outcome='skipped', path=['rules', 'final', 'skipped'], untested=['binding'])
            published = replay.publish(self.store, added, {f"{run['id']}_1-1": skipped for run in runs})
            self.assertEqual(published['untested'], ['binding'])
            for title in ('First Boxed', 'Second Boxed'):
                now = self.marked(title)[0]['now']
                self.assertEqual((now['basis'], now['version'], now['outcome']), ('Saved spine scan', added['id'], 'skipped'))
                self.assertEqual(now['untested_changes'], [change])

            partition = f"rerun:{added['id']}"
            group = next(group for group in reread.targets(compare.Scope(self.store)).values()
                         if group['capture'] == captures[0]['id'])
            boxed = spine('First Boxed', x0=20, pos=1)
            observed = self.made_run(captures[0], added, [boxed], [pull(boxed)])
            scans = flowchart.spine_scans(captures[0]['photos'], repo.load_results(self.store, captures[0]['id'], observed['id']))
            outcomes = reread._outcomes(self.store, group, observed, scans, {}, 'job_first_box')
            self.store.tables.write_batch('compare', partition, [('result_first_' + key, row) for key, row in outcomes])
            reread._set(self.store, partition, 'job_first_box', dict(group, state='done', result='first',
                        outcome_count=len(outcomes), new_run=observed['id'], finished=observed['finished']))
            reread._set(self.store, partition, 'about', dict(generations=['first'], version=added['id'], reads_done=1,
                        done=1, total=2, made=repo.now_iso('microseconds')))

            first = self.marked('First Boxed')[0]['now']
            self.assertEqual((first['run_id'], first['outcome']), (observed['id'], 'pull'))
            self.assertFalse(first.get('untested_changes'))
            second = self.marked('Second Boxed')[0]['now']
            self.assertEqual((second['basis'], second['untested_changes']), ('Saved spine scan', [change]))
            sides = {side['id']: side for side in self.get('/compare.json')['sides']}
            self.assertEqual((sides[added['id']]['kind'], sides[added['id']]['untested']), ('replay', ['binding']))
            self.assertEqual(sides[partition]['kind'], 'rerun')
            self.assertIn('rerun (1 of 2)', sides[partition]['label'])

    def test_flowcharts_count_distinct_marked_books_and_link_to_each_on_its_newest_run(self):
        first, minor = version.entries()[:2]
        twice = self.capture()
        book = spine('Twice Read', x0=20, pos=1)
        older = self.made_run(twice, first, [book])
        newer = self.made_run(twice, first, [dict(book)])
        books.update(self.store, older, '1-1', mark_fields={'should_pull': True})
        once = self.capture()
        other = self.made_run(once, minor, [spine('Read Once', x0=20, pos=1), spine('Only Starred', x0=60, pos=2)])
        books.update(self.store, other, '1-1', mark_fields={'should_pull': False})

        expected = {'runs': {first['id']: 2, minor['id']: 1}, 'counts': {first['id']: 1, minor['id']: 1}}
        self.assertEqual(self.get('/flowcharts/counts.json'), expected)
        books.update(self.store, newer, '1-1', starred=True)
        books.update(self.store, other, '1-2', starred=True)
        self.assertEqual(self.get('/flowcharts/counts.json'), expected)

        labels = {row['id']: row['label'] for row in self.get('/versions.json')['versions']}
        self.assertEqual(labels[minor['id']].split('.')[0], labels[first['id']])
        linked, = self.get('/marked.json', version=first['id'])['books']
        self.assertEqual((linked['title'], linked['run_id'], linked['starred']), ('Twice Read', newer['id'], True))
        whole = self.get('/marked.json', version=labels[first['id']])['books']
        self.assertEqual(sorted(row['title'] for row in whole), ['Read Once', 'Twice Read'])
        everything = self.get('/marked.json')['books']
        self.assertEqual(sorted(row['title'] for row in everything), ['Read Once', 'Twice Read'])
        starred = self.get('/marked.json', filter='starred')['books']
        # The page keeps the starred rows; the server adds starred Books without a mark.
        self.assertEqual(sorted(row['title'] for row in starred if row['starred']), ['Only Starred', 'Twice Read'])


if __name__ == '__main__':
    unittest.main()
