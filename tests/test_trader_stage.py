"""python3 tests/test_trader_stage.py (no network, no cluster)"""
import contextlib
import hashlib
import io
import os
import pathlib
import sys
import tarfile
import tempfile
import unittest
import unittest.mock
from datetime import datetime, timezone

HERE = pathlib.Path(__file__).resolve().parent
sys.path[:0] = [str(HERE), str(HERE.parent / 'argocd_applications' / 'workloads' / 'trader')]
import stage


class Signature(unittest.TestCase):
    """Expected signatures: AWS docs, "Signature Calculations for the Authorization Header", examples 3 and 4."""
    KEYS = ('AKIAIOSFODNN7EXAMPLE', 'wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY')
    NOW = datetime(2013, 5, 24, tzinfo=timezone.utc)

    def signature(self, query):
        headers = stage.signed('GET', 'examplebucket.s3.amazonaws.com', '/', query, self.KEYS, self.NOW)
        return headers['Authorization'].rpartition('Signature=')[2]

    def test_a_query_without_value(self):
        self.assertEqual(self.signature({'lifecycle': ''}), 'fea454ca298b7da1c68078a5d1bdbfbbe0d65c699e0f91ac7a200a0136783543')

    def test_a_listing(self):
        self.assertEqual(self.signature({'prefix': 'J', 'max-keys': '2'}), '34b48302e7b5fa45bde8084f4b7868a86f0a534bc59db6670ed5711ef69dc6f7')


class FakeBucket:
    """The S3 boundary: names to contents."""

    def __init__(self, **files):
        self.files, self.fetched = {k.replace('__', '/'): v for k, v in files.items()}, []

    def list(self, prefix):
        return [(k, hashlib.md5(v).hexdigest(), len(v)) for k, v in sorted(self.files.items()) if k.startswith(prefix)]

    def fetch(self, key, file):
        self.fetched.append(key)
        file.write_bytes(self.files[key])
        return hashlib.md5(self.files[key]).hexdigest()


class Wanted(unittest.TestCase):
    BUCKET = FakeBucket(tab__a=b'a', tab__ab=b'ab', other=b'o')

    def keys(self, text):
        return [found[0] for found in stage.wanted(self.BUCKET, text)]

    def test_a_key_means_exactly_that_file(self):
        self.assertEqual(self.keys('tab/a'), ['tab/a'])

    def test_a_folder_means_everything_below_it(self):
        self.assertEqual(self.keys('tab/\n\nother\n'), ['tab/a', 'tab/ab', 'other'])

    def test_a_file_asked_for_twice_comes_once(self):
        self.assertEqual(self.keys('tab/\ntab/a'), ['tab/a', 'tab/ab'])

    def test_a_missing_file_stops_the_job(self):
        with self.assertRaisesRegex(stage.StageError, 'not in the bucket: nope'):
            self.keys('nope')

    def test_a_key_that_would_leave_the_folder_is_refused(self):
        for key in ('../x', '/x', 'a/../../x'):
            with self.assertRaisesRegex(stage.StageError, 'not a usable key'):
                self.keys(key)


