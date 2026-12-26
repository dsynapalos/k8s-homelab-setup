"""python3 tests/test_trader_next_item.py (no network, no cluster)"""
import pathlib
import subprocess
import sys
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor

HERE = pathlib.Path(__file__).resolve().parent
sys.path[:0] = [str(HERE.parent / 'argocd_applications' / 'workloads' / 'trader')]
import next_item


class Take(unittest.TestCase):
    def setUp(self):
        self.root = pathlib.Path(tempfile.mkdtemp()) / 'items'

    def take(self, task='0', attempt='a', count=3):
        return next_item.take(self.root, count, task, attempt)

    def test_tasks_share_the_items_until_none_is_left(self):
        self.assertEqual([self.take('0'), self.take('1'), self.take('0'), self.take('1'), self.take('0')], [0, 1, 2, None, None])


class Together(unittest.TestCase):
    def test_no_item_is_given_twice_when_tasks_ask_at_once(self):
        root = pathlib.Path(tempfile.mkdtemp()) / 'items'

        def work(task):
            got = []
            while (item := next_item.take(root, 200, str(task), 'a')) is not None:
                got.append(item)
            return got
        with ThreadPoolExecutor(8) as pool:
            taken = [item for got in pool.map(work, range(8)) for item in got]
        self.assertEqual(sorted(taken), list(range(200)))


class Again(Take):
    def test_a_repeated_task_gets_its_unfinished_item_back(self):
        self.assertEqual((self.take('0', 'first'), self.take('1', 'x')), (0, 1))
        self.assertEqual(self.take('0', 'second'), 0)
        self.assertEqual(self.take('0', 'second'), 2)  # item 0 is finished now
        self.assertIsNone(self.take('0', 'second'))

    def test_an_item_another_task_won_is_not_taken_back(self):
        """The attempt ended between noting the item and winning it."""
        self.take('1', 'x')
        (self.root / 'task-0').write_text('0 first')
        self.assertEqual(self.take('0', 'second'), 1)


class CommandLine(unittest.TestCase):
    ENV = {'TASK_INDEX': '0', 'TASK_ATTEMPT': 'a'}

    def run_script(self, *args):
        script = next_item.__file__
        done = subprocess.run([sys.executable, script, *args], env=self.ENV | {'SHARED': self.folder}, capture_output=True, text=True)
        return done.returncode, done.stdout

    def test_prints_the_number_and_exits_1_after_the_last(self):
        self.folder = tempfile.mkdtemp()
        self.assertEqual([self.run_script('1'), self.run_script('1')], [(0, '0\n'), (1, '')])

    def test_a_wrong_count_is_not_mistaken_for_the_end(self):
        self.folder = tempfile.mkdtemp()
        self.assertEqual([self.run_script(*a)[0] for a in ((), ('x',), ('0',))], [2, 2, 2])


if __name__ == '__main__':
    unittest.main()
