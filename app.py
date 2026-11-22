"""Tome Raider (proof of concept): a small web app that takes shelf photos and returns the books worth pulling.

A capture is the photos and settings as uploaded; each run is one pass of the pipeline over a capture, recording the code
version (baseline) it ran on, so an old capture can be run again after the rules change (see DESIGN.md).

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
  SHELFSCAN_PRICE_FILES  comma-separated price files, if not the ones in data/"""
import datetime, hmac, mimetypes, os, queue, re, secrets, shutil, threading, time
from flask import Flask, Response, abort, redirect, render_template, request, session, url_for
from werkzeug.utils import secure_filename
from shelfscan import anthologies_web, credit, images, marks, marks_web, pipeline, repo, version
from shelfscan import index as capture_index
from shelfscan.claude import Claude
from shelfscan.rules import CATEGORIES
from shelfscan.store import NotFound, open_store

HOME = os.environ.get('SHELFSCAN_HOME') or os.path.join(os.path.dirname(os.path.abspath(__file__)), 'var')
JOBS, CACHE, WORK = os.path.join(HOME, 'jobs'), os.path.join(HOME, 'cache'), os.path.join(HOME, 'work')
THUMBS = os.path.join(HOME, 'thumbs')          # small copies of the photos, made when first asked for: they can be made again
THUMB_SIZES = {'sm': 240, 'md': 720}           # the longer side in px: the scan page's list, the capture's gallery
PHOTO_CAP = float(os.environ.get('SHELFSCAN_PHOTO_CAP', '2.00'))
DAILY_CAP = float(os.environ.get('SHELFSCAN_DAILY_CAP', '10.00'))
ADMIN_KEY = os.environ.get('ANTHROPIC_ADMIN_KEY', '').strip()
DESCRIPTIONS = {'thrift': 'under $10 a book', 'cheap': '$10–$30 a book', 'rare': '$30–$100 a book', 'extreme': '$100 and up', 'signed': 'signed copies'}
os.makedirs(HOME, exist_ok=True)
store = open_store(os.path.join(HOME, 'store'))

app = Flask(__name__)
app.secret_key = os.environ.get('SHELFSCAN_SECRET') or secrets.token_hex(32)
app.config.update(MAX_CONTENT_LENGTH=150 * 1024 * 1024, SESSION_COOKIE_HTTPONLY=True, SESSION_COOKIE_SAMESITE='Lax',
                  SESSION_COOKIE_SECURE=os.environ.get('SHELFSCAN_INSECURE_COOKIE') != '1', PERMANENT_SESSION_LIFETIME=datetime.timedelta(days=30))

work = queue.Queue()                    # (capture id, run id)
failures, failures_lock = {}, threading.Lock()


def ordinal(n):
    n = int(n)
    return f"{n}{'th' if 10 <= n % 100 <= 20 else {1: 'st', 2: 'nd', 3: 'rd'}.get(n % 10, 'th')}"


app.jinja_env.globals.update(ordinal=ordinal, categories=CATEGORIES, commit_time=version.commit_time, photos_read=repo.photos_read, is_current_baseline=version.is_current)


def queue_run(cid, again=False):
    """Starts a run of the capture on the current baseline and returns its id. Once the capture has a finished run, every
    run reads its photos again. Unless again (the Run button), a capture that already has a run on this baseline with the
    same settings (not failed or stopped) gets that one back instead: uploading the same photos twice doesn't pay twice."""
    if not again:
        same = repo.matching_run(store, cid, version.baseline())
        if same: return same['id']
    run = repo.start_run(store, cid, PHOTO_CAP, reread=any(r['status'] == 'done' for r in repo.list_runs(store, cid)))
    work.put((cid, run['id']))
    return run['id']


app.config['START_RUN'] = queue_run
app.config['STORE'] = store
app.register_blueprint(marks_web.bp)
app.register_blueprint(anthologies_web.bp)


