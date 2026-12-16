"""Verify exact live reads, partition evidence, and refusal to execute object hooks."""

import inspect
from pathlib import Path
import sys
import unittest

try:
    import numpy as np
except ImportError:
    np = None
try:
    import pandas as pd
except ImportError:
    pd = None

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from live_inspection import LiveInspector


class InspectionTests(unittest.TestCase):
    @unittest.skipIf(np is None, 'NumPy not installed')
    def test_reads_array_page_beyond_snapshot_and_stored_fields(self):
        class Holder:
            pass

        holder = Holder()
        holder.parts = [np.arange(30)]
        inspector = LiveInspector(inspect.currentframe())
        result = inspector('debugger_inspect', {'path': 'holder.parts[0]', 'offset': 19, 'limit': 3})
        self.assertEqual([item['value'] for item in result['items']], [19, 20, 21])
        self.assertEqual(result['shape'], [30])
        self.assertEqual(result['statistics']['finite_max'], 29)
        self.assertFalse(result['complete'])
        self.assertEqual(result['next_offset'], 22)

    @unittest.skipIf(np is None, 'NumPy not installed')
    def test_mece_checks_all_elements_and_detects_anomaly_after_first_six(self):
        left, right = np.arange(40), np.arange(40, 80)
        inspector = LiveInspector(inspect.currentframe())
        request = {'parts': ['left', 'right'], 'universe_size': 80}
        self.assertTrue(inspector('debugger_partition', request)['mece'])
        right[-1] = 39
        result = inspector('debugger_partition', request)
        self.assertTrue(result['checked_all_elements'])
        self.assertFalse(result['mutually_exclusive'])
        self.assertEqual(result['overlap'], {'count': 1, 'sample': [39]})
        self.assertEqual(result['missing'], {'count': 1, 'sample': [79]})
        self.assertFalse(result['mece'])
        np.testing.assert_array_equal(right, np.r_[np.arange(40, 79), 39])

    def test_exhaustiveness_needs_a_universe_and_reports_duplicates_and_extras(self):
        left, right, universe = [0, 1, 1], [2, 9], [0, 1, 2, 3]
        inspector = LiveInspector(inspect.currentframe())
        result = inspector('debugger_partition', {'parts': ['left', 'right']})
        self.assertTrue(result['mutually_exclusive'])
        self.assertIsNone(result['mece'])
        self.assertIsNone(result['collectively_exhaustive'])
        result = inspector('debugger_partition', {'parts': ['left', 'right'], 'universe': 'universe'})
        self.assertEqual(result['duplicates_within_parts'], [1, 0])
        self.assertEqual(result['missing']['sample'], [3])
        self.assertEqual(result['extra']['sample'], [9])
        self.assertFalse(result['mece'])

    @unittest.skipIf(np is None, 'NumPy not installed')
    def test_boolean_masks_use_positions_and_require_compatible_lengths(self):
        left = np.array([True, False, True, False])
        right = ~left
        short = np.array([True])
        inspector = LiveInspector(inspect.currentframe())
        result = inspector('debugger_partition', {'parts': ['left', 'right']})
        self.assertTrue(result['mece'])
        self.assertEqual(result['universe_size'], 4)
        self.assertIn('error', inspector('debugger_partition', {'parts': ['left', 'short']}))

    def test_rejects_properties_calls_custom_indexing_and_sensitive_paths(self):
        class Hostile:
            @property
            def data(self):
                raise AssertionError('property executed')

            def __getitem__(self, key):
                raise AssertionError('getitem executed')

            def __repr__(self):
                raise AssertionError('repr executed')

        hostile, items, api_token = Hostile(), [1, 2], 'not-for-sharing'
        inspector = LiveInspector(inspect.currentframe())
        for path in ('hostile.data', 'hostile[0]', 'items.append(3)', 'items.__class__', 'api_token', "__import__('os').getcwd()"):
            with self.subTest(path=path):
                self.assertIn('error', inspector('debugger_inspect', {'path': path}))
        self.assertEqual(items, [1, 2])
        self.assertNotIn(api_token, str(inspector('debugger_inspect', {})))
        self.assertIn('Hostile', inspector('debugger_inspect', {'path': 'hostile'})['summary'])

    @unittest.skipIf(np is None, 'NumPy not installed')
    def test_partition_rejects_objects_nan_and_oversized_inputs(self):
        class Hostile:
            def __hash__(self):
                raise AssertionError('hash executed')

        objects = np.array([Hostile()], dtype=object)
        nan = np.array([float('nan')])
        large = np.zeros(200001)
        right = [1]
        inspector = LiveInspector(inspect.currentframe())
        for path in ('objects', 'nan', 'large'):
            with self.subTest(path=path):
                result = inspector('debugger_partition', {'parts': [path, 'right']})
                self.assertIn('error', result)
                self.assertNotIn('mece', result)

    @unittest.skipIf(np is None or pd is None, 'NumPy/pandas not installed')
    def test_can_read_caller_and_page_dataframe_and_series(self):
        frame = pd.DataFrame({'value': range(30), 'label': [f'row-{i}' for i in range(30)]})
        series = frame['value']

        def child():
            inspector = LiveInspector(inspect.currentframe())
            return inspector('debugger_inspect', {'path': 'frame', 'frame': 1, 'offset': 22, 'limit': 2})

        result = child()
        self.assertEqual(result['items'][0]['values'], [22, 'row-22'])
        self.assertEqual(result['shape'], [30, 2])
        result = LiveInspector(inspect.currentframe())('debugger_inspect', {'path': 'series', 'offset': 28})
        self.assertEqual([item['values'] for item in result['items']], [28, 29])


if __name__ == '__main__':
    unittest.main()
