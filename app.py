"""Tome Raider (proof of concept): a small web app that takes shelf photos and returns the books worth pulling.

A capture is the photos and settings as uploaded; each run is one pass of the pipeline over a capture, recording the code
flowchart version it ran on, so an old capture can be run again after the rules change (see DESIGN.md).

Settings (environment variables):
  ANTHROPIC_API_KEY      required
  ANTHROPIC_ADMIN_KEY    optional; an Admin API key, read-only use: the account's spending, for the "credit left" figure
  SHELFSCAN_PASSCODE     required; the one passcode that signs people in
  SHELFSCAN_SECRET       signs the session cookie; set it so sign-ins survive restarts
  SHELFSCAN_HOME         the app's own disk: saved responses, the spend ledger, the credit balance, working folders and any
                         old jobs to migrate (default ./var; /home/shelfscan on Azure)
  AZURE_STORAGE_CONNECTION_STRING, SHELFSCAN_CONTAINER   where captures, runs and marks are kept (else ./var/store)
  SHELFSCAN_PHOTO_CAP    Claude spending cap per photo in $ (default 2.00); a run's cap is this times its photos
  SHELFSCAN_DAILY_CAP    Claude spending cap per UTC day in $ (default 10.00)
"""
import datetime, hmac, math, mimetypes, os, queue, secrets, shutil, threading, time
from flask import Flask, Response, abort, redirect, render_template, request, session, url_for
from werkzeug.utils import secure_filename
from shelfscan import anthologies_web, books, conversations_web, credit, images, live, pipeline, repo, reread, runs_web, version
from shelfscan import index as capture_index
from shelfscan.claude import Claude
from shelfscan.rules import CATEGORIES
from shelfscan.store import CONSOLIDATION, Conflict, MIGRATING, NotFound, open_store, rollout_owner

HOME = os.environ.get('SHELFSCAN_HOME') or os.path.join(os.path.dirname(os.path.abspath(__file__)), 'var')
JOBS, CACHE, WORK = os.path.join(HOME, 'jobs'), os.path.join(HOME, 'cache'), os.path.join(HOME, 'work')
THUMBS = os.path.join(HOME, 'thumbs')          # small copies of the photos, made when first asked for: they can be made again
THUMB_SIZES = {'sm': 240, 'md': 720, 'lg': 1440}           # the longer side in px: the scan page's list, the capture's gallery
PHOTO_CAP = float(os.environ.get('SHELFSCAN_PHOTO_CAP', '2.00'))
DAILY_CAP = float(os.environ.get('SHELFSCAN_DAILY_CAP', '10.00'))
reread._validate_caps(DAILY_CAP, PHOTO_CAP)
ADMIN_KEY = os.environ.get('ANTHROPIC_ADMIN_KEY', '').strip()
DESCRIPTIONS = {'thrift': 'under $10 a book', 'cheap': '$10–$30 a book', 'rare': '$30–$100 a book', 'extreme': '$100 and up', 'signed': 'signed copies'}
os.makedirs(HOME, exist_ok=True)
store = open_store() if os.environ.get('AZURE_STORAGE_CONNECTION_STRING') else open_store(os.path.join(HOME, 'store'))

app = Flask(__name__)
app.secret_key = os.environ.get('SHELFSCAN_SECRET') or secrets.token_hex(32)
app.config.update(MAX_CONTENT_LENGTH=150 * 1024 * 1024, SESSION_COOKIE_HTTPONLY=True, SESSION_COOKIE_SAMESITE='Lax',
                  SESSION_COOKIE_SECURE=os.environ.get('SHELFSCAN_INSECURE_COOKIE') != '1', PERMANENT_SESSION_LIFETIME=datetime.timedelta(days=30))

work = queue.Queue()                    # (capture id, run id)
failures, failures_lock = {}, threading.Lock()
ready = threading.Event()


def ordinal(n):
    n = int(n)
    return f"{n}{'th' if 10 <= n % 100 <= 20 else {1: 'st', 2: 'nd', 3: 'rd'}.get(n % 10, 'th')}"