class Cache(unittest.TestCase):
    def setUp(self):
        self.root = pathlib.Path(tempfile.mkdtemp())
        self.bucket = FakeBucket(tab__a=b'aaaa', b=b'bbbb', c=b'cccc')

    def provide(self, text, pod='pod-1', limit=100, now=1000.0):
        files = stage.wanted(self.bucket, text)
        stage.provide(self.bucket, files, self.root, pod, limit, now)
        return self.root / 'views' / pod

    def test_the_file_appears_under_its_key(self):
        self.assertEqual((self.provide('tab/a') / 'tab' / 'a').read_bytes(), b'aaaa')

    def test_the_second_pod_downloads_nothing(self):
        self.provide('tab/a')
        view = self.provide('tab/a', 'pod-2')
        self.assertEqual((self.bucket.fetched, (view / 'tab' / 'a').read_bytes()), (['tab/a'], b'aaaa'))

    def test_changed_contents_are_downloaded_again(self):
        self.provide('b')
        self.bucket.files['b'] = b'new!'
        self.assertEqual((self.provide('b', 'pod-2') / 'b').read_bytes(), b'new!')

    def test_the_longest_unused_goes_first_when_the_limit_is_passed(self):
        self.provide('tab/a', 'p1', 8, 1000.0)
        self.provide('b', 'p2', 8, 2000.0)
        self.provide('tab/a', 'p3', 8, 3000.0)
        self.provide('c', 'p4', 8, 4000.0)
        self.provide('tab/a', 'p5', 8, 5000.0)
        self.assertEqual(self.bucket.fetched, ['tab/a', 'b', 'c'])

    def test_a_running_pod_keeps_a_file_that_is_thrown_out(self):
        view = self.provide('b', 'p1', 4, 1000.0)
        self.provide('c', 'p2', 4, 2000.0)
        self.assertEqual((view / 'b').read_bytes(), b'bbbb')

    def test_a_job_larger_than_the_limit_is_refused_before_downloading(self):
        with self.assertRaisesRegex(stage.StageError, 'limit'):
            self.provide('b\nc', limit=7)
        self.assertEqual(self.bucket.fetched, [])

    def test_a_damaged_download_is_not_kept(self):
        self.bucket.fetch = lambda key, file: file.write_bytes(b'xxxx')
        with self.assertRaisesRegex(stage.StageError, 'damaged'):
            self.provide('b')
        self.assertEqual(list((self.root / 'objects').iterdir()), [])

    def test_views_of_pods_gone_for_a_day_are_removed(self):
        old = self.provide('b', 'old')
        os.utime(old, (1000, 1000))
        self.provide('b', 'new', now=1000 + stage.DAY + 1)
        self.assertFalse(old.exists())


class Bundle(unittest.TestCase):
    def bundle(self, name):
        out = io.BytesIO()
        with tarfile.open(fileobj=out, mode='w:gz') as tar:
            entry = tarfile.TarInfo(name)
            entry.size = 2
            tar.addfile(entry, io.BytesIO(b'ok'))
        return FakeBucket(inputs__x=out.getvalue())

    def test_unpacks_keeping_the_folders(self):
        into = pathlib.Path(tempfile.mkdtemp())
        stage.unpack(self.bundle('docs/run.py'), 'inputs/x', into)
        self.assertEqual((into / 'docs' / 'run.py').read_bytes(), b'ok')

    def test_refuses_a_file_outside_the_folder(self):
        with self.assertRaises(stage.StageError):
            stage.unpack(self.bundle('../evil'), 'inputs/x', pathlib.Path(tempfile.mkdtemp()))


class Scratch(unittest.TestCase):
    def test_removes_only_what_nobody_touched_for_a_week(self):
        root, now = pathlib.Path(tempfile.mkdtemp()), 100 * stage.DAY
        for job, age in (('old', 7.1), ('fresh', 6.9)):
            (root / job / '0').mkdir(parents=True)
            (root / job / '0' / 'state').write_text('s')
            for path in (root / job / '0' / 'state', root / job / '0', root / job):
                os.utime(path, (now - age * stage.DAY,) * 2)
        (root / 'in-use' / '0').mkdir(parents=True)
        (root / 'in-use' / '0' / 'state').write_text('s')
        os.utime(root / 'in-use' / '0' / 'state', (now, now))
        os.utime(root / 'in-use' / '0', (0, 0))
        os.utime(root / 'in-use', (0, 0))
        stage.tidy(root, now)
        self.assertEqual(sorted(p.name for p in root.iterdir()), ['fresh', 'in-use'])


