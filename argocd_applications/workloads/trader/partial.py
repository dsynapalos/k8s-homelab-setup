"""Sends finished files of /results to the bucket while the task still runs (sidecar "partial").

Files named *.tmp, *.part or .* are still being written: write under such a name, then rename.
The complete results are stored by Argo when the task ends. Tests: tests/test_trader_partial.py
"""
import os
import pathlib
import sys
import time

import stage


def send(bucket, root, prefix, sent):
    """`sent` remembers what went out. Trouble is reported, never raised: a sidecar's exit code would fail the task."""
    for path in sorted(root.rglob('*')):
        try:
            if path.is_symlink() or not path.is_file() or path.name.startswith('.') or path.suffix in ('.tmp', '.part'):
                continue
            state = path.stat()
            mark = (state.st_mtime_ns, state.st_size, state.st_ino)
            if sent.get(path) != mark:
                bucket.put(f'{prefix}/{path.relative_to(root).as_posix()}', path)
                sent[path] = mark
        except OSError as error:  # also network trouble, or a file renamed in between
            print(f'{path.name}: {error}', file=sys.stderr, flush=True)


if __name__ == '__main__':
    target, done = stage.bucket_of(os.environ), {}
    while True:
        time.sleep(60)
        send(target, pathlib.Path('/results'), f"partial/{os.environ['JOB']}/{os.environ['TASK']}", done)
