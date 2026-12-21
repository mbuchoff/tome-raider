"""Where captures, runs and marks are kept: a folder locally, Azure Blob Storage on Azure. Keys are '/'-separated paths.

Both stores give the same calls. ETags let racing writers (marks, the capture index) detect each other: read with the etag,
write with if_match, and retry on Conflict."""
from contextlib import contextmanager
import hashlib, json, mimetypes, os, threading, time
from urllib.parse import urlsplit


CONSOLIDATION = 'migration/consolidation.json'
MIGRATING = 'migration/in-progress.json'


def rollout_owner(store, marker):
    if marker and marker.get('rollout') == store.identity:
        return marker.get('owner')
    return None


def require_no_consolidation(store):
    if store.exists(CONSOLIDATION):
        raise Conflict('Finish Capture consolidation before changing the rollout or rollback interval')


def _check_maintenance(store, maintenance):
    if not maintenance and (store.exists(CONSOLIDATION) or store.exists(MIGRATING)):
        raise Conflict('The store is undergoing maintenance')


class NotFound(Exception):
    pass


class Conflict(Exception):
    """The key changed since it was read (if_match), or already exists (if_none_match)."""


class LocalStore:
    def __init__(self, root):
        self.root = os.path.realpath(root)
        self.lock = threading.Lock()
        os.makedirs(self.root, exist_ok=True)

    @property
    def identity(self):
        return f"folder:{self.root}"

    @property
    def tables(self):
        from .tables import LocalTables
        if not hasattr(self, '_tables'):
            self._tables = LocalTables(self.root + '-tables')
        return self._tables

    @contextmanager
    def mutate(self, *, maintenance=False, scope='write', timeout=10):
        import fcntl
        lock_path = self.root + '-' + hashlib.sha256(scope.encode()).hexdigest()[:16] + '.lock'
        with open(lock_path, 'a') as lock:
            deadline = time.monotonic() + timeout
            while True:
                try:
                    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except BlockingIOError as exc:
                    if time.monotonic() >= deadline:
                        raise Conflict('The store is busy') from exc
                    time.sleep(.1)
            _check_maintenance(self, maintenance)
            yield lambda: _check_maintenance(self, maintenance)

    def _p(self, key):
        p = os.path.abspath(os.path.join(self.root, *key.split('/')))
        if not p.startswith(self.root + os.sep): raise ValueError(f'bad key: {key}')
        return p

    @staticmethod
    def _etag(data):
        # a hash of the contents: modification times are too coarse on some disks to tell two quick writes apart
        return hashlib.sha1(data).hexdigest()

    def get_bytes(self, key):
        try:
            with open(self._p(key), 'rb') as f: return f.read()
        except (FileNotFoundError, IsADirectoryError): raise NotFound(key)

    def put_bytes(self, key, data, content_type=None, if_match=None, if_none_match=False):
        """Returns the new etag."""
        p = self._p(key)
        with self.lock:
            exists = os.path.isfile(p)
            if if_none_match and exists: raise Conflict(key)
            if if_match is not None:
                if not exists: raise Conflict(key)
                with open(p, 'rb') as f:
                    if self._etag(f.read()) != if_match: raise Conflict(key)
            os.makedirs(os.path.dirname(p), exist_ok=True)
            tmp = f'{p}.{os.getpid()}.{threading.get_ident()}.tmp'
            with open(tmp, 'wb') as f: f.write(data)
            os.replace(tmp, p)
            return self._etag(data)

    def get_json(self, key):
        """(object, etag)."""
        p = self._p(key)
        with self.lock:
            try:
                with open(p, 'rb') as f: data = f.read()
                return json.loads(data), self._etag(data)
            except (FileNotFoundError, IsADirectoryError): raise NotFound(key)

    def put_json(self, key, obj, if_match=None, if_none_match=False):
        return self.put_bytes(key, json.dumps(obj, indent=1, default=str).encode(), 'application/json', if_match, if_none_match)

    def exists(self, key):
        return os.path.isfile(self._p(key))

    def list(self, prefix):
        """Every key under prefix, sorted."""
        base = self._p(prefix.rstrip('/')) if prefix.strip('/') else self.root
        out = []
        for d, _, files in os.walk(base):
            for f in files:
                if not f.endswith('.tmp'): out.append(os.path.relpath(os.path.join(d, f), self.root).replace(os.sep, '/'))
        return sorted(out)

    def children(self, prefix):
        """The names one level below prefix ('captures/' -> capture ids), sorted."""
        base = self._p(prefix.rstrip('/')) if prefix.strip('/') else self.root
        try: return sorted(n for n in os.listdir(base) if not n.endswith('.tmp'))
        except FileNotFoundError: return []

    def delete(self, key, *, if_match=None):
        """Removes the key, and any folders it leaves empty, as a blob store has no empty folders."""
        p = self._p(key)
        with self.lock:
            if if_match is not None:
                try:
                    with open(p, 'rb') as source:
                        if self._etag(source.read()) != if_match:
                            raise Conflict(key)
                except FileNotFoundError as exc:
                    raise Conflict(key) from exc
            try: os.remove(p)
            except FileNotFoundError: return
            d = os.path.dirname(p)
            while d != self.root:
                try: os.rmdir(d)
                except OSError: break
                d = os.path.dirname(d)

    def delete_prefix(self, prefix):
        for k in self.list(prefix): self.delete(k)


