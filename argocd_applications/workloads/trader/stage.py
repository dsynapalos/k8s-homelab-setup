"""Prepares a trader job's files before its command starts (init container "stage").

- INPUT_KEY: a .tgz in the bucket, unpacked into /stage/input
- DATA_KEYS: one key per line ("folder/" takes everything below it), kept in a
  shared cache and linked read-only into this pod's view (/data in the job)
- removes scratch folders no job has touched for a week (scratch-tidy.yaml normally does so when a job is over)

Standard library only. Tests: tests/test_trader_stage.py
"""
import contextlib
import fcntl
import hashlib
import hmac
import os
import pathlib
import shutil
import sys
import tarfile
import tempfile
import time
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from xml.etree import ElementTree

DAY = 86400


class StageError(Exception):
    """Ends the task with one readable line."""


def encoded(query):
    return '&'.join(f'{urllib.parse.quote(k, safe="")}={urllib.parse.quote(v, safe="")}' for k, v in sorted(query.items()))


def signed(method, host, path, query, keys, now, payload=hashlib.sha256(b'').hexdigest()):
    """AWS Signature Version 4. `payload` is the hash of the body; `path` is already quoted."""
    stamp, day = now.strftime('%Y%m%dT%H%M%SZ'), now.strftime('%Y%m%d')
    names = 'host;x-amz-content-sha256;x-amz-date'
    request = '\n'.join([method, path, encoded(query), f'host:{host}', f'x-amz-content-sha256:{payload}',
                         f'x-amz-date:{stamp}', '', names, payload])
    scope = f'{day}/us-east-1/s3/aws4_request'
    text = '\n'.join(['AWS4-HMAC-SHA256', stamp, scope, hashlib.sha256(request.encode()).hexdigest()])
    key = b'AWS4' + keys[1].encode()
    for part in (day, 'us-east-1', 's3', 'aws4_request'):
        key = hmac.new(key, part.encode(), hashlib.sha256).digest()
    signature = hmac.new(key, text.encode(), hashlib.sha256).hexdigest()
    return {'x-amz-content-sha256': payload, 'x-amz-date': stamp,
            'Authorization': f'AWS4-HMAC-SHA256 Credential={keys[0]}/{scope},SignedHeaders={names},Signature={signature}'}


def wanted(bucket, text):
    found = {}
    for key in filter(None, map(str.strip, text.splitlines())):
        if key.startswith('/') or '..' in key.split('/'):
            raise StageError(f'not a usable key: {key}')
        matches = [f for f in bucket.list(key) if key.endswith('/') or f[0] == key]
        if not matches:
            raise StageError(f'not in the bucket: {key}')
        found.update({f[0]: f for f in matches})
    return list(found.values())


@contextlib.contextmanager
def locked(file, notice=None):
    """Hold `file` against tasks on any node; `notice` is printed when that means waiting."""
    with file.open('w') as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            if notice:
                print(notice, flush=True)
            fcntl.flock(lock, fcntl.LOCK_EX)
        yield


def provide(bucket, files, root, pod, limit, now, guard=contextlib.nullcontext, filling=contextlib.nullcontext):
    """Files in the cache, hard-linked into views/POD.

    `filling` is held during downloads (one at a time, the network is the limit), `guard` only
    while names change, so a task whose files are all cached never waits for a download.
    """
    if sum(size for _, _, size in files) > limit:
        raise StageError(f'the data is larger than the cache limit of {limit / 1e9:.0f} GB')
    objects, views, part = root / 'objects', root / 'views', root / 'part'
    objects.mkdir(parents=True, exist_ok=True)
    views.mkdir(exist_ok=True)
    names = {key: objects / tag for key, tag, _ in files}

    def link(key):
        os.utime(names[key], (now, now))
        file = views / pod / key
        file.parent.mkdir(parents=True, exist_ok=True)
        file.unlink(missing_ok=True)
        os.link(names[key], file)

    with guard():
        for view in views.iterdir():
            if view.stat().st_mtime < now - DAY:  # no job runs that long
                shutil.rmtree(view)
        if all(name.exists() for name in names.values()):
            for key in names:
                link(key)
            return
    with filling():
        for key, tag, size in files:
            with guard():
                if names[key].exists():
                    link(key)
                    continue
                kept = sorted((f for f in objects.iterdir() if f not in names.values()), key=lambda f: f.stat().st_mtime)
                used = sum(f.stat().st_size for f in objects.iterdir())
                while kept and used > limit - size:
                    used -= kept[0].stat().st_size
                    kept.pop(0).unlink()
            print(f'fetching {key} ({size / 1e6:.0f} MB)', flush=True)
            digest = bucket.fetch(key, part)
            if part.stat().st_size != size or ('-' not in tag and digest != tag):
                part.unlink()
                raise StageError(f'damaged download: {key}')
            with guard():
                part.rename(names[key])
                link(key)


