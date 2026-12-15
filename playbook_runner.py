"""Shared launcher for the Python entry points.

Every entry point (setup-clusters.py, setup-applications.py, cleanup-clusters.py,
expose-ca.py) runs exactly one playbook through ansible_runner. This module holds
the common logic so the entry points stay one-liners:

- re-executes under the project virtualenv if ansible_runner is not importable
- loads .env (fails fast if it is missing)
- removes stale ansible_runner state from previous runs
- runs the playbook without writing the environment to env/envvars
- strips the environment (which holds .env secrets) from artifacts/*/command
- exits with the playbook's return code so failures are visible to the shell
"""
import glob
import json
import os
import shutil
import sys
import time

DIR_PATH = os.path.dirname(os.path.realpath(__file__))
VENV_BIN = os.path.join(DIR_PATH, '.venv', 'bin')
VENV_PYTHON = os.path.join(VENV_BIN, 'python')
ARTIFACT_PATH = os.path.join(DIR_PATH, 'artifacts')
ENVVARS_PATH = os.path.join(DIR_PATH, 'env', 'envvars')
DOTENV_PATH = os.path.join(DIR_PATH, '.env')


def _ensure_venv():
    """Re-exec under .venv/bin/python when ansible_runner is not importable."""
    try:
        import ansible_runner  # noqa: F401
        import dotenv  # noqa: F401
    except ImportError:
        # The venv's python is a symlink to the system interpreter, so compare
        # sys.prefix (not the resolved executable) to tell whether we are in it.
        in_venv = os.path.realpath(sys.prefix) == os.path.realpath(os.path.dirname(VENV_BIN))
        if os.path.exists(VENV_PYTHON) and not in_venv and not os.environ.get('CLUSTER_SETUP_REEXEC'):
            os.environ['CLUSTER_SETUP_REEXEC'] = '1'
            os.execv(VENV_PYTHON, [VENV_PYTHON] + sys.argv)
        sys.exit("ansible_runner is not installed. Run ./init.sh first to create the .venv.")


def _remove(path):
    try:
        if os.path.isdir(path):
            shutil.rmtree(path)
        elif os.path.isfile(path):
            os.remove(path)
    except OSError as exc:
        print(f"warning: could not remove {path}: {exc}", file=sys.stderr)


def _scrub_command_artifacts():
    """Drop the 'env' block ansible_runner writes into artifacts/<id>/command.

    It contains the full process environment, including PROXMOX_API_PASSWORD
    and REPOSITORY_TOKEN from .env. The command line and cwd are kept for
    debugging.
    """
    for command_file in glob.glob(os.path.join(ARTIFACT_PATH, '*', 'command')):
        try:
            with open(command_file, encoding='utf-8') as f:
                data = json.load(f)
            if isinstance(data, dict) and 'env' in data:
                data.pop('env')
                with open(command_file, 'w', encoding='utf-8') as f:
                    json.dump(data, f)
        except (OSError, ValueError) as exc:
            print(f"warning: could not scrub {command_file}: {exc}", file=sys.stderr)


def run(playbook, timed=True, cleanup_after=False):
    """Run a playbook from the repository root and exit with its return code."""
    _ensure_venv()
    import ansible_runner
    from dotenv import load_dotenv

    if not os.path.isfile(DOTENV_PATH):
        sys.exit(f"{DOTENV_PATH} not found. Copy example.env to .env and fill it in.")
    load_dotenv(DOTENV_PATH)

    # Clean ansible_runner state so stale cached env vars never override .env
    for path in (ARTIFACT_PATH, ENVVARS_PATH):
        _remove(path)

    env = os.environ.copy()
    env['PATH'] = f"{VENV_BIN}:{env.get('PATH', '')}"
    env['ANSIBLE_STDOUT_CALLBACK'] = 'yaml'

    start_time = time.time()
    try:
        r = ansible_runner.run(
            private_data_dir=DIR_PATH,
            playbook=os.path.join(DIR_PATH, playbook),
            envvars=env,
            suppress_env_files=True,
        )
    finally:
        _scrub_command_artifacts()
        _remove(ENVVARS_PATH)

    print(r.stats)
    if timed:
        minutes, seconds = divmod(int(time.time() - start_time), 60)
        print(f"--- {minutes}:{seconds:02d} ---")

    if cleanup_after:
        _remove(ARTIFACT_PATH)

    rc = r.rc if isinstance(r.rc, int) else 1
    if r.status != 'successful' and rc == 0:
        rc = 1
    sys.exit(rc)
