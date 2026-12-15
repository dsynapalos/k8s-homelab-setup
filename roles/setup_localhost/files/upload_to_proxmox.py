#!/usr/bin/env python3
import os
import re
import sys
import time

try:
    from proxmoxer import ProxmoxAPI
except Exception as e:
    print('Missing dependency proxmoxer:', e)
    sys.exit(10)


def str2bool(v):
    return str(v).lower() in ('1', 'true', 'yes')


# The upload POST returns once the file has reached the node; the copy into the
# storage runs as a task afterwards. Wait for it before reporting success.
TASK_TIMEOUT = int(os.environ.get('UPLOAD_TASK_TIMEOUT', '900'))
TASK_POLL_INTERVAL = 3
_TASK_WARNINGS_RE = re.compile(r'^WARNINGS: \d+$')


def task_succeeded(exitstatus):
    return exitstatus == 'OK' or bool(_TASK_WARNINGS_RE.match(exitstatus or ''))


def wait_for_task(proxmox, node, upid, timeout=TASK_TIMEOUT):
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            status = proxmox.nodes(node).tasks(upid).status.get()
        except Exception as e:
            print(f'Error checking task status: {e}', file=sys.stderr)
            time.sleep(TASK_POLL_INTERVAL)
            continue
        if status.get('status') == 'stopped':
            exitstatus = status.get('exitstatus', '')
            if task_succeeded(exitstatus):
                return True
            print(f'Upload task {upid} failed: {exitstatus}', file=sys.stderr)
            return False
        time.sleep(TASK_POLL_INTERVAL)
    print(f'Upload task {upid} did not finish within {timeout} seconds', file=sys.stderr)
    return False

PROXMOX_HOST = os.environ.get('PROXMOX_HOST')
PROXMOX_USER = os.environ.get('PROXMOX_USER')
PROXMOX_PASSWORD = os.environ.get('PROXMOX_PASSWORD')
PROXMOX_VERIFY_SSL = os.environ.get('PROXMOX_VERIFY_SSL', 'false')
PROXMOX_NODE = os.environ.get('PROXMOX_NODE')
PROXMOX_STORAGE = os.environ.get('PROXMOX_STORAGE')
IMAGE = os.environ.get('IMAGE')

if not (PROXMOX_HOST and PROXMOX_USER and PROXMOX_PASSWORD and PROXMOX_NODE and PROXMOX_STORAGE and IMAGE):
    print('Missing required environment variables')
    sys.exit(3)

verify_ssl = str2bool(PROXMOX_VERIFY_SSL)
# Optional CA bundle (PROXMOX_CA_CERT): verify the Proxmox API certificate
# against it instead of skipping TLS verification.
_ca_cert = os.environ.get("PROXMOX_CA_CERT", "")
if _ca_cert:
    if not os.path.isfile(_ca_cert):
        sys.exit(f"PROXMOX_CA_CERT={_ca_cert} does not exist")
    verify_ssl = _ca_cert

try:
    proxmox = ProxmoxAPI(PROXMOX_HOST, user=PROXMOX_USER, password=PROXMOX_PASSWORD, verify_ssl=verify_ssl)
except Exception as e:
    print('Failed to connect to Proxmox API:', e)
    sys.exit(4)

candidates = []
# Also try relative to this script's directory (role files dir)
script_dir = os.path.dirname(os.path.realpath(__file__))
candidates.append(os.path.join(script_dir, 'iso', IMAGE))

# Also try absolute path in case full path was provided
candidates.append(IMAGE)

iso_path = None
for p in candidates:
    if p and os.path.exists(p):
        iso_path = p
        break

if not iso_path:
    print('ISO not found. Tried paths:')
    for p in candidates:
        print(' -', p)
    sys.exit(5)

try:
    with open(iso_path, 'rb') as f:
        print(f'Uploading {iso_path} to storage {PROXMOX_STORAGE} on node {PROXMOX_NODE}...')
        resp = proxmox.nodes(PROXMOX_NODE).storage(PROXMOX_STORAGE).upload.post(filename=f, content='iso')
except Exception as e:
    print('Upload failed:', e)
    sys.exit(2)

# Recent Proxmox versions return the UPID of the task that moves the file into
# the storage; older ones return nothing and finish synchronously.
if isinstance(resp, str) and resp.startswith('UPID:'):
    if not wait_for_task(proxmox, PROXMOX_NODE, resp):
        sys.exit(2)
print('Upload completed, response:', resp)
sys.exit(0)
