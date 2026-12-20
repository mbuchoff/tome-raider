"""Check normal Flask entry points with made-up images and pre-seeded completed runs."""
from io import BytesIO
from importlib.util import module_from_spec, spec_from_file_location
import os
from pathlib import Path
import tempfile
from threading import Thread
import unittest
from unittest.mock import patch

from PIL import Image

from shelfscan import flowchart, repo, reread, version


class CaptureRoutes(unittest.TestCase):
    def setUp(self):
        Path('var').mkdir(exist_ok=True)
        home = tempfile.TemporaryDirectory(dir='var')
        self.addCleanup(home.cleanup)
        env = patch.dict(os.environ, {'SHELFSCAN_HOME': str(Path(home.name).resolve()),
                                      'SHELFSCAN_PASSCODE': 'fixture', 'SHELFSCAN_INSECURE_COOKIE': '1'})
        env.start()
        self.addCleanup(env.stop)
        os.environ.pop('AZURE_STORAGE_CONNECTION_STRING', None)
        os.environ.pop('ANTHROPIC_API_KEY', None)
        os.environ.pop('ANTHROPIC_ADMIN_KEY', None)
        spec = spec_from_file_location('app', Path(__file__).resolve().parents[1] / 'app.py')
        app = module_from_spec(spec)
        with patch.object(Thread, 'start'):
            spec.loader.exec_module(app)
        self.web = app
        self.client = app.app.test_client()
        self.client.post('/login', data={'passcode': 'fixture'})
        old = app.version.current()['id']
        picture = BytesIO()
        Image.new('RGB', (120, 100), '#ccc').save(picture, 'JPEG')
        self.picture = picture.getvalue()
        settings = dict(category='rare', minimum=None, note='', second_read=False, overrides={}, publishers=None)
        self.capture = repo.create_capture(app.store, [('sample.jpg', self.picture), ('second.jpg', self.picture)], settings)
        self.cid = self.capture['id']
        self.run = repo.start_run(app.store, self.cid, 2)
        self.run.update(version=old, status='done', finished=repo.now_iso('microseconds'))
        spine = {'shelf': 1, 'title': 'Made-up spine', 'x0': 10, 'y0': 20, 'x1': 30, 'y1': 90}
        results = {'photos': [{'file': 'upload2.jpg', 'name': 'Second photo', 'readings': [spine], 'books': 1, 'unreadable': 0,
                               'pulls': [], 'leads': [], 'not_pulled': [], 'skipped': {}, 'shelves': [], 'annotated': 'sample.jpg'}]}
        self.run.update(repo.run_counts(results))
        repo.save_run(app.store, self.run)
        repo.put_run_file(app.store, self.cid, self.run['id'], 'sample.jpg', self.picture)
        app.store.put_json(repo.results_key(self.cid, self.run['id']), results)
        app.store.put_json(repo.paths_key(self.cid, self.run['id']), flowchart.freeze(
            self.capture['photos'], results, version.current()['flowchart']))

    def test_runs_require_sign_in_walkthrough_redirects_to_runs_and_eval_returns_not_found(self):
        browser = self.web.app.test_client()
        anonymous = browser.get('/runs.json')
        self.assertEqual(anonymous.status_code, 302)
        self.assertEqual(anonymous.headers['Location'], '/login')
        self.assertEqual(self.client.get('/walkthrough').headers['Location'], '/runs')
        self.assertEqual(self.client.get('/eval').status_code, 404)

    def test_resubmitting_identical_photos_and_settings_at_the_daily_spend_limit_reuses_the_finished_run(self):
        rid = self.run['id']
        response = self.client.post('/captures', data={'category': 'rare', 'photos': [
            (BytesIO(self.picture), 'first.jpg'), (BytesIO(self.picture), 'second.jpg')]})
        self.assertTrue(response.headers['Location'].endswith(f'?run={rid}'))
        self.assertEqual(len(repo.list_runs(self.web.store, self.cid)), 1)
        with patch.object(self.web, 'spent_today', return_value=self.web.DAILY_CAP):
            repeated = self.client.post('/captures', data={'category': 'rare', 'photos': [
                (BytesIO(self.picture), 'first.jpg'), (BytesIO(self.picture), 'second.jpg')]})
            self.assertEqual(repeated.status_code, 302)
            self.assertTrue(repeated.headers['Location'].endswith(f'?run={rid}'))
            changed = self.client.post('/captures', data={'category': 'signed', 'photos': [
                (BytesIO(self.picture), 'first.jpg'), (BytesIO(self.picture), 'second.jpg')]})
            self.assertEqual(changed.status_code, 429)
            self.assertEqual(repo.load_capture(self.web.store, self.cid)['settings']['category'], 'rare')
        self.assertEqual(len(repo.list_runs(self.web.store, self.cid)), 1)

    def test_when_only_photo_two_is_read_it_opens_and_its_book_can_be_marked(self):
        rid = self.run['id']
        run = self.client.get(f'/runs/{rid}.json').json
        self.assertEqual([photo['read'] for photo in run['photos']], [False, True])
        self.assertEqual([scan['id'] for scan in run['spine_scans']], ['2-1'])
        image = self.client.get(f'/captures/{self.cid}/images/2?run={rid}')
        self.assertEqual(image.status_code, 200)
        self.assertIn(b'Made-up spine', image.data)
        saved = self.client.patch(f'/runs/{rid}/spine-scans/2-1/mark', json={'should_pull': False})
        self.assertIs(saved.json['should_pull'], False)
        self.assertEqual(self.client.get(f'/captures/{self.cid}/thumbs/md/upload2.jpg').mimetype, 'image/jpeg')

    def test_marks_and_stars_save_the_same_values_from_pages_open_before_or_after_the_deploy(self):
        rid = self.run['id']
        book = {'run_id': rid, 'spine_scan': '2-1'}
        scan = f'/runs/{rid}/spine-scans/2-1'
        posted = self.client.post('/marks', json={**book, 'should_pull': False, 'note': 'Fixture'}).json
        patched = self.client.patch(scan + '/mark', json={'should_pull': False, 'note': 'Fixture'}).json
        self.assertEqual({k: v for k, v in posted.items() if k != 'at'},
                         {k: v for k, v in patched.items() if k != 'at'})
        for action, request in ((True, self.client.put), (False, self.client.delete)):
            with self.subTest(starred=action):
                old = self.client.post('/books/stars', json={**book, 'starred': action}).json
                self.assertEqual(request(scan + '/star').json, old)
                old = self.client.post('/runs/stars', json={'run_id': rid, 'starred': action}).json
                new = request(f'/runs/{rid}/star').json
                self.assertEqual(set(old['stars']), set(new['stars']))

    def test_worker_restart_queues_the_waiting_rerun_and_running_paid_batch_once_each(self):
        store = self.web.store
        partition = 'rerun:' + version.current()['id']
        ordinary = repo.start_run(store, self.cid, 2, reread=True)
        paid = repo.start_run(store, self.cid, 2, reread=True, paid_job=partition)
        reread._set(store, partition, 'about', {'state': 'running'})
        self.web.recover_work()
        self.assertEqual(list(self.web.work.queue), [(self.cid, ordinary['id']), (None, partition)])
        self.assertEqual(repo.load_run(store, self.cid, paid['id'])['status'], 'queued')


if __name__ == '__main__':
    unittest.main()
