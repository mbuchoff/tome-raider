"""Runs one job: every photo through shelf finding, reading, the rules and the result images.

A job is a folder holding job.json (the request and its status), the uploaded photos, and after a run results.json plus images.
run_stored() runs a stored capture this way in a temporary folder and saves the run's results and images to the store."""
import concurrent.futures as cf, datetime, json, os, re, tempfile, threading, time, traceback
from functools import partial
from . import anthologies, catalogs, decision_log, edition_check, flowchart, images, notes, reader, repo, rules, scan_note, version
from .claude import Budget, CapReached, Claude
from .reference import open_reference
from .store import NotFound

UNREADABLE_COLOR = '#ffb000'


def load_job(job_dir):
    return json.load(open(os.path.join(job_dir, 'job.json')))


def save_job(job_dir, job):
    tmp = os.path.join(job_dir, f'job.json.{os.getpid()}.{threading.get_ident()}.tmp')
    json.dump(job, open(tmp, 'w'), indent=1)
    os.replace(tmp, os.path.join(job_dir, 'job.json'))


def _shelf_range(first, last):
    start, stop = int(first), int(last or first)
    if stop - start >= 2000 or start > 99999 or stop > 99999:
        raise ValueError('Shelf overrides are too large')
    return range(start, stop + 1)


def parse_overrides(text):
    """'3=signed, 1-2 rare' -> {3: 'signed', 1: 'rare', 2: 'rare'}"""
    out = {}
    for a, b, cat in re.findall(r'(\d+)\s*(?:-\s*(\d+))?\s*[=:]?\s*(thrift|cheap|rare|extreme|signed)', (text or '').lower()):
        for s in _shelf_range(a, b): out[s] = cat
    return out


def parse_publishers(text):
    """The shelves the same field says hold one publisher's books, among those whose sales value only their own copies
    (Easton Press, Franklin Library, the specialty publishers): '4=Easton Press, 5-6 franklin' -> {4: 'Easton Press', 5:
    'Franklin Library', 6: 'Franklin Library'}."""
    out = {}
    for a, b, what in re.findall(r'(\d+)\s*(?:-\s*(\d+))?\s*[=:]?\s*([^,;\d]+)', text or ''):
        house = rules.special_house(re.sub(r'\bfranklin\b(?!\s+(?:library|mint))', 'Franklin Library', what, flags=re.I))
        if house:
            for s in _shelf_range(a, b): out[s] = house
    return out


def publisher_hints(p, bands, books):
    """Sets book['publisher_hint'] for the books on a shelf the user's setting, or else a sign on the shelf, gives a publisher
    (the rules use it when the spine names none). The scan's note can name one too (scan_note), over a sign's."""
    setting = {int(s): h for s, h in (p.get('publishers') or {}).items()}
    sign = {x['shelf']: x['sign'] for x in bands if rules.special_house(x.get('sign'))}
    for b in books:
        if setting.get(b['shelf']): b['publisher_hint'] = {'publisher': setting[b['shelf']], 'from': 'the shelf setting'}
        elif b['shelf'] in sign: b['publisher_hint'] = {'publisher': rules.special_house(sign[b['shelf']]), 'from': f"the shelf's sign (\"{sign[b['shelf']]}\")"}


