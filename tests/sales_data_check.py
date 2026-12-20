"""Exercise the Sales data copy and its deployment verification."""
import hashlib
import json
from pathlib import Path
import re
import subprocess
from tempfile import TemporaryDirectory
import unittest

from shelfscan import flowchart, version
from shelfscan.store import Conflict, LocalStore
from shelfscan.tables import LEGACY_SALES_TABLE
from tools import migrate_sales_data


class SalesDataChecks(unittest.TestCase):
    def test_v6_1_keeps_the_v6_detailed_flowchart(self):
        previous = version.entry('specialty-genres-always')
        current = version.entry('sales-data-storage')
        before = flowchart.read(flowchart.presentation(previous)['flowchart'])
        after = flowchart.read(flowchart.presentation(current)['flowchart'])
        self.assertEqual(before, after)

    def test_the_repository_allows_legacy_sales_data_names_only_in_the_documented_compatibility_allowlist(self):
        root = Path(version.HERE)
        allow_file = Path(__file__).with_name('sales_data_names.json')
        allowances = json.loads(allow_file.read_text())
        names = (
            r'reference[\s_-]+sets?', r'refsets', r'refdata', r'reference/',
            r'open_reference', r'reference_cache', r'shelfscan/reference\.py',
        )
        pattern = re.compile('|'.join(names), re.IGNORECASE)
        listed = subprocess.check_output(
            ['git', '-C', root, 'ls-files', '--cached', '--others', '--exclude-standard', '-z'], text=True,
        )
        for name in filter(None, listed.split('\0')):
            path = root / name
            if not path.is_file() or path in (allow_file, Path(__file__).resolve()):
                continue
            try:
                content = path.read_text()
            except UnicodeDecodeError:
                continue
            for match in pattern.finditer(name + '\n' + content):
                self.assertIn(match[0].lower(), allowances.get(name, []), name)

    def test_migrate_sales_data_can_repeat_and_verify_the_copy_after_the_legacy_sales_data_table_is_removed(self):
        with TemporaryDirectory() as folder:
            store = LocalStore(Path(folder, 'store'))
            store.tables.put(LEGACY_SALES_TABLE, 'fixture', 'sales.csv', {'order': 0, 'kind': 'sales', 'sha256': hashlib.sha256(b'fixture').hexdigest()})
            store.put_bytes('reference/sales.csv', b'fixture')
            first = migrate_sales_data.copy(store)
            self.assertEqual(migrate_sales_data.copy(store), first)
            self.assertEqual(first['rows']['count'], 1)
            self.assertEqual(first['files']['count'], 1)
            store.tables.delete(LEGACY_SALES_TABLE, 'fixture', 'sales.csv')
            store.tables.put('salesdata', 'later-set', 'different.csv', {'order': 0, 'kind': 'sales', 'sha256': hashlib.sha256(b'fixture').hexdigest()})
            self.assertEqual(migrate_sales_data.verify(store), first)

            store.tables.put('salesdata', 'fixture', 'extra.csv', {'order': 1, 'kind': 'sales'})
            with self.assertRaisesRegex(Conflict, 'membership'):
                migrate_sales_data.verify(store)
            store.tables.put(LEGACY_SALES_TABLE, 'fixture', 'sales.csv',
                             {'order': 0, 'kind': 'sales', 'sha256': hashlib.sha256(b'fixture').hexdigest()})
            with self.assertRaisesRegex(Conflict, 'membership'):
                migrate_sales_data.copy(store)
            store.tables.delete('salesdata', 'fixture', 'extra.csv')

            store.delete('sales-data/sales.csv')
            store.put_bytes('sales-data/other.csv', b'fixture')
            with self.assertRaises(Conflict):
                migrate_sales_data.verify(store)

    def test_migration_retry_refuses_a_missing_source_set_or_changed_source_file_and_preserves_the_receipt(self):
        with TemporaryDirectory() as folder:
            store = LocalStore(Path(folder, 'store'))
            for name in ('first', 'second'):
                store.tables.put(LEGACY_SALES_TABLE, name, 'sales.csv', {'order': 0, 'sha256': hashlib.sha256(b'original').hexdigest()})
            source = migrate_sales_data.SOURCE + 'sales.csv'
            store.put_bytes(source, b'original')
            report = migrate_sales_data.copy(store)
            receipt = store.get_json(migrate_sales_data.RECEIPT)
            store.tables.delete(LEGACY_SALES_TABLE, 'second', 'sales.csv')
            with self.assertRaisesRegex(Conflict, 'inventory'):
                migrate_sales_data.copy(store)
            store.tables.put(LEGACY_SALES_TABLE, 'second', 'sales.csv', {'order': 0, 'sha256': hashlib.sha256(b'original').hexdigest()})
            store.put_bytes(source, b'changed')
            with self.assertRaisesRegex(Conflict, 'content'):
                migrate_sales_data.copy(store)
            self.assertEqual(store.get_json(migrate_sales_data.RECEIPT), receipt)
            self.assertEqual(migrate_sales_data.verify(store), report)

    def test_the_first_sales_data_copy_refuses_a_missing_source_file_or_bytes_that_differ_from_its_pin(self):
        with TemporaryDirectory() as folder:
            store = LocalStore(Path(folder, 'store'))
            checksum = hashlib.sha256(b'expected').hexdigest()
            store.put_bytes(migrate_sales_data.SOURCE + 'unrelated.json', b'{}')
            store.tables.put(LEGACY_SALES_TABLE, 'fixture', 'sales.csv', {'order': 0, 'sha256': checksum})
            with self.assertRaisesRegex(Conflict, 'missing file'):
                migrate_sales_data.copy(store)
            store.put_bytes(migrate_sales_data.SOURCE + 'sales.csv', b'changed')
            with self.assertRaisesRegex(Conflict, 'pinned checksum'):
                migrate_sales_data.copy(store)
            self.assertFalse(store.exists(migrate_sales_data.RECEIPT))
            self.assertFalse(store.exists('sales-data/sales.csv'))
            store.put_bytes(migrate_sales_data.SOURCE + 'sales.csv', b'expected')
            self.assertEqual(migrate_sales_data.copy(store), migrate_sales_data.verify(store))

    def test_migrate_sales_data_refuses_a_same_name_destination_file_with_different_bytes(self):
        with TemporaryDirectory() as folder:
            store = LocalStore(Path(folder, 'store'))
            store.tables.put(LEGACY_SALES_TABLE, 'fixture', 'sales.csv',
                             {'order': 0, 'kind': 'sales', 'sha256': hashlib.sha256(b'expected').hexdigest()})
            store.put_bytes('reference/sales.csv', b'expected')
            store.put_bytes('sales-data/sales.csv', b'different')
            with self.assertRaises(Conflict):
                migrate_sales_data.copy(store)
            self.assertFalse(store.exists(migrate_sales_data.RECEIPT))
            self.assertEqual(store.get_bytes('sales-data/sales.csv'), b'different')


if __name__ == '__main__':
    unittest.main()
