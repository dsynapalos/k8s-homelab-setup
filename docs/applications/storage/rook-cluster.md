# Rook-Ceph Cluster

## What It Does

Defines the actual Ceph storage cluster running inside Kubernetes — the monitors, managers, OSDs, metadata servers, and RADOS gateway. It also creates the storage pools and StorageClasses that workloads use to request persistent volumes.

## Why It's Here

When `ENABLE_ROOK=true`, the cluster needs persistent storage without relying on external infrastructure. Rook-Ceph turns raw block devices attached to infra-role worker VMs into a fully functional distributed storage system, providing block, filesystem, and object storage — all managed through Kubernetes CRDs.

This is what actually stores data for Matrix (Synapse DB), Thanos (metric blocks), and any other stateful workload.

## How It's Configured

**Ceph version**: v20.2.5 (Tentacle stable)

**CephX key rotation** (`security.cephx.daemon`): `keyRotationPolicy: KeyGeneration`, `keyGeneration: 2` — the Rook quick-resolution for CVE-2025-30156. Ceph ≥ 19.2.6/20.2.4 reports `HEALTH_ERR` until the daemon keys are rotated, so the rotation was applied in the same change as the Tentacle image. Daemon keys now use `aes256k`; CSI and rbd-mirror keys are not rotated and stay on `aes` (node kernels < 7.0). Check progress with `kubectl get cephcluster -n rook-ceph rook-ceph -o jsonpath='{.status.cephx}'`. `disruptionManagement.pgHealthCheckTimeout` was removed — Rook 1.21 documents it as having no effect.

**Multi-node replication**: All pools use 2-way replication with `failureDomain: host`, ensuring data survives the loss of an entire worker node. MON quorum (3 instances) and MGR standby provide control-plane redundancy for Ceph itself.

### Core Components

| Component | Count | Purpose |
|-----------|-------|---------|
| **MON** (Monitor) | 3 | Maintains cluster map and consensus (quorum) |
| **MGR** (Manager) | 2 (active + standby) | Metrics, dashboard, pg_autoscaler module |
| **OSD** (Object Storage Daemon) | Per-disk | One per raw block device, stores actual data |
| **MDS** (Metadata Server) | 1 active, 1 standby | Required for CephFS filesystem access |
| **RGW** (RADOS Gateway) | 2 | S3-compatible API for object storage |

### Storage Discovery

```yaml
storage:
  useAllNodes: true
  useAllDevices: false
  deviceFilter: "^sd[b-z]"
```

Discovery runs on all nodes, but placement (see below) restricts OSD pods to infra-role nodes. The `deviceFilter` matches `/dev/sdb`, `/dev/sdc`, etc. (excludes `/dev/sda` OS disk). Only infra-role nodes have secondary disks attached during VM provisioning, so platform nodes have no matching devices.

### Config Override

```ini
[global]
osd_pool_default_size = 2
osd_pool_default_min_size = 1
```

2-way replication by default. `min_size = 1` allows degraded I/O when one replica is temporarily unavailable (e.g., during OSD restart), preventing a single node outage from blocking all writes.

### Dashboard

Enabled on HTTP (no SSL) for local access:
```bash
kubectl port-forward -n rook-ceph svc/rook-ceph-mgr-dashboard 8443:8443
```

### Full Disks and Freed Space

Each OSD disk is 2-3 % larger than the Proxmox thin pool behind it, and a full thin pool pauses the whole VM. Two settings in `cluster.yaml` prevent that:

- **`fullRatio: 0.90`** (warning at 0.85, no backfill above 0.87): Ceph refuses writes before the pool is full.
- **`cephConfig.osd.bdev_enable_discard`**: the OSDs hand freed space back. This needs `discard=on` on the VM disks, which `create_vm.py` sets.

For a disk attached without it (`qm config <vmid>` on the Proxmox host), no VM restart is needed. One disk at a time, with Ceph healthy and every PG deep-scrubbed: set `noout`, scale the OSD deployment to 0, `qm set <vmid> --delete scsiN`, `qm set <vmid> --scsiN <same volume>,discard=on`. Space that was freed earlier is returned by `ceph-bluestore-tool trim`, run in a copy of the OSD pod whose command is `sleep`: `fsck` first, and pass `CEPH_ARGS=--bdev_enable_discard=true`. It took between 30 seconds and 15 minutes. Then scale back to 1 and unset `noout`. The other host serves the data meanwhile, from a single copy.