def run(job_dir, claude, now=time.time, on_progress=None, *, ref, sale_photo=lambda sale: None):
    """on_progress(job): called after each change of status or progress, as job.json is saved."""
    def save(job):
        save_job(job_dir, job)
        if on_progress: on_progress(job)

    job = load_job(job_dir)
    job.update(status='running', started=datetime.datetime.now(datetime.timezone.utc).isoformat(timespec='seconds'), error=None)
    save(job)
    t0 = now()
    budget = Budget(job.get('cap', 2.0), fresh_since=job.get('fresh_since'))
    parts = [budget.part() for _ in job['photos']]       # one per photo, in order, so the cost says what each photo cost
    results = {'photos': []}
    lock = threading.Lock()
    status = {}                                         # photo number -> what it's doing, for the progress line

    def progress(k, msg):
        with lock:
            status[k] = msg
            n = len(job['photos'])
            job['progress'] = '; '.join((f'photo {i}: ' if n > 1 else '') + status[i] for i in sorted(status))
            job['cost'] = budget.summary()
            save(job)

    def settings(p):
        overrides = {int(s): c for s, c in (p.get('overrides') or {}).items()}
        def shelf_category(s): return overrides.get(s, p['category'])
        def minimum_for(cat): return p.get('minimum') or ref.rules['minimum_value'][cat]
        return shelf_category, minimum_for

    def read_one(k, p):
        budget = parts[k - 1]                           # this photo's calls spend through its part of the job's budget
        progress(k, 'finding shelves')
        im = images.load(os.path.join(job_dir, p['file']))
        shelf_category, _ = settings(p)
        def wants_second(s): return bool(p.get('second_read')) and shelf_category(s) in ('rare', 'extreme', 'signed')
        def note(s): return reader.STICKER_NOTE if shelf_category(s) in rules.CHECK_ORDER else ''
        bands, books = decision_log.call(reader.read_photo, claude, im, budget, wants_second,
                                         progress=lambda d, n, msg=None: progress(k, msg or f'read {d} of {n} crops'),
                                         note=note, timeline=logs[k])
        return im, bands, books

    def one_photo(k, p, im, bands, books, note_applied):
        budget = parts[k - 1]
        shelf_category, minimum_for = settings(p)
        # a book with no author whose title found no sales is looked up in free catalogs; an author found there is used
        # like one read on the spine
        decision_log.record_note(logs[k], p, note_applied)
        progress(k, 'looking up authors')
        try: decision_log.call(catalogs.add_authors, books, ref, timeline=logs[k])
        except Exception as e:                  # the lookups are extra; keep the results
            print(f'photo {k}: no author lookups ({type(e).__name__}: {e})', flush=True)
        wants = []          # leatherbound copies with no publisher on the spine, to compare with their title's sale photos
        pulls, leads, not_pulled, skipped = decision_log.call(
                rules.evaluate, books, shelf_category, ref, minimum_for, wants, timeline=logs[k], phase='initial')
        # paperbacks whose titles sell as hardcovers, up close: a hardcover without its dust jacket is easily read as a
        # paperback at shelf scale, and a paperback is skipped before any check below could see it
        bindings = rules.binding_candidates(books, shelf_category, ref, minimum_for)
        if decision_log.after(bindings, decision_log.binding_queue, logs[k]):
            progress(k, 'looking again at the bindings of paperbacks that sell as hardcovers')
            if decision_log.after(decision_log.call(reader.check_bindings, claude, im, bindings, budget, timeline=logs[k]),
                                  decision_log.group_answer, logs[k], 'binding_rerun?'):
                wants = []
                pulls, leads, not_pulled, skipped = decision_log.call(
                rules.evaluate, books, shelf_category, ref, minimum_for, wants, timeline=logs[k], phase='binding')
        # the feet of the candidates' spines, up close: book-club logos and reprint imprints there are easy to miss at shelf scale
        progress(k, 'checking the feet of the candidate spines')
        if decision_log.after(
                decision_log.call(reader.check_feet, claude, im, decision_log.after(
                    [c['book'] for x in pulls + leads for c in [x] + x['copies']], decision_log.candidates, logs[k], 'candidate?'),
                    budget, timeline=logs[k]), decision_log.group_answer, logs[k], 'feet_rerun?'):
            wants = []
            pulls, leads, not_pulled, skipped = decision_log.call(
                rules.evaluate, books, shelf_category, ref, minimum_for, wants, timeline=logs[k], phase='foot')
        # which edition each of those is, from the sale photos: it's valued only from the sales that match
        if decision_log.after(wants, decision_log.edition_queue, logs[k]):
            progress(k, 'comparing leather spines with sale photos')
            if decision_log.after(edition_check.run(claude, im, wants, budget, sale_photo),
                                  decision_log.edition_results, logs[k], wants):
                pulls, leads, not_pulled, skipped = decision_log.call(
                    rules.evaluate, books, shelf_category, ref, minimum_for, timeline=logs[k], phase='edition')
        # when each candidate copy was printed, from its whole spine, so it's valued from sales of its own years
        progress(k, 'dating the candidate copies')
        try: dated = decision_log.call(reader.date_copies, claude, im,
                                       [c['book'] for x in pulls + leads for c in [x] + x['copies']], budget, timeline=logs[k])
        except Exception as e:                  # the dates are extra; keep the results
            dated = 0
            print(f'photo {k}: no dates ({type(e).__name__}: {e})', flush=True)
        if decision_log.after(dated, decision_log.group_answer, logs[k], 'dates_rerun?'):
            pulls, leads, not_pulled, skipped = decision_log.call(
                rules.evaluate, books, shelf_category, ref, minimum_for, timeline=logs[k], phase='dates')
        progress(k, 'writing notes on the candidates')
        try: written = decision_log.call(notes.add_notes, claude, pulls + leads, budget, timeline=logs[k])
        except Exception as e:                  # the notes are extra; keep the results
            written = 0
            print(f'photo {k}: no notes ({type(e).__name__}: {e})', flush=True)
        # what the notes found (the author, who a book is about, the copy's publisher, a collection) can change a decision
        if decision_log.after(written or any(ref.collections.kind(x['book'])[0] for x in pulls + leads),
                              decision_log.group_answer, logs[k], 'notes_rerun?'):
            pulls, leads, not_pulled, skipped = decision_log.call(
                rules.evaluate, books, shelf_category, ref, minimum_for, timeline=logs[k], phase='notes')
        # pulls and leads valued from first-edition sales: their spines against those sales' photos, for a line on the card
        # when one looks like another edition (or like the first); the values stay as they are
        decision_log.record_first_candidates(logs[k], pulls + leads)
        if any(c['assessment'].get('on_firsts') and 'first_photos' not in c['book'] for x in pulls + leads for c in [x] + x['copies']):
            firsts = []
            pulls, leads, not_pulled, skipped = rules.evaluate(books, shelf_category, ref, minimum_for, firsts=firsts)
            progress(k, 'comparing spines with first-edition photos')
            if firsts and edition_check.run(claude, im, firsts, budget, sale_photo, how=edition_check.compare_first):
                pulls, leads, not_pulled, skipped = rules.evaluate(books, shelf_category, ref, minimum_for)
        decision_log.record_first_results(logs[k])
        stem = f'photo{k}'
        # spines nothing could be read from get a '?' box, drawn first so the numbered boxes sit on top
        unread = [b for b in books if rules.unreadable(b)]
        boxes = [('?', b['x0'], b['y0'], b['x1'], b['y1'], UNREADABLE_COLOR, 2) for b in unread]
        boxes += [(x['n'], c['book']['x0'], c['book']['y0'], c['book']['x1'], c['book']['y1'], color, 3)
                  for xs, color in ((leads, '#1e5be0'), (pulls, '#e01e1e')) for x in xs for c in [x] + x['copies']]
        open(os.path.join(job_dir, f'{stem}_annotated.jpg'), 'wb').write(images.annotate(im, boxes))
        for x in pulls + leads:
            for j, c in enumerate([x] + x['copies']):
                b = c['book']
                pad = (b['x1'] - b['x0']) * 0.6 + 20
                crop = im.crop((max(0, b['x0'] - pad), b['y0'], min(im.size[0], b['x1'] + pad), b['y1']))
                crop.thumbnail((360, 260) if j == 0 else (180, 130))
                c['thumb'] = f"{stem}_pull{x['n']}" + (f'_{j}' if j else '') + '.jpg'
                open(os.path.join(job_dir, c['thumb']), 'wb').write(images.jpeg(crop, 85))
        progress(k, 'done')
        shelves = sorted({b['shelf'] for b in bands})
        signs = {x['shelf']: x['sign'] for x in bands if x.get('sign')}      # a sign on the shelf, as read
        return dict(
            name=p.get('name') or p['file'], file=p['file'], note=p.get('note', ''), category=p['category'],
            shelves=[{'shelf': s, 'category': shelf_category(s), 'minimum': minimum_for(shelf_category(s)), 'check_order': shelf_category(s) in rules.CHECK_ORDER,
                      'books': sum(1 for b in books if b['shelf'] == s), 'unreadable': sum(1 for b in unread if b['shelf'] == s),
                      **({'sign': signs[s]} if s in signs else {})}
                     for s in shelves],
            annotated=f'{stem}_annotated.jpg', books=len(books), unreadable=len(unread), pulls=pulls, leads=leads, not_pulled=not_pulled, skipped=skipped,
            decision_visits=decision_log.export(logs[k]),
            second_read=bool(p.get('second_read')), readings=books,       # every reading, so the rules can be replayed for free
            **({'note_applied': note_applied} if note_applied else {}))

    # photos run side by side (each already reads four crops at a time), so a three-photo scan takes about as long as one;
    # a photo that fails or hits the cap doesn't lose the others' results. Every photo is read before any is assessed, since
    # the scan's note can name a section on any of them (scan_note); its call counts toward the scan, not a photo.
    photos = list(enumerate(job['photos'], 1))
    logs = decision_log.photos(photos)
    with cf.ThreadPoolExecutor(min(3, len(photos))) as ex:
        reads = {k: ex.submit(read_one, k, p) for k, p in photos}
    read = {k: f.result() for k, f in reads.items() if not f.exception()}
    for k, p in photos:
        if k in read:
            publisher_hints(p, read[k][1], read[k][2])
            decision_log.record_publishers(logs[k], read[k][2])
    applied = {}
    noted = [(k, p.get('name') or p['file'], p.get('note'), read[k][2]) for k, p in photos if k in read and (p.get('note') or '').strip()]
    if noted:
        for k, *_ in noted: progress(k, 'applying the note')
        try: applied = scan_note.apply(claude, noted, budget)
        except Exception as e:                  # the note is extra; keep the results, and say it wasn't applied
            applied = {k: {'error': f'{type(e).__name__}: {e}'} for k, *_ in noted}
            print(f'note not applied ({type(e).__name__}: {e})', flush=True)
    with cf.ThreadPoolExecutor(min(3, len(photos))) as ex:
        futures = {k: ex.submit(one_photo, k, p, *read[k], applied.get(k)) for k, p in photos if k in read}
    final, error = 'done', None            # job.json keeps saying 'running' until every photo has finished
    for k, _ in photos:
        f = futures.get(k) or reads[k]          # a photo that failed in reading has its reading's error
        try:
            results['photos'].append(f.result())
        except CapReached as e:
            final, error = 'stopped', f'photo {k}: {e}'
        except Exception as e:
            if final != 'stopped': final, error = 'failed', f'photo {k}: {type(e).__name__}: {e}'
            traceback.print_exception(e)
    results['cost'] = budget.summary()
    results['seconds'] = round(now() - t0, 1)
    tmp = os.path.join(job_dir, f'results.json.{os.getpid()}.tmp')        # written whole or not at all
    json.dump(results, open(tmp, 'w'), indent=1, default=str)
    os.replace(tmp, os.path.join(job_dir, 'results.json'))
    job['status'], job['error'] = final, error
    job['cost'], job['progress'] = budget.summary(), ''
    job['finished'] = datetime.datetime.now(datetime.timezone.utc).isoformat(timespec='seconds')
    save(job)
    return job, results


