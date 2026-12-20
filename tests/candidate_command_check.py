"""Exercise candidate publication in a disposable Git checkout and paired store."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

from shelfscan import books, conversations, flowchart, replay, sale_files, version
from shelfscan.store import LocalStore
from tests.browser_fixture import seed_run

BRANCH = 'candidate/fixture'


class CandidateCommandChecks(unittest.TestCase):
    def test_the_replay_command_requires_the_candidate_branch_its_one_new_version_and_a_detailed_drawing(self):
        Path('var').mkdir(exist_ok=True)
        with TemporaryDirectory(dir='var') as directory:
            root = Path(directory).resolve()
            checkout = root / 'checkout'
            checkout.mkdir()
            for name in ('tools', 'shelfscan', 'data'):
                shutil.copytree(Path(version.HERE, name), checkout / name,
                                ignore=shutil.ignore_patterns('__pycache__'))
            store = LocalStore(root / 'store')
            released = version.current()
            store.put_bytes('sales-data/fixture-sales.csv', b'Title,Sold Price\nGlass Meridian by Ivy Hill,90\n')
            store.put_json('sales-data/fixture-catalogue.json', {'works': []})
            sale_files.write(store, version.sales_data_id(released), [('fixture-sales.csv', 'sales'),
                             ('fixture-catalogue.json', 'catalogue')], root / 'cache', data_dir=Path(version.HERE, 'data'))
            run = seed_run(store, '#abc')
            books.update(store, run, '1-1', mark_fields={'should_pull': True})
            published = replay.publish(store, released, {f"{run['id']}_1-1": {'outcome': 'skipped'}})
            env = dict(os.environ, SHELFSCAN_HOME=str(root), PYTHONDONTWRITEBYTECODE='1')
            env.pop('AZURE_STORAGE_CONNECTION_STRING', None)

            def git(*args):
                return subprocess.check_output(['git', *args], cwd=checkout, text=True, stderr=subprocess.PIPE).strip()

            def command(branch=BRANCH):
                return subprocess.run([sys.executable, '-m', 'tools.replay', '--local', store.root, '--candidate', branch],
                                      cwd=checkout, env=env, text=True, capture_output=True, timeout=20)

            git('init', '-qb', 'main')
            git('config', 'user.name', 'Fixture')
            git('config', 'user.email', 'fixture@example.invalid')
            git('add', '.')
            git('commit', '-qm', 'Released fixtures')
            git('remote', 'add', 'origin', str(checkout))
            git('fetch', '-q', 'origin', 'main')
            wrong = command()
            self.assertNotEqual(wrong.returncode, 0)
            self.assertIn('Check out the candidate branch', wrong.stderr)

            git('checkout', '-qb', BRANCH)
            missing = command()
            self.assertNotEqual(missing.returncode, 0)
            self.assertIn('append exactly one', missing.stderr)

            metadata = checkout / 'data' / 'versions.json'
            historical = json.loads(metadata.read_text())
            entry = dict(released, id='candidate-fixture', fingerprint=version.expected_fingerprint(released))
            extra = dict(entry, id='second-fixture')
            metadata.write_text(json.dumps([*historical, entry, extra]))
            self.assertIn('append exactly one', command().stderr)
            metadata.write_text(json.dumps([*historical, entry]))
            self.assertIn('needs its own detailed flowchart', command().stderr)

            revisions = checkout / 'data' / 'flowchart-revisions.json'
            pinned = json.loads(revisions.read_text())
            drawing = flowchart.presentation(released)['flowchart']
            pinned[entry['id']] = {'flowchart': drawing}
            revisions.write_text(json.dumps(pinned))
            git('add', 'data')
            git('commit', '-qm', 'Add fixture candidate')
            completed = command()
            self.assertEqual(completed.returncode, 0, completed.stdout + completed.stderr)
            about, rows = replay.read(store, replay.candidate_key(BRANCH), draw=True)
            self.assertEqual(about['started_from'], released['id'])
            self.assertEqual(about['chart'], flowchart.read(drawing))
            self.assertIn(f"{run['id']}_1-1", rows)
            self.assertEqual(replay.about(store, released['id'])['made'], published['made'])
            conversation = conversations.start(store, 'Proposal fixture', 'A made-up question', [])
            first, = conversations.messages(store, conversation)
            preview_line = [sys.executable, '-m', 'tools.talk', '--local', store.root, 'reply', conversation,
                            '--after', first['at'], '--candidate', BRANCH, '--text', 'A made-up answer']
            previewed = subprocess.run(preview_line, cwd=checkout, env=env, text=True, capture_output=True, timeout=20)
            self.assertEqual(previewed.returncode, 0, previewed.stdout + previewed.stderr)
            preview = json.loads(previewed.stdout)
            self.assertEqual(preview['latest'], released['id'])
            self.assertEqual(preview['candidates'][0]['version'], entry['id'])
            self.assertEqual(conversations.messages(store, conversation), [first])
            _, saved = conversations.reply(store, conversation, first['at'], 'A made-up answer', [BRANCH])
            self.assertEqual(saved, [{'kind': 'flowchart', 'id': entry['id']}])
            release = subprocess.run([sys.executable, '-m', 'tools.replay', '--local', store.root],
                                     cwd=checkout, env=dict(env, SHELFSCAN_CANDIDATE=BRANCH),
                                     text=True, capture_output=True, timeout=20)
            self.assertEqual(release.returncode, 0, release.stdout + release.stderr)
            command_line = [sys.executable, '-m', 'tools.promote_candidate', '--local', store.root, '--candidate', BRANCH]
            promoted = subprocess.run(command_line, cwd=checkout, env=env, text=True, capture_output=True, timeout=20)
            self.assertEqual(promoted.returncode, 0, promoted.stdout + promoted.stderr)
            self.assertIsNone(replay.about(store, replay.candidate_key(BRANCH)))
            self.assertEqual(conversations.references(store, conversation), saved)
            self.assertIsNotNone(replay.about(store, entry['id']))



if __name__ == '__main__':
    unittest.main()
