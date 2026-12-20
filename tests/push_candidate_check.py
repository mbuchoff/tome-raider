"""Check made-up conversation content before pushing to a disposable Git remote."""
import json
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from shelfscan import books, conversations, version
from shelfscan.store import Conflict, LocalStore, NotFound
from tests.browser_fixture import seed_run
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

    def test_a_book_title_or_six_words_from_the_sme_blocks_a_candidate_push(self):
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
        head = self.commit('Preserve edition-specific matching', 'Describe the rule change')
        hook = self.checkout / '.git' / 'hooks' / 'pre-push'
        hook.write_text('#!/bin/sh\ngit -c core.hooksPath=/dev/null commit -q --allow-empty -m "Later fixture commit"\n')
        hook.chmod(0o700)
        pushed = push_candidate.push(self.store, self.cid)
        self.assertEqual(pushed['commit'], head)
        remote_head = self.git('ls-remote', '--heads', 'origin', 'candidate/fixture').split()[0]
        self.assertEqual(remote_head, head)
        self.assertNotEqual(self.git('rev-parse', 'HEAD'), head)

    def test_a_missing_conversation_blocks_the_push(self):
        self.commit('Preserve edition-specific matching', 'Describe the rule change')
        with self.assertRaises(NotFound):
            push_candidate.push(self.store, 'missing')

    def test_saved_conversations_and_web_pubsub_keys_are_rejected_in_public_history(self):
        path = self.checkout / 'sample.json'
        path.write_text(json.dumps(conversations.detail(self.store, self.cid)))
        private = self.checkout / 'sample.txt'
        private.write_text('AccessKey=' + 'x' * 40)
        self.git('add', path.name, private.name)
        self.git('commit', '-qm', 'Synthetic private data')
        self.assertEqual(public_check.check('main', 'HEAD', cwd=self.checkout), [path.name, private.name])


if __name__ == '__main__':
    unittest.main()