app.jinja_env.globals.update(ordinal=ordinal, categories=CATEGORIES, photos_read=repo.photos_read, run_photos=repo.run_photos)


def queue_run(cid, settings=None, runs=None):
    """Queue work with the settings captured by the submitting request."""
    if runs is None:
        runs = repo.list_runs(store, cid)
    run = repo.start_run(store, cid, PHOTO_CAP, settings=settings, reread=any(r['status'] == 'done' for r in runs))
    work.put((cid, run['id']))
    return run['id']


app.config.update(STORE=store, SCAN_HOME=HOME, DAILY_CAP=DAILY_CAP, PHOTO_CAP=PHOTO_CAP,
                  QUEUE_REREAD=lambda partition: work.put((None, partition)))
app.register_blueprint(runs_web.bp)
app.register_blueprint(anthologies_web.bp)
app.register_blueprint(conversations_web.bp)
# Build the local token client once at startup so the first live request can use it.
live.client()


def recent_captures(n=25):
    """The newest captures' summaries, from the index (rebuilt from the store if it's missing or out of date)."""
    entries = capture_index.read(store).get('captures') or []
    return entries[:n]


def spent_today():
    midnight = datetime.datetime.now(datetime.timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0)
    return credit.ledger_spent(HOME, midnight)


def run_shop_work(cid, rid, claude):
    guard = claude.before_charge or (lambda: None)
    with store.mutate() as write:
        guard()
        run = repo.load_run(store, cid, rid)
        if run['status'] not in (*repo.WAITING, 'blocked'):
            return
        try:
            exhausted = credit.strict_daily_spend(HOME) >= DAILY_CAP
        except ValueError:
            write()
            repo.save_run(store, dict(run, status='deferred', progress='Waiting for the spending ledger'))
            return
        if not run.get('started'):
            if exhausted:
                write()
                repo.save_run(store, dict(run, status='deferred', progress='Waiting for the next UTC daily budget'))
                return
            write()
            repo.save_run(store, dict(run, status='running', started=repo.now_iso('microseconds')))
    pipeline.run_stored(store, cid, rid, claude, WORK)


def recover_work():
    """Read durable work when the queue is empty, including after a lost queue item."""
    try:
        maintenance = store.get_json(MIGRATING)[0]
    except NotFound:
        maintenance = None
    if store.exists(CONSOLIDATION):
        raise Conflict('Capture consolidation is awaiting recovery')
    if rollout_owner(store, maintenance):
        return
    if maintenance is not None:
        raise Conflict('The staged store is awaiting activation')
    waiting = [run for run in reversed(repo.all_runs(store)) if run['status'] in (*repo.WAITING, 'blocked') and not run.get('paid_job')]
    try:
        budget_available = credit.strict_daily_spend(HOME) < DAILY_CAP
        ledger_readable = True
    except ValueError:
        budget_available = False
        ledger_readable = False
    repaired_inputs = False
    if any(run['status'] == 'blocked' for run in waiting):
        try:
            version.inputs(store, version.current(), verify_bytes=True)
            repaired_inputs = True
        except (NotFound, ValueError):
            pass
    for run in waiting:
        if run['status'] == 'blocked' and not repaired_inputs:
            continue
        if run['status'] != 'deferred' or budget_available or (ledger_readable and run.get('started')):
            work.put((run['capture_id'], run['id']))
    for partition in reread.partitions(store, state='running'):
        if not partition.startswith('rerun:candidate:'):
            work.put((None, partition))


