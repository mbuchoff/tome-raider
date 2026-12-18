"""Verify conditional writes and listings using generated content."""
from contextlib import contextmanager
import os
from pathlib import Path
import secrets
import tempfile
import unittest
from unittest.mock import patch

from shelfscan.store import BlobStore, Conflict, LocalStore, NotFound
from shelfscan.tables import encode
from tests import emulator


class StoreTests(unittest.TestCase):
    @contextmanager
    def paired_stores(self):
        Path('var').mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory(dir='var') as root:
            if os.getenv('SHELFSCAN_TEST_AZURITE') == '1':
                store = emulator.store()
                if not store.container.exists():
                    store.container.create_container()
                other = emulator.store()
            else:
                store = LocalStore(Path(root) / 'store')
                other = LocalStore(store.root)
            store.tables.create()
            yield store, other

    def test_a_blob_rejects_duplicate_creation_and_stale_updates_then_can_be_listed_and_deleted(self):
        with self.paired_stores() as (store, _):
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

    def test_replacing_a_mark_saves_should_not_pull_and_refuses_updates_and_deletes_using_the_old_revision(self):
        with self.paired_stores() as (first, second):
            key = secrets.token_hex(6)
            first.tables.put('marks', 'etag-check', key, {'should_pull': True, 'note': 'Look again'}, create=True)
            _, stale = first.tables.read('marks', 'etag-check', key)
            _, current = second.tables.read('marks', 'etag-check', key)
            replacement = encode({'should_pull': False, 'note': None})
            try:
                second.tables.put('marks', 'etag-check', key, replacement, match=current)
                with self.assertRaises(Conflict):
                    first.tables.put('marks', 'etag-check', key, {'should_pull': True}, match=stale)
                with self.assertRaises(Conflict):
                    first.tables.delete('marks', 'etag-check', key, match=stale)
                saved, latest = first.tables.read('marks', 'etag-check', key)
                self.assertEqual(saved, {'should_pull': False})
                first.tables.delete('marks', 'etag-check', key, match=latest)
                with self.assertRaises(NotFound):
                    second.tables.get('marks', 'etag-check', key)
            finally:
                first.tables.delete('marks', 'etag-check', key)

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
