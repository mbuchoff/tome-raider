"""Exercise candidate publication in a disposable Git checkout and paired store."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from shelfscan import books, conversations, flowchart, replay, version
from shelfscan.store import LocalStore
from tests.browser_fixture import SPINE, seed_run
from tests.candidate_fixture import git, new_checkout, pin_drawing, sales_data, tool

BRANCH = 'candidate/fixture'


class CandidateCommandChecks(unittest.TestCase):
    def setUp(self):
        Path('var').mkdir(exist_ok=True)
        self.home = Path(self.enterContext(TemporaryDirectory(dir='var'))).resolve()
        self.checkout = self.home / 'checkout'
        new_checkout(self.checkout)
        self.store = LocalStore(self.home / 'store')
        self.release = version.current()
        self.versions = self.checkout / 'data' / 'versions.json'
        self.history = json.loads(self.versions.read_text())
        self.candidate = dict(self.release, id='candidate-fixture', fingerprint=version.expected_fingerprint(self.release))
        sales_data(self.store, version.sales_data_id(self.release), 1, self.home)
        self.run = seed_run(self.store, '#abc')
        book = books.update(self.store, self.run, '1-1', mark_fields={'should_pull': True})['book']
        self.book = {'kind': 'book', 'capture': self.run['capture_id'], 'book': book}
        self.key = f"{self.run['id']}_1-1"
        self.publication = replay.publish(self.store, self.release, {self.key: {'outcome': 'skipped'}})
        self.partition = replay.candidate_key(BRANCH)

    def start_branch(self):
        git(self.checkout, 'checkout', '-qb', BRANCH)

    def write_versions(self, *entries):
        self.versions.write_text(json.dumps([*self.history, *entries]))

    def commit_candidate(self):
        self.write_versions(self.candidate)
        pin_drawing(self.checkout, self.candidate, self.release)
        git(self.checkout, 'add', 'data')
        git(self.checkout, 'commit', '-qm', 'Update fixture candidate')

    def replay_candidate(self):
        return tool(self.checkout, 'replay', '--local', self.store.root, '--candidate', BRANCH, SHELFSCAN_HOME=str(self.home))

    def test_candidate_publication_requires_the_requested_branch_and_one_new_version_with_its_own_drawing(self):
        wrong = self.replay_candidate()
        self.assertNotEqual(wrong.returncode, 0)
        self.assertIn('Check out the candidate branch', wrong.stderr)

        self.start_branch()
        missing = self.replay_candidate()
        self.assertNotEqual(missing.returncode, 0)
        self.assertIn('append exactly one', missing.stderr)

        self.write_versions(self.candidate, dict(self.candidate, id='second-fixture'))
        self.assertIn('append exactly one', self.replay_candidate().stderr)
        self.write_versions(self.candidate)
        self.assertIn('needs its own detailed flowchart', self.replay_candidate().stderr)

        self.write_versions(dict(self.candidate, id=self.history[0]['id']))
        self.assertIn('already belongs to release history', self.replay_candidate().stderr)
        self.commit_candidate()
        completed = self.replay_candidate()
        self.assertEqual(completed.returncode, 0, completed.stdout + completed.stderr)
        about, rows = replay.read(self.store, self.partition, draw=True)
        self.assertEqual(about['started_from'], self.release['id'])
        drawing = flowchart.presentation(self.release)['flowchart']
        self.assertEqual(about['chart'], flowchart.read(drawing))
        self.assertIn(self.key, rows)
        self.assertEqual(replay.about(self.store, self.release['id'])['made'], self.publication['made'])

    def test_preview_uses_a_revised_candidate_and_current_marks_without_publishing_a_release_or_reply(self):
        self.start_branch()
        self.commit_candidate()
        first = self.replay_candidate()
        self.assertEqual(first.returncode, 0, first.stdout + first.stderr)
        self.assertEqual(replay.read(self.store, self.partition)[1][self.key]['outcome'], 'not pulled')

        sales_data(self.store, 'candidate-sales', 150, self.home)
        self.candidate['sales_data'] = 'candidate-sales'
        self.commit_candidate()
        second = self.replay_candidate()
        self.assertEqual(second.returncode, 0, second.stdout + second.stderr)
        self.assertEqual(replay.read(self.store, self.partition)[1][self.key]['outcome'], 'pull')

        late = seed_run(self.store, '#decaab', readings=[dict(SPINE, title='Winter Orchard')])
        late_id = books.update(self.store, late, '1-1', mark_fields={'should_pull': False})['book']
        late_book = {'kind': 'book', 'capture': late['capture_id'], 'book': late_id}
        conversation = conversations.start(self.store, 'Proposal fixture', 'A made-up question', [self.book, late_book])
        [message] = conversations.messages(self.store, conversation)

        def preview():
            result = tool(self.checkout, 'talk', '--local', self.store.root, 'reply', conversation, '--after', message['at'],
                          '--candidate', BRANCH, '--text', 'A made-up answer.', SHELFSCAN_HOME=str(self.home))
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            return json.loads(result.stdout)

        before = preview()
        self.assertEqual(before['latest'], self.release['id'])
        self.assertEqual(before['candidates'][0]['version'], self.candidate['id'])
        self.assertEqual(before['candidates'][0]['score']['after'], 1)
        books.update(self.store, self.run, '1-1', mark_fields={'should_pull': False})
        after = preview()
        self.assertEqual(after['candidates'][0]['score']['after'], 0)
        self.assertEqual([book['book'] for book in after['unscored_books']], [late_id])
        self.assertEqual(conversations.messages(self.store, conversation), [message])
        self.assertEqual(replay.about(self.store, self.release['id'])['made'], self.publication['made'])

    def test_the_agent_cli_refuses_a_production_reply_from_a_branch_ahead_of_origin_main(self):
        self.start_branch()
        self.commit_candidate()
        conversation = conversations.start(self.store, 'Proposal fixture', 'A made-up question', [])
        [message] = conversations.messages(self.store, conversation)
        connection = ('DefaultEndpointsProtocol=https;AccountName=fixture;AccountKey=ZmFrZQ==;'
                      'BlobEndpoint=https://azure-fixture.invalid;TableEndpoint=https://azure-fixture.invalid')
        result = tool(self.checkout, 'talk', '--azure', 'reply', conversation, '--after', message['at'],
                      '--text', 'A made-up answer.', '--send', AZURE_STORAGE_CONNECTION_STRING=connection)
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertTrue(result.stdout, result.stderr)
        self.assertIn('origin/main', json.loads(result.stdout)['error'])


if __name__ == '__main__':
    unittest.main()
