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
page = open(os.path.join(ROOT, 'pages', 'walkthrough.html'), 'rb').read()
check('signed in, the walkthrough is the static page byte for byte', r.status_code == 200 and r.data == page, r.status_code)
check('it is served as HTML', r.mimetype == 'text/html', r.mimetype)
check('it is not cached by shared caches', 'private' in r.headers.get('Cache-Control', ''), r.headers.get('Cache-Control'))
check('the scan page links to it', b'href="/walkthrough"' in c.get('/').data)
marks_page = open(os.path.join(ROOT, 'pages', 'walkthrough-marks.html'), 'rb').read()
r = c.get('/walkthrough/marks')
check('signed in, the marks walkthrough is its static page byte for byte', r.status_code == 200 and r.data == marks_page, r.status_code)
check('the scan page links to the marks walkthrough', b'href="/walkthrough/marks"' in c.get('/').data)
c2 = web.app.test_client()
r = c2.get('/walkthrough/marks')
check('signed out, the marks walkthrough sends you to sign in', r.status_code == 302 and '/login' in r.headers.get('Location', ''), r.status_code)
sys.exit(1 if failed else 0)
