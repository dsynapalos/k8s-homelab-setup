#!/usr/bin/env python3
"""
Discover available storage on Proxmox host for secondary disk provisioning.

This script queries a Proxmox host to identify:
1. The OS disk (the disk backing the `pve` volume group)
2. Secondary disks:
   - disks already initialised as secondary storage on an earlier run
     (their PV belongs to a VG named <VG_NAME>-<N>), reported with that index N
   - raw, unused disks, given the next free indices
3. Existing storage pools that could be used for VM disks

Because disks from an earlier run keep their index, a re-run reports the same
secondary disks (and therefore the same per-node disk spec) as the first run.

Output: JSON with disk information for Ansible consumption

Environment Variables:
  PROXMOX_HOST: Proxmox API host (required)
  PROXMOX_USER: API user (required for API mode)
  PROXMOX_PASSWORD: API password (required for API mode)
  PROXMOX_NODE: Target node name (default: pve)
  PROXMOX_VERIFY_SSL: Verify SSL certificates (default: false)
  VG_NAME: Base name of the secondary volume groups (default: vg-secondary)
  STORAGE_NAME: Base name of the secondary storage pools (default: vm-storage)
"""

import os
import re
import sys
import json
import logging
from proxmoxer import ProxmoxAPI

logging.basicConfig(level=logging.INFO, format="%(levelname)s: %(message)s")


def getenv(key, default=None):
    val = os.environ.get(key)
    return val if val is not None else default


def getenv_bool(key, default=False):
    val = getenv(key, None)
    if val is None:
        return bool(default)
    return val.lower() in ("1", "true", "yes", "on")


def bytes_to_gib(size_bytes):
    """Convert bytes to GiB (base-2)."""
    return size_bytes / (1024 ** 3)


def get_proxmox_connection():
    """Establish connection to Proxmox API."""
    host = getenv("PROXMOX_HOST")
    if not host:
        logging.error("PROXMOX_HOST must be set")
        sys.exit(1)

    token_name = getenv("PROXMOX_TOKEN_NAME")
    token_value = getenv("PROXMOX_TOKEN_VALUE")
    user = getenv("PROXMOX_USER")
    password = getenv("PROXMOX_PASSWORD", getenv("PROXMOX_PASS"))
    verify_ssl = getenv_bool("PROXMOX_VERIFY_SSL", False)
    # Optional CA bundle (PROXMOX_CA_CERT): verify the Proxmox API certificate
    # against it instead of skipping TLS verification.
    _ca_cert = os.environ.get("PROXMOX_CA_CERT", "")
    if _ca_cert:
        if not os.path.isfile(_ca_cert):
            sys.exit(f"PROXMOX_CA_CERT={_ca_cert} does not exist")
        verify_ssl = _ca_cert

    try:
        if token_name and token_value:
            return ProxmoxAPI(host, token_name=token_name, token_value=token_value, verify_ssl=verify_ssl)
        else:
            if not user or not password:
                logging.error("PROXMOX_USER and PROXMOX_PASSWORD must be set")
                sys.exit(1)
            return ProxmoxAPI(host, user=user, password=password, verify_ssl=verify_ssl)
    except Exception as e:
        logging.error(f"Failed to connect to Proxmox API: {e}")
        sys.exit(1)


def get_storage_info(proxmox, node):
    """Get information about Proxmox storage pools.

    Fatal on error: the registered pool names decide which indices new
    secondary disks may use.
    """
    try:
        storages = proxmox.nodes(node).storage.get()
    except Exception as e:
        logging.error(f"Failed to list storage pools on node {node}: {e}")
        sys.exit(1)
    return {s['storage']: s for s in storages}


def get_disk_info(proxmox, node):
    """List the node's physical disks (GET /nodes/{node}/disks/list)."""
    return proxmox.nodes(node).disks.list.get()


def get_volume_groups(proxmox, node):
    """
    Return {vg_name: [pv_device, ...]} from GET /nodes/{node}/disks/lvm.

    The API answers {"children": [{"name": <vg>, "children": [{"name": <pv>}, ...]}, ...]}.
    """
    resp = proxmox.nodes(node).disks.lvm.get() or {}
    vgs = {}
    for vg in resp.get("children", []) or []:
        vg_name = vg.get("name")
        if not vg_name:
            continue
        vgs[vg_name] = [pv.get("name") for pv in (vg.get("children", []) or []) if pv.get("name")]
    return vgs


def pv_on_disk(pv, devpath):
    """True if the PV is the whole disk or one of its partitions (/dev/sda3, /dev/nvme0n1p3)."""
    if not pv or not devpath:
        return False
    return pv == devpath or re.fullmatch(re.escape(devpath) + r"p?\d+", pv) is not None


def secondary_index(vg_name, vg_base_name):
    """Return N for a VG named <vg_base_name>-N, else None."""
    m = re.fullmatch(re.escape(vg_base_name) + r"-(\d+)", vg_name or "")
    return int(m.group(1)) if m else None


