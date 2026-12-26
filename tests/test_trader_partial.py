"""python3 tests/test_trader_partial.py (no network, no cluster)"""
import contextlib
import hashlib
import io
import os
import pathlib
import sys
import tempfile
import unittest
import unittest.mock
from datetime import datetime, timezone

HERE = pathlib.Path(__file__).resolve().parent
sys.path[:0] = [str(HERE.parent / 'argocd_applications' / 'workloads' / 'trader')]
import partial
import stage


class FakeBucket:
    def __init__(self):
        self.puts, self.broken = [], False

    def put(self, key, file):
        if self.broken:
            raise OSError('connection refused')
        self.puts.append((key, file.read_bytes()))


class Send(unittest.TestCase):
    def setUp(self):
        self.root, self.bucket, self.sent = pathlib.Path(tempfile.mkdtemp()), FakeBucket(), {}
        (self.root / 'sub').mkdir()

    def send(self):
        partial.send(self.bucket, self.root, 'partial/job-x/2', self.sent)
        puts, self.bucket.puts = self.bucket.puts, []
        return puts

    def test_finished_files_are_sent_once_and_again_after_a_change(self):
        (self.root / 'a').write_text('1')
        (self.root / 'sub' / 'b').write_text('2')
        self.assertEqual(self.send(), [('partial/job-x/2/a', b'1'), ('partial/job-x/2/sub/b', b'2')])
        self.assertEqual(self.send(), [])
        (self.root / 'a').write_text('longer')
        self.assertEqual(self.send(), [('partial/job-x/2/a', b'longer')])

    def test_files_still_being_written_are_left_out(self):
        for name in ('x.tmp', 'x.part', '.x'):
            (self.root / name).write_text('half')
        self.assertEqual(self.send(), [])
        (self.root / 'x.tmp').rename(self.root / 'x')
        self.assertEqual(self.send(), [('partial/job-x/2/x', b'half')])

    def test_links_are_not_followed(self):
        (self.root / 'link').symlink_to('/etc/hostname')
        self.assertEqual(self.send(), [])

    def test_a_failed_upload_is_tried_again_next_time(self):
        (self.root / 'a').write_text('1')
        self.bucket.broken = True
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(self.send(), [])
        self.bucket.broken = False
        self.assertEqual(self.send(), [('partial/job-x/2/a', b'1')])


class Put(unittest.TestCase):
    def test_the_file_is_sent_with_its_size_and_a_signature(self):
        file = pathlib.Path(tempfile.mkdtemp()) / 'a b'
        file.write_bytes(b'hello')
        seen = {}

        def urlopen(request, timeout):
            seen.update(method=request.method, url=request.full_url, body=request.data.read(), **dict(request.header_items()))
            return contextlib.nullcontext()
        with unittest.mock.patch('urllib.request.urlopen', urlopen):
            stage.bucket_of({'AWS_ENDPOINT_URL': 'http://s3', 'BUCKET_NAME': 'b', 'AWS_ACCESS_KEY_ID': 'k',
                             'AWS_SECRET_ACCESS_KEY': 's'}).put('partial/a b', file)
        self.assertEqual((seen['method'], seen['url'], seen['body'], seen['Content-length']), ('PUT', 'http://s3/b/partial/a%20b', b'hello', '5'))
        self.assertEqual(seen['X-amz-content-sha256'], 'UNSIGNED-PAYLOAD')  # S3 docs: allowed instead of a hash of the body


if __name__ == '__main__':
    unittest.main()
