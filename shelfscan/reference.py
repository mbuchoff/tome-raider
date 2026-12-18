"""Load the sale roles and catalogue pinned by a version."""
from functools import lru_cache
import json
import os
from pathlib import Path

from . import refsets, version
from .refdata import DATA, Reference


@lru_cache(maxsize=3)
def _reference(store, rows_json, title_supplementary, cache):
    rows = json.loads(rows_json)
    paths = {row['name']: refsets.fetch(store, row, cache, DATA) for row in rows}
    sales = [paths[row['name']] for row in rows if row['kind'] in refsets.SALES]
    supplementary = [row['name'] for row in rows if row['kind'] == 'supplementary']
    catalogue = next(paths[row['name']] for row in rows if row['kind'] == 'catalogue')
    return Reference(price_files=sales, supplementary=supplementary, title_supplementary=title_supplementary,
                     catalogue=json.loads(catalogue.read_text()))


def reference_cache():
    return Path(os.environ.get('SHELFSCAN_HOME', 'var'), 'reference')


def open_reference(store, entry=None, cache=None):
    entry = entry or version.current()
    rows = refsets.read(store, entry['reference'])
    return _reference(store, json.dumps(rows, sort_keys=True), entry.get('title_supplementary', True),
                      str(cache or reference_cache()))