## Storage Classes

Three StorageClasses are created for different workload needs:

### Block Storage (RBD)
| Property | Value |
|----------|-------|
| StorageClass | `rook-ceph-block` |
| Pool | `replicapool` |
| Filesystem | ext4 |
| Reclaim | Delete |
| Expansion | Yes |
| **Use case** | Database volumes, StatefulSet data (Matrix, Thanos) |

### Filesystem Storage (CephFS)
| Property | Value |
|----------|-------|
| StorageClass | `rook-cephfs` |
| Filesystem | `cephfs` |
| Access | ReadWriteMany |
| Reclaim | Delete |
| Expansion | Yes |
| **Use case** | Shared storage across pods, log aggregation |

### Object Storage (S3)
| Property | Value |
|----------|-------|
| StorageClass | `rook-ceph-bucket`; `rook-ceph-bucket-retain` keeps the bucket when its claim is deleted |
| Object Store | `rook-ceph-rgw` |
| Protocol | S3-compatible HTTP API (port 80 in the cluster, `https://s3.k8s.local` from outside, path-style addresses only) |
| Reclaim | Delete |
| **Use case** | Thanos metric blocks, backups, artifacts |

## Consumers in This Cluster

| Application | StorageClass | Size | Purpose |
|-------------|-------------|------|---------|
| [Matrix](../monitoring/matrix.md) | `rook-ceph-block` | 10Gi | Synapse data directory |
| [Thanos Receive](../monitoring/thanos.md) | `rook-ceph-block` | 10Gi | TSDB buffer before S3 upload |
| [Thanos Store](../monitoring/thanos.md) | `rook-ceph-block` | 5Gi | Block metadata cache |
| [Thanos Compactor](../monitoring/thanos.md) | `rook-ceph-block` | 5Gi | Compaction working directory |
| [Thanos](../monitoring/thanos.md) | `rook-ceph-bucket` | Dynamic | Long-term metric storage (S3) |
| [Trader workspace](../workloads/trader.md) | `rook-ceph-bucket-retain` | 300 GB cap | Research data, job logs and results (S3) |

## Placement

All Ceph components are placed on infra-role worker nodes using both node affinity and taint tolerations:

```yaml
placement:
  all:
    nodeAffinity:
      requiredDuringSchedulingIgnoredDuringExecution:
        nodeSelectorTerms:
        - matchExpressions:
          - key: role
            operator: In
            values:
            - infra
    tolerations:
    - key: role
      operator: Equal
      value: infra
      effect: NoSchedule
    - key: node.kubernetes.io/not-ready
      operator: Exists
      effect: NoSchedule
    - key: node.kubernetes.io/unreachable
      operator: Exists
      effect: NoSchedule
```

The `not-ready` and `unreachable` tolerations ensure Ceph pods stay running during node disruptions (important for storage availability). The `CephObjectStore` and `CephFilesystem` CRs have matching placement to keep RGW and MDS pods on infra nodes as well.

## Expected Health Warnings

These are normal and expected:
- `MON_CLOCK_SKEW` — minor clock drift between nodes (resolve with NTP if persistent)
- `AUTH_INSECURE_ROTATING_SERVICE_KEY_TYPE` — for 2–3 hours after the CVE-2025-30156 daemon key rotation (`security.cephx.daemon.keyGeneration`), until the old rotating service keys expire. ArgoCD shows `rook-ceph-cluster` as **Degraded** meanwhile (it maps `HEALTH_WARN` to Degraded); it clears on its own
- `AUTH_INSECURE_CLIENT_KEY_TYPE`, `AUTH_INSECURE_KEYS_ALLOWED`, `AUTH_INSECURE_KEYS_CREATABLE` — permanent: the CSI keys (`client.csi-*`) are pinned to the `aes` key type (`security.cephx.csi.keyType: aes`), because `aes256k` kernel mounts need Linux 7.0+ and the nodes run Ubuntu 24.04's 6.8. These three are muted in the CephCluster (`spec.healthCheck.muteHealthWarning`, sticky mutes), so they show up as `(muted: ...)` and don't degrade health. Removing an entry does not unmute it: run `ceph health unmute <CODE>`

