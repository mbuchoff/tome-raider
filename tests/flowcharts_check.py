"""Exercise version labels and frozen paths over made-up runs."""
from pathlib import Path
import re
from tempfile import TemporaryDirectory
import unittest

from PIL import Image

from shelfscan import decision_log, flowchart, pipeline, reader, rules, version
from shelfscan.sale_prices import SalePrices


class ShelfReader:
    def __init__(self, format_):
        self.format = format_

    def ask(self, model, image, prompt, *args):
        if prompt == reader.SHELF_PROMPT:
            return '{"shelves":[{"top_pct":10,"bottom_pct":87,"sign":""}]}'
        if prompt.startswith('This is part of one shelf'):
            values = ['1', '8', '15', '5', '90', 'Glass Meridian', 'Ivy Hill', 'Glass Meridian',
                      '', self.format, '', 'modern', '', '', 'clear', '0.95']
            return '\t'.join(reader.COLS) + '\n' + '\t'.join(values)
        if self.format == 'hardcover':
            return '{"books":[]}'
        raise AssertionError('Unexpected paid step after a paperback was set aside')


class FlowchartTests(unittest.TestCase):
    def test_a_v4_run_before_the_first_edition_comparison_shows_that_step_as_not_applicable(self):
        scan = {'id': '1-1', 'outcome': 'pull', 'reading': {}}
        for sha in ('8e7154930c27bc1835a1504d3355ab7d658b452a', '0420b12fa94490e497e4362a97edbffdf3f78102'):
            with self.subTest(sha=sha):
                run = {'version': 'author-and-edition-lookup', 'commit': sha}
                _, visits = flowchart.present(run, scan, {}, {})
                self.assertEqual(dict(visits)['firsts?'], 'not applicable')
                self.assertEqual(dict(visits)['firsts'], 'not applicable')

    def test_a_saved_binding_answer_is_kept_while_unsaved_rules_answers_are_unknown(self):
        run = {'version': 'binding-closeup'}
        scan = {'id': '1-1', 'outcome': 'pull', 'reason': None,
                'reading': {'binding': {'binding': 'hardcover', 'read_as': 'paperback'}}}
        chart, visits = flowchart.present(run, scan, {}, {})
        self.assertIn(['g_main_match?', 'unknown'], visits)
        self.assertIn(['binding', 'hardcover'], visits)
        self.assertEqual(visits[-1], ['pull', None])
        self.assertIn('g_main_match?', {node['id'] for node in chart['nodes']})

    def test_the_current_flowchart_searches_the_combined_title_files_and_keeps_the_author_fallback(self):
        entry = version.current()
        chart = flowchart.read(flowchart.presentation(entry)['flowchart'])
        nodes = {node['id']: node for node in chart['nodes']}
        self.assertIn('including Specialty Genres', nodes['g_match']['title'])
        self.assertNotIn('g_main_match?', nodes)
        self.assertIn('g_author_main?', nodes)
        combined_sales = version.entry('specialty-genres-always')
        self.assertEqual(version.labels(version.entries(), {combined_sales['id']: 'v5.1'},
                                        {'binding-closeup'})[combined_sales['id']], 'v6')

    def test_a_version_keeps_its_recorded_label_once_a_run_uses_it(self):
        entry = version.current()
        labels = version.labels(version.entries(), {entry['id']: 'v5.1'}, {'binding-closeup', entry['id']})
        self.assertEqual(labels[entry['id']], 'v5.1')

    def test_a_signed_shelf_run_checks_the_author_sales_once_before_setting_check_order(self):
        with TemporaryDirectory() as home:
            Image.new('RGB', (240, 300), 'linen').save(Path(home, 'upload1.jpg'))
            sales = Path(home, 'specialty_genres.csv')
            sales.write_text('Title,Price,Author,Signed\nA Different Title signed,90,Ivy Hill,yes\n')
            photos = [{'file': 'upload1.jpg', 'category': 'signed'}]
            pipeline.save_job(home, {'photos': photos})
            job, results = pipeline.run(home, ShelfReader('hardcover'), ref=SalePrices(price_files=[sales]))
        self.assertEqual(job['status'], 'done')
        self.assertEqual(results['photos'][0]['pulls'][0]['assessment']['value'], 90)
        visits = flowchart.freeze(photos, results, version.current()['flowchart'])['visits']['1-1']
        self.assertEqual([step for step, _ in visits if step in ('g_author_main?', 'g_author_retry', 'g_check_order')],
                         ['g_author_main?', 'g_author_retry', 'g_check_order'])
        self.assertEqual(visits[visits.index(['g_check_order', None]) + 1], ['g_decision', 'pull'])

    def test_recording_decisions_preserves_the_published_replay_logic(self):
        from shelfscan.flowchart import revisions

        receipt = revisions()[version.current()['id']]['receipt_logic']
        self.assertEqual(version.outcome_digest(), receipt)

    def test_a_modern_copy_without_title_sales_continues_as_a_lead_only_on_a_rare_shelf(self):
        ref = SalePrices(price_files=[])
        ref.watch = [('Ivy Hill', re.compile('ivy hill', re.IGNORECASE))]
        copy = {'title': 'Glass Meridian', 'author': 'Ivy Hill', 'format': 'hardcover', 'look': 'modern'}
        chart = flowchart.read(flowchart.presentation(version.current())['flowchart'])
        fork = next(node for node in chart['nodes'] if node['id'] == 'g_modern_rare?')
        for category, answer, next_step, decision in (
            ('cheap', 'no', 'g_decision', 'not pulled'),
            ('rare', 'yes', 'g_shelf_evidence', 'lead'),
        ):
            with self.subTest(category=category):
                log = decision_log.PhotoLog()
                assessment = log.call(decision_log.assess, rules.assess, copy, category, ref, 50, phase='initial')
                visits = log.routes[id(copy)]
                self.assertEqual(assessment['decision'], decision)
                self.assertEqual(visits[visits.index(['g_modern_rare?', answer]) + 1][0], next_step)
                self.assertEqual(fork['next'][answer], next_step)

    def test_a_new_scan_saves_the_rules_answers_that_led_to_skipping_a_paperback(self):
        with TemporaryDirectory() as home:
            Image.new('RGB', (240, 300), 'linen').save(Path(home, 'upload1.jpg'))
            photos = [{'file': 'upload1.jpg', 'category': 'cheap'}]
            pipeline.save_job(home, {'photos': photos})
            job, results = pipeline.run(home, ShelfReader('paperback'), ref=SalePrices(price_files=[]))
        self.assertEqual(job['status'], 'done')
        frozen = flowchart.freeze(photos, results, version.current()['flowchart'])
        visits = frozen['visits']['1-1']
        decisions = {step: answer for step, answer in visits}
        self.assertEqual([decisions[step] for step in ('g_unread', 'g_paperback', 'g_pb_sales?', 'g_pb_eligible?')],
                         ['no', 'yes', 'no', 'yes'])
        self.assertLess(visits.index(['g_pb_eligible?', 'yes']), visits.index(['g_decision', 'skipped']))
        self.assertEqual(visits[-1], ['skipped', None])

    def test_when_only_photo_two_is_read_overlapping_boxes_keep_distinct_paths_and_photo_two_spine_scan_ids(self):
        capture = [{'file': 'upload1.jpg'}, {'file': 'upload2.jpg'}]
        first = dict(title='A', shelf=1, x0=0, y0=0, x1=10, y1=20)
        second = dict(first, title='B')
        photo = dict(file='upload2.jpg', readings=[first, second], pulls=[
            {'book': second, 'assessment': {'value': 42}, 'copies': []}
        ], skipped={'unreadable': 0})
        scans = flowchart.spine_scans(capture, {'photos': [photo]})
        self.assertEqual([(s['id'], s['outcome']) for s in scans],
                         [('2-1', 'skipped'), ('2-2', 'pull')])
        frozen = flowchart.freeze(capture, {'photos': [photo]}, version.current()['flowchart'])
        self.assertEqual({scan: path[-1] for scan, path in frozen['spine_scans'].items()},
                         {'2-1': 'skipped', '2-2': 'pull'})
        self.assertEqual(frozen['counts']['outcomes'], {'skipped': 1, 'pull': 1})

    def test_binding_call_with_no_answer_is_recorded(self):
        chart = flowchart.read('binding-closeup')
        path, choices = flowchart.trace({'outcome': 'skipped', 'reading': {'binding': {}}}, chart)
        self.assertIn('binding', path)
        self.assertIn(('binding', 'no answer'), choices)
        self.assertEqual(path[-1], 'skipped')

    def test_path_shows_both_binding_branches_after_the_closeup_finds_a_hardcover(self):
        photos = [{'file': 'upload1.jpg'}]
        book = {'binding': {'binding': 'hardcover'}}
        photo = {'file': 'upload1.jpg', 'readings': [book], 'pulls': [{'book': book}]}
        paths = flowchart.freeze(photos, {'photos': [photo]}, 'binding-closeup')
        self.assertEqual(paths['answers']['1-1']['binding?'], ['yes', 'no'])
        self.assertEqual(paths['answers']['1-1']['binding'], 'hardcover')
        self.assertEqual(paths['spine_scans']['1-1'][-1], 'pull')

    def test_apply_scan_note_appears_in_the_path_for_a_publisher_supplied_by_the_capture_note(self):
        chart = flowchart.read('binding-closeup')
        for origin, expected in (("the scan's note", True), ('the shelf setting', False)):
            with self.subTest(origin=origin):
                scan = {'outcome': 'pull', 'reading': {'publisher_hint': {'publisher': 'Example Press', 'from': origin}}}
                path, _ = flowchart.trace(scan, chart)
                self.assertEqual('note' in path, expected)

    def test_the_early_v4_path_shows_the_recorded_second_read_and_close_up_and_omits_the_first_editions_comparison(self):
        photos = [{'file': 'upload1.jpg'}]
        book = {'source': 'second read, close-up', 'first_photos': {'compared': []}}
        results = {'photos': [{'file': 'upload1.jpg', 'readings': [book]}]}
        frozen = flowchart.freeze(photos, results, 'author-and-edition-lookup', omitted=('firsts?', 'firsts'))
        self.assertIn('second', frozen['spine_scans']['1-1'])
        self.assertIn('closeup', frozen['spine_scans']['1-1'])
        self.assertNotIn('firsts?', frozen['spine_scans']['1-1'])
        self.assertNotIn('firsts', frozen['spine_scans']['1-1'])
        self.assertEqual(frozen['omitted'], ['firsts?', 'firsts'])

    def test_skipped_reasons_are_saved_only_when_photo_totals_match(self):
        photos = [{'file': 'upload1.jpg'}]
        photo = {'file': 'upload1.jpg', 'readings': [
            {'title': 'Plain paperback', 'format': 'paperback'},
            {'title': 'Unfamiliar book', 'author': 'Ivy Hill', 'format': 'hardcover'},
        ]}
        photo['skipped'] = {'paperback not on the whitelist': 1, 'no signal': 1}
        frozen = flowchart.freeze(photos, {'photos': [photo]}, version.current()['flowchart'], worked_out=True)
        self.assertEqual(frozen['skipped_reasons'], {'1-1': 'paperback not on the whitelist', '1-2': 'no signal'})
        photo['skipped'] = {'no signal': 2}
        frozen = flowchart.freeze(photos, {'photos': [photo]}, version.current()['flowchart'], worked_out=True)
        self.assertEqual(frozen['skipped_reasons'], {})

    def test_recorded_labels_remain_reserved(self):
        entries = [
            {'id': 'one', 'kind': 'major'},
            {'id': 'attempt-a', 'kind': 'minor'},
            {'id': 'attempt-b', 'kind': 'minor'},
        ]
        self.assertEqual(version.labels(entries, {'one': 'v1', 'failed': 'v1.10'},
                                        {'attempt-b'}), {'one': 'v1', 'attempt-b': 'v1.11'})


if __name__ == '__main__':
    unittest.main()