def unpack(bucket, key, into):
    with tempfile.TemporaryDirectory(dir=into) as folder:
        file = pathlib.Path(folder) / 'bundle'
        bucket.fetch(key, file)
        with tarfile.open(file) as tar:
            try:
                tar.extractall(into, filter='data')
            except tarfile.FilterError as error:
                raise StageError(f'refused a file in the input: {error}') from error


def tidy(root, now):
    for job in root.iterdir():
        try:
            newest = max(p.lstat().st_mtime for p in (job, *job.rglob('*')))
        except FileNotFoundError:  # its job is writing or another task is tidying
            continue
        if newest < now - 7 * DAY:
            shutil.rmtree(job, ignore_errors=True)


STEP = 1 << 25  # 32 MiB


def copy(source, out):
    """Write in steps that reach the disk: data still in memory counts towards the container's limit."""
    digest = hashlib.md5()
    while part := source.read(STEP):
        digest.update(part)
        out.write(part)
        out.flush()
        os.fsync(out.fileno())
        os.posix_fadvise(out.fileno(), 0, 0, os.POSIX_FADV_DONTNEED)
    return digest.hexdigest()


def bucket_of(env):
    return Bucket(env['AWS_ENDPOINT_URL'], env['BUCKET_NAME'], (env['AWS_ACCESS_KEY_ID'], env['AWS_SECRET_ACCESS_KEY']))


class Bucket:
    def __init__(self, url, name, keys):
        self.url, self.name, self.keys = url, name, keys

    def open(self, key='', query=None):
        path, query = f'/{self.name}/{urllib.parse.quote(key)}', query or {}
        host = urllib.parse.urlsplit(self.url).netloc
        headers = signed('GET', host, path, query, self.keys, datetime.now(timezone.utc))
        address = self.url + path + (f'?{encoded(query)}' if query else '')
        return urllib.request.urlopen(urllib.request.Request(address, headers=headers), timeout=60)

    def list(self, prefix):
        ns, found, after = '{http://s3.amazonaws.com/doc/2006-03-01/}', [], ''
        while True:
            query = {'list-type': '2', 'prefix': prefix} | ({'start-after': after} if after else {})
            with self.open(query=query) as answer:
                page = ElementTree.parse(answer).getroot()
            for item in page.iter(f'{ns}Contents'):
                after = item.findtext(f'{ns}Key')
                found.append((after, item.findtext(f'{ns}ETag').strip('"'), int(item.findtext(f'{ns}Size'))))
            if page.findtext(f'{ns}IsTruncated') != 'true':
                return found

    def put(self, key, file):
        path, host = f'/{self.name}/{urllib.parse.quote(key)}', urllib.parse.urlsplit(self.url).netloc
        headers = signed('PUT', host, path, {}, self.keys, datetime.now(timezone.utc), 'UNSIGNED-PAYLOAD')
        with file.open('rb') as body:
            headers['Content-Length'] = str(os.fstat(body.fileno()).st_size)
            with urllib.request.urlopen(urllib.request.Request(self.url + path, body, headers, method='PUT'), timeout=300):
                pass

    def fetch(self, key, file):
        with self.open(key) as answer, file.open('wb') as out:
            return copy(answer, out)


def main(env, bucket=None):
    root, now = pathlib.Path(env['STAGE_ROOT']), time.time()
    bucket = bucket or bucket_of(env)
    try:
        (root / 'input').chmod(0o777)
        if (root / 'scratch').exists():
            tidy(root / 'scratch', now)
            for name in (env['TASK'], 'shared'):
                folder = root / 'scratch' / env['JOB'] / name
                folder.mkdir(parents=True, exist_ok=True)
                folder.chmod(0o777)
        if env.get('INPUT_KEY'):
            unpack(bucket, env['INPUT_KEY'], root / 'input')
        if env.get('DATA_KEYS', '').strip():
            files = wanted(bucket, env['DATA_KEYS'])
            cache = root / 'cache'
            provide(bucket, files, cache, env['POD'], int(env['CACHE_LIMIT']), now,
                    lambda: locked(cache / 'names'), lambda: locked(cache / 'lock', 'waiting for another download'))
            print(f'data: {len(files)} files, {sum(f[2] for f in files) / 1e6:.0f} MB, {time.time() - now:.0f} s')
    except (StageError, OSError) as error:  # OSError covers network trouble
        print(error, file=sys.stderr)
        return 1
    print('files ready')
    return 0

if __name__ == '__main__':
    sys.exit(main(os.environ))
