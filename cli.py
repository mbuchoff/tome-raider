"""Run a scan from the command line and write a static results page.

The photos become a capture with one run in a folder store under --out (out/store), as the app would keep them; results.json
and report.html are also written straight into --out.

usage: ANTHROPIC_API_KEY=... python cli.py PHOTO [PHOTO...] --category rare --out DIR [--overrides "3=signed"] [--minimum 75]
       --sales-data-store STORE [--note "..."] [--no-second-read] [--cap 2.00] [--cache DIR]"""
import argparse, json, os
import jinja2
from shelfscan import pipeline, repo, version
from shelfscan import compare, sale_files
from shelfscan.store import NotFound, open_store
from shelfscan.claude import Claude
from shelfscan.rules import CATEGORIES
from shelfscan.store import LocalStore

HERE = os.path.dirname(os.path.abspath(__file__))

ap = argparse.ArgumentParser()
ap.add_argument('photos', nargs='+')
ap.add_argument('--category', required=True, choices=sorted(CATEGORIES))
ap.add_argument('--out', required=True)
ap.add_argument('--overrides', default='')
ap.add_argument('--minimum', type=float)
ap.add_argument('--note', default='')
ap.add_argument('--no-second-read', action='store_true')
ap.add_argument('--cap', type=float, default=2.00, help='spending cap per photo in $')
ap.add_argument('--sales-data-store', required=True, help='Local store containing the current version’s pinned sales data')
ap.add_argument('--cache', default=os.path.join(HERE, 'var', 'cache'))
a = ap.parse_args()

os.makedirs(a.out, exist_ok=True)
store = LocalStore(os.path.join(a.out, 'store'))
sales_data_store = open_store(a.sales_data_store)
entry = version.current()
version.inputs(sales_data_store, entry, verify_bytes=True)
sales_data_id = version.sales_data_id(entry)
sales_rows = sale_files.read(sales_data_store, sales_data_id)
try:
    existing = sale_files.read(store, sales_data_id)
except NotFound:
    existing = None
if existing is not None and existing != sales_rows:
    ap.error('Output already contains a different Sales data set')
for row in sales_rows:
    key = f"sales-data/{row['name']}"
    data = sales_data_store.get_bytes(key)
    if store.exists(key) and store.get_bytes(key) != data:
        ap.error(f"Output already contains different bytes for {row['name']}")
for row in sales_rows:
    key = f"sales-data/{row['name']}"
    if not store.exists(key):
        store.put_bytes(key, sales_data_store.get_bytes(key), if_none_match=True)
if existing is None:
    sale_files.register(store, sales_data_id, sales_rows)
settings = dict(category=a.category, overrides={str(k): v for k, v in pipeline.parse_overrides(a.overrides).items()},
                publishers={str(k): v for k, v in pipeline.parse_publishers(a.overrides).items()} or None,
                minimum=a.minimum, note=a.note, second_read=not a.no_second_read)
capture = repo.create_capture(store, [(os.path.basename(p), open(p, 'rb').read()) for p in a.photos], settings)
cid = capture['id']
run = repo.start_run(store, cid, a.cap)
run = pipeline.run_stored(store, cid, run['id'], Claude(a.cache), os.path.join(a.out, 'work'), archive_store=sales_data_store)
results = repo.load_results(store, cid, run['id']) or {'photos': [], 'cost': run.get('cost'), 'seconds': None}
json.dump(results, open(os.path.join(a.out, 'results.json'), 'w'), indent=1, default=str)

env = jinja2.Environment(loader=jinja2.FileSystemLoader(os.path.join(HERE, 'templates')), autoescape=True)
env.globals.update(ordinal=lambda n: f"{int(n)}{'th' if 10 <= int(n) % 100 <= 20 else {1: 'st', 2: 'nd', 3: 'rd'}.get(int(n) % 10, 'th')}", categories=CATEGORIES, photos_read=repo.photos_read, run_photos=repo.run_photos)
labels = compare.label_map(sales_data_store, [*repo.all_runs(sales_data_store), run])
html = env.get_template('report.html').render(capture=capture, run=run, results=results,
                                              version_label=labels[run['version']],
                                              photo_results={p['file']: p for p in results['photos']},
                                              file_url=lambda name: 'store/' + repo.run_file_key(cid, run['id'], name),
                                              photo_url=lambda name: 'store/' + repo.photo_key(cid, name))
open(os.path.join(a.out, 'report.html'), 'w').write(html)
print(json.dumps({'status': run['status'], 'error': run.get('error'), 'cost': results.get('cost'), 'seconds': results.get('seconds'),
                  'capture': cid, 'run': run['id'], 'version': run['version'],
                  'pulls': [[x['n'], x['label'], x['assessment']['value'], 1 + len(x['copies'])] for ph in results['photos'] for x in ph['pulls']],
                  'leads': [[x['n'], x['label'], 1 + len(x['copies'])] for ph in results['photos'] for x in ph.get('leads', [])]}, indent=1))
