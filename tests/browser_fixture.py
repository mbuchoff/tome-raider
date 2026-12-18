"""Generated shelf images and a paid-reader substitute for Azurite browser checks."""
from io import BytesIO
import json
import os
from pathlib import Path
import sys
import time

from PIL import Image
from werkzeug.serving import make_server

from shelfscan import flowchart, repo, version


SPINE = {'title': 'Glass Meridian', 'author': 'Ivy Hill', 'shelf': 1, 'x0': 51, 'y0': 15, 'x1': 75, 'y1': 140,
         'pos': 1, 'of': 1, 'format': 'hardcover', 'look': 'modern', 'legibility': 'clear', 'confidence': .99}


def shelf_picture(tone, rotated=False):
    with BytesIO() as data:
        image = Image.new('RGB', (240, 160), tone)
        exif = image.getexif()
        if rotated:
            exif[274] = 6
        image.save(data, 'JPEG', exif=exif)
        return data.getvalue()


def seed_run(store, tone, *, rotated=False, count=1, old=False, entry=None, readings=None, pulls=(), capture=None):
    jpg = shelf_picture(tone, rotated)
    if capture is None:
        photos = [('fixture.jpg' if i == 0 else 'second fixture.jpg', jpg) for i in range(count)]
        capture = repo.create_capture(store, photos, {'category': 'rare'})
    readings = [dict(reading) for reading in readings or [SPINE]]
    cid = capture['id']
    run = repo.start_run(store, cid, 2)
    entry = entry or (version.entries()[-2] if old else version.current())
    result = {'photos': [
        {'file': photo['file'], 'readings': readings, 'books': len(readings), 'unreadable': 0,
         'shelves': [], 'pulls': list(pulls), 'leads': [], 'not_pulled': [], 'skipped': {'no signal': 1},
         'annotated': f'photo{i}_annotated.jpg'}
        for i, photo in enumerate(capture['photos'], 1)
    ]}
    paths = flowchart.freeze(capture['photos'], result, entry['flowchart'])
    store.put_json(repo.results_key(cid, run['id']), result)
    store.put_json(repo.paths_key(cid, run['id']), paths)
    for photo in result['photos']:
        repo.put_run_file(store, cid, run['id'], photo['annotated'], jpg)
    run.update(version=entry['id'], status='done', finished=repo.now_iso('microseconds'), **repo.run_counts(result))
    repo.save_run(store, run)
    return run


def add_fixture_versions():
    """Append made-up versions named by SHELFSCAN_FIXTURE_VERSIONS after the released ones."""
    extra = json.loads(os.environ.get('SHELFSCAN_FIXTURE_VERSIONS') or '[]')
    if extra:
        released = version.entries
        version.entries = lambda: [*released(), *extra]


def read_shelf(claude, image, budget, second_read, progress=None, note=None):
    cost = .25
    budget.reserve(cost)
    budget.settle(cost, {'cost': cost, 'usage': {'input_tokens': 100, 'output_tokens': 50}})
    with claude.ledger_lock, open(claude.ledger, 'a') as ledger:
        ledger.write(json.dumps({'at': time.time(), 'cost': cost}) + '\n')
    return [{'shelf': 1, 'y0': 0, 'y1': image.height}], [dict(SPINE)]


def refuse_provider(*_args, **_kwargs):
    raise AssertionError('A browser fixture attempted a provider call')


def main():
    from shelfscan import claude, reader

    reader.read_photo = read_shelf
    add_fixture_versions()
    claude.Claude.ask = refuse_provider
    from app import app

    server = make_server('127.0.0.1', 0, app, threaded=True)
    Path(sys.argv[1]).write_text(str(server.server_port))
    server.serve_forever()


if __name__ == '__main__':
    main()