def read_capture(store, capture, run_, claude, work_root, write_file, write_json, on_progress=None, *, archive_store=None):
    """Read every photo with one settings snapshot and publish the results and images together."""
    entry = version.current()
    os.makedirs(work_root, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=f"{capture['id']}-", dir=work_root) as directory:
        for photo in capture['photos']:
            with open(os.path.join(directory, photo['file']), 'wb') as target:
                target.write(repo.get_photo(store, capture['id'], photo['file']))
        fresh = datetime.datetime.fromisoformat(run_['created']).timestamp() if run_.get('reread') else None
        save_job(directory, dict(id=capture['id'], created=capture['created'], status='queued',
                                 cap=run_.get('cap') or 2.0, photos=repo.run_photos(capture, run_), fresh_since=fresh))
        reference_set = open_reference(store, entry)
        job, results = run(directory, claude, on_progress=on_progress, ref=reference_set,
                           sale_photo=partial(edition_check.sale_photo, archive_store or store))
        uploads = {p['file'] for p in capture['photos']} | {'job.json', 'results.json'}
        for name in sorted(os.listdir(directory)):
            if name not in uploads and not name.endswith('.tmp'):
                with open(os.path.join(directory, name), 'rb') as source:
                    write_file(name, source.read())
        paths = flowchart.freeze(capture['photos'], results, entry['flowchart'], collections=reference_set.collections)
        write_json('paths.json', paths)
        write_json('results.json', results)
        return dict(status=job['status'], error=job.get('error'), progress='', cost=job.get('cost'),
                    started=job.get('started'), finished=job.get('finished'), **repo.run_counts(results))