def recent_captures(n=25):
    """The newest captures' summaries, from the index (rebuilt from the store if it's missing or out of date)."""
    entries = capture_index.read(store).get('captures') or []
    if (not entries or any('runs' not in e or 'images' not in e for e in entries)) and repo.capture_ids(store):      # or from before run counts or thumbnails
        capture_index.rebuild(store)
        entries = capture_index.read(store).get('captures') or []
    return entries[:n]


def spent_today():
    midnight = datetime.datetime.now(datetime.timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0)
    return credit.ledger_spent(HOME, midnight)


def worker():
    claude = Claude(CACHE, ledger=os.path.join(HOME, 'spend.jsonl'))
    while True:
        cid, rid = work.get()
        try: pipeline.run_stored(store, cid, rid, claude, WORK)
        except Exception as e:                 # keep the worker alive whatever happens to one run
            print('run', cid, rid, 'failed:', e, flush=True)


def boot():
    """Copies old job folders into the store (once), requeues interrupted runs, then works the queue. Runs in the background,
    so the app answers at once while a first migration uploads the old scans."""
    if os.path.isdir(JOBS):
        try:
            from tools import migrate_jobs
            migrate_jobs.migrate(JOBS, store, log=lambda m: print(m, flush=True))
        except (ImportError, NotImplementedError) as e: print('old jobs not migrated:', e, flush=True)
    pending = []                                       # resume work interrupted by a restart; saved responses aren't paid twice
    for cid in repo.capture_ids(store):
        for run in repo.list_runs(store, cid):
            if run['status'] in ('queued', 'running'): pending.append((run['created'], cid, run['id']))
    for _, cid, rid in sorted(pending): work.put((cid, rid))
    worker()


def start():
    shutil.rmtree(WORK, ignore_errors=True)            # working folders left by a restart; their runs start again in boot()
    threading.Thread(target=boot, daemon=True).start()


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


@app.route('/healthz')
def health():
    return 'ok'


@app.route('/')
def index(credit_error=None, error=None):
    return render_template('index.html', captures=recent_captures(), descriptions=DESCRIPTIONS, photo_cap=PHOTO_CAP, daily_cap=DAILY_CAP,
                           spent_today=spent_today(), credit=credit.remaining(HOME, ADMIN_KEY), credit_error=credit_error, error=error)



WALKTHROUGH_DATA = ('data/runs-real.js', 'data/photos-real.js', 'data/marks-real.js')     # private: gitignored, deployed
SCRIPT_SRC = re.compile(r'<script src="([^"]+)"></script>')
CLOSE_SCRIPT = re.compile(r'</(script)', re.I)       # inside an inlined script it would end the element: any case
_walkthrough = {}


def walkthrough_page(folder):
    """The walkthrough as one page: folder/walk.html with each <script src> inlined (as the build's build_page.py does),
    built once per folder; None when one of its private data files is missing."""
    if folder not in _walkthrough:
        if not all(os.path.isfile(os.path.join(folder, f)) for f in WALKTHROUGH_DATA): return None
        root = os.path.realpath(folder)
        def script(m):
            path = os.path.realpath(os.path.join(root, m.group(1)))
            if not path.startswith(root + os.sep): raise ValueError(f'script outside the walkthrough folder: {m.group(1)}')
            return '<script>\n' + CLOSE_SCRIPT.sub(r'<\\/\1', open(path, encoding='utf-8').read()) + '\n</script>'
        page = open(os.path.join(root, 'walk.html'), encoding='utf-8').read()
        _walkthrough[folder] = SCRIPT_SRC.sub(script, page).encode('utf-8')
    return _walkthrough[folder]


