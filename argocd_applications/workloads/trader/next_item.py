"""Hands out the numbers 0 to N-1 among the tasks of one job, so a fast node does more.

    while i=$(python /tools/next_item.py 50); do python work.py "$i" || exit 1; done

Prints the next number, or exits 1 when none is left. One call at a time per task.
Standard library only. Tests: tests/test_trader_next_item.py
"""
import os
import pathlib
import sys
import tempfile


def claim(root, item, task):
    """Exactly one task gets the item: creating a hard link either works or finds the name taken."""
    with tempfile.NamedTemporaryFile('w', dir=root) as file:
        file.write(task)
        file.flush()
        try:
            os.link(file.name, root / f'{item}.claim')
        except FileExistsError:
            return False
    return True


def take(root, count, task, attempt):
    """`attempt` differs when the task is repeated: then it gets the item it had not finished."""
    root.mkdir(exist_ok=True)
    note = root / f'task-{task}'  # noted before the claim, so an item is never lost in between
    if note.exists():
        item, _, before = note.read_text().partition(' ')
        held = root / f'{item}.claim'
        if before != attempt and held.exists() and held.read_text() == task:
            note.write_text(f'{item} {attempt}')
            return int(item)
    for item in range(count):
        if (root / f'{item}.claim').exists():
            continue
        note.write_text(f'{item} {attempt}')
        if claim(root, item, task):
            return item
    note.unlink(missing_ok=True)
    return None


def main(args, env):
    if len(args) != 1 or not args[0].isdecimal() or int(args[0]) < 1:
        print('usage: next_item.py COUNT', file=sys.stderr)
        return 2
    item = take(pathlib.Path(env.get('SHARED', '/shared')) / 'items', int(args[0]), env['TASK_INDEX'], env['TASK_ATTEMPT'])
    if item is None:
        return 1
    print(item)
    return 0


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:], os.environ))