def worker():
    while True:
        try:
            recover_work()
            ready.set()
        except Exception as exc:
            ready.clear()
            print('work recovery failed:', exc, flush=True)
            time.sleep(5)
            continue
        while True:
            try:
                cid, rid = work.get(timeout=10)
            except queue.Empty:
                break
            try:
                with store.mutate(scope='shop-worker') as ownership:
                    claude = Claude(CACHE, ledger=os.path.join(HOME, 'spend.jsonl'), before_charge=ownership)
                    if cid is None:
                        reread.work(store, rid, HOME, DAILY_CAP, PHOTO_CAP, claude, WORK)
                    else:
                        run_shop_work(cid, rid, claude)
            except Exception as exc:
                ready.clear()
                print('run', cid, rid, 'failed:', exc, flush=True)
            finally:
                work.task_done()


def start():
    os.makedirs(WORK, exist_ok=True)
    threading.Thread(target=worker, daemon=True).start()


def capture_or_404(cid):
    if not repo.valid_id(cid): abort(404)
    try: return repo.load_capture(store, cid)
    except NotFound: abort(404)


def stream(data, name, max_age=86400):
    return Response(data, mimetype=mimetypes.guess_type(name)[0] or 'application/octet-stream',
                    headers={'Cache-Control': f'private, max-age={max_age}'})


@app.before_request
def require_sign_in():
    if request.endpoint in ('login', 'health', 'static'): return None
    if not session.get('ok'): return redirect(url_for('login'))


@app.route('/login', methods=['GET', 'POST'])
def login():
    error = None
    if request.method == 'POST':
        ip = request.headers.get('X-Forwarded-For', request.remote_addr or '').split(',')[0].strip()
        with failures_lock:
            recent = [t for t in failures.get(ip, []) if t > time.time() - 600]
            failures[ip] = recent
        passcode = os.environ.get('SHELFSCAN_PASSCODE', '')
        if len(recent) >= 10: error = 'Too many attempts. Try again in a few minutes.'
        elif passcode and hmac.compare_digest(request.form.get('passcode', '').encode(), passcode.encode()):
            session.permanent, session['ok'] = True, True
            return redirect(url_for('index'))
        else:
            with failures_lock: failures.setdefault(ip, []).append(time.time())
            error = 'That passcode is not right.'
    return render_template('login.html', error=error)


@app.errorhandler(Conflict)
def storage_conflict(exc):
    return {'error': str(exc)}, 409


@app.route('/healthz')
def health():
    revision = (version.baseline() or {}).get('sha', '')
    expected = request.args.get('version')
    live_stopping = request.args.get('live') == 'off' and os.environ.get('SHELFSCAN_WEB_PUBSUB') != 'off'
    if live_stopping or (expected is not None and (expected != revision or not ready.is_set())):
        return 'starting', 503
    return 'ok', 200, {'X-Shelfscan-Commit': revision}


@app.route('/')
def index(credit_error=None, error=None):
    return render_template('index.html', captures=recent_captures(),
                           version_labels={v['id']: v['label'] for v in runs_web.versions(store)}, descriptions=DESCRIPTIONS, photo_cap=PHOTO_CAP, daily_cap=DAILY_CAP,
                           spent_today=spent_today(), credit=credit.remaining(HOME, ADMIN_KEY), credit_error=credit_error, error=error)



@app.route('/walkthrough')
@app.route('/walkthrough/marks')
def walkthrough():
    return redirect(url_for('runs.page'), code=301)


@app.route('/credit', methods=['POST'])
def set_credit():
    """Records the Anthropic balance shown in the Console; spending from then on is subtracted from it."""
    try:
        balance = float(request.form.get('balance', ''))
        if not 0 <= balance <= 100000: raise ValueError
    except ValueError:
        return index('Enter the balance in dollars, for example 37.50.'), 400
    try: credit.set_balance(HOME, ADMIN_KEY, balance, note=request.form.get('note', ''))
    except Exception as e: return index(f"The balance wasn't saved, because the account's spending couldn't be read: {e}"), 502
    return redirect(url_for('index'))


