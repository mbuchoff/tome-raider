"""Compare across independently covered Runs and replay generations."""
from pathlib import Path
import tempfile
import unittest
import os
from unittest.mock import patch

from shelfscan import books, compare, conversations, flowchart, repo, replay, reread, version
from tools import export_store
from shelfscan.store import Conflict, LocalStore
from tests.browser_fixture import SPINE, seed_run
from tests.candidate_fixture import publish_candidate


class CompareChecks(unittest.TestCase):
    def test_compare_uses_the_older_run_on_one_side_and_flags_a_tie_between_two_spine_scans_on_the_other(self):
        Path('var').mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory(dir='var') as root:
            store = LocalStore(Path(root) / 'store')
            cid = repo.create_capture(store, [('fixture.jpg', b'made-up image')], {'category': 'rare'})['id']
            spine = {'title': 'Winter Window', 'shelf': 1, 'x0': 40, 'x1': 60, 'y0': 10, 'y1': 140}
            older = self.save_run(store, cid, [spine])
            books.update(store, older, '1-1', mark_fields={'should_pull': False})
            newer = self.save_run(store, cid, [dict(spine, pos=1), dict(spine, pos=2)])
            before, after = version.entries()[-2:]
            first = f"{older['id']}_1-1"
            skipped = {'outcome': 'skipped', 'path': ['rules', 'final', 'skipped'], 'untested': []}
            replay.publish(store, before, {first: skipped})
            replay.publish(store, after, {first: skipped, f"{newer['id']}_1-1": skipped, f"{newer['id']}_1-2": skipped})

            for left, right, covered, ambiguous in (
                (before, after, 'before', 'after'),
                (after, before, 'after', 'before'),
            ):
                with self.subTest(covered=covered, ambiguous=ambiguous):
                    score = compare.compare(compare.Scope(store), left['id'], right['id'])
                    row, = score['marked']
                    self.assertEqual(row[covered]['run_id'], older['id'])
                    self.assertEqual(row[covered]['spine_scan'], '1-1')
                    self.assertIsNone(row[ambiguous])
                    self.assertEqual(row[f'{ambiguous}_gap'], 'ambiguous')
                    self.assertEqual(score['apart']['ambiguous'], [row])
                    self.assertEqual((score['score']['of'], score['score']['unscored']), (0, 1))

    def test_failed_publication_keeps_the_previous_generation_and_label(self):
        Path('var').mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory(dir='var') as root:
            store = LocalStore(Path(root) / 'store')
            entry = version.current()
            first = {'earlier_1-1': {'outcome': 'lead', 'path': ['rules', 'lead']}}
            published = replay.publish(store, entry, first)
            table = store.tables
            write = table.write_batch

            def broken(name, partition, rows):
                write(name, partition, rows[:1])
                raise OSError('fixture interrupted publication')

            with patch.object(table, 'write_batch', side_effect=broken), self.assertRaises(OSError):
                replay.publish(store, entry, {'earlier_1-1': {'outcome': 'skipped', 'path': []}})
            cold = LocalStore(store.root)
            active, rows = replay.read(cold, entry['id'])
            self.assertEqual(active['made'], published['made'])
            self.assertEqual(active['label'], published['label'])
            self.assertEqual(rows, first)

    def test_compare_reports_the_paid_read_id_and_date_for_missing_or_ambiguous_books(self):
        Path('var').mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory(dir='var') as root:
            store = LocalStore(Path(root) / 'store')
            capture = repo.create_capture(store, [('fixture.jpg', b'made-up image')], {'category': 'rare'})
            cid = capture['id']
            tied = dict(title='Winter Window', shelf=1, x0=40, x1=60, y0=10, y1=140)
            absent = dict(tied, title='Summer Gate', x0=140, x1=160)
            source = self.save_run(store, cid, [tied, absent])
            source_at = '2026-01-01T12:00:00+00:00'
            source.update(created=source_at)
            repo.save_run(store, source)
            for sid in ('1-1', '1-2'):
                books.update(store, source, sid, mark_fields={'should_pull': False})
            group, = reread.targets(compare.Scope(store)).values()
            readings = [dict(tied, pos=1), dict(tied, pos=2)]
            scans = flowchart.spine_scans(capture['photos'], {'photos': [{'file': 'upload1.jpg', 'readings': readings}]})
            entry = version.current()
            for origin, partition, observed_at in (
                ('run', f"rerun:{entry['id']}", '2026-01-02T12:00:00+00:00'),
                ('mac', 'rerun:candidate:fixture', '2026-01-03T12:00:00+00:00'),
            ):
                with self.subTest(origin=origin):
                    if origin == 'run':
                        observed = self.save_run(store, cid, readings)
                        observed.update(created=observed_at)
                        repo.save_run(store, observed)
                    else:
                        observed = dict(id='candidate-observation', created=observed_at)
                    outcomes = reread._outcomes(store, group, observed, scans, {}, 'job_fixture_group')
                    store.tables.write_batch('compare', partition, [('result_fixture_' + key, row) for key, row in outcomes])
                    reread._set(store, partition, 'job_fixture_group', dict(group, state='done', result='fixture',
                                 outcome_count=len(outcomes), new_run=observed['id'], finished=observed_at))
                    reread._set(store, partition, 'about', dict(generations=['fixture'], version=entry['id'], reads_done=1))
                    report = compare.compare(compare.Scope(store), 'asran', partition)
                    gaps = {record['after_gap']: record['after'] for record in report['marked']}
                    self.assertEqual(set(gaps), {'ambiguous', 'missing'})
                    for row in gaps.values():
                        self.assertEqual((row['observation_origin'], row['observation_id'], row['observed_at']),
                                         (origin, observed['id'], observed_at))
                        self.assertEqual((row['source_run'], row['source_at']), (source['id'], source_at))
                        self.assertIsNone(row['run_id'])

    def test_candidate_replacements_keep_their_version_and_release_inputs_must_match_the_selected_candidates_replay(self):
        with tempfile.TemporaryDirectory() as root:
            store = LocalStore(Path(root) / 'store')
            release = version.current()
            candidate = dict(release, id='fixture-candidate')
            inputs = {'logic': 'fixture'}
            with self.assertRaises(Conflict):
                publish_candidate(store, release, {}, branch='first')
            replay.publish(store, release, {})
            with self.assertRaises(Conflict):
                publish_candidate(store, release, {}, branch='first', started_from=release['id'])
            first = publish_candidate(store, candidate, {}, branch='first', inputs=inputs, started_from=release['id'])
            with self.assertRaises(Conflict):
                publish_candidate(store, dict(candidate, id='different-id'), {}, branch='first')
            with self.assertRaises(Conflict):
                publish_candidate(store, candidate, {}, branch='second')
            replacement = publish_candidate(store, candidate, {'fixture_1-1': {'outcome': 'pull'}}, branch='first',
                                         inputs=inputs, started_from=release['id'])
            self.assertNotEqual(replacement['made'], first['made'])
            self.assertEqual(replay.read(store, 'candidate:first')[1]['fixture_1-1']['outcome'], 'pull')
            with patch.dict(os.environ, SHELFSCAN_CANDIDATE=''):
                with self.assertRaises(Conflict):
                    replay.publish(store, candidate, {}, inputs=inputs)
            with patch.dict(os.environ, SHELFSCAN_CANDIDATE='first'), patch.object(version, 'entries',
                                                                                  return_value=[*version.entries(), candidate]):
                with self.assertRaises(Conflict):
                    replay.publish(store, candidate, {}, inputs={'logic': 'wrong'}, selected_candidate='first')
                published = replay.publish(store, candidate, {}, inputs=inputs, selected_candidate='first')
                self.assertEqual(published['version'], candidate['id'])

    def test_a_scoring_export_keeps_the_files_needed_to_finish_interrupted_candidate_cleanup(self):
        with tempfile.TemporaryDirectory(dir=Path(version.HERE).parent) as directory:
            root = Path(directory)
            store = LocalStore(root / 'source')
            entry = dict(version.current(), id='export-fixture')
            partition = replay.candidate_key('export-fixture')
            first = publish_candidate(store, entry, {}, branch='export-fixture')
            replay.schedule_cleanup(store, partition, 'interrupted', ('interrupted_',))
            store.tables.put('compare', partition, 'interrupted_spine', {'outcome': 'skipped'})
            export_store.export(store, root / 'copy')
            exported = LocalStore(root / 'copy' / 'store')
            self.assertEqual(replay.about(exported, partition)['made'], first['made'])
            publish_candidate(exported, entry, {}, branch='export-fixture')
            self.assertFalse(list(exported.tables.rows('compare', partition, prefix='interrupted_')))

    def test_a_scoring_export_fails_if_a_book_is_marked_while_feedback_is_copied(self):
        with tempfile.TemporaryDirectory(dir=Path(version.HERE).parent) as directory:
            root = Path(directory)
            source = LocalStore(root / 'source')
            run = seed_run(source, '#c9e8e1')
            saved = source.tables.rows
            inserted = False

            def during_copy(table, *args, **kwargs):
                nonlocal inserted
                if table == 'marks' and not inserted:
                    inserted = True
                    books.update(source, run, '1-1', mark_fields={'should_pull': True})
                return saved(table, *args, **kwargs)

            with patch.object(source.tables, 'rows', during_copy):
                with self.assertRaisesRegex(ValueError, 'Feedback changed'):
                    export_store.export(source, root / 'copy')
            self.assertFalse((root / 'copy').exists())
            export_store.export(source, root / 'copy')
            self.assertEqual(len(books.feedback(LocalStore(root / 'copy' / 'store'))), 1)

    def test_export_refuses_to_publish_if_a_marked_or_starred_books_anchor_run_or_spine_scan_is_unavailable(self):
        for copy_state in ('missing run', 'pending run', 'missing marked scan', 'missing starred scan'):
            with self.subTest(copy_state=copy_state), tempfile.TemporaryDirectory(dir=Path(version.HERE).parent) as directory:
                root = Path(directory)
                source = LocalStore(root / 'source')
                surviving = dict(SPINE, title='Surviving spine')
                missing = dict(SPINE, title='Second spine', pos=2, x0=95, x1=120)
                run = seed_run(source, '#cecdda', readings=[surviving, missing])
                cid, rid = run['capture_id'], run['id']
                if copy_state == 'missing run':
                    source.tables.delete('runs', 'run', rid)
                elif copy_state == 'pending run':
                    repo.save_run(source, dict(run, status='running'))
                saved = source.tables.rows
                marked = False
                result_path = repo.results_key(cid, rid)
                results = repo.load_results(source, cid, rid)

                def finish_during_copy(table, *args, **kwargs):
                    nonlocal marked
                    if table == 'books' and not marked:
                        marked = True
                        repo.save_run(source, run)
                        if copy_state == 'missing starred scan':
                            books.update(source, run, '1-2', starred=True)
                        else:
                            books.update(source, run, '1-2', mark_fields={'should_pull': True})
                        if copy_state.endswith('scan'):
                            source.put_json(result_path, {'photos': [dict(results['photos'][0], readings=[surviving])]})
                    return saved(table, *args, **kwargs)

                with patch.object(source.tables, 'rows', finish_during_copy):
                    with self.assertRaisesRegex(ValueError, 'readable Run or saved spine scan'):
                        export_store.export(source, root / 'copy')
                self.assertFalse((root / 'copy').exists())
                source.put_json(result_path, results)
                with patch.object(source, 'mutate', side_effect=AssertionError('An export must read the source')):
                    export_store.export(source, root / 'copy')
                copied = LocalStore(root / 'copy' / 'store')
                [((captured, _), anchor)] = books.feedback(copied).items()
                self.assertEqual(captured, cid)
                self.assertEqual(anchor['spine_scan'], '1-2')
                self.assertEqual([scan['id'] for scan in books.scans(copied, repo.get_run(copied, rid))], ['1-1', '1-2'])

    def test_export_fails_if_a_referenced_books_copied_run_is_pending_and_a_stable_retry_preserves_the_source_score(self):
        with tempfile.TemporaryDirectory(dir=Path(version.HERE).parent) as directory:
            root = Path(directory)
            source = LocalStore(root / 'source')
            left = dict(SPINE, title='Twin Lanterns', x0=20, x1=30, of=2)
            right = dict(left, x0=30, x1=40, pos=2)
            first = seed_run(source, '#a9bec2', readings=[left, right])
            cid = first['capture_id']
            capture = repo.load_capture(source, cid)
            marked = books.update(source, first, '1-1', mark_fields={'should_pull': True})['book']
            retained = books.update(source, first, '1-2', mark_fields={'note': 'Right copy'})['book']
            ref = {'kind': 'book', 'capture': cid, 'book': retained}
            thread = conversations.start(source, 'Right copy', 'Synthetic question', [ref])
            second = seed_run(source, '#a9bec2', capture=capture, readings=[dict(left, x0=24, x1=40, of=1)])
            third = seed_run(source, '#a9bec2', capture=capture, readings=[dict(right, pos=1, of=1)])
            repo.save_run(source, dict(third, status='running', finished=None))
            current = version.current()['id']
            replay.publish(source, version.current(), {
                f'{first["id"]}_1-1': {'outcome': 'skipped'},
                f'{second["id"]}_1-1': {'outcome': 'pull'},
            })
            original_rows = source.tables.rows
            finish = True

            def finish_after_copying_runs(table, *args, **kwargs):
                nonlocal finish
                yield from original_rows(table, *args, **kwargs)
                if table == 'runs' and finish:
                    finish = False
                    repo.save_run(source, third)
                    saved = books.update(source, third, '1-1', mark_fields={'note': 'Moved right copy'})
                    self.assertEqual(saved['book'], retained)
                    books.update(source, third, '1-1', mark_fields={'note': ''})

            with patch.object(source.tables, 'rows', finish_after_copying_runs):
                with self.assertRaisesRegex(ValueError, 'readable Run or saved spine scan'):
                    export_store.export(source, root / 'copy')
            self.assertFalse((root / 'copy').exists())
            self.assertEqual(set(books.feedback(source, cid)), {(cid, marked)})

            export_store.export(source, root / 'copy')
            copied = LocalStore(root / 'copy' / 'store')
            for store in (source, copied):
                scope = compare.Scope(store)
                self.assertEqual(scope.placements[second['id']][0], {retained: '1-1'})
                score = compare.compare(scope, compare.AS_RAN, current)
                [row] = score['marked']
                self.assertEqual(row['book'], marked)
                after = row['after']
                self.assertEqual((after['run_id'], after['spine_scan'], after['outcome']), (first['id'], '1-1', 'skipped'))
                self.assertEqual((score['score']['of'], score['score']['after']), (1, 0))

            def detach_after_copying_references(table, *args, **kwargs):
                yield from original_rows(table, *args, **kwargs)
                if table == 'references' and not args and not kwargs:
                    conversations.change_reference(source, thread, ref, adding=False)

            with patch.object(source.tables, 'rows', detach_after_copying_references):
                with self.assertRaisesRegex(ValueError, 'Book placement changed'):
                    export_store.export(source, root / 'detached')
            self.assertFalse((root / 'detached').exists())

    def test_paid_results_keep_their_starting_release_when_the_current_candidate_replay_starts_from_a_newer_release(self):
        with tempfile.TemporaryDirectory(dir='var') as directory:
            store = LocalStore(Path(directory) / 'store')
            old, new = version.entries()[-2:]
            branch = 'retained-paid'
            key = replay.candidate_key(branch)
            entry = dict(new, id='retained-paid-version')
            publish_candidate(store, entry, {}, branch=branch, started_from=new['id'])
            paid = 'rerun:' + key
            reread._set(store, paid, 'about', {'version': entry['id'], 'candidate': branch, 'state': 'done',
                                               'done': 1, 'total': 1, 'started_from': old['id']})
            sides = {side['id']: side for side in compare.sides(store, [])}
            self.assertEqual(sides[paid]['started_from'], old['id'])
            self.assertEqual(sides[key]['started_from'], new['id'])
            reread._set(store, paid, 'about', {'version': entry['id'], 'candidate': branch, 'state': 'done'})
            sides = {side['id']: side for side in compare.sides(store, [])}
            self.assertIsNone(sides[paid]['started_from'])

    def test_compare_lists_rule_changes_since_the_release_where_the_candidate_started(self):
        entries = version.entries()
        start, latest = entries[-4], entries[-1]
        candidate_change = {'step': 'rules', 'type': 'rule', 'text': 'Candidate fixture'}
        candidate_side = {'id': 'candidate:fixture', 'version': 'fixture-candidate', 'changes': [candidate_change],
                          'started_from': start['id']}
        release_side = {'id': latest['id'], 'version': latest['id'], 'changes': latest['changes']}
        expected = [change for release in entries[-3:] for change in release['changes']]
        self.assertEqual(compare.flowchart_changes(release_side, candidate_side), [*expected, candidate_change])
        self.assertEqual(compare.flowchart_changes(release_side, dict(candidate_side, started_from=None)), [candidate_change])

    @staticmethod
    def save_run(store, cid, readings):
        run = repo.start_run(store, cid, 2)
        store.put_json(repo.results_key(cid, run['id']), {'photos': [{'file': 'upload1.jpg', 'readings': readings}]})
        run.update(status='done', finished=repo.now_iso('microseconds'))
        repo.save_run(store, run)
        return run


if __name__ == '__main__':
    unittest.main()
