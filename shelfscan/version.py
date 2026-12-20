"""The baseline a run used: the code's git commit, from version.json (written by deploy.sh) or from git in a checkout."""
import ast, functools, hashlib, json, os, re, subprocess
from pathlib import Path

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


# Public history rewrote this exact legacy build without changing its scan logic.
ROLLBACK_REVISION = '7ed136200708c814609c15ec70cfdf6d3b784bbf'
ROLLBACK_VERSION = 'specialty-genres-always'


LOGIC_FILES = sorted([
    'data/rules.json', 'data/given-names.txt', 'data/frequent-authors.tsv', 'data/watchlist.txt',
    'shelfscan/anthologies.py', 'shelfscan/catalogs.py', 'shelfscan/claude.py', 'shelfscan/edition_check.py',
    'shelfscan/images.py', 'shelfscan/notes.py', 'shelfscan/pipeline.py', 'shelfscan/reader.py',
    'shelfscan/sales_data.py', 'shelfscan/sale_files.py', 'shelfscan/sale_prices.py', 'shelfscan/rules.py', 'shelfscan/scan_note.py', 'shelfscan/xlsx_read.py',
])


class _WithoutDecisionLog(ast.NodeTransformer):
    """Remove observation calls and unwrap their original expressions for replay receipts."""

    _records = {
        'match', 'record', 'record_catalog', 'record_first_candidates', 'record_first_results',
        'record_kept', 'record_note', 'record_publishers', 'record_readings', 'record_selection', 'revise', 'visit',
    }
    @staticmethod
    def _method(node):
        if (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                and isinstance(node.func.value, ast.Name) and node.func.value.id == 'decision_log'):
            return node.func.attr
        return None

    def visit_ImportFrom(self, node):
        if node.level == 1 and node.module is None:
            node.names = [name for name in node.names if name.name != 'decision_log']
            if not node.names:
                return None
        return node

    def visit_Expr(self, node):
        if self._method(node.value) in self._records:
            return None
        return self.generic_visit(node)

    def visit_Assign(self, node):
        if self._method(node.value) == 'photos':
            return None
        return self.generic_visit(node)

    def visit_Call(self, node):
        method = self._method(node)
        if method == 'after':
            return self.visit(node.args[0])
        if method in ('answer', 'reached', 'match'):
            return self.visit(node.args[1])
        if method == 'record_answer':
            return self.visit(node.args[2])
        if method in ('assess', 'call', 'for_book', 'lookup', 'unrecorded'):
            arguments = node.keywords
            if method == 'call':
                arguments = [kw for kw in arguments if kw.arg not in ('timeline', 'phase')]
            return self.generic_visit(ast.Call(func=node.args[0], args=node.args[1:], keywords=arguments))
        node.keywords = [kw for kw in node.keywords
                         if kw.arg != 'decision_visits' or self._method(kw.value) != 'export']
        return self.generic_visit(node)

    def visit_BoolOp(self, node):
        self.generic_visit(node)
        node.values = [value for term in node.values
                       for value in (term.values if isinstance(term, ast.BoolOp) and type(term.op) is type(node.op) else [term])]
        return node


def _digest(files, semantic=False, *, strip_observation=False):
    digest = hashlib.sha256()
    for name in files:
        data = Path(HERE, name).read_bytes()
        if semantic and name.endswith('.py'):
            tree = ast.parse(data)
            if strip_observation:
                tree = _WithoutDecisionLog().visit(tree)
            data = ast.dump(tree).encode()
        elif semantic and name.endswith('.json'):
            data = json.dumps(json.loads(data), sort_keys=True, separators=(',', ':')).encode()
        digest.update(name.encode() + b'\0' + data + b'\0')
    return 'sha256:' + digest.hexdigest()


def fingerprint():
    return _digest(LOGIC_FILES + ['shelfscan/decision_log.py'])


def outcome_digest():
    return _digest(LOGIC_FILES, semantic=True, strip_observation=True)


def expected_fingerprint(entry):
    from .flowchart import revisions
    return revisions().get(entry['id'], {}).get('fingerprint', entry['fingerprint'])


def historical_evaluator():
    files = [name for name in LOGIC_FILES if name.startswith('data/') or
             name in ('shelfscan/rules.py', 'shelfscan/sale_prices.py', 'shelfscan/sales_data.py',
                      'shelfscan/sale_files.py', 'shelfscan/anthologies.py', 'shelfscan/xlsx_read.py')]
    return _digest(files, semantic=True, strip_observation=True)


def validate_logic():
    from .sale_prices import DATA
    for filename in LOGIC_FILES:
        if filename.startswith('data/') and Path(DATA, Path(filename).name).read_bytes() != Path(HERE, filename).read_bytes():
            raise ValueError(f'The configured data directory has different logic: {filename}')
    if expected_fingerprint(current()) != fingerprint():
        raise ValueError('Logic files differ from the current version fingerprint')


def chart_digest(entry):
    from . import flowchart
    chart = flowchart.DATA / f"{flowchart.read(entry['flowchart'])['id']}.json"
    return hashlib.sha256(chart.read_bytes()).hexdigest()