def run_stored(store, cid, rid, claude, work_root, *, archive_store=None):
    """Mirror progress to the Run row and update its final status after all artifacts are present."""
    capture, run_ = repo.load_capture(store, cid), repo.load_run(store, cid, rid)
    entry = version.current()
    guard = getattr(claude, 'before_charge', None) or (lambda: None)

    def save_run():
        with store.mutate() as write:
            guard()
            write()
            repo.save_run(store, run_)

    try:
        effective = version.inputs(store, entry, verify_bytes=True)
    except (NotFound, ValueError) as exc:
        run_.update(status='blocked', progress='', error=str(exc))
        save_run()
        return run_
    run_.update(version=entry['id'], inputs=effective, commit=(version.baseline() or {}).get('sha'))
    save_run()
    last = 0.0

    def mirror(job):
        nonlocal last
        if job['status'] == 'running' and time.time() - last >= 2:
            last = time.time()
            run_.update({k: job.get(k) for k in ('status', 'started', 'progress', 'cost', 'error')})
            save_run()

    def save_artifact(name, data):
        guard()
        store.put_json(f'{prefix}/{name}', data)

    def save_file(name, data):
        guard()
        repo.put_run_file(store, cid, rid, name, data)

    try:
        prefix = f'captures/{cid}/runs/{rid}'
        run_.update(read_capture(store, capture, run_, claude, work_root,
                                 save_file, save_artifact, mirror, archive_store=archive_store))
    except Exception as e:
        run_.update(status='failed', error=f'{type(e).__name__}: {e}', progress='', finished=repo.now_iso())
        traceback.print_exception(e)
    save_run()
    return run_
