"""python3 tests/test_trader_tidy.py (no network, no cluster)"""
import contextlib
import io
import json
import pathlib
import sys
import tempfile
import unittest

HERE = pathlib.Path(__file__).resolve().parent
sys.path[:0] = [str(HERE.parent / 'argocd_applications' / 'workloads' / 'trader')]
import tidy


class Sweep(unittest.TestCase):
    def setUp(self):
        self.root = pathlib.Path(tempfile.mkdtemp())
        for job in ('over-1', 'busy-1'):
            (self.root / job / '0').mkdir(parents=True)
            (self.root / job / '0' / 'state').write_text('x')

    def left(self):
        return sorted(p.name for p in self.root.iterdir())

    def test_folder_of_a_job_that_is_over_goes_and_a_running_jobs_stays(self):
        tidy.sweep(self.root, lambda: {'busy-1'})
        self.assertEqual(self.left(), ['busy-1'])
        self.assertEqual((self.root / 'busy-1' / '0' / 'state').read_text(), 'x')

    def test_job_that_starts_during_the_sweep_keeps_its_folder(self):
        def active():
            (self.root / 'new-1').mkdir(exist_ok=True)
            return {'busy-1'}

        tidy.sweep(self.root, active)
        self.assertEqual(self.left(), ['busy-1', 'new-1'])


class Active(unittest.TestCase):
    def test_names_of_the_jobs_the_cluster_calls_not_completed(self):
        asked = []

        def get(path):
            asked.append(path)
            return json.dumps({'items': [{'metadata': {'name': 'busy-1'}}, {'metadata': {'name': 'busy-2'}}]})

        self.assertEqual(tidy.active_jobs(get), {'busy-1', 'busy-2'})
        self.assertEqual(asked, ['/apis/argoproj.io/v1alpha1/namespaces/trader/workflows'
                                 '?labelSelector=workflows.argoproj.io%2Fcompleted%21%3Dtrue'])


class Main(unittest.TestCase):
    def test_nothing_goes_when_the_cluster_gives_no_usable_answer(self):
        root = pathlib.Path(tempfile.mkdtemp())
        (root / 'job-1').mkdir()

        def refused(path):
            raise OSError('connection refused')

        for get in (refused, lambda path: '<html>', lambda path: '{"kind": "Status"}'):
            with self.subTest(get=get), contextlib.redirect_stderr(io.StringIO()) as said:
                self.assertEqual(tidy.main(root, get), 1)
                self.assertIn('nothing removed', said.getvalue())
                self.assertTrue((root / 'job-1').exists())


if __name__ == '__main__':
    unittest.main()
