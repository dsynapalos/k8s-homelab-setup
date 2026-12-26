"""Removes the scratch folders of jobs that are over (CronJob "scratch-tidy", scratch-tidy.yaml).

Standard library only. Tests: tests/test_trader_tidy.py
"""
import json
import pathlib
import shutil
import ssl
import sys
import urllib.parse
import urllib.request


def sweep(root, active):
    """`active` gives the names of all jobs not over. Folders are listed first: a job that starts in between is safe."""
    folders = list(root.iterdir())
    busy = active()
    for folder in folders:
        if folder.name not in busy:
            print(f'removing {folder.name}', flush=True)
            shutil.rmtree(folder, ignore_errors=True)


def active_jobs(get):
    """Argo labels a workflow once it is over; a cancelled one too."""
    query = urllib.parse.urlencode({'labelSelector': 'workflows.argoproj.io/completed!=true'})
    answer = json.loads(get(f'/apis/argoproj.io/v1alpha1/namespaces/trader/workflows?{query}'))
    return {item['metadata']['name'] for item in answer['items']}


def main(root, get):
    try:
        sweep(root, lambda: active_jobs(get))
    except (OSError, ValueError, KeyError) as error:  # OSError covers network trouble
        print(f'nothing removed: {error!r}', file=sys.stderr)
        return 1
    return 0


ACCOUNT = pathlib.Path('/var/run/secrets/kubernetes.io/serviceaccount')


def cluster(path):
    request = urllib.request.Request('https://kubernetes.default.svc' + path,
                                     headers={'Authorization': f"Bearer {(ACCOUNT / 'token').read_text()}"})
    with urllib.request.urlopen(request, context=ssl.create_default_context(cafile=ACCOUNT / 'ca.crt'), timeout=30) as answer:
        return answer.read()


if __name__ == '__main__':
    sys.exit(main(pathlib.Path('/work/scratch'), cluster))
