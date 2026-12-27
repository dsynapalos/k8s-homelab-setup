"""python3 tests/test_create_vm.py (no network, no Proxmox)"""
import contextlib
import io
import logging
import os
import pathlib
import sys
import types
import unittest
from unittest import mock

HERE = pathlib.Path(__file__).resolve().parent
sys.path[:0] = [str(HERE.parent / 'roles' / 'provision_infra' / 'files')]
sys.modules['proxmoxer'] = types.SimpleNamespace(ProxmoxAPI=None)
import create_vm

logging.disable(logging.CRITICAL)


def created_with(**settings):
    """Run the script against a fake Proxmox API; return the VM it asks for."""
    api = mock.MagicMock()
    node = api.nodes.return_value
    node.qemu.get.return_value = []
    node.storage.get.return_value = [{'storage': 'local-lvm', 'content': 'images'}]
    node.tasks.return_value.status.get.return_value = {'status': 'stopped', 'exitstatus': 'OK'}
    env = {'PROXMOX_HOST': 'pve.example', 'PROXMOX_USER': 'u', 'PROXMOX_PASSWORD': 'p',
           'VMID': '105', 'START_VM': '0', **settings}
    with mock.patch.dict(os.environ, env, clear=True), \
            mock.patch.object(create_vm, 'ProxmoxAPI', return_value=api), \
            contextlib.redirect_stdout(io.StringIO()):
        create_vm.main()
    return node.qemu.post.call_args.kwargs


class SecondaryDisks(unittest.TestCase):
    def test_every_secondary_disk_returns_freed_space_to_the_host(self):
        vm = created_with(SECONDARY_DISKS='vm-storage-1:476,vm-storage-2:447')
        self.assertEqual(vm['scsi1'], 'vm-storage-1:476,discard=on')
        self.assertEqual(vm['scsi2'], 'vm-storage-2:447,discard=on')


if __name__ == '__main__':
    unittest.main()
