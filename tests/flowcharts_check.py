"""Exercise version labels and frozen paths over made-up runs."""
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from PIL import Image

from shelfscan import flowchart, pipeline, reader, version
from shelfscan.refdata import Reference


class FlowchartTests(unittest.TestCase):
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
        self.assertEqual(version.labels(version.entries(), {entry['id']: 'v5.1'},
                                        {'binding-closeup'})[entry['id']], 'v6')

    def test_a_new_scan_saves_the_rules_answers_that_led_to_skipping_a_paperback(self):
        class ShelfReader:
            def ask(self, model, image, prompt, *args):
                if prompt == reader.SHELF_PROMPT:
                    return '{"shelves":[{"top_pct":10,"bottom_pct":87,"sign":""}]}'
                if prompt.startswith('This is part of one shelf'):
                    values = ['1', '8', '15', '5', '90', 'Glass Meridian', 'Ivy Hill', 'Glass Meridian',
                              '', 'paperback', '', 'modern', '', '', 'clear', '0.95']
                    return '\t'.join(reader.COLS) + '\n' + '\t'.join(values)
                raise AssertionError('Unexpected paid step after a paperback was set aside')

        with TemporaryDirectory() as home:
            Image.new('RGB', (240, 300), 'linen').save(Path(home, 'upload1.jpg'))
            photos = [{'file': 'upload1.jpg', 'category': 'cheap'}]
            pipeline.save_job(home, {'photos': photos})
            job, results = pipeline.run(home, ShelfReader(), ref=Reference(price_files=[]))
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
