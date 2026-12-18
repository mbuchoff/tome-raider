"""Run a scan from the command line and write a static results page.

The photos become a capture with one run in a folder store under --out (out/store), as the app would keep them; results.json
and report.html are also written straight into --out.

usage: ANTHROPIC_API_KEY=... python cli.py PHOTO [PHOTO...] --category rare --out DIR [--overrides "3=signed"] [--minimum 75]
       --reference-store STORE [--note "..."] [--no-second-read] [--cap 2.00] [--cache DIR]"""
import argparse, json, os
import jinja2
from shelfscan import pipeline, repo, version
from shelfscan import compare, refsets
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
ap.add_argument('--reference-store', required=True, help='Local store containing the current version’s pinned reference set')
ap.add_argument('--cache', default=os.path.join(HERE, 'var', 'cache'))
a = ap.parse_args()

os.makedirs(a.out, exist_ok=True)
store = LocalStore(os.path.join(a.out, 'store'))
reference_store = open_store(a.reference_store)
entry = version.current()
version.inputs(reference_store, entry, verify_bytes=True)
reference_id = entry['reference']
reference_rows = refsets.read(reference_store, reference_id)
try:
    existing = refsets.read(store, reference_id)
except NotFound:
    existing = None
if existing is not None and existing != reference_rows:
    ap.error('Output already contains a different reference set')
for row in reference_rows:
    key = f"reference/{row['name']}"
    data = reference_store.get_bytes(key)
    if store.exists(key) and store.get_bytes(key) != data:
        ap.error(f"Output already contains different bytes for {row['name']}")
for row in reference_rows:
    key = f"reference/{row['name']}"
    if not store.exists(key):
        store.put_bytes(key, reference_store.get_bytes(key), if_none_match=True)
if existing is None:
    store.tables.create_partition('refsets', reference_id, {
        row['name']: {key: value for key, value in row.items() if key != 'name'} for row in reference_rows
    })
settings = dict(category=a.category, overrides={str(k): v for k, v in pipeline.parse_overrides(a.overrides).items()},
                publishers={str(k): v for k, v in pipeline.parse_publishers(a.overrides).items()} or None,
                minimum=a.minimum, note=a.note, second_read=not a.no_second_read)
capture = repo.create_capture(store, [(os.path.basename(p), open(p, 'rb').read()) for p in a.photos], settings)
cid = capture['id']
run = repo.start_run(store, cid, a.cap)
run = pipeline.run_stored(store, cid, run['id'], Claude(a.cache), os.path.join(a.out, 'work'), archive_store=reference_store)
results = repo.load_results(store, cid, run['id']) or {'photos': [], 'cost': run.get('cost'), 'seconds': None}
json.dump(results, open(os.path.join(a.out, 'results.json'), 'w'), indent=1, default=str)

env = jinja2.Environment(loader=jinja2.FileSystemLoader(os.path.join(HERE, 'templates')), autoescape=True)
env.globals.update(ordinal=lambda n: f"{int(n)}{'th' if 10 <= int(n) % 100 <= 20 else {1: 'st', 2: 'nd', 3: 'rd'}.get(int(n) % 10, 'th')}", categories=CATEGORIES, photos_read=repo.photos_read, run_photos=repo.run_photos)
labels = compare.label_map(reference_store, [*repo.all_runs(reference_store), run])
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