def classify_disks(disks, vgs, vg_base_name, storage_base_name, storage_names=()):
    """
    Split the node's disks into OS disk, secondary disks and other disks.

    Pure function (no API calls) so the classification can be tested offline.
    """
    result = {
        "os_disk": None,
        "secondary_disks": [],
        "existing_storage_pools": [],
        "total_secondary_gib": 0,
    }

    existing = []
    new = []
    other_used = []
    for disk in disks:
        devpath = disk.get('devpath', '')
        size_bytes = disk.get('size', 0) or 0
        size_gib = round(bytes_to_gib(size_bytes), 1)
        used = disk.get('used', '') or ''

        disk_info = {
            "devpath": devpath,
            "size_bytes": size_bytes,
            "size_gib": size_gib,
            "model": disk.get('model', 'unknown'),
            "serial": disk.get('serial', 'unknown'),
            "type": disk.get('type', 'unknown'),
            "used": used,
            "gpt": disk.get('gpt', 0),
        }

        disk_vgs = sorted(vg for vg, pvs in vgs.items() if any(pv_on_disk(pv, devpath) for pv in pvs))
        indices = sorted(i for i in (secondary_index(vg, vg_base_name) for vg in disk_vgs) if i is not None)

        if indices:
            # Initialised as secondary storage by an earlier run: keep its index
            idx = indices[0]
            disk_info.update({"index": idx, "existing": True})
            existing.append(disk_info)
            logging.info(f"Existing secondary disk: {devpath} ({size_gib} GiB) - VG {vg_base_name}-{idx}")
        elif 'pve' in disk_vgs:
            result["os_disk"] = disk_info
            logging.info(f"OS disk identified: {devpath} ({size_gib} GiB) - VG pve")
        elif not used:
            new.append(disk_info)
        else:
            # Used for something else (ZFS, another VG, mounted, BIOS boot, ...): never touch it
            other_used.append(disk_info)
            logging.info(f"Disk in use: {devpath} ({size_gib} GiB) - {used}")

    if result["os_disk"] is None and other_used:
        # No `pve` VG (e.g. a ZFS install): report the first in-use disk, for display only
        result["os_disk"] = other_used[0]

    # New disks get indices after every index already taken by a secondary VG or a
    # registered secondary storage pool, so they never collide with earlier pools.
    taken = {d["index"] for d in existing}
    for sname in storage_names:
        m = re.fullmatch(re.escape(storage_base_name) + r"-(\d+)", sname or "")
        if m:
            taken.add(int(m.group(1)))
    next_idx = max(taken, default=0) + 1
    for disk_info in new:
        disk_info.update({"index": next_idx, "existing": False})
        next_idx += 1
        logging.info(f"Secondary disk available: {disk_info['devpath']} ({disk_info['size_gib']} GiB) "
                     f"-> index {disk_info['index']}")

    for disk_info in existing + new:
        disk_info["vg_name"] = f"{vg_base_name}-{disk_info['index']}"
        disk_info["storage_name"] = f"{storage_base_name}-{disk_info['index']}"

    result["secondary_disks"] = sorted(existing + new, key=lambda d: d["index"])
    result["total_secondary_gib"] = round(sum(d["size_gib"] for d in result["secondary_disks"]), 1)
    return result


def discover_secondary_disks(proxmox, node, vg_base_name, storage_base_name):
    """
    Discover disks for secondary storage provisioning.

    API failures are fatal: continuing with an empty disk list would silently
    provision infra VMs without their Rook disks.
    """
    try:
        disks = get_disk_info(proxmox, node)
    except Exception as e:
        logging.error(f"Could not list disks on node {node}: {e}")
        sys.exit(1)
    try:
        vgs = get_volume_groups(proxmox, node)
    except Exception as e:
        logging.error(f"Could not list LVM volume groups on node {node}: {e}")
        sys.exit(1)

    storages = get_storage_info(proxmox, node)
    result = classify_disks(disks or [], vgs, vg_base_name, storage_base_name, storages.keys())

    for name, storage in storages.items():
        if storage.get('type') in ('lvmthin', 'lvm', 'dir', 'zfspool'):
            result["existing_storage_pools"].append({
                "name": name,
                "type": storage.get('type'),
                "content": storage.get('content', ''),
                "total": storage.get('total', 0),
                "avail": storage.get('avail', 0),
                "used": storage.get('used', 0),
            })

    return result


def main():
    node = getenv("PROXMOX_NODE", "pve")
    vg_base_name = getenv("VG_NAME", "vg-secondary")
    storage_base_name = getenv("STORAGE_NAME", "vm-storage")

    logging.info(f"Discovering storage on Proxmox node: {node}")

    proxmox = get_proxmox_connection()

    result = discover_secondary_disks(proxmox, node, vg_base_name, storage_base_name)
    
    # Output as JSON for Ansible consumption
    print(json.dumps(result, indent=2))
    
    return 0


if __name__ == "__main__":
    sys.exit(main())
