"""Verify pinned catalogue and sales file behavior with made-up sales."""
import hashlib
import os
from pathlib import Path
import tempfile
import unittest

from shelfscan import sale_files
from shelfscan.sale_prices import DATA
from shelfscan.sales_data import open_sales_data
from shelfscan.store import Conflict, LocalStore


class ReferenceChecks(unittest.TestCase):
    def test_renaming_a_supplementary_sales_file_keeps_the_same_title_and_author_sales(self):
        Path('var').mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory(dir='var') as root:
            root = Path(root)
            store = LocalStore(root / 'store')
            base = b'Title,Sold Price,Sale Date\nWest Gate Tower Ivy Hill first edition,900,2025-02-01\n'
            more = b'Title,Sold Price,Sale Date\nWest Gate Tower Ivy Hill first edition,4000,2025-02-03\n'
            store.put_bytes('sales-data/sales.csv', base)
            store.put_bytes('sales-data/supplemental-fixture.csv', more)
            store.put_bytes('sales-data/renamed.csv', more)
            store.put_json('sales-data/catalogue.json', {'works': [{'work': 'Invented Stories', 'author': 'Ivy Hill', 'kind': 'story'}]})
            def files(name):
                return [('sales.csv', 'sales'), (name, 'supplementary'), ('catalogue.json', 'catalogue')]
            for key, name in [('old', 'supplemental-fixture.csv'), ('new', 'renamed.csv')]:
                sale_files.write(store, key, files(name), root / 'cache', data_dir=DATA)
                ref = open_sales_data(store, {'sales_data': key}, root / 'cache')
                self.assertEqual([sale['price'] for sale in ref.author_sales('Ivy Hill')], [900.0])
                self.assertEqual(sorted(sale['price'] for sale in ref.comps('Ivy Hill', 'West Gate Tower')[0]), [900.0, 4000.0])
                self.assertEqual(ref.collections.catalog()[0]['kind'], 'story')
            with self.assertRaises(Conflict):
                sale_files.write(store, 'old', files('renamed.csv'), root / 'cache', data_dir=DATA)

    def test_a_sales_file_that_differs_from_the_pin_is_replaced_in_the_cache_and_refused_in_the_store(self):
        Path('var').mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory(dir='var') as root:
            root = Path(root)
            store = LocalStore(root / 'store')
            expected = b'made-up bytes'
            digest = hashlib.sha256(expected).hexdigest()
            row = {'name': 'inventory.csv', 'sha256': digest}
            cache = root / 'cache'
            bad = cache / digest / 'inventory.csv'
            bad.parent.mkdir(parents=True)
            bad.write_bytes(b'mismatched')
            store.put_bytes('sales-data/inventory.csv', expected)
            self.assertEqual(sale_files.fetch(store, row, cache, DATA).read_bytes(), expected)
            store.put_bytes('sales-data/inventory.csv', b'mismatched')
            bad.write_bytes(b'mismatched')
            with self.assertRaises(ValueError):
                sale_files.fetch(store, row, cache, DATA)


if __name__ == '__main__':
    unittest.main()
