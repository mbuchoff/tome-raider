"""Checks the walkthrough page: signed in it's pages/walkthrough/walk.html with its scripts inlined, signed out it's sent
to sign in, it answers 503 when its private data isn't deployed, and the scan page links to it. Offline, no Claude calls.
The real data (pages/walkthrough/data/*-real.js) is built outside the repository; without it the served-page checks
check the 503 instead.
usage: python tests/walkthrough_check.py"""
import os, re, shutil, sys, tempfile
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


WALK = os.path.join(ROOT, 'pages', 'walkthrough')
template = open(os.path.join(WALK, 'walk.html'), encoding='utf-8').read()
srcs = re.findall(r'<script src="([^"]+)"></script>', template)
check('the template loads the page code, the made-up runs and the three real-data files',
      set(srcs) == {'data/model.js', 'data/runs-fake.js', *web.WALKTHROUGH_DATA}, srcs)

c = web.app.test_client()
r = c.get('/walkthrough')
check('signed out, the walkthrough sends you to sign in', r.status_code == 302 and '/login' in r.headers.get('Location', ''), r.status_code)

c.post('/login', data={'passcode': 'x'})
r = c.get('/walkthrough?data=real')
if all(os.path.isfile(os.path.join(WALK, f)) for f in web.WALKTHROUGH_DATA):
    page = r.data.decode('utf-8')
    check('signed in, the walkthrough is served', r.status_code == 200, r.status_code)
    check('it is served as HTML', r.mimetype == 'text/html', r.mimetype)
    check('it is not cached by shared caches', 'private' in r.headers.get('Cache-Control', ''), r.headers.get('Cache-Control'))
    check('every script is inlined', '<script src=' not in page and page.startswith(template[:template.index('<script src=')]))
    check('each script file is in the page, its "</script" escaped',
          all(re.sub(r'</(script)', r'<\\/\1', open(os.path.join(WALK, s), encoding='utf-8').read(), flags=re.I) in page for s in srcs))
    check('it saves marks to the app', "fetchJSON('/marks/placed.json?" in page and '/captures/${encodeURIComponent(run.capture)}/marks' in page)
    check("its runs are decided by today's rules", '"rules":"' in page and 'out0' in page)
else:
    print('(the real data is not here: checking the 503 instead)')
    check('without its real data the walkthrough answers 503', r.status_code == 503, r.status_code)

# a deploy without the private data: a plain 503, not a page with no runs
tmp = tempfile.mkdtemp()
os.makedirs(os.path.join(tmp, 'data'))
shutil.copy(os.path.join(WALK, 'walk.html'), tmp)
for s in ('data/model.js', 'data/runs-fake.js'): shutil.copy(os.path.join(WALK, s), os.path.join(tmp, s))
web.app.config['WALKTHROUGH_DIR'] = tmp
r = c.get('/walkthrough')
check('a missing real-data file gives 503 with a plain message', r.status_code == 503 and r.mimetype == 'text/plain' and b'built outside' in r.data, (r.status_code, r.data[:80]))
check('that answer is not cached', r.headers.get('Cache-Control') == 'no-store', r.headers.get('Cache-Control'))
for i, s in enumerate(web.WALKTHROUGH_DATA): open(os.path.join(tmp, s), 'w').write(f'window.X{i} = "</script><b>x</b> </ScRiPt><i>y</i> </SCRIPT >";\n')
r = c.get('/walkthrough')
check('with the data the page is assembled, and "</script" in data is escaped in any case', r.status_code == 200
      and b'window.X0 = "<\\/script><b>x</b> <\\/ScRiPt><i>y</i> <\\/SCRIPT >"' in r.data and not re.search(rb'</script[^>]*>\s*<[bi]>', r.data, re.I), r.status_code)
