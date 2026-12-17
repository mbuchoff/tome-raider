"""The baseline a run used: the code's git commit, from version.json (written by deploy.sh) or from git in a checkout."""
import functools, json, os, subprocess

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


@functools.lru_cache(maxsize=1)
def baseline():
    """{'sha', 'committed_at', 'dirty'}, or None when neither version.json nor git can say."""
    try:
        v = json.load(open(os.path.join(HERE, 'version.json')))
        if v.get('sha'): return {'sha': v['sha'], 'committed_at': v.get('committed_at'), 'dirty': bool(v.get('dirty'))}
    except (OSError, ValueError): pass
    try:
        git = lambda *a: subprocess.run(['git', '-C', HERE, *a], capture_output=True, text=True, timeout=5, check=True).stdout.strip()
        return {'sha': git('rev-parse', 'HEAD'), 'committed_at': git('log', '-1', '--format=%cI'), 'dirty': bool(git('status', '--porcelain'))}
    except (OSError, subprocess.SubprocessError): return None


def is_current(b):
    """Whether a run's baseline is the code running now: the same commit, and neither has uncommitted changes."""
    cur = baseline()
    return bool(b and cur and b.get('sha') and b['sha'] == cur.get('sha') and not b.get('dirty') and not cur.get('dirty'))


def commit_time(b):
    """The baseline's commit time in UTC as 'YYYY-MM-DD HH:MM', the way the pages show times, or None before git."""
    import datetime
    if not b or not b.get('sha'): return None
    try: t = datetime.datetime.fromisoformat(b['committed_at']).astimezone(datetime.timezone.utc)
    except (KeyError, TypeError, ValueError): return b['sha'][:7]
    return t.strftime('%Y-%m-%d %H:%M')


def entries():
    with open(os.path.join(HERE, 'data', 'versions.json'), encoding='utf-8') as source:
        return json.load(source)


def current():
    return entries()[-1]


def label_order(label):
    return tuple(int(n) for n in label[1:].split('.')) if '.' in label else (int(label[1:]), 0)


def labels(versions, recorded, used):
    """Assign labels in order, retaining recorded labels even for deployments that never went live."""
    latest = max(map(label_order, recorded.values()), default=(0, 0))
    provisional = (0, 0)
    result = {}
    for entry in versions:
        key = entry['id']
        if key in recorded:
            result[key] = recorded[key]
            provisional = max(provisional, label_order(result[key]))
        elif key in used or entry is versions[-1]:
            # Historical versions were labelled before any replay. A new entry starts after
            # every reservation, including reservations the current checkout doesn't know.
            if entry.get('history'):
                major, minor = provisional
            else:
                major, minor = max(latest, provisional)
            provisional = (major + 1, 0) if entry['kind'] == 'major' or not major else (major, minor + 1)
            major, minor = provisional
            result[key] = f'v{major}.{minor}' if minor else f'v{major}'
    return result


@functools.lru_cache(maxsize=None)
def _ancestor(ancestor, commit):
    return subprocess.run(['git', '-C', HERE, 'merge-base', '--is-ancestor', ancestor, commit],
                          capture_output=True, timeout=5).returncode == 0


def historical(run, results, versions=None):
    """Map a legacy run using version boundaries in git, or the rules it recorded before git."""
    if run.get('version'):
        return run['version']
    versions = entries() if versions is None else versions
    commit = (run.get('baseline') or {}).get('sha')
    if commit:
        for entry in reversed(versions):
            anchor = entry.get('history', {}).get('commit')
            if anchor and _ancestor(anchor, commit):
                return entry['id']
    else:
        rules = ((results or {}).get('version') or {}).get('rules') or ''
        for entry in versions:
            marker = entry.get('history', {}).get('rules')
            if marker and marker in rules:
                return entry['id']
    raise ValueError(f"cannot identify the rules used by run {run['id']}")
