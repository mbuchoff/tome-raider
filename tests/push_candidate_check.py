"""Check made-up conversation content before pushing to a disposable Git remote."""
import json
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from shelfscan import books, conversations, repo, version
from shelfscan.store import Conflict, LocalStore, NotFound
from tests.browser_fixture import SPINE, seed_run
from tools import public_check, push_candidate


class CandidatePushChecks(unittest.TestCase):
    def setUp(self):
        Path('var').mkdir(exist_ok=True)
        root = Path(self.enterContext(TemporaryDirectory(dir='var'))).resolve()
        self.checkout, self.remote = root / 'checkout', root / 'remote'
        self.checkout.mkdir()
        subprocess.run(['git', 'init', '-q', '--bare', str(self.remote)], check=True)
        self.git('init', '-qb', 'main')
        self.git('config', 'user.name', 'Fixture')
        self.git('config', 'user.email', 'fixture@example.invalid')
        self.git('config', 'core.hooksPath', str(self.checkout / '.git' / 'hooks'))
        self.git('remote', 'add', 'origin', str(self.remote))
        self.file = self.checkout / 'candidate.txt'
        self.file.write_text('Initial fixture\n')
        self.git('add', '.')
        self.git('commit', '-qm', 'Initial fixture')
        self.git('push', '-q', 'origin', 'main')
        self.git('checkout', '-qb', 'candidate/fixture')
        self.store = LocalStore(root / 'store')
        run = seed_run(self.store, '#ccd')
        book = books.update(self.store, run, '1-1', mark_fields={'should_pull': True})['book']
        self.cid = conversations.start(self.store, 'Fixture',
                                       'Please examine the overlooked copy beside the red edition.', [
            {'kind': 'book', 'capture': run['capture_id'], 'book': book},
        ])
        self.enterContext(patch.object(version, 'HERE', str(self.checkout)))

    def git(self, *args):
        return subprocess.check_output(['git', '-C', self.checkout, *args], stderr=subprocess.PIPE, text=True).strip()

    def commit(self, content, note):
        self.file.write_text(content + '\n')
        self.git('add', self.file.name)
        self.git('commit', '-qm', note)
        return self.git('rev-parse', 'HEAD')

    def test_an_attached_book_title_or_six_consecutive_sme_words_block_a_candidate_push(self):
        base = self.git('rev-parse', 'HEAD')
        for content, message in (
            ('No fixture terms', 'Try glass meridian'),
            ('Glass\nMeridian should be skipped', 'Synthetic proposal'),
            ('A fixture: examine the overlooked copy beside the rules.', 'Synthetic proposal'),
        ):
            with self.subTest(message=message):
                self.git('reset', '--hard', base)
                self.commit(content, message)
                with self.assertRaises(Conflict):
                    push_candidate.push(self.store, self.cid)
                self.assertEqual(self.git('ls-remote', '--heads', 'origin', 'candidate/fixture'), '')
        self.git('reset', '--hard', base)
        self.git('branch', '-m', 'candidate/glass-meridian')
        with self.assertRaises(Conflict):
            push_candidate.push(self.store, self.cid)

    def test_a_clean_candidate_push_sends_the_checked_commit_even_if_the_checkout_moves(self):
        existing = self.checkout / 'glass-meridian.txt'
        existing.write_text('Existing fixture\n')
        self.git('add', existing.name)
        self.git('commit', '-qm', 'Seed an existing file')
        self.git('push', '-q', 'origin', 'HEAD:refs/heads/existing-fixture')
        head = self.commit('Preserve edition-specific matching', 'Describe the rule change')
        check = public_check.check

        def move_checkout(*args, **kwargs):
            later = self.checkout / 'glass-meridian-later.txt'
            later.write_text('Later fixture content\n')
            self.git('add', later.name)
            self.git('commit', '-qm', 'Later fixture commit')
            return check(*args, **kwargs)

        self.git('tag', '-am', 'Fixture tag', 'fixture-tag', head)
        self.git('branch', 'unrelated')
        self.git('config', 'remote.origin.mirror', 'true')
        self.git('config', 'push.followTags', 'true')
        with patch.object(public_check, 'check', side_effect=move_checkout):
            pushed = push_candidate.push(self.store, self.cid)
        self.assertEqual(pushed['commit'], head)
        remote_head = self.git('ls-remote', '--heads', 'origin', 'candidate/fixture').split()[0]
        self.assertEqual(remote_head, head)
        self.assertNotEqual(self.git('rev-parse', 'HEAD'), head)
        self.assertEqual(self.git('ls-remote', 'origin', 'unrelated', 'fixture-tag'), '')

    def test_an_attached_book_title_or_six_consecutive_sme_words_in_a_new_or_edited_file_path_block_push(self):
        base = self.git('rev-parse', 'HEAD')
        self.git('config', 'core.quotePath', 'true')
        phrase_path = 'notes/examine-the-overlooked-copy\tbeside\nthe.txt'
        for name in ('tests/glass-meridian.py', 'tests/Ｇlass-Meridian.py', phrase_path):
            with self.subTest(name=name):
                self.git('reset', '--hard', base)
                path = self.checkout / name
                path.parent.mkdir(exist_ok=True)
                path.write_text('Synthetic content\n')
                self.git('add', '--', name)
                self.git('commit', '-qm', 'Add a candidate file')
                with self.assertRaisesRegex(Conflict, 'matches a book title or SME message'):
                    push_candidate.push(self.store, self.cid)
                self.assertEqual(self.git('ls-remote', '--heads', 'origin', 'candidate/fixture'), '')

        self.git('push', '-q', 'origin', 'HEAD:refs/heads/existing-fixture')
        (self.checkout / phrase_path).write_text('Revised synthetic content\n')
        self.git('add', '--', phrase_path)
        self.git('commit', '-qm', 'Edit the existing fixture')
        with self.assertRaisesRegex(Conflict, 'matches a book title or SME message'):
            push_candidate.push(self.store, self.cid)
        self.assertEqual(self.git('ls-remote', '--heads', 'origin', 'candidate/fixture'), '')

    def test_an_attached_book_title_in_either_path_of_a_pure_rename_blocks_the_push(self):
        protected = 'tests/glass-meridian.py'
        (self.checkout / protected).parent.mkdir()
        self.git('mv', '--', self.file.name, protected)
        self.git('commit', '-qm', 'Move the candidate fixture')
        self.assertIn('R100', self.git('show', '--format=', '--name-status', '-M', 'HEAD'))
        with self.assertRaisesRegex(Conflict, 'matches a book title'):
            push_candidate.push(self.store, self.cid)
        self.assertEqual(self.git('ls-remote', '--heads', 'origin', 'candidate/fixture'), '')

        self.git('push', '-q', 'origin', 'HEAD:refs/heads/existing-fixture')
        self.git('mv', '--', protected, 'neutral-name.py')
        self.git('commit', '-qm', 'Rename the existing fixture')
        self.assertIn('R100', self.git('show', '--format=', '--name-status', '-M', 'HEAD'))
        with self.assertRaisesRegex(Conflict, 'matches a book title'):
            push_candidate.push(self.store, self.cid)
        self.assertEqual(self.git('ls-remote', '--heads', 'origin', 'candidate/fixture'), '')

    def test_multiple_push_urls_refuse_the_candidate_before_either_remote_changes(self):
        self.commit('Preserve edition-specific matching', 'Describe the rule change')
        second = self.remote.with_name('second')
        subprocess.run(['git', 'init', '-q', '--bare', str(second)], check=True)
        self.git('remote', 'set-url', '--add', '--push', 'origin', str(self.remote))
        self.git('remote', 'set-url', '--add', '--push', 'origin', str(second))
        with self.assertRaisesRegex(Conflict, 'one push URL'):
            push_candidate.push(self.store, self.cid)
        for remote in (self.remote, second):
            self.assertEqual(self.git('ls-remote', str(remote), 'candidate/fixture'), '')

    def test_a_diverged_candidate_push_asks_for_approval_and_preserves_the_remote_commit(self):
        remote_head = self.commit('Keep the remote proposal', 'Remote proposal')
        self.git('push', '-q', 'origin', 'candidate/fixture')
        self.git('reset', '--hard', 'main')
        self.commit('Revise the local proposal', 'Local proposal')
        output = StringIO()
        with (patch.object(sys, 'argv', ['push_candidate', self.cid, '--local', str(self.store.root)]),
              redirect_stdout(output)):
            self.assertEqual(push_candidate.main(), 1)
        self.assertIn('Ask before pushing it manually', json.loads(output.getvalue())['error'])
        self.assertEqual(self.git('ls-remote', '--heads', 'origin', 'candidate/fixture').split()[0], remote_head)

    def test_a_corrected_attached_book_title_blocks_a_push_in_serialized_json(self):
        with patch.object(version, 'HERE', str(Path(__file__).resolve().parents[1])):
            anchor = seed_run(self.store, '#acb')
            capture_id = anchor['capture_id']
            book = books.update(self.store, anchor, '1-1', mark_fields={'should_pull': True})['book']
            corrected = dict(SPINE, title='Glass Méridian')
            seed_run(self.store, '#acb', capture=repo.load_capture(self.store, capture_id), readings=[corrected])
        cid = conversations.start(self.store, 'Fixture', 'Another made-up question', [
            {'kind': 'book', 'capture': capture_id, 'book': book},
        ])
        self.commit(json.dumps({'summary': corrected['title']}), 'Synthetic proposal')
        with self.assertRaisesRegex(Conflict, 'matches a book title'):
            push_candidate.push(self.store, cid)

    def test_an_attached_books_title_from_its_linked_run_blocks_push_with_colored_and_relative_git_diffs(self):
        with patch.object(version, 'HERE', str(Path(__file__).resolve().parents[1])):
            anchor = seed_run(self.store, '#dea', readings=[dict(SPINE, title='Glass Library Meridian')])
            capture = repo.load_capture(self.store, anchor['capture_id'])
            book = books.update(self.store, anchor, '1-1', mark_fields={'should_pull': True})['book']
            linked_title = 'Glass Meridian Library Edition'
            linked = seed_run(self.store, '#dea', capture=capture, readings=[dict(SPINE, title=linked_title)])
            seed_run(self.store, '#dea', capture=capture, readings=[dict(SPINE, title='Glass Library Meridian Revised')])
        cid = conversations.start(self.store, 'Fixture', 'Fixture question', [
            {'kind': 'book', 'capture': capture['id'], 'book': book},
            {'kind': 'run', 'id': linked['id']},
        ])
        for key, value in (('color.ui', 'always'), ('diff.relative', 'true'), ('diff.interHunkContext', '4')):
            self.git('config', key, value)
        self.commit(linked_title, 'Synthetic proposal')
        with self.assertRaisesRegex(Conflict, 'matches a book title'):
            push_candidate.push(self.store, cid)
        self.assertEqual(self.git('ls-remote', '--heads', 'origin', 'candidate/fixture'), '')

    def test_a_missing_conversation_blocks_the_push(self):
        self.commit('Preserve edition-specific matching', 'Describe the rule change')
        with self.assertRaises(NotFound):
            push_candidate.push(self.store, 'missing')

    def test_the_public_repository_check_rejects_saved_conversations_and_web_pubsub_keys(self):
        path = self.checkout / 'sample.json'
        path.write_text(json.dumps(conversations.detail(self.store, self.cid)))
        saved = {
            'list.json': {'conversations': conversations.list_rows(self.store)},
            'message.json': {'from': 'agent', 'text': 'Synthetic reply'},
            'preview.json': {'id': self.cid, 'title': 'Fixture', 'sent': False, 'text': 'Synthetic answer',
                             'after': conversations.messages(self.store, self.cid)[0]['at'], 'references': [],
                             'latest': 'fixture', 'candidates': [], 'unscored_books': []},
            'unrelated.json': {'from': 'system', 'text': 'An unrelated payload'},
        }
        header = {'title': 'Fixture header', 'status': 'open'}
        table_row = Path('store-tables', 'conversations', 'conversation', self.cid + '.json')
        (self.checkout / table_row.parent).mkdir(parents=True)
        saved[str(table_row)] = header
        saved['ordinary-header.json'] = header
        for name, payload in saved.items():
            (self.checkout / name).write_text(json.dumps(payload))
        private = self.checkout / 'sample.txt'
        private.write_text('AccessKey=' + 'x' * 40)
        self.git('add', path.name, private.name, *saved)
        self.git('commit', '-qm', 'Synthetic private data')
        self.assertEqual(public_check.check('main', 'HEAD', cwd=self.checkout), sorted([path.name, private.name, 'list.json', 'message.json', 'preview.json', str(table_row)]))


if __name__ == '__main__':
    unittest.main()