bad = tempfile.mkdtemp(); shutil.copytree(tmp, bad, dirs_exist_ok=True)
open(os.path.join(bad, 'walk.html'), 'w').write('<script src="../outside.js"></script>')
try: web.walkthrough_page(bad); refused = False
except ValueError: refused = True
check('a script outside the walkthrough folder is refused', refused)
web.app.config.pop('WALKTHROUGH_DIR')

home = c.get('/').data
check('the scan page links to it once, at the top, before the scan form',
      home.count(b'href="/walkthrough"') == 1 and home.index(b'href="/walkthrough"') < home.index(b'<form') and b'Walk through the runs' in home)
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

# starred runs: one shared set in the store, set only on stored runs
from shelfscan import repo, stars
RID, CID = '20260101T000000Z-abcd', 'abc123'
for name, r in (('GET', c2.get('/walkthrough/stars.json')), ('POST', c2.post('/walkthrough/stars', json={'capture': CID, 'run_id': RID, 'starred': True}))):
    check(f'signed out, {name} of the stars sends you to sign in', r.status_code == 302 and '/login' in r.headers.get('Location', ''), r.status_code)
check('before any star, the stars are empty', c.get('/walkthrough/stars.json').get_json() == {'stars': {}})
check('a run that is not stored cannot be starred', c.post('/walkthrough/stars', json={'capture': CID, 'run_id': RID, 'starred': True}).status_code == 404)
web.store.put_json(repo.run_key(CID, RID), {'id': RID, 'status': 'done'})
for bad in ({'capture': CID, 'run_id': RID}, {'capture': CID, 'run_id': RID, 'starred': 'yes'}, {'capture': 'a/b', 'run_id': RID, 'starred': True},
            {'capture': CID, 'run_id': '../x', 'starred': True}):
    check(f'a bad request is refused: {bad}', c.post('/walkthrough/stars', json=bad).status_code == 400)
check('a form post (not JSON) is refused', c.post('/walkthrough/stars', data={'capture': CID, 'run_id': RID, 'starred': 'true'}).status_code == 400)
r = c.post('/walkthrough/stars', json={'capture': CID, 'run_id': RID, 'starred': True})
check('a stored run is starred', r.status_code == 200 and r.get_json()['ok'] and list(r.get_json()['stars']) == [RID], r.data[:120])
check('the star is kept in the store with its capture and time', web.store.get_json(repo.STARS_KEY)[0][RID]['capture'] == CID and web.store.get_json(repo.STARS_KEY)[0][RID]['at'])
c3 = web.app.test_client(); c3.post('/login', data={'passcode': 'x'})
check('another signed-in browser sees the same star', list(c3.get('/walkthrough/stars.json').get_json()['stars']) == [RID])
at = web.store.get_json(repo.STARS_KEY)[0][RID]['at']
check('starring it again changes nothing', c.post('/walkthrough/stars', json={'capture': CID, 'run_id': RID, 'starred': True}).get_json()['stars'][RID]['at'] == at)
r = c3.post('/walkthrough/stars', json={'capture': CID, 'run_id': RID, 'starred': False})
check('unstarred from the other browser, it is gone for both', r.get_json()['stars'] == {} and c.get('/walkthrough/stars.json').get_json() == {'stars': {}})
check('unstarring a run that has no star is fine', c.post('/walkthrough/stars', json={'capture': CID, 'run_id': '20260101T000000Z-ffff', 'starred': False}).get_json() == {'ok': True, 'stars': {}})
full = {f'20260101T0000{i:02d}Z-{i:04x}': {'capture': CID, 'at': '2026-01-01T00:00:00+00:00'} for i in range(stars.MOST)}
web.store.put_json(repo.STARS_KEY, full)
r = c.post('/walkthrough/stars', json={'capture': CID, 'run_id': RID, 'starred': True})
check(f'at most {stars.MOST} stars', r.status_code == 400 and 'at most' in r.get_json()['error'], r.data[:120])
web.store.delete(repo.STARS_KEY)
sys.exit(1 if failed else 0)
