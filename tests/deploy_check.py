"""Exercise deployment ordering with disposable Git and local command substitutes."""
from contextlib import contextmanager
from pathlib import Path
import os
import shutil
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
import zipfile

from shelfscan import repo, reread, version
from shelfscan.version import ROLLBACK_REVISION
from shelfscan.store import Conflict, LocalStore
from tools import deploy_preflight, release_check
import json

ROOT = Path(__file__).resolve().parents[1]


class DeployChecks(unittest.TestCase):
    @contextmanager
    def fixture(self):
        Path('var').mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory(dir=Path('var').resolve()) as work:
            base = Path(work)
            checkout, commands, scratch = (base / p for p in ('app', 'bin', 'state'))
            for directory in (checkout, commands, scratch):
                directory.mkdir()
            for name in ('app.py', 'deploy.sh', 'requirements.txt', 'shelfscan', 'templates', 'pages', 'data', 'tests', 'tools'):
                source, destination = ROOT / name, checkout / name
                if source.is_dir():
                    shutil.copytree(source, destination, ignore=shutil.ignore_patterns('__pycache__', '*.csv', '*.xlsx', '*-real.js'))
                else:
                    shutil.copy2(source, destination)
            self.write(checkout / '.gitignore', 'var/\n__pycache__/\n*-real.js\n')
            self.write(base / 'azure.md', 'AZURE_CLIENT_ID=dummy\nAZURE_CLIENT_SECRET=dummy\n'
                       'AZURE_SUBSCRIPTION_ID=dummy\nAZURE_TENANT_ID=dummy\n')
            self.write(base / 'shelfscan.md', 'SHELFSCAN_APP=dummy\nSHELFSCAN_PASSCODE=dummy\nSHELFSCAN_SECRET=dummy\n')
            self.write(base / 'anthropic.md', 'sk-ant-fixture\n')
            self.write(base / 'azure-storage.md', 'AZURE_STORAGE_CONNECTION_STRING=dummy\n')
            self.write(base / 'web-pubsub.md',
                       'SHELFSCAN_WEB_PUBSUB=Endpoint=https://fixture.example.invalid;AccessKey=disposable-test-value;Version=1.0;\n')
            self.executable(commands / 'az', '''#!/bin/bash
printf 'az %s %s %s\n' "$1" "${2:-}" "${3:-}" >>"$TRACE"
if [ "${FAIL_STAGE:-}" = missing ] && [ "$1 $2 $3" = "appservice plan show" ]; then exit 1; fi
if [ "$1 $2 $3" = "webapp config appsettings" ]; then
  while [ "$1" != "--settings" ]; do shift; done
  cp "${2#@}" "$SAVED_SETTINGS"
fi
if [ "$1 $2" = "webapp deploy" ]; then
  while [ "$1" != "--src-path" ]; do shift; done
  cp "$2" "$SAVED_ZIP"
  if [ "${FAIL_STAGE:-}" = azure ]; then exit 1; fi
fi
''')
            self.executable(commands / 'curl', '''#!/bin/bash
while [ "$1" != -D ]; do shift; done
headers="$2"
shift 2
url="${!#}"
case "${FAIL_STAGE:-}" in
  old-health) : > "$headers" ;;
  wrong-health) printf 'X-Shelfscan-Commit: other-revision\\r\\n' > "$headers" ;;
  *) printf 'X-Shelfscan-Commit: %s\\r\\n' "${url##*version=}" > "$headers" ;;
esac
printf 200
''')
            self.executable(commands / 'python-check', '''#!/bin/bash
if [ "$1" = -m ]; then
  case "$2" in
    tools.release_check)
      printf 'verify %s\n' "${4:-forward}" >>"$TRACE"
      if [ "${TEST_REAL_ROLLOUT:-}" = 1 ]; then exec "$CHECK_PYTHON" "$@"; fi
      if [ "${FAIL_STAGE:-}" = pairing ]; then exit 1; fi
      exit 0 ;;
    tools.deploy_preflight)
      printf 'preflight %s\n' "$3" >>"$TRACE"
      if [ "${TEST_REAL_ROLLOUT:-}" = 1 ]; then exec "$CHECK_PYTHON" "$@"; fi
      if [ "$3" = begin-rollout ] && [ "${FAIL_STAGE:-}" = probe ]; then exit 1; fi
      if [ "$3" = missing ]; then printf 'Missing conversation tables: references\n'; fi
      exit 0 ;;
    tools.migrate_sales_data)
      printf 'sales data verify\n' >>"$TRACE"
      if [ "${FAIL_STAGE:-}" = sales-data ]; then exit 1; fi
      exit 0 ;;
    tools.replay)
      printf 'replay %s\n' "$3" >>"$TRACE"
      printf 'container %s\n' "$SHELFSCAN_CONTAINER" >>"$TRACE"
      if [ "${FAIL_STAGE:-}" = replay ] && [ "$3" = --prepare ]; then exit 1; fi
      if [ "$3" = --prepare ]; then printf '{}' >"$4"; fi
      exit 0
      ;;
    tools.stop_live) printf 'disconnect conversations\n' >>"$TRACE"; exit 0 ;;
    tools.promote_candidate) printf 'promote\n' >>"$TRACE"; exit 0 ;;
  esac
else
  if [ "$1" = "-" ] && [ "$#" -eq 1 ]; then
    if [ "${FAIL_STAGE:-}" = probe ]; then exit 1; fi
    echo idle
    exit 0
  fi
fi
exec "$CHECK_PYTHON" "$@"
''')
            def git(*args):
                return subprocess.check_output(['git', '-C', checkout, *args], text=True, stderr=subprocess.STDOUT).strip()

            git('init', '-qb', 'main')
            git('config', 'user.name', 'Fixture')
            git('config', 'user.email', 'fixture@example.invalid')
            git('add', '.')
            git('commit', '-qm', 'Published fixture')
            git('remote', 'add', 'origin', str(checkout))
            git('fetch', str(ROOT), ROLLBACK_REVISION)
            trace = scratch / 'trace'
            env = dict(os.environ, PATH=str(commands) + os.pathsep + os.environ['PATH'],
                       TRACE=str(trace), SAVED_ZIP=str(scratch / 'archive.zip'),
                       AZURE_CONFIG_DIR=str(scratch), SAVED_SETTINGS=str(scratch / 'settings.json'), SHELFSCAN_PYTHON=str(commands / 'python-check'),
                       CHECK_PYTHON=sys.executable, SHELFSCAN_CANDIDATE='fixture', SHELFSCAN_READY_ATTEMPTS='1',
                       AZURE_STORAGE_CONNECTION_STRING='dummy')
            def deploy(stage='', container='shelfscan', args=(), **variables):
                trace.write_text('')
                return subprocess.run(['bash', 'deploy.sh', *args], cwd=checkout, env=dict(env, FAIL_STAGE=stage, SHELFSCAN_CONTAINER=container, **variables),
                                      capture_output=True, text=True, timeout=25)

            yield SimpleNamespace(base=base, checkout=checkout, scratch=scratch, trace=trace, git=git, deploy=deploy)

    def test_deploy_checks_readiness_before_promotion_and_packages_only_committed_files(self):
        with self.fixture() as fixture:
            base, checkout, scratch, trace, deploy = (fixture.base, fixture.checkout, fixture.scratch,
                                                      fixture.trace, fixture.deploy)
            dirty = checkout / 'dirty.txt'
            dirty.write_text('temporary')
            self.assertNotEqual(deploy().returncode, 0)
            self.assertEqual(trace.read_text(), '')
            dirty.unlink()
            self.assertNotEqual(deploy('missing').returncode, 0)
            self.assertNotIn('az webapp deploy', trace.read_text())
            self.assertNotEqual(deploy('probe').returncode, 0)
            self.assertNotIn('az webapp deploy', trace.read_text())
            self.assertNotEqual(deploy('replay').returncode, 0)
            self.assertNotIn('replay --publish', trace.read_text())
            self.assertNotIn('az webapp deploy', trace.read_text())
            self.assertNotEqual(deploy('azure').returncode, 0)
            self.assertNotIn('promote', trace.read_text())
            for stage in ('old-health', 'wrong-health'):
                self.assertNotEqual(deploy(stage).returncode, 0)
                self.assertNotIn('promote', trace.read_text())
            for args in ((), ('--rollback', str(base / 'inventory.json'))):
                self.write(base / 'inventory.json', '{}')
                self.assertNotEqual(deploy('pairing', args=args).returncode, 0)
                self.assertNotIn('az webapp config appsettings', trace.read_text())
            rollback = deploy(container='stub-blob-container', args=('--rollback', str(base / 'inventory.json')))
            self.assertEqual(rollback.returncode, 0, rollback.stdout + rollback.stderr)
            self.assertNotIn('promote', trace.read_text())
            self.assertNotIn('replay', trace.read_text())
            with zipfile.ZipFile(scratch / 'archive.zip') as archive:
                self.assertIn('legacy_release.py', archive.namelist())
                self.assertEqual(json.loads(archive.read('version.json'))['sha'], ROLLBACK_REVISION)

            ignored = checkout / 'pages' / 'example-real.js'
            ignored.write_text('const synthetic = true;\n')
            completed = deploy(container='stub-blob-container')
            self.assertEqual(completed.returncode, 0, completed.stdout + completed.stderr)
            with zipfile.ZipFile(scratch / 'archive.zip') as archive:
                self.assertIn('version.json', archive.namelist())
                self.assertIn('shelfscan/conversations.py', archive.namelist())
                self.assertIn('tools/talk.py', archive.namelist())
                self.assertNotIn('pages/example-real.js', archive.namelist())
            lines = trace.read_text()
            self.assertIn('container stub-blob-container', lines)
            self.assertLess(lines.index('replay --publish'), lines.index('az webapp deploy'))
            self.assertLess(lines.index('az webapp deploy'), lines.index('promote'))

    def test_deploy_lists_missing_tables_and_checks_sales_data_and_pending_work_before_creating_them(self):
        with self.fixture() as fixture:
            report = fixture.deploy(args=('--missing-tables',))
            self.assertEqual(report.returncode, 0, report.stderr)
            self.assertIn('references', report.stdout)
            self.assertEqual(fixture.trace.read_text(), 'preflight missing\n')
            for blocker in ('sales-data', 'probe'):
                self.assertNotEqual(fixture.deploy(blocker).returncode, 0)
                self.assertNotIn('preflight create', fixture.trace.read_text())
                self.assertNotIn('az webapp config', fixture.trace.read_text())
            result = fixture.deploy()
            self.assertEqual(result.returncode, 0, result.stderr)
            trace = fixture.trace.read_text()
            self.assertLess(trace.index('preflight begin-rollout'), trace.index('replay --prepare'))
            self.assertLess(trace.index('az webapp deploy'), trace.index('preflight finish-rollout'))
            self.assertLess(trace.index('preflight missing'), trace.index('preflight create'))
            self.assertLess(trace.index('preflight create'), trace.index('replay --publish'))

    def test_deploy_requires_the_live_connection_file_and_switching_live_off_requests_hub_disconnect_after_restart(self):
        with self.fixture() as fixture:
            private = fixture.base / 'private'
            private.mkdir()
            for path in fixture.base.glob('*.md'):
                path.rename(private / path.name)
            result = fixture.deploy(SHELFSCAN_PRIVATE_DIR=str(private))
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn('SHELFSCAN_WEB_PUBSUB', (fixture.scratch / 'settings.json').read_text())
            live_file = private / 'web-pubsub.md'
            saved_connection = live_file.read_text()
            live_file.unlink()
            failure = fixture.deploy(SHELFSCAN_PRIVATE_DIR=str(private))
            self.assertNotEqual(failure.returncode, 0)
            self.assertIn('web-pubsub.md', failure.stderr)
            live_file.write_text(saved_connection)
            result = fixture.deploy(args=('--settings-only',), SHELFSCAN_PRIVATE_DIR=str(private), SHELFSCAN_LIVE='off')
            self.assertEqual(result.returncode, 0, result.stderr)
            settings = json.loads((fixture.scratch / 'settings.json').read_text())
            live = next(row for row in settings if row['name'] == 'SHELFSCAN_WEB_PUBSUB')
            self.assertEqual(live['value'], 'off')
            trace = fixture.trace.read_text()
            self.assertLess(trace.index('az webapp restart'), trace.index('disconnect conversations'))
            inventory = fixture.base / 'inventory.json'
            inventory.write_text('{}')
            rollback = fixture.deploy(args=('--rollback', str(inventory)), SHELFSCAN_PRIVATE_DIR=str(private))
            self.assertEqual(rollback.returncode, 0, rollback.stderr)

    def test_deploy_refuses_a_branch_missing_released_versions_and_accepts_restored_rules_as_a_new_version(self):
        with self.fixture() as fixture:
            checkout, git, deploy, trace = fixture.checkout, fixture.git, fixture.deploy, fixture.trace
            (checkout / 'var').mkdir(exist_ok=True)

            def python(code):
                return subprocess.check_output([sys.executable, '-c', code], cwd=checkout, text=True,
                                               env=dict(os.environ, PYTHONDONTWRITEBYTECODE='1')).strip()

            def add_version(entry_id, fingerprint, chart, text):
                versions = checkout / 'data' / 'versions.json'
                entries = json.loads(versions.read_text())
                entry = {key: value for key, value in entries[-1].items() if key != 'history'}
                entry.update(id=entry_id, kind='minor', fingerprint=fingerprint, flowchart=chart,
                             changes=[{'step': 'g_match', 'type': 'rule', 'text': text}])
                versions.write_text(json.dumps([*entries, entry], indent=2) + '\n')

            def page_commit(message):
                page = checkout / 'pages' / 'shared' / 'top.css'
                page.write_text(page.read_text() + f'/* {message} */\n')
                git('commit', '-qam', message)

            def labels():
                return json.loads(python(
                    'import json, tempfile\n'
                    'from shelfscan import compare, flowchart, version\n'
                    'from shelfscan.store import LocalStore\n'
                    "with tempfile.TemporaryDirectory(dir='var') as root:\n"
                    "    labels = compare.label_map(LocalStore(root), [{'version': 'fixture-change'}])\n"
                    "print(json.dumps({key: [label, flowchart.presentation(version.entry(key))['flowchart']]\n"
                    '                  for key, label in labels.items()}))'))

            def refused(completed):
                self.assertNotEqual(completed.returncode, 0, completed.stdout + completed.stderr)
                self.assertIn('Published versions are immutable', completed.stderr)
                self.assertNotIn('az webapp deploy', trace.read_text())

            def deployed(completed):
                self.assertEqual(completed.returncode, 0, completed.stdout + completed.stderr)
                self.assertIn('az webapp deploy', trace.read_text())

            fingerprint = 'from shelfscan import repo, reread, version; print(version.fingerprint())'
            rules = checkout / 'shelfscan' / 'rules.py'
            original = rules.read_bytes()
            released = python(fingerprint)
            chart = python('from shelfscan import repo, reread, version; print(version.current()["flowchart"])')
            older = git('rev-parse', 'HEAD')
            rules.write_bytes(original + b'\n# A made-up rule change for the deploy check.\n')
            add_version('fixture-change', python(fingerprint), chart, 'A made-up rule change')
            git('commit', '-qam', 'A made-up rule change')
            changed = git('rev-parse', 'HEAD')

            git('checkout', '-q', older)
            refused(deploy())
            git('checkout', '-qb', 'from-older-main', older)
            page_commit('A page change on a branch from an older main')
            refused(deploy())

            git('checkout', '-qb', 'from-current-main', changed)
            page_commit('A page change on a branch holding every main version')
            deployed(deploy())
            before_undo = labels()

            rules.write_bytes(original)
            self.assertEqual(python(fingerprint), released)
            add_version('fixture-undo', released, chart, 'Undo the made-up rule change')
            git('commit', '-qam', 'Undo the made-up rule change')
            deployed(deploy())
            after_undo = labels()
            self.assertEqual(after_undo['fixture-change'], before_undo['fixture-change'])
            self.assertEqual(after_undo['fixture-undo'][1], before_undo['fixture-change'][1])
            self.assertNotEqual(after_undo['fixture-undo'][0], after_undo['fixture-change'][0])

    def test_deploy_accepts_a_comment_only_tidy_up_and_refuses_an_outcome_change_without_a_version(self):
        with self.fixture() as fixture:
            checkout, git = fixture.checkout, fixture.git
            rules, revisions = checkout / 'shelfscan' / 'rules.py', checkout / 'data' / 'flowchart-revisions.json'
            original = rules.read_text()

            def digest(name):
                return subprocess.check_output([sys.executable, '-c', f'from shelfscan import repo, reread, version; print(version.{name}())'],
                                               cwd=checkout, text=True, env=dict(os.environ, PYTHONDONTWRITEBYTECODE='1')).strip()

            def revise(**fields):
                saved = json.loads(revisions.read_text())
                saved[version.current()['id']].update(fields)
                revisions.write_text(json.dumps(saved, indent=2) + '\n')

            def deploy(message):
                git('commit', '-qam', message)
                completed = fixture.deploy()
                return completed, 'az webapp deploy' in fixture.trace.read_text()

            rules.write_text(original + '\n# A made-up comment.\n')
            revise(fingerprint=digest('fingerprint'))
            git('checkout', '-qb', 'tidy-up')
            completed, sent = deploy('Tidy up a comment')
            self.assertEqual(completed.returncode, 0, completed.stdout + completed.stderr)
            self.assertTrue(sent)

            git('checkout', '-qb', 'outcome-change')
            rules.write_text(original + '\nMADE_UP_LIMIT = 1\n')
            revise(fingerprint=digest('fingerprint'))
            completed, sent = deploy('Change the rules without a version')
            self.assertNotEqual(completed.returncode, 0)
            self.assertIn('Outcome logic differs from the published replay receipt', completed.stderr)
            self.assertFalse(sent)

            revise(receipt_logic=digest('outcome_digest'))
            completed, sent = deploy('Change the published receipt to match')
            self.assertNotEqual(completed.returncode, 0)
            self.assertIn('Published replay receipt or source fingerprint changed', completed.stderr)
            self.assertFalse(sent)

    def test_a_deferred_scan_or_unfinished_paid_reread_blocks_the_deploy(self):
        with tempfile.TemporaryDirectory() as folder:
            store = LocalStore(Path(folder) / 'store')
            capture = repo.create_capture(store, [('fixture.jpg', b'fixture')], {'category': 'rare'})
            run = repo.start_run(store, capture['id'], 2)
            for state in ('deferred', 'blocked'):
                repo.save_run(store, dict(run, status=state))
                with self.subTest(state=state), self.assertRaisesRegex(Conflict, '1 scans'):
                    deploy_preflight.check_work(store)
            repo.save_run(store, dict(run, status='done'))
            partition = 'rerun:' + version.current()['id']
            for state in ('ready', 'paused: limit'):
                reread._set(store, partition, 'about', {'state': state})
                with self.subTest(state=state), self.assertRaisesRegex(Conflict, '1 paid rereads'):
                    deploy_preflight.begin_rollout(store, 'a' * 32)
            reread._set(store, partition, 'about', {'state': 'done'})
            deploy_preflight.begin_rollout(store, 'a' * 32)
            deploy_preflight.begin_rollout(store, 'a' * 32)
            with self.assertRaisesRegex(Conflict, 'undergoing maintenance'), store.mutate():
                repo.start_run(store, capture['id'], 2)
            deploy_preflight.finish_rollout(store, 'a' * 32)
            with store.mutate():
                repo.start_run(store, capture['id'], 2)

    def test_deploy_settings_must_match_the_cutover_account_and_container(self):
        def connection(account):
            return f'DefaultEndpointsProtocol=http;AccountName={account};AccountKey=ZmFrZQ=='

        for account, container in (('unselected', 'selected-box'), ('selected', 'another-box')):
            settings = {'AZURE_STORAGE_CONNECTION_STRING': connection(account), 'SHELFSCAN_CONTAINER': container}
            with self.subTest(account=account, container=container), self.assertRaisesRegex(ValueError, 'different account'):
                release_check.verify(settings, connection('selected'), 'selected-box')

    def test_deploy_rejects_a_different_table_endpoint_for_the_same_blob_container(self):
        selected = 'DefaultEndpointsProtocol=http;AccountName=fixture;AccountKey=ZmFrZQ=='
        configured = selected + ';TableEndpoint=http://127.0.0.1:9000/other'
        settings = {'AZURE_STORAGE_CONNECTION_STRING': configured, 'SHELFSCAN_CONTAINER': 'selected'}
        with self.assertRaisesRegex(ValueError, 'different account'):
            release_check.verify(settings, selected, 'selected')

    @staticmethod
    def write(path, content):
        path.write_text(content)

    @staticmethod
    def executable(path, content):
        path.write_text(content)
        path.chmod(0o700)


if __name__ == '__main__':
    unittest.main()