@app.route('/captures', methods=['POST'])
def create_capture():
    files = [f for f in request.files.getlist('photos') if f and f.filename][:10]
    if not files: return redirect(url_for('index'))
    category = request.form.get('category', 'cheap')
    if category not in CATEGORIES: abort(400)
    try:
        minimum = float(request.form['minimum']) if request.form.get('minimum') else None
        if minimum is not None and not math.isfinite(minimum):
            raise ValueError('The minimum must be finite.')
        raw = request.form.get('overrides')
        publishers = {str(k): v for k, v in pipeline.parse_publishers(raw).items()}
        settings = dict(category=category, overrides={str(k): v for k, v in pipeline.parse_overrides(raw).items()},
                        publishers=publishers or None, minimum=max(1.0, minimum) if minimum is not None else None,
                        note=request.form.get('note', '')[:300], second_read=request.form.get('second_read') == '1')
        repo.encode({'settings': settings}, ('settings',))
    except ValueError as exc:
        return index(error=str(exc)), 400
    try:
        version.validate_logic()
    except ValueError as exc:
        return index(error=str(exc)), 503
    photos = [(secure_filename(f.filename), f.read()) for f in files]
    prints = repo.fingerprint([data for _, data in photos])
    with store.mutate():
        cid = repo.find_capture(store, prints)
        runs = repo.list_runs(store, cid) if cid else []
        if cid:
            current = version.current()['id']
            same = repo.reusable_run(runs, current, settings)
            if same and same.get('inputs'):
                try:
                    if version.inputs(store, version.current()) != same['inputs']:
                        same = None
                except (NotFound, ValueError):
                    same = None
            if same:
                repo.update_settings(store, cid, settings)
                return redirect(url_for('capture_page', cid=cid, run=same['id']))
        if spent_today() >= DAILY_CAP:
            return index(error=f"Today's ${DAILY_CAP:.2f} limit is used up."), 429
        if cid:
            repo.update_settings(store, cid, settings)
        else:
            cid = repo.create_capture(store, photos, settings)['id']
        rid = queue_run(cid, settings=settings, runs=runs)
    return redirect(url_for('capture_page', cid=cid, run=rid))


def merged_into(cid):
    """The capture a merged capture's id now points to, or None."""
    return repo.valid_id(cid) and repo.resolve_alias(store, cid)


def chosen_run(cid):
    """(runs, run, results): the capture's runs, newest first, the one ?run= names (else the newest), and its results once
    it has finished (else None). An unknown ?run= is not found."""
    runs = repo.list_runs(store, cid)
    rid = request.args.get('run')
    run = next((r for r in runs if r['id'] == rid), None) if rid else (runs[0] if runs else None)
    if rid and not run: abort(404)
    results = repo.load_results(store, cid, run['id']) if run and run['status'] not in ('queued', 'running') else None
    return runs, run, results


@app.route('/captures/<cid>')
def capture_page(cid):
    to = merged_into(cid)
    if to: return redirect(url_for('capture_page', cid=to, **request.args), 301)
    capture = capture_or_404(cid)
    if len(capture['photos']) == 1: return redirect(url_for('image_page', cid=cid, n=1, **request.args))     # its image page has it all
    runs, run, results = chosen_run(cid)
    photo_results = {photo['file']: photo for photo in (results or {}).get('photos', [])}
    return render_template('capture.html', capture=capture, runs=runs, run=run, results=results,
                           photo_results=photo_results, **run_parts(cid, runs, run))


def run_parts(cid, runs, run):
    """What the runs section (_runs.html) needs besides the runs, and the page's refresh while any run is under way."""
    from shelfscan import sale_files
    present = {v['id']: v['label'] for v in runs_web.versions(store)}
    entry = next((v for v in version.entries() if run and v['id'] == run.get('version')), None)
    try:
        sales = sale_files.read(store, version.sales_data_id(entry)) if entry else []
    except NotFound:
        sales = []
    return dict(version_labels=present, current_version=version.current()['id'], sales_rows=sales,
                busy=any(r['status'] in ('queued', 'running') for r in runs), new_run_url=url_for('new_run', cid=cid),
                run_arg={'run': run['id']} if run and request.args.get('run') else {},
                results_url=run and url_for('run_results', cid=cid, rid=run['id']), credit=credit.remaining(HOME, ADMIN_KEY))