def sales_data_id(entry):
    # Released Versions and their saved publications retain their original field name.
    return entry['sales_data'] if 'sales_data' in entry else entry['reference']


def inputs(store, entry, *, verify_bytes=False):
    """Effective identifiers shared by rereads, prepared replays and publication."""
    from . import sale_files
    from .flowchart import revisions
    from .sale_prices import DATA
    from .sales_data import sales_data_cache

    validate_logic()
    current_entry = current()
    if entry['id'] == current_entry['id']:
        # Recording decision visits leaves existing scores, reference inputs and paid reads valid.
        # validate_logic above checks the instrumented source separately.
        revision = revisions().get(entry['id'], {})
        logic = revision.get('receipt_logic') or _digest(LOGIC_FILES, semantic=True)
    elif entry.get('replay_evaluator') == historical_evaluator():
        logic = entry['replay_evaluator']
    else:
        raise ValueError(f"No verified evaluator for historical version {entry['id']}")
    rows = sale_files.read(store, sales_data_id(entry))
    if verify_bytes:
        for row in rows:
            sale_files.fetch(store, row, sales_data_cache(), DATA, check_store=True)
    return dict(logic=logic, chart=chart_digest(entry),
                references=sale_files.digest(rows), supplementary=entry.get('title_supplementary', True))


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


def valid_id(value):
    return bool(isinstance(value, str) and re.fullmatch(r'[a-z0-9][a-z0-9-]{0,79}', value)
                and value not in ('asran', 'labels', 'reclamation'))


def entries():
    with open(os.path.join(HERE, 'data', 'versions.json'), encoding='utf-8') as source:
        return json.load(source)


@functools.lru_cache(maxsize=128)
def entry(key):
    return next(item for item in entries() if item['id'] == key)


def current():
    return entries()[-1]


def label_order(label):
    return tuple(int(n) for n in label[1:].split('.')) if '.' in label else (int(label[1:]), 0)


def labels(versions, recorded, used, *, published=()):
    """Assign labels in order, retaining recorded labels even for deployments that never went live."""
    from .flowchart import revisions

    revised = revisions()
    recorded = dict(recorded)
    for item in versions:
        key = item['id']
        rename = revised.get(key, {}).get('rename_unused')
        if rename and key not in used and recorded.get(key) == rename['from']:
            recorded[key] = rename['to']
    latest = max(map(label_order, recorded.values()), default=(0, 0))
    provisional = (0, 0)
    result = {}
    for entry in versions:
        key = entry['id']
        if key in recorded:
            result[key] = recorded[key]
            provisional = max(provisional, label_order(result[key]))
        elif key in used or key in published or entry is versions[-1]:
            # Historical versions were labelled before any replay. A new entry starts after
            # every reservation, including reservations the current checkout doesn't know.
            if entry.get('history'):
                major, minor = provisional
            else:
                major, minor = max(latest, provisional)
            rename = revised.get(key, {}).get('rename_unused') or {}
            kind = rename.get('kind', entry['kind'])
            provisional = (major + 1, 0) if kind == 'major' or not major else (major, minor + 1)
            major, minor = provisional
            result[key] = f'v{major}.{minor}' if minor else f'v{major}'
    return result


@functools.lru_cache(maxsize=None)
def _ancestor(ancestor, commit):
    result = subprocess.run(['git', '-C', HERE, 'merge-base', '--is-ancestor', ancestor, commit],
                            capture_output=True, timeout=5)
    if result.returncode not in (0, 1):
        raise ValueError('Historical Git objects are missing. Attach the private Git archive before copying.')
    return result.returncode == 0


@functools.lru_cache(maxsize=None)
def _require_history(anchors):
    result = subprocess.run(['git', '-C', HERE, 'cat-file', '--batch-check=%(objecttype)'],
                            input=''.join(f'{anchor}^{{commit}}\n' for anchor in anchors),
                            text=True, capture_output=True, timeout=5, check=True)
    if result.stdout.splitlines() != ['commit'] * len(anchors):
        raise ValueError('Historical Git objects are missing. Attach the private Git archive before copying.')


def historical(run, results, versions=None):
    """Map a legacy run using version boundaries in git, or the rules it recorded before git."""
    if run.get('version'):
        return run['version']
    versions = entries() if versions is None else versions
    commit = (run.get('baseline') or {}).get('sha')
    if commit == ROLLBACK_REVISION:
        return ROLLBACK_VERSION
    if commit:
        anchors = [(entry['id'], entry.get('history', {}).get('commit')) for entry in versions]
        _require_history(tuple(anchor for _, anchor in anchors if anchor))
        for key, anchor in reversed(anchors):
            if anchor and _ancestor(anchor, commit):
                return key
    else:
        rules = ((results or {}).get('version') or {}).get('rules') or ''
        for entry in versions:
            marker = entry.get('history', {}).get('rules')
            if marker and marker in rules:
                return entry['id']
    raise ValueError(f"cannot identify the rules used by run {run['id']}")
