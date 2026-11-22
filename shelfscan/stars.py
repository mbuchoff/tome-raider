"""Stars on the walkthrough's runs (pages/walkthrough): one set shared by everyone signed in (the app's sign-in is one
passcode), kept in the store at repo.STARS_KEY as {run id: {capture, at}}. A star only marks a run as worth coming back
to; nothing else reads it."""
import datetime
from . import repo
from .store import Conflict, NotFound

RETRIES = 8
MOST = 200


def load(store):
    """(stars, etag); ({}, None) before the first star."""
    try:
        stars, etag = store.get_json(repo.STARS_KEY)
        return (stars if isinstance(stars, dict) else {}), etag
    except NotFound: return {}, None


def set_star(store, cid, run_id, starred, now=None):
    """Stars (starred true) or unstars a run of capture cid, and returns the stars. Setting what is already set writes
    nothing. ValueError when MOST runs are starred already."""
    for _ in range(RETRIES):
        stars, etag = load(store)
        if bool(starred) == (run_id in stars): return stars
        if starred:
            if len(stars) >= MOST: raise ValueError(f'at most {MOST} runs can be starred')
            stars[run_id] = {'capture': cid, 'at': (now or datetime.datetime.now(datetime.timezone.utc)).isoformat(timespec='seconds')}
        else: del stars[run_id]
        try:
            if etag is None: store.put_json(repo.STARS_KEY, stars, if_none_match=True)
            else: store.put_json(repo.STARS_KEY, stars, if_match=etag)
        except Conflict: continue
        return stars
    raise Conflict(repo.STARS_KEY)