@app.route('/captures/<cid>/images/<int:n>')
def image_page(cid, n):
    """One photo of a capture (n from 1, as in the marks' keys) with what a run found on it: the newest run, or ?run=."""
    to = merged_into(cid)
    if to: return redirect(url_for('image_page', cid=to, n=n, **request.args), 301)
    capture = capture_or_404(cid)
    if not 1 <= n <= len(capture['photos']): abort(404)
    runs, run, results = chosen_run(cid)
    ph = next((p for p in (results or {}).get('photos', []) if p['file'] == capture['photos'][n - 1]['file']), None)
    records = books.placement_records(store, cid) if ph else {}
    mapped, _ = books.placed(store, run, records) if ph else ({}, set())
    by_scan = {sid: book for book, sid in mapped.items()}
    spines = [
        dict(scan, feedback=records.get((cid, by_scan.get(scan['id'])), {}))
        for scan in books.scans(store, run) if scan['photo'] == n
    ] if ph else []
    # a capture of one image has no capture page: this page carries its runs too
    parts = run_parts(cid, runs, run)
    return render_template('image.html', capture=capture, n=n, photo=capture['photos'][n - 1], runs=runs, run=run, results=results, ph=ph,
                           single=len(capture['photos']) == 1, **parts,
                           file_url=lambda name: url_for('run_file', cid=cid, rid=run['id'], name=name),
                           spines=spines)


@app.route('/captures/<cid>/runs', methods=['POST'])
def new_run(cid):
    capture_or_404(cid)
    if spent_today() >= DAILY_CAP: abort(429)
    with store.mutate():
        rid = queue_run(cid)
    return redirect(url_for('capture_page', cid=cid, run=rid))


@app.route('/captures/<cid>/runs/<rid>/files/<name>')
def run_file(cid, rid, name):
    if not (repo.valid_id(cid) and repo.valid_id(rid)): abort(404)
    name = secure_filename(name)
    try: return stream(repo.get_run_file(store, cid, rid, name), name)
    except NotFound: abort(404)


@app.route('/captures/<cid>/runs/<rid>/results.json')
def run_results(cid, rid):
    if not (repo.valid_id(cid) and repo.valid_id(rid)): abort(404)
    try: return stream(store.get_bytes(repo.results_key(cid, rid)), 'results.json', max_age=0)
    except NotFound: abort(404)


@app.route('/captures/<cid>/photos/<name>')
def capture_photo(cid, name):
    if not repo.valid_id(cid): abort(404)
    name = secure_filename(name)
    try: return stream(repo.get_photo(store, cid, name), name)
    except NotFound: abort(404)


@app.route('/captures/<cid>/thumbs/<size>/<name>')
def photo_thumb(cid, size, name):
    """A small JPEG of an uploaded photo (size: a THUMB_SIZES key), made the first time it's asked for and then kept on the
    app's disk. A photo Pillow can't read has none."""
    if not repo.valid_id(cid) or size not in THUMB_SIZES: abort(404)
    name = secure_filename(name)
    path = os.path.join(THUMBS, cid, f'{size}-{name}.jpg')
    if not os.path.exists(path):
        try: data = images.thumbnail(repo.get_photo(store, cid, name), THUMB_SIZES[size])
        except (NotFound, OSError): abort(404)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        tmp = f'{path}.{secrets.token_hex(4)}.tmp'
        with open(tmp, 'wb') as f: f.write(data)
        os.replace(tmp, path)
    with open(path, 'rb') as f: return stream(f.read(), path, max_age=7 * 86400)


@app.route('/jobs/<cid>')
@app.route('/jobs/<cid>/<path:rest>')
def old_job(cid, rest=None):
    """Links from before captures: a job became a capture with the same id."""
    return redirect(url_for('capture_page', cid=cid), 301)


start()
