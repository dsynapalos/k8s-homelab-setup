# Storage

## What This Document Covers

The two persistent storage layers available for the cluster. **Rook-Ceph is required**: Harbor, Keycloak, Matrix, Loki, Alertmanager, Jaeger, Dragonfly and Thanos use the `rook-ceph-block` StorageClass, and Thanos stores its blocks in a Rook object bucket — `validate_env` fails unless `ENABLE_ROOK=true`. The external CephFS CSI driver is an optional add-on that can coexist with Rook (it adds the `cephfs` / `cephfs-retain` StorageClasses).

![Storage Architecture](../diagrams/storage-architecture.svg)

## At a Glance

| | CephFS CSI | Rook-Ceph |
|---|-----------|-----------|
| **Feature flag** | `ENABLE_CEPH=true` (optional add-on) | `ENABLE_ROOK=true` (required) |
| **Ceph runs** | Outside the cluster (external) | Inside the cluster (in-cluster) |
| **Requires** | Existing Ceph infrastructure | Raw block devices on Proxmox host |
| **Storage types** | CephFS (filesystem only) | Block (RBD), Filesystem (CephFS), Object (S3) |
| **Management** | Manual Ceph administration | GitOps via ArgoCD |
| **Resource impact** | Minimal (just CSI driver pods) | Significant (MON, MGR, OSD, MDS, RGW pods on workers) |
| **Best for** | Already have Proxmox Ceph | Self-contained homelab, no external dependencies |

---

## CephFS CSI Driver (`ENABLE_CEPH=true`)

### What It Does

Connects the cluster to an external Ceph cluster using the kernel CephFS mount. The CSI driver handles dynamic provisioning — when a pod requests a PersistentVolumeClaim, the driver creates a CephFS subvolume and mounts it into the pod automatically.

### Why You'd Use It

If your Proxmox host already runs Ceph (common in Proxmox clusters), this is the simplest path to persistent storage. You don't need extra disks or in-cluster Ceph daemons — just point the CSI driver at your existing monitors.

### How It's Configured

**Deployment**: Ceph CSI CephFS Helm chart in the `ceph-csi-cephfs` namespace.

**Tolerations**: The provisioner (Deployment) tolerates `role=infra:NoSchedule` to schedule on infra nodes. The nodeplugin (DaemonSet) tolerates all `role` taints with `operator: Exists` since it must run on every worker node to mount CephFS volumes into pods.

**Helm `cephconf`**: Injects monitor host and authentication requirements into `ceph.conf` on each node:
- `mon_host = <CEPH_MONITOR>`
- `auth_cluster_required = cephx`, `auth_service_required = cephx`, `auth_client_required = cephx`
- `fuse_big_writes = true` (improves write performance)

**Credentials**: Stored in a Kubernetes Secret with careful encoding:
- `userID` and `adminID`: Plain text encoded with Ansible's `b64encode` filter
- `userKey` and `adminKey`: Passed through as-is (Ceph keys are already base64)

**Provisioner replicas**: Scaled dynamically based on worker node count — 1 replica for single-node clusters, 2+ for multi-node.

**Mount method**: Uses kernel CephFS mount (not FUSE) for better performance.

**StorageClasses created**:

| StorageClass | Reclaim Policy | Mount Options | Use Case |
|-------------|---------------|---------------|----------|
| `cephfs` (default) | Delete | `recover_session=clean` | General workloads — PV deleted when PVC is removed |
| `cephfs-retain` | Retain | `recover_session=clean`, `cache_size=33554432` | Important data — PV preserved after PVC deletion |

### CSI Version Compatibility

| Version | Ceph Client Permissions Needed |
|---------|-------------------------------|
| v3.9.0 and earlier | `cephfs_data` + `cephfs_metadata` pools |
| v3.12.0 through v3.15.0 | Above + `.mgr` pool (volumes manager API) |

If you upgrade to v3.12+ and see `"rados: ret=-1, Operation not permitted"`, update the Ceph client permissions:

