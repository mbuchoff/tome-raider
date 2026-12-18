"""The read-only catalogue and whitelist for the current version."""
from flask import Blueprint, current_app, render_template
from . import anthologies
from .reference import open_reference
from .store import NotFound

bp = Blueprint('collections', __name__)


@bp.get('/collections')
def page():
    try:
        collection = open_reference(current_app.config['STORE']).collections
    except NotFound:
        return render_template('collections.html', unavailable=True), 503
    works = sorted(collection.catalog(), key=lambda w: -(w.get('median') or 0))
    return render_template('collections.html', works=works, whitelist=collection.whitelist(), kind_names=anthologies.KIND_NAMES)
