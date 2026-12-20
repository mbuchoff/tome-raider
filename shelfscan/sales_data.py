"""Load the sale roles and catalogue pinned by a version."""
from functools import lru_cache
import json
import os
from pathlib import Path

from . import sale_files, version
from .sale_prices import DATA, SalePrices


@lru_cache(maxsize=3)
def _sales_data(store, rows_json, title_supplementary, cache):
    rows = json.loads(rows_json)
    paths = {row['name']: sale_files.fetch(store, row, cache, DATA) for row in rows}
    sales = [paths[row['name']] for row in rows if row['kind'] in sale_files.SALES]
    supplementary = [row['name'] for row in rows if row['kind'] == 'supplementary']
    catalogue = next(paths[row['name']] for row in rows if row['kind'] == 'catalogue')
    return SalePrices(price_files=sales, supplementary=supplementary, title_supplementary=title_supplementary,
                     catalogue=json.loads(catalogue.read_text()))


def sales_data_cache():
    return Path(os.environ.get('SHELFSCAN_HOME', 'var'), 'sales-data')


def open_sales_data(store, entry=None, cache=None):
    entry = entry or version.current()
    rows = sale_files.read(store, version.sales_data_id(entry))
    return _sales_data(store, json.dumps(rows, sort_keys=True), entry.get('title_supplementary', True),
                      str(cache or sales_data_cache()))
