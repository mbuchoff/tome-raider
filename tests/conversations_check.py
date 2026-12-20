"""Exercise the signed-in conversation requests through local and Azure table storage."""
from contextlib import contextmanager, redirect_stdout
from io import StringIO
import json
from importlib.util import module_from_spec, spec_from_file_location
import os
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread
import unittest
from unittest.mock import patch

from azure.core.exceptions import ServiceResponseError

from shelfscan import books, conversations, replay, repo, version
from shelfscan.store import Conflict, LocalStore
from tests import emulator
from tests.browser_done_when import pull
from tests.browser_fixture import SPINE, seed_competing_books, seed_run
from tools import deploy_preflight, talk
from tools.consolidate import merge
from tests.candidate_fixture import publish_candidate


class ConversationChecks(unittest.TestCase):
    def setUp(self):
        Path('var').mkdir(exist_ok=True)
        home = self.enterContext(TemporaryDirectory(dir='var'))
        use_azure = os.getenv('SHELFSCAN_TEST_AZURITE') == '1'
        self.enterContext(patch.dict(os.environ, SHELFSCAN_HOME=str(Path(home).resolve()),
                                      SHELFSCAN_PASSCODE='fixture', SHELFSCAN_INSECURE_COOKIE='1',
                                      SHELFSCAN_WEB_PUBSUB='off'))
        if use_azure:
            self.store = emulator.store()
            if not self.store.container.exists():
                self.store.container.create_container()
        else:
            os.environ.pop('AZURE_STORAGE_CONNECTION_STRING', None)
            self.store = LocalStore(Path(home, 'store'))
        self.store.tables.create()

        spec = spec_from_file_location('conversation_app', Path(version.HERE, 'app.py'))
        web = module_from_spec(spec)
        with patch.object(Thread, 'start'):
            spec.loader.exec_module(web)
        web.app.config['STORE'] = self.store
        self.web = web.app
        self.client = web.app.test_client()
        self.client.post('/login', data={'passcode': 'fixture'})

    def start(self, **changes):
        return self.client.post('/conversations', json={
            'title': 'Shelf rules', 'text': 'A made-up question?', 'references': [], **changes,
        })

    def test_reading_after_a_message_time_returns_only_later_messages_in_that_conversation_in_order(self):
        anchor = '2026-01-01T00:00:00.000000+00:00'
        successors = [
            {'at': '2026-01-01T00:00:00.000001+00:00', 'from': 'sme', 'text': 'One more detail.'},
            {'at': '2026-01-01T00:00:00.000002+00:00', 'from': 'sme', 'text': 'A final detail.'},
        ]
        with patch.object(repo, 'now_iso', return_value=anchor):
            response = self.start()
            self.assertEqual(response.status_code, 200, response.get_data(as_text=True))
            cid = response.json['id']
            path = f'/conversations/{cid}'
            unrelated = self.start(title='Unrelated conversation').json['id']
            for message in successors:
                response = self.client.post(path + '/messages', json={'text': message['text']})
                self.assertEqual(response.status_code, 200, response.get_data(as_text=True))
                self.assertEqual(response.json['at'], message['at'])
            self.assertEqual(self.client.post(f'/conversations/{unrelated}/messages',
                                             json={'text': 'Unrelated detail.'}).status_code, 200)
        self.assertEqual(conversations.messages(self.store, cid, at=successors[0]['at']), successors[:1])
        self.assertEqual(conversations.messages(self.store, cid, after=anchor), successors)

    def test_the_sme_can_rename_close_reopen_and_delete_a_conversation_and_its_references(self):
        self.assertEqual(self.web.test_client().post('/conversations', json={}).status_code, 302)
        rid = seed_run(self.store, '#ddd')['id']
        ref = {'kind': 'run', 'id': rid}
        response = self.start(references=[ref])
        self.assertEqual(response.status_code, 200, response.get_data(as_text=True))
        cid = response.json['id']
        path = f'/conversations/{cid}'
        self.assertEqual(self.client.patch(path, json={'title': 'Revised question'}).json, {'ok': True})
        self.assertEqual(self.client.delete(path).status_code, 409)
        self.assertEqual(self.client.patch(path, json={'status': 'closed'}).status_code, 200)
        self.assertEqual(self.client.post(path + '/messages', json={'text': 'Cannot save this.'}).status_code, 409)
        ref_path = path + '/references/run/' + rid
        self.assertEqual(self.client.delete(ref_path).status_code, 409)
        self.assertEqual(self.client.put(ref_path).status_code, 409)
        self.assertEqual(self.client.patch(path, json={'status': 'open'}).status_code, 200)
        self.assertEqual(self.client.put(ref_path).json, {'references': [ref]})
        self.assertEqual(self.client.get(path + '.json').json['title'], 'Revised question')
        self.assertEqual(self.client.patch(path, json={'status': 'closed'}).status_code, 200)
        self.assertEqual(self.client.delete(path).status_code, 200)
        self.assertEqual(self.client.get(path + '.json').status_code, 404)
        self.assertEqual(list(self.store.tables.rows('messages', cid)), [])
        self.assertEqual(list(self.store.tables.rows('references', cid)), [])
        self.assertEqual(repo.get_run(self.store, rid)['id'], rid)

    def test_start_conversation_refuses_blank_overlong_or_invalid_titles_messages_and_references(self):
        current = version.current()['id']
        ref = {'kind': 'flowchart', 'id': current}
        for fields in ({'title': ''}, {'title': 'x' * 101}, {'text': ' '}, {'text': 'x' * 10001},
                       {'references': [ref] * 101}, {'references': [{'kind': []}]},
                       {'references': [{'kind': 'book', 'capture': 'unsafe/name', 'book': 'fixture'}]},
                       {'references': [{'kind': 'flowchart', 'id': 'missing'}]}):
            with self.subTest(fields=repr(fields)[:85]):
                self.assertIn(self.start(**fields).status_code, (400, 404))

    def test_start_conversation_accepts_a_100_character_title_a_10000_character_message_and_100_repeated_references(self):
        ref = {'kind': 'flowchart', 'id': version.current()['id']}
        response = self.start(title='x' * 100, text='📚' * 10000, references=[ref] * 100)
        self.assertEqual(response.status_code, 200, response.get_data(as_text=True))
        cid = response.json['id']
        data = self.client.get(f'/conversations/{cid}.json').json
        self.assertEqual(data['title'], 'x' * 100)
        self.assertEqual(data['messages'][0]['text'], '📚' * 10000)
        self.assertEqual(data['references'], [ref])

    def test_the_sme_cannot_send_a_message_as_the_agent(self):
        cid = self.start().json['id']
        self.assertEqual(self.client.post(f'/conversations/{cid}/messages', json={'from': 'agent', 'text': 'Invalid author'}).status_code, 400)

    def test_a_conversation_stays_unread_until_the_newest_reply_is_marked_seen(self):
        cid = self.start().json['id']
        path = f'/conversations/{cid}'
        earlier = '2099-01-01T00:00:00.000001+00:00'
        newest = '2099-01-01T00:00:00.000002+00:00'
        self.store.tables.put('messages', cid, earlier, {'from': 'agent', 'text': 'First reply.'})
        self.store.tables.put('messages', cid, newest, {'from': 'agent', 'text': '<img src=x>'})
        def row():
            return next(row for row in self.client.get('/conversations.json').json['conversations'] if row['id'] == cid)
        self.assertEqual(row(), {'id': cid, 'title': 'Shelf rules', 'status': 'open',
                                 'last_at': newest, 'last_from': 'agent', 'unread': True})
        detail = self.client.get(path + '.json').json
        self.assertEqual(set(detail), {'title', 'status', 'messages', 'references'})
        messages = detail['messages']
        self.assertTrue(row()['unread'])
        self.assertEqual(messages[-1]['text'], '<img src=x>')
        self.assertEqual(self.client.patch(path, json={'seen': messages[0]['at']}).status_code, 400)
        self.assertEqual(self.client.patch(path, json={'seen': earlier}).status_code, 200)
        self.assertEqual(conversations.conversation(self.store, cid)['seen'], earlier)
        self.assertTrue(row()['unread'])
        self.assertEqual(self.client.patch(path, json={'seen': newest}).status_code, 200)
        self.assertFalse(row()['unread'])
        self.assertEqual(self.client.patch(path, json={'seen': earlier}).status_code, 200)
        self.assertEqual(conversations.conversation(self.store, cid)['seen'], newest)
        self.assertFalse(row()['unread'])
        self.assertEqual(self.client.get(path + '.json').json, detail)

    def test_start_conversation_is_refused_during_rollout_and_succeeds_after_the_owner_finishes(self):
        owner, replacement = 'a' * 32, 'b' * 32
        deploy_preflight.begin_rollout(self.store, owner)
        self.assertEqual(self.client.get('/conversations.json').status_code, 200)
        self.assertEqual(self.start().status_code, 409)
        with self.assertRaises(Conflict):
            deploy_preflight.begin_rollout(self.store, replacement)
        deploy_preflight.begin_rollout(self.store, replacement, resume=owner)
        with self.assertRaises(Conflict):
            deploy_preflight.finish_rollout(self.store, owner)
        self.assertEqual(self.start().status_code, 409)
        deploy_preflight.finish_rollout(self.store, replacement)
        self.assertEqual(self.start().status_code, 200)

    def test_the_sme_can_attach_a_marked_book_and_cannot_add_or_remove_candidate_references(self):
        run = seed_run(self.store, '#eee')
        cid = self.start().json['id']
        path = f'/conversations/{cid}'
        book = books.update(self.store, run, '1-1', starred=True)['book']
        book_path = f"{path}/references/book/{run['capture_id']}/{book}"
        self.assertEqual(self.client.put(book_path).status_code, 404)
        self.assertEqual(books.update(self.store, run, '1-1', mark_fields={'note': 'Fixture mark'})['book'], book)
        self.assertEqual(self.client.put(book_path).status_code, 200)
        entry = dict(version.current(), id='conversation-fixture-candidate')
        publish_candidate(self.store, entry, {}, branch='conversation-fixture-candidate')
        candidate_path = f"{path}/references/flowchart/{entry['id']}"
        self.assertEqual(self.client.put(candidate_path).status_code, 409)
        self.store.tables.put('references', cid, f"flowchart:{entry['id']}", {})
        self.assertEqual(self.client.delete(candidate_path).status_code, 409)

    def talk(self, *words, success=True):
        options = ['--azure'] if os.getenv('SHELFSCAN_TEST_AZURITE') == '1' else ['--local', self.store.root]
        private = str(Path(os.environ['SHELFSCAN_HOME'], 'private-conversations'))
        tool = subprocess.run([sys.executable, '-m', 'tools.talk', *options, '--files', private, *words],
                              cwd=version.HERE, capture_output=True, text=True, timeout=25)
        self.assertEqual(tool.returncode, 0 if success else 1, tool.stderr)
        return json.loads(tool.stdout)

    def test_an_agent_reply_cannot_remove_a_released_flowchart_even_when_its_replay_is_missing(self):
        release = version.entry('binding-closeup')
        seed_run(self.store, '#dae', entry=release)
        self.assertIsNone(replay.about(self.store, release['id']))
        reference = {'kind': 'flowchart', 'id': release['id']}
        started = self.start(references=[reference])
        self.assertEqual(started.status_code, 200, started.get_data(as_text=True))
        cid = started.json['id']
        first, = conversations.messages(self.store, cid)
        reply = ('reply', cid, '--after', first['at'], '--text', 'A made-up answer.', '--drop', release['id'])
        for options in ((), ('--send',)):
            with self.subTest(send=bool(options)):
                self.assertFalse(self.talk(*reply, *options, success=False)['sent'])
        saved = self.client.get(f'/conversations/{cid}.json').json
        self.assertEqual(saved['references'], [reference])
        self.assertEqual(saved['messages'], [first])

    def test_the_agent_can_preview_and_send_one_reply_and_drop_a_candidate_in_a_later_reply(self):
        run = seed_run(self.store, '#cab')
        book = books.update(self.store, run, '1-1', mark_fields={'should_pull': True})['book']
        current = version.current()
        branch = 'agent-fixture'
        entry = dict(current, id='agent-fixture-version', changes=[])
        replay.publish(self.store, current, {f"{run['id']}_1-1": {'outcome': 'skipped'}})
        publish_candidate(self.store, entry, {f"{run['id']}_1-1": {'outcome': 'pull'}}, branch=branch)
        response = self.start(references=[{'kind': 'run', 'id': run['id']},
                                          {'kind': 'book', 'capture': run['capture_id'], 'book': book}])
        self.assertEqual(response.status_code, 200, response.get_data(as_text=True))
        cid = response.json['id']
        self.assertIn(cid, [row['id'] for row in self.talk()['conversations']])
        details = self.talk('show', cid, '--photos', '--steps', '--books')
        export = Path(details['files']['directory'])
        self.assertTrue(list(export.rglob('spine-*.jpg')))
        self.assertTrue(list(export.rglob('steps.json')))
        self.assertTrue(list(export.rglob('books.json')))
        first, = details['messages']
        words = ('reply', cid, '--after', first['at'], '--text', 'A made-up answer.', '--candidate', branch)
        preview = self.talk(*words)
        self.assertFalse(preview['sent'])
        self.assertEqual(preview['candidates'][0]['score']['after'], 1)
        self.assertEqual(conversations.messages(self.store, cid), [first])
        self.assertNotIn({'kind': 'flowchart', 'id': entry['id']}, conversations.references(self.store, cid))
        sent = self.talk(*words, '--send')
        self.assertTrue(sent['sent'])
        self.assertFalse(sent['notified'])
        self.assertIn({'kind': 'flowchart', 'id': entry['id']}, conversations.references(self.store, cid))
        self.assertEqual(self.talk('show', cid, '--at', sent['at'])['messages'][0]['from'], 'agent')
        sme = conversations.write(self.store, cid, 'This message arrived later.')
        self.assertFalse(self.talk(*words, '--send', success=False)['sent'])
        conflict = self.talk('reply', cid, '--after', sme, '--text', 'Another answer.', '--candidate', branch,
                             '--drop', branch, '--send', success=False)
        self.assertFalse(conflict['sent'])
        dropped = self.talk('reply', cid, '--after', sme, '--text', 'Another answer.', '--drop', branch, '--send')
        self.assertTrue(dropped['sent'])
        self.assertNotIn({'kind': 'flowchart', 'id': entry['id']}, conversations.references(self.store, cid))
        conversations.change(self.store, cid, 'status', 'closed')
        self.assertFalse(self.talk('reply', cid, '--after', sme, '--text', 'Cannot save.', '--send', success=False)['sent'])
        conversations.delete(self.store, cid)
        self.talk()
        self.assertFalse(export.exists())

    def test_the_agent_reads_the_latest_outcome_and_its_steps_when_an_older_run_is_attached(self):
        older = seed_run(self.store, '#cba')
        capture = repo.load_capture(self.store, older['capture_id'])
        book = books.update(self.store, older, '1-1', mark_fields={'should_pull': True})['book']
        newer = seed_run(self.store, '#cba', capture=capture, pulls=[pull(SPINE)])
        conversation = conversations.start(self.store, 'An older outcome', 'A made-up question', [
            {'kind': 'run', 'id': older['id']},
            {'kind': 'book', 'capture': capture['id'], 'book': book},
        ])
        details = self.talk('show', conversation, '--steps')
        reference = next(ref for ref in details['references'] if ref['kind'] == 'book')
        self.assertEqual([(row['run'], row['outcome']) for row in reference['outcomes']], [(older['id'], 'skipped')])
        self.assertEqual((reference['latest_outcome']['run'], reference['latest_outcome']['outcome']),
                         (newer['id'], 'pull'))
        directory = Path(details['files']['directory'])
        self.assertTrue((directory / f"{newer['id']}-1-1" / 'steps.json').is_file())

    def test_run_detail_marked_books_compare_and_the_agent_use_the_same_run_and_spine_scan_for_an_attached_book(self):
        newer, ref, retained = seed_competing_books(self.store)
        cid, rid = ref['capture'], newer['id']
        conversation = conversations.start(self.store, 'An attached copy', 'Fixture message', [
            ref, {'kind': 'run', 'id': rid},
        ])
        detail = self.talk('show', conversation, '--steps')
        placed = next(row for row in detail['references'] if row['kind'] == 'book')
        self.assertEqual(placed['title'], 'Glass Meridian revised')
        self.assertEqual(placed['latest_outcome']['scan'], '1-2')
        self.assertEqual(placed['latest_outcome']['outcome'], 'pull')
        self.assertTrue((Path(detail['files']['directory']) / f'{rid}-1-2' / 'steps.json').is_file())
        scans = self.client.get(f'/runs/{rid}.json').json['spine_scans']
        self.assertEqual([(scan['id'], scan['book']) for scan in scans],
                         [('1-1', retained['book']), ('1-2', ref['book'])])
        for url in ('/marked.json', f'/marked.json?conversation={conversation}'):
            rows = [row for row in self.client.get(url).json['books'] if row['capture'] == cid]
            self.assertEqual([(row['book'], row['run_id'], row['spine_scan']) for row in rows], [(ref['book'], rid, '1-2')])
        compared = self.client.get('/compare.json?before=asran&after=asran').json
        rows = [row for row in compared['marked'] if row['capture'] == cid]
        self.assertEqual([(row['book'], row['after']['run_id'], row['after']['spine_scan']) for row in rows],
                         [(ref['book'], rid, '1-2')])

    def test_a_scratch_store_cannot_replace_or_remove_another_stores_private_conversation_export(self):
        folder = Path(os.environ['SHELFSCAN_HOME'], 'shared-exports')
        scratch = LocalStore(Path(os.environ['SHELFSCAN_HOME'], 'scratch'))
        cid = self.start().json['id']
        exported = talk._private_export(self.store, cid, [], folder, photos=True, steps=False, run_books=False)
        path = Path(exported['directory'])
        talk.remove_deleted_exports(scratch, folder)
        self.assertTrue(path.is_dir())
        scratch.tables.put('conversations', conversations.PARTITION, cid, {'title': 'Scratch', 'status': 'open'})
        with self.assertRaises(Conflict):
            talk._private_export(scratch, cid, [], folder, photos=True, steps=False, run_books=False)
        conversations.change(self.store, cid, 'status', 'closed')
        conversations.delete(self.store, cid)
        legacy = folder / 'legacy-export'
        legacy.mkdir()
        (legacy / '.tome-raider-export').touch()
        talk.remove_deleted_exports(self.store, folder)
        self.assertFalse(path.exists())
        self.assertTrue(legacy.is_dir())

    def test_a_lost_azure_response_reports_unknown_even_when_the_reply_was_saved(self):
        cid = self.start().json['id']
        [first] = conversations.messages(self.store, cid)
        output = StringIO()
        save = conversations._message

        def lost_response(*args, **kwargs):
            save(*args, **kwargs)
            raise ServiceResponseError('Fixture response lost after write')

        argv = ['talk', '--files', os.environ['SHELFSCAN_HOME'] + '/cli-exports',
                'reply', cid, '--after', first['at'], '--text', 'Private synthetic reply', '--send']
        with (patch.object(sys, 'argv', argv), patch.object(talk, 'open_store', return_value=self.store),
              patch.object(conversations, '_message', side_effect=lost_response), redirect_stdout(output)):
            self.assertEqual(talk.main(), 1)
        response = json.loads(output.getvalue())
        self.assertIsNone(response['sent'])
        self.assertIn('Read the conversation', response['error'])
        self.assertEqual(conversations.messages(self.store, cid)[-1]['text'], 'Private synthetic reply')

    def test_a_store_error_after_saving_an_agent_reply_reports_unknown_with_the_saved_message_time(self):
        original = self.store.mutate
        for failure in (Conflict('Fixture lease lost'), ServiceResponseError('Fixture response lost')):
            with self.subTest(error=type(failure).__name__):
                cid = self.start().json['id']
                [first] = conversations.messages(self.store, cid)
                output = StringIO()

                @contextmanager
                def failed_exit():
                    with original() as guard:
                        yield guard
                    raise failure

                argv = ['talk', '--files', os.environ['SHELFSCAN_HOME'] + '/cli-exports',
                        'reply', cid, '--after', first['at'], '--text', 'Synthetic reply', '--send']
                with (patch.object(sys, 'argv', argv), patch.object(talk, 'open_store', return_value=self.store),
                      patch.object(self.store, 'mutate', failed_exit), redirect_stdout(output)):
                    self.assertEqual(talk.main(), 1)
                response = json.loads(output.getvalue())
                self.assertIsNone(response['sent'])
                self.assertIn('Read the conversation', response['error'])
                _, saved = conversations.messages(self.store, cid)
                self.assertEqual((saved['at'], saved['text']), (response['at'], 'Synthetic reply'))

    def test_the_sme_can_remove_a_released_flowchart_and_the_agent_cannot_publish_its_version_as_a_candidate(self):
        entry = dict(version.current(), id='reservation-fixture')
        inputs = {'logic': 'fixture'}
        publish_candidate(self.store, entry, {}, branch='reservation-owner', inputs=inputs)
        cid = self.start().json['id']
        [question] = conversations.messages(self.store, cid)
        conversations.reply(self.store, cid, question['at'], 'Synthetic proposal', add=['reservation-owner'])
        path = f'/conversations/{cid}/references/flowchart/{entry["id"]}'
        with patch.object(version, 'entries', return_value=[*version.entries(), entry]):
            with patch.object(self.store.tables, 'write_batch', side_effect=InterruptedError):
                with self.assertRaises(InterruptedError):
                    replay.publish(self.store, entry, {}, inputs=inputs, selected_candidate='reservation-owner')
            self.assertTrue(list(self.store.tables.rows('compare', 'labels', field=('version', entry['id']))))
            self.assertEqual(self.client.delete(path).status_code, 409)
            self.assertIn(entry['id'], conversations.flowchart_publications(self.store)[1])
            replay.publish(self.store, entry, {}, inputs=inputs, selected_candidate='reservation-owner')
        self.assertEqual(self.client.delete(path).status_code, 200)
        labels = list(self.store.tables.rows('compare', 'labels', field=('version', entry['id'])))
        for _, label, _ in labels:
            self.store.tables.delete('compare', 'labels', label)
        self.assertEqual(list(self.store.tables.rows('compare', 'labels', field=('version', entry['id']))), [])
        self.assertEqual(replay.about(self.store, entry['id'])['version'], entry['id'])
        with self.assertRaisesRegex(Conflict, 'belongs to a release'):
            publish_candidate(self.store, entry, {}, inputs=inputs, branch='reservation-owner')

    def test_add_and_drop_resolve_the_branch_when_it_is_another_candidates_version_id(self):
        entry = version.current()
        publish_candidate(self.store, dict(entry, id='branch-fixture-version'), {}, branch='token-fixture')
        publish_candidate(self.store, dict(entry, id='token-fixture'), {}, branch='different-branch')
        cid = self.start().json['id']
        [first] = conversations.messages(self.store, cid)
        conversations.reply(self.store, cid, first['at'], 'Synthetic proposals', add=['token-fixture', 'different-branch'])
        _, refs = conversations.reply(self.store, cid, first['at'], 'Synthetic removal', drop=['token-fixture'])
        self.assertEqual(refs, [{'kind': 'flowchart', 'id': 'token-fixture'}])

    def test_only_the_full_send_flag_saves_an_agent_reply(self):
        cid = self.start().json['id']
        [first] = conversations.messages(self.store, cid)
        words = ('reply', cid, '--after', first['at'], '--text', 'A synthetic reply')
        self.assertFalse(self.talk(*words)['sent'])
        flags = ['--azure'] if os.getenv('SHELFSCAN_TEST_AZURITE') == '1' else ['--local', self.store.root]
        result = subprocess.run([sys.executable, '-m', 'tools.talk', *flags, *words, '--sen'],
                                text=True, capture_output=True, timeout=15)
        self.assertEqual(result.returncode, 2)
        self.assertEqual(conversations.messages(self.store, cid), [first])
        self.assertTrue(self.talk(*words, '--send')['sent'])

    def test_attaching_a_moved_book_from_its_old_capture_fails_and_says_to_open_the_current_capture(self):
        kept = seed_run(self.store, '#9ac3dc')
        moved = seed_run(self.store, '#9ac3dc')
        bid = books.update(self.store, moved, '1-1', mark_fields={'should_pull': True})['book']
        cid = self.start().json['id']
        req = f"/conversations/{cid}/references/book/{moved['capture_id']}/{bid}"
        merge(self.store, kept['capture_id'], moved['capture_id'], log=lambda _: None)
        response = self.client.put(req)
        self.assertEqual(response.status_code, 404)
        self.assertEqual(response.json, {'error': 'This book moved. Open it from its current Capture.'})
        raw = self.client.put(f'/conversations/{cid}/references/book/fixture-missing/{bid}')
        self.assertEqual(raw.status_code, 404)
        self.assertEqual(raw.json, {'error': 'The conversation or reference is unavailable.'})

    def test_reply_preview_scores_both_candidates_against_the_release_that_was_latest_when_it_started(self):
        run = seed_run(self.store, '#e3cfe0')
        book = books.update(self.store, run, '1-1', mark_fields={'should_pull': True})['book']
        current = version.current()
        key = f"{run['id']}_1-1"
        replay.publish(self.store, current, {key: {'outcome': 'skipped'}})
        names = ['pinned-first', 'pinned-second']
        for name in names:
            publish_candidate(self.store, dict(current, id=name), {key: {'outcome': 'pull'}}, branch=name)
        cid = self.start(references=[{'kind': 'book', 'capture': run['capture_id'], 'book': book}]).json['id']
        [first] = conversations.messages(self.store, cid)
        read = replay.read
        generations = []

        def publish_after_read(store, partition, **kwargs):
            result = read(store, partition, **kwargs)
            if partition == current['id']:
                generations.append(result[0]['made'])
                if len(generations) == 1:
                    replay.publish(store, current, {key: {'outcome': 'pull'}})
            return result

        with patch.object(replay, 'read', side_effect=publish_after_read):
            result = talk.preview(self.store, cid, first['at'], 'Compare the candidates.', names, [])
        self.assertEqual(len(generations), 1)
        self.assertEqual([candidate['score']['before'] for candidate in result['candidates']], [0, 0])
        self.assertEqual([candidate['score']['after'] for candidate in result['candidates']], [1, 1])

    def test_the_agent_keeps_the_books_newest_available_run_outcome_and_lists_the_unknown_run_as_its_own_reference(self):
        old = seed_run(self.store, '#c8e8db')
        capture = repo.load_capture(self.store, old['capture_id'])
        newer = seed_run(self.store, '#c8e8db', capture=capture)
        latest = seed_run(self.store, '#c8e8db', capture=capture, pulls=[pull(SPINE)])
        book = books.update(self.store, newer, '1-1', mark_fields={'should_pull': True})['book']
        repo.save_run(self.store, dict(latest, order_at='2001-01-01T00:00:00+00:00'))
        unrelated = seed_run(self.store, '#dacce4')
        other = books.update(self.store, unrelated, '1-1', mark_fields={'note': 'Different shelf'})['book']
        unknown = repo.start_run(self.store, unrelated['capture_id'], 2)['id']
        cid = self.start(references=[{'kind': 'book', 'capture': capture['id'], 'book': book},
                                     {'kind': 'book', 'capture': unrelated['capture_id'], 'book': other},
                                     {'kind': 'run', 'id': old['id']}, {'kind': 'run', 'id': latest['id']},
                                     {'kind': 'run', 'id': unknown}]).json['id']
        older_results, _ = self.store.get_json(repo.results_key(capture['id'], old['id']))
        self.store.delete(repo.results_key(capture['id'], old['id']))
        self.store.tables.delete('runs', 'run', unknown)
        refs = self.talk('show', cid)['references']
        [ref] = [row for row in refs if row.get('book') == book]
        self.assertEqual([(outcome['run'], outcome.get('unavailable', False)) for outcome in ref['outcomes']],
                         [(old['id'], True), (latest['id'], False)])
        self.assertEqual(ref['latest_outcome']['run'], newer['id'])
        [other_ref] = [row for row in refs if row.get('book') == other]
        self.assertEqual([outcome['run'] for outcome in other_ref['outcomes']], [unrelated['id']])
        self.assertEqual(other_ref['latest_outcome']['run'], unrelated['id'])
        self.assertIn({'kind': 'run', 'id': unknown, 'unavailable': True}, refs)
        self.store.put_json(repo.results_key(capture['id'], old['id']), older_results)
        [ref] = [row for row in self.talk('show', cid)['references'] if row.get('book') == book]
        self.assertEqual([outcome['run'] for outcome in ref['outcomes']], [old['id'], latest['id']])
        self.assertTrue(all('scan' in outcome for outcome in ref['outcomes']))

    def test_a_failed_reply_reports_the_candidate_attachment_that_saved_and_the_one_it_could_not_confirm(self):
        for id_ in ('partial-first', 'partial-second'):
            publish_candidate(self.store, dict(version.current(), id=id_), {}, branch=id_)
        cid = self.start().json['id']
        [first] = conversations.messages(self.store, cid)
        save = self.store.tables.put

        def save_reference(table, partition, key, *args, **kwargs):
            save(table, partition, key, *args, **kwargs)
            if table == 'references' and key == 'flowchart:partial-second':
                raise ServiceResponseError('Lost the result of storing the second Reference')

        output = StringIO()
        argv = ['talk', '--files', os.environ['SHELFSCAN_HOME'] + '/cli-exports',
                'reply', cid, '--after', first['at'], '--text', 'Synthetic reply', '--send',
                '--candidate', 'partial-first', '--candidate', 'partial-second']
        with (patch.object(sys, 'argv', argv), patch.object(talk, 'open_store', return_value=self.store),
              patch.object(self.store.tables, 'put', side_effect=save_reference), redirect_stdout(output)):
            self.assertEqual(talk.main(), 1)
        response = json.loads(output.getvalue())
        self.assertFalse(response['sent'])
        self.assertIn('Read the conversation', response['error'])
        first_ref = {'kind': 'flowchart', 'id': 'partial-first'}
        second_ref = {'kind': 'flowchart', 'id': 'partial-second'}
        self.assertEqual(response['reference_effects'], {
            'added': [first_ref], 'removed': [], 'uncertain': {'operation': 'add', 'reference': second_ref},
        })
        self.assertEqual(conversations.references(self.store, cid), [first_ref, second_ref])
        self.assertEqual(conversations.messages(self.store, cid), [first])

    def test_an_interrupted_start_leaves_no_list_entry_and_retrying_delete_clears_remaining_references(self):
        original_put = self.store.tables.put
        def interrupt_start(table, *args, **options):
            if table == 'conversations':
                raise OSError('Interrupted start')
            return original_put(table, *args, **options)
        with patch.object(self.store.tables, 'put', side_effect=interrupt_start):
            with self.assertRaises(OSError):
                conversations.start(self.store, 'Interrupted start', 'Fixture message', [])
        self.assertFalse(any(row['title'] == 'Interrupted start' for row in conversations.list_rows(self.store)))

        run = seed_run(self.store, '#cdd')
        run_fields = self.store.tables.get('runs', 'run', run['id'])
        refs = [{'kind': 'run', 'id': f"{run['id']}-{i:03d}"} for i in range(101)]
        self.store.tables.write_batch('runs', 'run', [(ref['id'], run_fields) for ref in refs])
        other = self.start(title='Keep this conversation', references=[refs[0]]).json['id']
        other_path = f'/conversations/{other}.json'
        untouched = self.client.get(other_path).json
        self.assertEqual(untouched['references'], refs[:1])

        response = self.start(title='Interrupted delete', references=refs[:100])
        self.assertEqual(response.status_code, 200, response.get_data(as_text=True))
        cid = response.json['id']
        path = f'/conversations/{cid}'
        detail = self.client.get(path + '.json').json
        self.assertEqual(detail['references'], refs[:100])
        self.assertEqual(len(detail['messages']), 1)
        added = self.client.put(path + '/references/run/' + refs[-1]['id'])
        self.assertEqual(added.status_code, 200)
        self.assertEqual(added.json['references'], refs)
        self.assertEqual(self.client.patch(path, json={'status': 'closed'}).status_code, 200)
        delete_batch = self.store.tables.delete_batch

        def interrupt_delete(table, partition, keys):
            if table == 'references' and partition == cid:
                self.assertEqual(len(keys), 101)
                delete_batch(table, partition, keys[:100])
                raise OSError('Interrupted before the final Reference batch')
            delete_batch(table, partition, keys)

        with (patch.object(self.store.tables, 'delete_batch', side_effect=interrupt_delete),
              patch.dict(self.web.config, TESTING=True), self.assertRaises(OSError)):
            self.client.delete(path)
        row = next(row for row in conversations.list_rows(self.store) if row['id'] == cid)
        self.assertIsNone(row['last_at'])
        self.assertEqual(list(self.store.tables.rows('messages', cid)), [])
        self.assertEqual(len(conversations.references(self.store, cid)), 1)
        self.assertEqual(self.client.delete(path).status_code, 200)
        self.assertEqual(self.client.get(path + '.json').status_code, 404)
        self.assertEqual(list(self.store.tables.rows('messages', cid)), [])
        self.assertEqual(list(self.store.tables.rows('references', cid)), [])
        self.assertEqual(self.client.get(other_path).json, untouched)


if __name__ == '__main__':
    unittest.main()
