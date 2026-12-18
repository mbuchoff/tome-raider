"""Exercise version labels and frozen paths over made-up runs."""
import unittest

from shelfscan import flowchart, version


class FlowchartTests(unittest.TestCase):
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
