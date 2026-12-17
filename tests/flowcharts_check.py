"""Exercise version labels and frozen paths over made-up runs."""
import unittest

from shelfscan import flowchart, version


class FlowchartTests(unittest.TestCase):
    def test_partial_photo_and_duplicate_box(self):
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
        self.assertEqual(frozen['spine_scans']['2-2'][-1], 'pull')
        self.assertEqual(frozen['counts']['outcomes'], {'skipped': 1, 'pull': 1})

    def test_binding_call_with_no_answer_is_recorded(self):
        chart = flowchart.read('binding-closeup')
        path, choices = flowchart.trace({'outcome': 'skipped', 'reading': {'binding': {}}}, chart)
        self.assertIn('binding', path)
        self.assertIn(('binding', 'no answer'), choices)
        self.assertEqual(path[-1], 'skipped')

    def test_early_version_four_and_opus_source(self):
        photos = [{'file': 'upload1.jpg'}]
        book = {'source': 'second read, close-up', 'first_photos': {'compared': []}}
        results = {'photos': [{'file': 'upload1.jpg', 'readings': [book]}]}
        frozen = flowchart.freeze(photos, results, 'author-and-edition-lookup', omitted=('firsts?', 'firsts'))
        self.assertIn('second', frozen['spine_scans']['1-1'])
        self.assertIn('closeup', frozen['spine_scans']['1-1'])
        self.assertNotIn('firsts?', frozen['spine_scans']['1-1'])
        self.assertEqual(frozen['omitted'], ['firsts?', 'firsts'])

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