Not muted, but tuned: `MON_DISK_LOW`. The mon store lives under `dataDirHostPath` on the node's root disk, next to the container images. Ceph warns below 30% free by default, while the kubelet only garbage-collects images above 85% used, so a node that has pulled a few upgrades would warn with plenty of room left. `spec.cephConfig.mon.mon_data_avail_warn: "10"` moves the warning below the kubelet's GC threshold (critical stays at 5%). If it fires, the node's images or logs are not being cleaned up: check `df -h /` on the node.

## Integration Points

| Component | Relationship |
|-----------|-------------|
| [Rook Operator](rook-operator.md) | Operator reconciles this CephCluster CR |
| [Matrix](../monitoring/matrix.md) | Block PVC for Synapse data |
| [Thanos](../monitoring/thanos.md) | Block PVCs for local data + S3 bucket for long-term storage |
| `setup_localhost` role | Provisions secondary disks on Proxmox for infra-role VMs that become Ceph OSDs |

## Troubleshooting

```bash
# Check CephCluster status
kubectl get cephcluster -n rook-ceph
kubectl describe cephcluster rook-ceph -n rook-ceph | tail -20

# Ceph health from tools pod
kubectl exec -n rook-ceph deploy/rook-ceph-tools -- ceph status
kubectl exec -n rook-ceph deploy/rook-ceph-tools -- ceph health detail
kubectl exec -n rook-ceph deploy/rook-ceph-tools -- ceph osd tree

# Check individual components
kubectl get pods -n rook-ceph -l app=rook-ceph-mon
kubectl get pods -n rook-ceph -l app=rook-ceph-mgr
kubectl get pods -n rook-ceph -l app=rook-ceph-osd
kubectl get pods -n rook-ceph -l app=rook-ceph-mds
kubectl get pods -n rook-ceph -l app=rook-ceph-rgw

# Check pool status
kubectl exec -n rook-ceph deploy/rook-ceph-tools -- ceph osd pool ls detail
kubectl exec -n rook-ceph deploy/rook-ceph-tools -- ceph mds stat

# Dashboard access
kubectl port-forward -n rook-ceph svc/rook-ceph-mgr-dashboard 8443:8443

# Check StorageClasses
kubectl get storageclass | grep rook

# Verify block devices on worker node
ssh <worker-node> "lsblk"
```

**CephCluster stuck in "Creating"**: Initial OSD creation takes 5–10 minutes. Check operator logs: `kubectl logs -n rook-ceph -l app=rook-ceph-operator --tail=50`. If stuck longer, verify disks are raw on the worker node.

**OSD not starting**: Check that `lsblk` on the worker shows `/dev/sdb`, `/dev/sdc`, etc. matching the `deviceFilter: "^sd[b-z]"` pattern. Any leftover LVM signatures prevent OSD creation.

**`POOL_NO_REDUNDANCY` warning**: Expected for single-node clusters — pools have `size=1`.

**`MDS_UP_LESS_THAN_MAX` warning**: Expected — no standby MDS is configured for the homelab.

**PVC stuck in Pending**: Check that the corresponding CSI provisioner pod is running and the pool has available space: `kubectl exec -n rook-ceph deploy/rook-ceph-tools -- ceph df`.

## Links

- [Rook Ceph Cluster CRD](https://rook.io/docs/rook/latest/CRDs/Cluster/ceph-cluster-crd/)
- [Rook Block Storage](https://rook.io/docs/rook/latest/Storage-Configuration/Block-Storage-RBD/block-storage/)
- [Rook Shared Filesystem](https://rook.io/docs/rook/latest/Storage-Configuration/Shared-Filesystem-CephFS/filesystem-storage/)
- [Rook Object Storage](https://rook.io/docs/rook/latest/Storage-Configuration/Object-Storage-RGW/object-storage/)
- [Ceph Documentation](https://docs.ceph.com/en/latest/)