class Main(unittest.TestCase):
    def run_stage(self, bucket, **env):
        self.root = pathlib.Path(tempfile.mkdtemp())
        for name in ('input', 'cache', 'scratch'):
            (self.root / name).mkdir()
        given = {'STAGE_ROOT': str(self.root), 'POD': 'p', 'JOB': 'j', 'TASK': '3', 'CACHE_LIMIT': '100'} | env
        return stage.main(given, bucket)

    def test_with_nothing_to_fetch_only_the_scratch_folder_is_made_for_any_user(self):
        self.assertEqual(self.run_stage(FakeBucket()), 0)
        self.assertEqual((self.root / 'scratch' / 'j' / '3').stat().st_mode & 0o777, 0o777)
        self.assertEqual((self.root / 'input').stat().st_mode & 0o777, 0o777)

    def test_the_tasks_of_a_job_get_a_common_folder_any_user_can_write(self):
        self.run_stage(FakeBucket())
        self.assertEqual((self.root / 'scratch' / 'j' / 'shared').stat().st_mode & 0o777, 0o777)

    def test_data_goes_to_the_view_of_this_pod(self):
        self.assertEqual(self.run_stage(FakeBucket(tab__a=b'a'), DATA_KEYS='tab/'), 0)
        self.assertEqual((self.root / 'cache' / 'views' / 'p' / 'tab' / 'a').read_bytes(), b'a')

    def test_a_retry_finds_its_scratch_files(self):
        self.run_stage(FakeBucket())
        root = self.root
        (root / 'scratch' / 'j' / '3' / 'state').write_text('minute 7')
        stage.main({'STAGE_ROOT': str(root), 'POD': 'p2', 'JOB': 'j', 'TASK': '3', 'CACHE_LIMIT': '100'}, FakeBucket())
        self.assertEqual((root / 'scratch' / 'j' / '3' / 'state').read_text(), 'minute 7')

    def test_a_missing_file_fails_the_task(self):
        with contextlib.redirect_stderr(io.StringIO()) as err:
            code = self.run_stage(FakeBucket(), DATA_KEYS='nope')
        self.assertEqual((code, err.getvalue()), (1, 'not in the bucket: nope\n'))


class Output(unittest.TestCase):
    """The client's `status` shows the last line while a task is being prepared."""

    def lines(self, root, pod):
        env = {'STAGE_ROOT': str(root), 'POD': pod, 'JOB': 'j', 'TASK': '0', 'CACHE_LIMIT': '9000000', 'DATA_KEYS': 'big'}
        with contextlib.redirect_stdout(io.StringIO()) as out:
            stage.main(env, FakeBucket(big=bytes(3_000_000)))
        return out.getvalue().splitlines()

    def test_names_the_file_being_fetched_and_says_when_the_files_are_ready(self):
        root = pathlib.Path(tempfile.mkdtemp())
        (root / 'input').mkdir()
        (root / 'cache').mkdir()
        first, second = self.lines(root, 'p1'), self.lines(root, 'p2')
        self.assertEqual((first[0], first[-1]), ('fetching big (3 MB)', 'files ready'))
        self.assertNotIn('fetching big (3 MB)', second)


class Copy(unittest.TestCase):
    def test_a_large_file_reaches_the_disk_in_steps(self):
        """Unwritten data counts as the container's memory: 2.8 GB at once got it killed (2026-12-25)."""
        data, unwritten, sizes = os.urandom(2 * stage.STEP + 5), [0], []
        with tempfile.TemporaryFile() as out:
            def fsync(_):
                sizes.append(out.tell() - unwritten[0])
                unwritten[0] = out.tell()
            with unittest.mock.patch('os.fsync', fsync):
                stage.copy(io.BytesIO(data), out)
            out.seek(0)
            self.assertEqual(out.read(), data)
        self.assertEqual(sizes, [stage.STEP, stage.STEP, 5])


class Checksum(unittest.TestCase):
    def test_copying_returns_the_checksum(self):
        with tempfile.TemporaryFile() as out:
            self.assertEqual(stage.copy(io.BytesIO(b'abc'), out), '900150983cd24fb0d6963f7d28e17f72')  # RFC 1321, A.5

    def test_the_checksum_of_the_download_decides(self):
        """No second read of the file: that doubled the time for 2.8 GB."""
        bucket, root = FakeBucket(b=b'bbbb'), pathlib.Path(tempfile.mkdtemp())
        bucket.fetch = lambda key, file: file.write_bytes(b'bbbb') and '0' * 32
        with self.assertRaisesRegex(stage.StageError, 'damaged'):
            stage.provide(bucket, stage.wanted(bucket, 'b'), root, 'p', 100, 1000.0)


class Turns(unittest.TestCase):
    def test_only_a_download_waits_for_other_downloads(self):
        bucket, root, turns = FakeBucket(a=b'aa', b=b'bb'), pathlib.Path(tempfile.mkdtemp()), []

        def provide(text, pod):
            stage.provide(bucket, stage.wanted(bucket, text), root, pod, 100, 1000.0,
                          filling=lambda: turns.append(pod) or contextlib.nullcontext())
        provide('a', 'first')
        provide('a', 'cached')
        provide('a\nb', 'half')
        self.assertEqual(turns, ['first', 'half'])
        self.assertEqual((root / 'views' / 'cached' / 'a').read_bytes(), b'aa')


if __name__ == '__main__':
    unittest.main()
