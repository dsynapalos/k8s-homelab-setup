#!/usr/bin/env bash
# One-time bootstrap: Python virtualenv + Ansible dependencies.
# The entry points (python3 setup-clusters.py etc.) re-exec under .venv
# automatically, so there is no need to activate it afterwards.
set -euo pipefail
cd "$(dirname "$0")"

sudo apt install -y python3 python3-pip python3-venv
python3 -m venv .venv
.venv/bin/pip install --upgrade pip
.venv/bin/pip install -r requirements.txt