class BlobStore:
    """The same calls on an Azure Blob Storage container. prefix puts every key under a folder (used by the live test)."""
    def __init__(self, connection_string, container='shelfscan', prefix=''):
        from azure.storage.blob import BlobServiceClient
        self.container = BlobServiceClient.from_connection_string(
            connection_string, retry_total=0, connection_timeout=5, read_timeout=10
        ).get_container_client(container)
        self.prefix = prefix
        self._connection_string = connection_string
        self._active = threading.local()

    @property
    def identity(self):
        url = urlsplit(self.container.url)
        return f'{url.scheme}://{url.netloc.lower()}{url.path.rstrip("/")}/{self.prefix}'.rstrip('/')

    @property
    def tables(self):
        from .tables import AzureTables
        if self.prefix:
            raise ValueError('A blob prefix cannot isolate Azure tables. Use a dedicated storage account.')
        if not hasattr(self, '_tables'):
            self._tables = AzureTables(self._connection_string, self.identity, self.check_write)
        return self._tables

    def check_write(self):
        for ownership in getattr(self._active, 'scopes', ()):
            ownership()

    @contextmanager
    def mutate(self, *, maintenance=False, scope='write', timeout=10):
        from azure.core.exceptions import AzureError, HttpResponseError, ResourceExistsError
        from azure.storage.blob import BlobLeaseClient
        self.tables.verify()
        key = 'migration/write-lock' if scope == 'write' else 'migration/locks/' + hashlib.sha256(scope.encode()).hexdigest()
        blob = self._b(key)
        try:
            if not blob.exists():
                blob.upload_blob(b'')
        except ResourceExistsError:
            pass
        lease = BlobLeaseClient(blob)
        deadline = time.monotonic() + timeout
        while True:
            try:
                started = time.monotonic()
                lease.acquire(lease_duration=60, timeout=5, retry_total=0, connection_timeout=5, read_timeout=5)
                break
            except HttpResponseError as exc:
                if exc.error_code != 'LeaseAlreadyPresent':
                    raise
                if time.monotonic() >= deadline:
                    raise Conflict('The store is busy') from exc
                time.sleep(.2)
        stop = threading.Event()
        renewal_lock = threading.Lock()
        expires = started + 60
        failure = None

        def ownership():
            with renewal_lock:
                if failure or time.monotonic() >= expires - 15:
                    raise Conflict('The store lease was lost') from failure

        def check():
            ownership()
            _check_maintenance(self, maintenance)

        def renew():
            nonlocal expires, failure
            while not stop.wait(15):
                try:
                    started = time.monotonic()
                    lease.renew(timeout=5, retry_total=0, connection_timeout=5, read_timeout=5)
                except Exception as exc:
                    with renewal_lock:
                        failure = exc
                    return
                with renewal_lock:
                    expires = started + 60

        thread = threading.Thread(target=renew, daemon=True)
        thread.start()
        active = getattr(self._active, 'scopes', ())
        self._active.scopes = (*active, ownership)
        try:
            check()
            yield check
            check()
        finally:
            self._active.scopes = active
            stop.set()
            thread.join()
            try:
                lease.release(timeout=5, retry_total=0, connection_timeout=5, read_timeout=5)
            except AzureError:
                # A lost lease cannot release the new owner's lease ID.
                pass

    def _b(self, key):
        if not key or key.startswith('/') or '..' in key.split('/'): raise ValueError(f'bad key: {key}')
        return self.container.get_blob_client(self.prefix + key)

    def get_bytes(self, key):
        from azure.core.exceptions import ResourceNotFoundError
        try: return self._b(key).download_blob().readall()
        except ResourceNotFoundError: raise NotFound(key)

    def put_bytes(self, key, data, content_type=None, if_match=None, if_none_match=False):
        """Returns the new etag."""
        self.check_write()
        from azure.core import MatchConditions
        from azure.core.exceptions import ResourceExistsError, ResourceModifiedError, ResourceNotFoundError
        from azure.storage.blob import ContentSettings
        kw = dict(overwrite=not if_none_match, content_settings=ContentSettings(content_type=content_type or _content_type(key)))
        if if_match is not None: kw.update(etag=if_match, match_condition=MatchConditions.IfNotModified)
        try: return self._b(key).upload_blob(data, **kw)['etag']
        except (ResourceExistsError, ResourceModifiedError, ResourceNotFoundError): raise Conflict(key)

    def get_json(self, key):
        """(object, etag)."""
        from azure.core.exceptions import ResourceNotFoundError
        try: d = self._b(key).download_blob()
        except ResourceNotFoundError: raise NotFound(key)
        return json.loads(d.readall()), d.properties.etag

    def put_json(self, key, obj, if_match=None, if_none_match=False):
        return self.put_bytes(key, json.dumps(obj, indent=1, default=str).encode(), 'application/json', if_match, if_none_match)

    def exists(self, key):
        return self._b(key).exists()

    def list(self, prefix):
        """Every key under prefix, sorted."""
        n = len(self.prefix)
        return sorted(name[n:] for name in self.container.list_blob_names(name_starts_with=self.prefix + prefix))

    def children(self, prefix):
        """The names one level below prefix ('captures/' -> capture ids and index.json), sorted."""
        p = self.prefix + (prefix.rstrip('/') + '/' if prefix.strip('/') else '')
        return sorted(item.name[len(p):].rstrip('/') for item in self.container.walk_blobs(name_starts_with=p, delimiter='/'))

    def delete(self, key):
        self.check_write()
        from azure.core.exceptions import ResourceNotFoundError
        try: self._b(key).delete_blob()
        except ResourceNotFoundError: pass

    def delete_prefix(self, prefix):
        for k in self.list(prefix): self.delete(k)


def _content_type(key):
    return mimetypes.guess_type(key)[0] or {'.heic': 'image/heic'}.get(os.path.splitext(key)[1].lower(), 'application/octet-stream')


def open_store(local_root=None, *, connection_string=None):
    """Azure Blob Storage when AZURE_STORAGE_CONNECTION_STRING is set (container SHELFSCAN_CONTAINER, default 'shelfscan'),
    else a folder: local_root, or ./var/store next to the app."""
    if connection_string is None and local_root is None:
        connection_string = os.environ.get('AZURE_STORAGE_CONNECTION_STRING')
    if connection_string:
        if local_root is not None:
            raise ValueError('Choose a folder or a storage connection string')
        return BlobStore(connection_string, os.environ.get('SHELFSCAN_CONTAINER') or 'shelfscan')
    default_home = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'var')
    return LocalStore(local_root or os.path.join(os.environ.get('SHELFSCAN_HOME') or default_home, 'store'))
