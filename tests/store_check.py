"""Verify conditional writes and listings using generated content."""
import os
from pathlib import Path
import secrets
import tempfile
import unittest
from unittest.mock import patch

from shelfscan.store import BlobStore, Conflict, LocalStore, NotFound
from tests import emulator


class StoreTests(unittest.TestCase):
    def test_condition_on_write_and_table_properties(self):
        Path('var').mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory(dir='var') as root:
            if os.getenv('SHELFSCAN_TEST_AZURITE') == '1':
                store = emulator.store()
                if not store.container.exists():
                    store.container.create_container()
            else:
                store = LocalStore(Path(root) / 'store')
            store.tables.create()
            key = 'example/' + secrets.token_hex(6) + '.json'
            store.put_json(key, {'made_up': True}, if_none_match=True)
            row, etag = store.get_json(key)
            self.assertEqual(row, {'made_up': True})
            with self.assertRaises(Conflict):
                store.put_json(key, row, if_none_match=True)
            store.put_json(key, {'made_up': False}, if_match=etag)
            with self.assertRaises(Conflict):
                store.put_json(key, row, if_match=etag)
            self.assertIn(key, store.list('example/'))
            store.delete(key)
            with self.assertRaises(NotFound):
                store.get_json(key)

    def test_emulator_flag_rejects_nonlocal_connection_before_opening_a_store(self):
        with patch.dict(os.environ, {'SHELFSCAN_TEST_AZURITE': '1',
                                    'AZURE_STORAGE_CONNECTION_STRING': 'AccountName=fixture;AccountKey=sample',
                                    'AZURITE_ACCOUNTS': 'fixture:sample'}):
            with patch.object(emulator, 'open_store') as opened:
                with self.assertRaises(ValueError):
                    emulator.store()
                opened.assert_not_called()

    @unittest.skipUnless(os.getenv('SHELFSCAN_TEST_AZURITE') == '1', 'requires Azurite')
    def test_another_container_cannot_use_bound_tables(self):
        primary = emulator.store()
        primary.tables.create()
        key = secrets.token_hex(6)
        primary.tables.put('captures', 'isolation', key, {'saved': True})
        other = BlobStore(os.environ['AZURE_STORAGE_CONNECTION_STRING'], f'isolation-{key}')
        other.container.create_container()
        try:
            with self.assertRaises(Conflict):
                other.tables.create()
            with self.assertRaises(Conflict):
                other.tables.delete('captures', 'isolation', key)
            self.assertEqual(primary.tables.get('captures', 'isolation', key), {'saved': True})
        finally:
            other.container.delete_container()
            primary.tables.delete('captures', 'isolation', key)


if __name__ == '__main__':
    unittest.main()
