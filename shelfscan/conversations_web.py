"""Authenticated SME conversation requests."""
from flask import Blueprint, current_app, render_template, request

from . import conversations, live, runs_web
from .store import NotFound

bp = Blueprint('conversations', __name__, template_folder=str(runs_web.PAGES))


def store():
    return current_app.config['STORE']


@bp.after_request
def no_cache(response):
    response.headers['Cache-Control'] = 'private, no-store'
    return response


@bp.errorhandler(NotFound)
def missing(exc):
    return {'error': 'The conversation or reference is unavailable.'}, 404


@bp.errorhandler(conversations.ReferenceUnavailable)
def unavailable_reference(exc):
    return {'error': str(exc)}, 404


@bp.errorhandler(ValueError)
def invalid(exc):
    return {'error': str(exc)}, 400


def body(required=None):
    data = request.get_json(silent=True)
    if not isinstance(data, dict) or (required is not None and set(data) != set(required)):
        raise ValueError('Invalid conversation request')
    return data


@bp.get('/conversations')
def page():
    return render_template('conversations/index.html', main_tab=request.path)


@bp.get('/live.json')
def live_url():
    return {'url': live.access_url()}


@bp.get('/conversations.json')
def rows():
    return {'conversations': conversations.list_rows(store())}


@bp.get('/conversations/<cid>.json')
def detail(cid):
    return conversations.detail(store(), cid)


@bp.post('/conversations')
def start():
    data = body(('title', 'text', 'references'))
    return {'id': conversations.start(store(), data['title'], data['text'], data['references'])}


@bp.post('/conversations/<cid>/messages')
def write(cid):
    return {'at': conversations.write(store(), cid, body(('text',))['text'])}


@bp.patch('/conversations/<cid>')
def change(cid):
    data = body()
    if len(data) != 1:
        raise ValueError('Choose one of title, status or seen')
    field, value = next(iter(data.items()))
    changed = conversations.change(store(), cid, field, value)
    if changed and field == 'seen':
        live.notify(cid)
    return {'ok': True}


def reference_change(cid, ref):
    return {'references': conversations.change_reference(store(), cid, ref, adding=request.method == 'PUT')}


@bp.route('/conversations/<cid>/references/book/<capture>/<book>', methods=('PUT', 'DELETE'))
def book_reference(cid, capture, book):
    return reference_change(cid, dict(kind='book', capture=capture, book=book))


@bp.route('/conversations/<cid>/references/<kind>/<id>', methods=('PUT', 'DELETE'))
def other_reference(cid, kind, id):
    return reference_change(cid, dict(kind=kind, id=id))


@bp.delete('/conversations/<cid>')
def delete(cid):
    conversations.delete(store(), cid)
    return {'ok': True}
