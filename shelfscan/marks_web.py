"""Routes for marks and scoring (see DESIGN.md), as a Flask blueprint the app registers: POST /captures/<cid>/marks sets
or clears a mark, /marks.json lists them, /marks/placed.json places them on given runs' books (for the walkthrough page), /eval scores runs against them and re-runs the marked captures.
The walkthrough's starred runs are here too: /walkthrough/stars.json lists them and POST /walkthrough/stars sets one.

The app sets app.config['STORE'] (the store) and app.config['START_RUN'] = function(cid) -> run id."""
import re
from flask import Blueprint, abort, current_app, redirect, render_template, request, url_for
from . import evaluate, marks, repo, stars
from .store import Conflict, NotFound, open_store

bp = Blueprint('marks', __name__)
RUN_ID = re.compile(r'^[0-9A-Za-z-]{1,40}$')
TAG = re.compile(r'^[a-z][a-z-]{0,23}$')
PLACED_RUNS = 60


def store():
    s = current_app.config.get('STORE')
    if s is None: s = current_app.config['STORE'] = open_store()
    return s


@bp.route('/captures/<cid>/marks', methods=['POST'])
def set_mark(cid):
    """JSON {run_id, key, verdict, note, tags, box}; verdict 'worth', 'not' or 'should', or '' to clear it (unanswered); note
    is optional text, '' to remove it; tags an optional list of what-went-wrong tags, [] to remove them. Leaving any of
    them out keeps it as it is. box [x0, x1, y0, y1], if given, must be the box of the run's book at that key: two
    stacked books can share a key, and only one of them can hold a mark (409 for the other)."""
    data = request.get_json(silent=True) or {}
    run_id, key = str(data.get('run_id') or ''), str(data.get('key') or '')[:80]
    verdict = (data.get('verdict') or '') if 'verdict' in data else marks.KEEP
    note = str(data.get('note') or '') if 'note' in data else marks.KEEP
    if not cid.isalnum() or not RUN_ID.match(run_id) or not key: abort(400)
    tags = data.get('tags') if 'tags' in data else marks.KEEP
    if verdict is not marks.KEEP and verdict not in ('',) + marks.VERDICTS: abort(400)
    if tags is not marks.KEEP and (not isinstance(tags, list) or len(tags) > 12 or not all(isinstance(t, str) and TAG.match(t) for t in tags)): abort(400)
    try: results = store().get_json(repo.results_key(cid, run_id))[0]
    except NotFound: abort(404)
    if data.get('box') is not None:
        b = next((x['book'] for x in marks.books(results) if x['key'] == key), None)
        if b is not None and list(data['box']) != [b['x0'], b['x1'], b.get('y0'), b.get('y1')]:
            return {'ok': False, 'error': 'another book shares this place; only that one can be marked'}, 409
    try: r = marks.set_mark(store(), cid, run_id, key, verdict, results, note=note, tags=tags)
    except KeyError: abort(404)
    except Conflict: abort(409)
    return {'ok': True, 'verdict': r['verdict'], 'note': r['note'], 'tags': r['tags'], 'id': r['id'], 'marked': r['marked']}


@bp.route('/marks/placed.json')
def placed_marks():
    """?run=<capture>/<run id> (repeated, up to PLACED_RUNS): {runs: {run id: {capture, books, marks}}} from marks.placed;
    a run that isn't stored is left out."""
    out = {}
    for spec in request.args.getlist('run')[:PLACED_RUNS]:
        cid, _, rid = spec.partition('/')
        if not cid.isalnum() or not RUN_ID.match(rid): abort(400)
        try: results = store().get_json(repo.results_key(cid, rid))[0]
        except NotFound: continue
        out[rid] = dict(capture=cid, **marks.placed(store(), cid, results))
    return {'runs': out}


@bp.route('/walkthrough/stars.json')
def walkthrough_stars():
    """{stars: {run id: {capture, at}}}: the walkthrough's starred runs, one set shared by everyone signed in."""
    return {'stars': stars.load(store())[0]}


@bp.route('/walkthrough/stars', methods=['POST'])
def star_run():
    """JSON {capture, run_id, starred}: stars (starred true) or unstars (false) a stored run. Answers {ok, stars}."""
    data = request.get_json(silent=True) or {}
    cid, run_id, starred = str(data.get('capture') or ''), str(data.get('run_id') or ''), data.get('starred')
    if not cid.isalnum() or not RUN_ID.match(run_id) or not isinstance(starred, bool): abort(400)
    if starred and not store().exists(repo.run_key(cid, run_id)): abort(404)
    try: s = stars.set_star(store(), cid, run_id, starred)
    except ValueError as e: return {'ok': False, 'error': str(e)}, 400
    except Conflict: abort(409)
    return {'ok': True, 'stars': s}


@bp.route('/marks.json')
@bp.route('/feedback.json')
def all_marks():
    """Every mark across all captures, for tuning the rules."""
    return {'marks': marks.all_marks(store())}


@bp.route('/eval')
def eval_page():
    return render_template('eval.html', summary=evaluate.summary(store()), can_rerun=bool(current_app.config.get('START_RUN')))


@bp.route('/eval/rerun', methods=['POST'])
def rerun_marked():
    """A new run, with the current baseline, of every capture that has marks."""
    start = current_app.config.get('START_RUN')
    if not start: abort(501)
    for cid in marks.capture_ids(store()):          # START_RUN skips captures that already have a run on the current baseline
        if marks.load(store(), cid)[0]: start(cid)
    return redirect(url_for('marks.eval_page'))