```bash
ceph auth caps client.kubernetes \
  mon 'allow r' \
  mds 'allow rw fsname=cephfs' \
  osd 'allow rw pool=cephfs_data, allow rw pool=cephfs_metadata, allow rw pool=.mgr' \
  mgr 'allow rw'
```

### Prerequisites

- External Ceph cluster with CephFS filesystem created
- Ceph kernel module loaded on all nodes (handled by `setup_os` role)
- Client credentials gathered (see [Configuration](configuration.md#cephfs-storage-external-ceph))

---

## Rook-Ceph (`ENABLE_ROOK=true`)

### What It Does

Rook is a Kubernetes operator that runs a full Ceph cluster inside your Kubernetes cluster. It discovers raw block devices attached to worker VMs, creates OSDs from them, and provides block, filesystem, and S3-compatible object storage — all managed through Kubernetes CRDs and GitOps.

### Why You'd Use It

If you don't have external Ceph infrastructure and want a fully self-contained storage solution:

- No external dependencies — everything runs inside Kubernetes
- GitOps-managed via ArgoCD (operator + cluster config are Application manifests)
- Provides all three Ceph storage types: block, filesystem, and S3
- Lifecycle tied to the cluster — deploy, upgrade, and tear down together

### How It's Configured

**Two-phase deployment** via ArgoCD sync waves:

1. **Operator (wave 1)**: CRDs, RBAC, and the Rook operator Deployment from upstream v1.21.4 manifests
2. **Cluster (wave 2)**: CephCluster CR, storage pools, and StorageClasses

**Ceph version**: v20.2.5 (Tentacle stable release), with daemon CephX keys rotated to generation 2 (`security.cephx.daemon`, CVE-2025-30156) — see [Rook Cluster](../applications/storage/rook-cluster.md#how-its-configured)

**Operator configuration patches** (`operator-config-patch.yaml`):

| Setting | Value | Purpose |
|---------|-------|----------|
| `ROOK_ENABLE_DISCOVERY_DAEMON` | `"false"` | Discovery daemon off — OSDs come from the CephCluster `deviceFilter`, and the `rook-discover` DaemonSet has no role-taint tolerations |

CSI settings (single controller replica, tolerations) live on the ceph-csi-operator `OperatorConfig` (`csi-operator-config-patch.yaml`) since Rook v1.20 — see [Rook Operator](../applications/storage/rook-operator.md#how-its-configured). Upgrade Rook one minor version at a time.

Operator sync policy: `prune: false` (never auto-delete operator), `selfHeal: true`.

**Single-node optimization**: This setup is designed for a homelab, not production:
- MON count 3 with `allowMultiplePerNode: true` (quorum across 2 workers)
- MGR count 2 (active + standby)
- Replication size = 2 with `failureDomain: host` (replicas on different workers)
- `osd_pool_default_min_size = 1` allows degraded I/O during single-node outages

**CephCluster configuration** (`cluster.yaml`):

| Component | Config | Notes |
|-----------|--------|--------|
| **Monitor (MON)** | 3 instances, `allowMultiplePerNode: true`, `system-node-critical` priority | Maintains cluster map; quorum requires majority |
| **Manager (MGR)** | 2 instances (active + standby), `pg_autoscaler` enabled | Automatic placement group tuning |
| **Dashboard** | HTTP (no SSL), port 8443 | Local cluster access only |
| **Storage discovery** | `useAllNodes: true`, `useAllDevices: false` | `deviceFilter: "^sd[b-z]"` (excludes sda OS disk), discovers on all nodes but placement restricts to infra |
| **Placement** | Node affinity targets infra role + toleration | `role: infra` affinity + `role=infra:NoSchedule` toleration |
| **Resources** | 250m CPU, 512Mi–1Gi memory per component | Conservative for test clusters; OSD: 10m/2Gi req, 4Gi limit |
| **Log collector** | Enabled, 24h periodicity | Collects Ceph daemon logs |
| **Crash collector** | Enabled | Captures crash dumps for debugging |
| **Encryption/Compression** | Both disabled | `connections.encryption.enabled: false`, `connections.compression.enabled: false` |
| **Cleanup policy** | `sanitizeDisks: quick`, `dataSource: zero`, `allowUninstallWithVolumes: false` | Prevents accidental data loss |

**Config override** (`rook-config-override.yaml`):
```yaml
osd_pool_default_size = 2
osd_pool_default_min_size = 1
```

**Ansible wait conditions**: Operator deployment must reach `Available` condition (5 min timeout). CephCluster must reach `Ready` phase (15 min Kubernetes wait + up to 30 Ansible retries at 30s intervals — potentially 30 minutes total for large OSD creation).

### Secondary Disk Provisioning

Before Rook can use storage, physical disks on the Proxmox host need to become virtual disks inside infra-role worker VMs. The `setup_localhost` role handles this automatically (only when `ENABLE_ROOK=true`, for each Proxmox cluster in turn — `setup_storage_for_cluster.yaml` resets its per-cluster facts at the start of every iteration, so one host's disks never leak into another host's spec):

1. **Discovery**: `discover_storage.py` classifies disks by LVM volume-group membership (`GET nodes/<node>/disks/lvm`), not by the `used` field:
   - The disk backing the `pve` VG = OS disk (never touched)
   - Disks whose PV belongs to `<PROXMOX_SECONDARY_VG>-N` (default `vg-secondary-N`) = **existing** secondary disks from an earlier run; they keep index `N`
   - Blank disks (no `used` value) = **new** secondary disks; they get the next free indices after every index already taken by a secondary VG or a `<PROXMOX_SECONDARY_STORAGE>-N` pool
   - Every other in-use disk (other VGs, ZFS, mounted, …) is left alone
   - Each disk entry carries `index`, `existing`, `vg_name`, `storage_name`, plus device path, size, model, serial, type. Failing to list disks, VGs or storage pools is fatal (instead of silently reporting no disks)
   - Because existing disks keep their index, a re-run reports the same secondary disks — and the same per-node spec — as the first run
2. **Pool creation**: `setup_secondary_storage.py` receives `SECONDARY_DISKS` as `index:device` entries and creates LVM thin pools for disks that are not set up yet:
   - Naming: `vm-storage-<N>` (VG: `vg-secondary-<N>`) using the disk's index
   - Each physical disk becomes one storage pool (1:1 mapping)
   - Registered in Proxmox with `content: images,rootdir` (VM disks + containers)
   - Restricted to the specific Proxmox node
   - Waits for async Proxmox UPID task completion (`OK` or `WARNINGS: n` = success); an "already exists" error only counts as success when the API confirms the pool/storage really exists
3. **Allocation**: `setup_storage_for_cluster.yaml` divides each secondary pool equally among the infra-role worker nodes on that Proxmox cluster (nodes with `role: infra` label) and builds the per-node spec `<storage_name>:<GiB per node>,...` (e.g. `vm-storage-1:500,vm-storage-3:149`)
4. **Attachment**: Virtual disks are only attached to infra-role VMs during provisioning (the `provision_infra` role checks `labels.role == 'infra'`). They appear as `/dev/sdb`, `/dev/sdc`, etc. inside VMs (matching Rook's `deviceFilter: "^sd[b-z]"`)

**Example allocations**:

| Proxmox Disks | Infra Nodes | Each Node Gets |
|--------------|-------------|----------------|
| 2 × (477G, 447G) | 1 infra node | 2 disks (477G, 447G) |
| 2 × (477G, 447G) | 2 infra nodes | 2 disks each (238G, 223G) |

### StorageClasses Created

| StorageClass | Type | Access Modes | Pool Config | Use Case |
|-------------|------|-------------|-------------|----------|
| `rook-ceph-block` | RBD (block) | ReadWriteOnce | Pool: `replicapool`, size=2, failureDomain: host | Databases, StatefulSets (Matrix, Thanos) |
| `rook-cephfs` | CephFS (filesystem) | ReadWriteMany | Metadata + data pools, both size=2; 1 active MDS + 1 standby; `preserveFilesystemOnDelete: true` | Shared storage across pods |
| `rook-ceph-bucket` | S3 (object) | Via ObjectBucketClaim | RADOS Gateway: 2 instances, HTTP port 80; `preservePoolsOnDelete: true` | Thanos metrics, backups, artifacts |

All StorageClasses support volume expansion. Block uses ext4 filesystem with Delete reclaim policy.

**Multi-node/production scaling**: Separate device classes (e.g. NVMe vs. SATA SSD pools) are not configured; `rook-ceph-block` (`blockpool.yaml`) is the only RBD StorageClass.

### Cluster Health

**Dashboard access**:
```bash
kubectl port-forward -n rook-ceph svc/rook-ceph-mgr-dashboard 8443:8443
```

**Ceph CLI**:
```bash
kubectl exec -n rook-ceph deploy/rook-ceph-tools -- ceph status
```

**Expected warnings** (normal for homelab):
- `MON_CLOCK_SKEW` — minor clock drift between nodes (resolve with NTP if persistent)
- `AUTH_INSECURE_CLIENT_KEY_TYPE`, `AUTH_INSECURE_KEYS_ALLOWED`, `AUTH_INSECURE_KEYS_CREATABLE`, `AUTH_INSECURE_ROTATING_SERVICE_KEY_TYPE` — after the CVE-2025-30156 daemon key rotation, the CSI (`client.csi-*`) and `rbd-mirror-peer` keys deliberately stay on the `aes` key type, because `aes256k` kernel mounts need Linux 7.0+. ArgoCD therefore shows `rook-ceph-cluster` as **Degraded** (it maps `HEALTH_WARN` to Degraded). Expected; mute them if the noise bothers you: `ceph health mute AUTH_INSECURE_CLIENT_KEY_TYPE` (and the other three codes)

### Cleanup for Re-provisioning

When you destroy the cluster and want to start fresh, `cleanup-clusters.py` removes the secondary storage. It only touches VGs whose name exactly matches `^<PROXMOX_SECONDARY_VG>-[0-9]+$` with a `/dev/` PV (so e.g. `vg-secondary-backup` or `pve` are never removed), fails if a storage pool cannot be removed before tearing down the LVM under it, and wipes the disk signatures. To do it by hand on the Proxmox host:

```bash
# Remove Proxmox storage registrations
pvesm remove vm-storage-1; pvesm remove vm-storage-2

# Remove LVM structures
lvremove -f vg-secondary-1/vm-storage-1; lvremove -f vg-secondary-2/vm-storage-2
vgremove -f vg-secondary-1; vgremove -f vg-secondary-2
pvremove -y /dev/nvme0n1; pvremove -y /dev/sda    # Adjust device paths

# Wipe filesystem signatures (required for clean discovery)
wipefs -a /dev/nvme0n1; wipefs -a /dev/sda
```

Leftover `vg-secondary-N` VGs are not an obstacle to re-provisioning: discovery recognises them as existing secondary disks and re-uses them.

---

## Migrating Between Options

Both CephFS CSI and Rook-Ceph can coexist (they create different StorageClasses), and Rook is always present. To move a workload from CephFS to Rook:

1. Create new PVCs using Rook StorageClasses
2. Copy data from old PVCs to new ones
3. Update workload manifests to reference new PVCs
4. Optionally disable `ENABLE_CEPH` and remove the CSI driver

## Integration Points

| Component | Relationship |
|-----------|-------------|
| [Rook Operator](../applications/storage/rook-operator.md) | Manages the CephCluster lifecycle |
| [Rook Cluster](../applications/storage/rook-cluster.md) | Defines storage pools, OSDs, and StorageClasses |
| [Matrix](../applications/monitoring/matrix.md) | Uses `rook-ceph-block` for Synapse data |
| [Thanos](../applications/monitoring/thanos.md) | Uses `rook-ceph-block` for local data + `rook-ceph-bucket` for S3 |
| [Loki](../applications/monitoring/loki.md) | Uses `rook-ceph-block` (StatefulSet volumeClaimTemplate, 20Gi) for chunks and index |
| [Alertmanager](../applications/monitoring/alertmanager.md) | Uses `rook-ceph-block` (1Gi PVC) for silences and the notification log |

## Troubleshooting

### CephFS CSI

```bash
# Check CSI driver pods
kubectl get pods -n ceph-csi-cephfs

# Check provisioner logs for PVC creation errors
kubectl logs -n ceph-csi-cephfs -l app=ceph-csi-cephfs --tail=50

# Verify Ceph kernel module is loaded on nodes
ssh <node> "lsmod | grep ceph"

# Test Ceph monitor connectivity from a node
ssh <node> "nc -zv <ceph-monitor-ip> 6789"

# Check StorageClasses exist
kubectl get storageclass | grep cephfs

# Check PVC status
kubectl get pvc -A | grep -E 'Pending|Bound'

# Inspect a Pending PVC for events
kubectl describe pvc <name> -n <namespace>
```

**"Operation not permitted" errors**: CSI v3.12+ needs `.mgr` pool access. Update Ceph client permissions (see CSI Version Compatibility above).

### Rook-Ceph

```bash
# Check Rook operator status
kubectl get pods -n rook-ceph -l app=rook-ceph-operator
kubectl logs -n rook-ceph -l app=rook-ceph-operator --tail=50

# Check CephCluster health
kubectl get cephcluster -n rook-ceph
kubectl exec -n rook-ceph deploy/rook-ceph-tools -- ceph status
kubectl exec -n rook-ceph deploy/rook-ceph-tools -- ceph health detail

# Check OSD status (are disks being used?)
kubectl get pods -n rook-ceph -l app=rook-ceph-osd
kubectl exec -n rook-ceph deploy/rook-ceph-tools -- ceph osd tree

# Verify block devices on worker node
ssh <worker-node> "lsblk"

# Check CSI provisioner pods
kubectl get pods -n rook-ceph -l app=csi-rbdplugin-provisioner
kubectl get pods -n rook-ceph -l app=csi-cephfsplugin-provisioner

# Check StorageClasses
kubectl get storageclass | grep rook

# Dashboard access
kubectl port-forward -n rook-ceph svc/rook-ceph-mgr-dashboard 8443:8443

# Check pool status
kubectl exec -n rook-ceph deploy/rook-ceph-tools -- ceph osd pool ls detail

# Check MDS for CephFS
kubectl exec -n rook-ceph deploy/rook-ceph-tools -- ceph mds stat

# Check RADOS Gateway for S3
kubectl get pods -n rook-ceph -l app=rook-ceph-rgw
```

**OSD not starting**: Check `lsblk` on the worker node — disks must match the `deviceFilter: "^sd[b-z]"` pattern. If disks have leftover LVM signatures, clean them on the Proxmox host (see Cleanup for Re-provisioning above).

**Infra VM created without a Rook disk**: Check the "Display allocation" output of the `setup_localhost` play — it prints each Proxmox cluster's per-node spec. An empty spec means discovery found neither a blank disk nor an existing `<PROXMOX_SECONDARY_VG>-N` VG on that host; disks in any other VG are deliberately ignored. Secondary storage is only set up when `ENABLE_ROOK=true`.

**Discovery fails instead of reporting no disks**: listing disks, VGs or storage pools on the Proxmox API now aborts the run (check API connectivity and the user's permissions) rather than continuing without secondary storage.

**CephCluster stuck in "Creating"**: Initial OSD creation takes 5–10 minutes. Check operator logs for progress. If stuck longer, look for device discovery issues.

**PVC Pending with Rook StorageClass**: Ensure all CSI pods in `rook-ceph` namespace are Ready. Check the provisioner logs for the specific error.

---

## Links

- [Rook Documentation](https://rook.io/docs/rook/latest/)
- [Ceph CSI Driver](https://github.com/ceph/ceph-csi)
- [Ceph Documentation](https://docs.ceph.com/en/latest/)
- [Kubernetes Persistent Volumes](https://kubernetes.io/docs/concepts/storage/persistent-volumes/)