@app.route('/walkthrough')
def walkthrough():
    """A static page that walks one book of a stored run through each paid step and each check that can drop it, and lets
    you mark each book "should pull" / "should not pull", with tags and a note. Its runs and photos are a snapshot (27 runs
    as of 13 Nov 2026, so new runs don't appear on it) whose decisions are today's rules re-applied to each run's stored
    readings, with the run's own decision shown as "at the time". The page code is pages/walkthrough/; its real data
    (pages/walkthrough/data/*-real.js) is built outside the repository and deployed from the working tree. The marks are
    live: the page reads them from /marks/placed.json and saves them with POST /captures/<cid>/marks, into marks.json. Its
    starred runs are shared too: /walkthrough/stars.json and POST /walkthrough/stars (shelfscan/stars.py)."""
    page = walkthrough_page(app.config.get('WALKTHROUGH_DIR') or os.path.join(app.root_path, 'pages', 'walkthrough'))
    if page is None:
        return Response("The walkthrough's data isn't part of this deploy: pages/walkthrough/data/*-real.js are built outside "
                        "the repository (see README.md).\n", status=503, mimetype='text/plain', headers={'Cache-Control': 'no-store'})
    return stream(page, 'walkthrough.html', max_age=3600)


@app.route('/walkthrough/marks')
def walkthrough_marks():
    """Its old address."""
    return redirect('/walkthrough' + ('?' + request.query_string.decode() if request.query_string else ''))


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
    if spent_today() >= DAILY_CAP: return index(error=f"Today's ${DAILY_CAP:.2f} limit is used up."), 429
    files = [f for f in request.files.getlist('photos') if f and f.filename][:10]
    if not files: return redirect(url_for('index'))
    category = request.form.get('category', 'cheap')
    if category not in CATEGORIES: abort(400)
    try: minimum = max(1.0, float(request.form['minimum'])) if request.form.get('minimum') else None
    except ValueError: minimum = None
    publishers = {str(k): v for k, v in pipeline.parse_publishers(request.form.get('overrides')).items()}
    settings = dict(category=category, overrides={str(k): v for k, v in pipeline.parse_overrides(request.form.get('overrides')).items()},
                    publishers=publishers or None, minimum=minimum, note=request.form.get('note', '')[:300], second_read=request.form.get('second_read') == '1')
    photos = [(secure_filename(f.filename), f.read()) for f in files]
    cid = repo.find_capture(store, repo.fingerprint([data for _, data in photos]))
    if cid: repo.update_settings(store, cid, settings)          # the same photos again: a new run of that capture
    else: cid = repo.create_capture(store, photos, settings)['id']
    queue_run(cid)
    return redirect(url_for('capture_page', cid=cid))         # the page shows the newest run


def merged_into(cid):
    """The capture a merged capture's id now points to, or None."""
    return repo.valid_id(cid) and not store.exists(repo.capture_key(cid)) and repo.resolve_alias(store, cid)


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
    return render_template('capture.html', capture=capture, runs=runs, run=run, results=results, **run_parts(cid, runs, run),
                           marks=marks.for_run(store, cid, results) if results else {})


def run_parts(cid, runs, run):
    """What the runs section (_runs.html) needs besides the runs, and the page's refresh while any run is under way."""
    return dict(busy=any(r['status'] in ('queued', 'running') for r in runs), baseline=version.baseline(), new_run_url=url_for('new_run', cid=cid),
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
    ph = results['photos'][n - 1] if results and n <= len(results['photos']) else None
    # a capture of one image has no capture page: this page carries its runs too
    parts = run_parts(cid, runs, run) if len(capture['photos']) == 1 else dict(
        busy=bool(run) and run['status'] in ('queued', 'running'), run_arg={'run': run['id']} if run and request.args.get('run') else {})
    return render_template('image.html', capture=capture, n=n, photo=capture['photos'][n - 1], runs=runs, run=run, results=results, ph=ph,
                           single=len(capture['photos']) == 1, **parts,
                           file_url=lambda name: url_for('run_file', cid=cid, rid=run['id'], name=name),
                           marks=marks.for_run(store, cid, results) if ph else {}, marks_url=f'/captures/{cid}/marks')


@app.route('/captures/<cid>/runs', methods=['POST'])
def new_run(cid):
    capture_or_404(cid)
    if spent_today() >= DAILY_CAP: abort(429)
    return redirect(url_for('capture_page', cid=cid, run=queue_run(cid, again=True)))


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
