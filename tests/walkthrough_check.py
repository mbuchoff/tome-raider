"""Checks the route walkthrough page: signed in it's served as the static file, signed out it's sent to sign in, and the
scan page links to it. Offline, no Claude calls.
usage: python tests/walkthrough_check.py"""
import os, sys, tempfile
os.environ.update(SHELFSCAN_HOME=tempfile.mkdtemp(), SHELFSCAN_PASSCODE='x', SHELFSCAN_INSECURE_COOKIE='1', ANTHROPIC_API_KEY='unused')
for k in ('AZURE_STORAGE_CONNECTION_STRING', 'ANTHROPIC_ADMIN_KEY'): os.environ.pop(k, None)
ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), '..')
sys.path.insert(0, ROOT)
import app as web

failed = False


def check(name, ok, detail=''):
    global failed
    print(('ok  ' if ok else 'FAIL'), name, '' if ok else detail)
    failed |= not ok


c = web.app.test_client()
r = c.get('/walkthrough')
check('signed out, the walkthrough sends you to sign in', r.status_code == 302 and '/login' in r.headers.get('Location', ''), r.status_code)

c.post('/login', data={'passcode': 'x'})
r = c.get('/walkthrough?data=real')
page = open(os.path.join(ROOT, 'pages', 'walkthrough-marks.html'), 'rb').read()
check('signed in, the walkthrough is the marks page byte for byte', r.status_code == 200 and r.data == page, r.status_code)
check('it is served as HTML', r.mimetype == 'text/html', r.mimetype)
check('it is not cached by shared caches', 'private' in r.headers.get('Cache-Control', ''), r.headers.get('Cache-Control'))
check('it saves marks to the app', b"fetchJSON('/marks/placed.json?" in page and b'/captures/${encodeURIComponent(run.capture)}/marks' in page)
check('the scan page links to it', b'href="/walkthrough"' in c.get('/').data)
check('the scan page no longer links to the old marks address', b'href="/walkthrough/marks"' not in c.get('/').data)
r = c.get('/walkthrough/marks?data=fake')
check('the old marks address redirects to it, keeping the query', r.status_code == 302 and r.headers.get('Location', '').endswith('/walkthrough?data=fake'), (r.status_code, r.headers.get('Location')))
r = c.get('/marks/placed.json?run=abc123/20260101T000000Z-abcd')
check('signed in, /marks/placed.json answers (no such run: empty)', r.status_code == 200 and r.get_json() == {'runs': {}}, (r.status_code, r.data[:80]))
c2 = web.app.test_client()
r = c2.get('/walkthrough/marks')
check('signed out, the old marks address sends you to sign in', r.status_code == 302 and '/login' in r.headers.get('Location', ''), r.status_code)
r = c2.get('/marks/placed.json?run=abc123/20260101T000000Z-abcd')
check('signed out, /marks/placed.json sends you to sign in', r.status_code == 302 and '/login' in r.headers.get('Location', ''), r.status_code)
sys.exit(1 if failed else 0)
