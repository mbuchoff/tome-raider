"""Verify conditional writes and listings using generated content."""
import os
from pathlib import Path
import secrets
import tempfile
import unittest

from shelfscan.store import Conflict, LocalStore, NotFound, open_store


class StoreTests(unittest.TestCase):
    def test_condition_on_write_and_table_properties(self):
        Path('var').mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory(dir='var') as root:
            if os.getenv('SHELFSCAN_TEST_AZURITE') == '1':
                store = open_store()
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


if __name__ == '__main__':
    unittest.main()
