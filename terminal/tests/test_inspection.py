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

    def test_indexes_by_frame_names_and_reads_fixed_views(self):
        rows, i, key, table = [{'a': 1}, {'a': 2}], 1, 'a', {'x': [10, 20]}
        flag, text = True, 'hi'
        inspector = LiveInspector(inspect.currentframe())

        def value(path):
            return inspector('debugger_inspect', {'path': path})

        self.assertEqual(value('rows[i][key]')['value'], 2)
        self.assertEqual(value('rows[-2]')['items'][0]['value'], 1)
        self.assertEqual(value('len(rows)')['value'], 2)
        self.assertEqual(value('len(table)')['value'], 1)
        self.assertEqual(value('table.keys()')['items'][0]['value'], 'x')
        self.assertEqual(value('table.values()')['items'][0]['value']['type'], 'builtins.list')
        # Names must hold a plain string or integer, and still obey the privacy filter.
        for path in ('rows[flag]', 'rows[rows]', 'rows[text.upper()]', 'len(rows, 1)', 'len(5)', 'len(*rows)', 'table.pop()', 'rows[i + 1]'):
            with self.subTest(path=path):
                self.assertIn('error', value(path))

    def test_named_index_cannot_leak_credential_names_or_run_hooks(self):
        class Hostile:
            def __len__(self):
                raise AssertionError('len executed')

            def keys(self):
                raise AssertionError('keys executed')

        secret_key, hostile, data = 'api_key', Hostile(), {'api_key': 'not-for-sharing', 'ok': 1}
        inspector = LiveInspector(inspect.currentframe())
        for path in ('data[secret_key]', 'len(hostile)', 'hostile.keys()'):
            with self.subTest(path=path):
                result = inspector('debugger_inspect', {'path': path})
                self.assertIn('error', result)
                self.assertNotIn('not-for-sharing', str(result))

    @unittest.skipIf(np is None, 'NumPy not installed')
    def test_numpy_views_and_numpy_integer_indexes(self):
        grid, position = np.zeros((3, 4)), np.int64(2)
        values = [5, 6, 7]
        inspector = LiveInspector(inspect.currentframe())
        self.assertEqual(inspector('debugger_inspect', {'path': 'grid.shape'})['items'][1]['value'], 4)
        self.assertEqual(inspector('debugger_inspect', {'path': 'grid.dtype'})['value'], 'float64')
        self.assertEqual(inspector('debugger_inspect', {'path': 'grid.size'})['value'], 12)
        self.assertEqual(inspector('debugger_inspect', {'path': 'values[position]'})['value'], 7)
        self.assertEqual(inspector('debugger_inspect', {'path': 'len(grid)'})['value'], 3)

    @unittest.skipIf(pd is None or np is None, 'pandas and NumPy not installed')
    def test_pandas_column_row_and_head_reads_are_positional_and_filtered(self):
        class Sub(pd.DataFrame):
            @property
            def _constructor(self):
                raise AssertionError('subclass hook executed')

        frame = pd.DataFrame({'a': [1, 2, 3], 'b': [4, 5, 6], 'api_token': ['x', 'y', 'z']})
        sub, column = Sub({'a': [1]}), 'b'
        inspector = LiveInspector(inspect.currentframe())

        def read(path):
            return inspector('debugger_inspect', {'path': path})

        self.assertEqual([item['values'] for item in read('frame["a"]')['items']], [1, 2, 3])
        self.assertEqual([item['values'] for item in read('frame[column]')['items']], [4, 5, 6])
        self.assertEqual(read('frame[["a","b"]]')['shape'], [3, 2])
        self.assertEqual(read('frame.iloc[0:2]')['shape'], [2, 3])
        self.assertEqual(read('frame.head(2)')['shape'], [2, 3])
        self.assertEqual(read('frame.tail()')['shape'], [3, 3])
        self.assertEqual(read('len(frame)')['value'], 3)
        self.assertEqual(read('frame.shape')['items'][0]['value'], 3)
        self.assertEqual(read('frame.columns')['items'][2]['value'], '<redacted>')
        for path in ('frame["api_token"]', 'frame[["a","api_token"]]', 'frame["missing"]', 'frame.loc[0]', 'frame.head(5000)',
                     'frame.sum()', 'frame.iloc[[0, 1]]', 'sub["a"]', 'len(sub)', 'sub.head()', 'sub.shape'):
            with self.subTest(path=path):
                self.assertIn('error', read(path))
        series = frame['a']
        self.assertEqual(read('series[1]')['value'], 2)
        self.assertEqual(read('series.dtype')['value'], 'int64')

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
