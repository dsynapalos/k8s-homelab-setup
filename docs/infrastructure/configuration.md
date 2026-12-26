# Configuration

## What This Document Covers

Reference for all optional features and their environment variables. Every value lives in your `.env` file (see [example.env](../../example.env)). The base cluster variables are covered in [Getting Started](../getting-started.md) — this document focuses on the features you opt into.

---

## Preflight Validation

Neither the inventory nor the roles provide fallback values: `lookup('env', X)` returns `''` for an unset variable, so a `| default(...)` would never apply. Instead, the first play of `setup_cluster.yaml` (and of `setup_applications.yaml`, with a smaller scope) runs the `validate_env` role, which fails with a single message before anything is provisioned when:

- a required variable is missing or empty — core variables (versions, SSH, `PROXMOX_*` incl. `PROXMOX_STORAGE`, `VM_GATEWAY`, `VM_NAMESERVER`, `ARGOCD_*`, `REPOSITORY_*`) plus the variables of every enabled feature (listed in each section below)
- a host in `inventory/k8s.yaml` lacks `<HOST>_IP`, `_CPU`, `_MEM_MB` or `_DISK_GB` (e.g. `K8S_NODE_3_IP`), or a Proxmox cluster used by a host lacks `PROXMOX_API_HOST_<n>` / `PROXMOX_NODE_<n>`
- a feature flag is ambiguous: flags must be exactly `true` or `false` (`True`, `yes`, `1` are rejected, because roles test flags both as `== 'true'` and as `| bool`, which disagree on those values)
- `ENABLE_ROOK` is not `true` (see [Rook-Ceph](#rook-ceph-storage-in-cluster))
- `REPOSITORY_SSH_URL` does not match the `repoURL` in the ArgoCD Application CRs — child CRs are read by ArgoCD straight from git, so a fork must update them (the message prints the `git grep | sed` command)

---

## Kubernetes Version and Upgrades

| Variable | Description | Example |
|----------|-------------|---------|
| `K8S_VERSION` | Kubernetes minor version: the pkgs.k8s.io repository for kubeadm, kubelet (nodes) and kubectl (control machine). New clusters get its latest patch | `1.37` |
| `CRIO_VERSION` | CRI-O minor version; keep it equal to `K8S_VERSION` | `1.37` |
| `ETCD_IMAGE_TAG` | *Optional.* `registry.k8s.io/etcd` tag to pin during the next upgrade (written to `etcd.local.imageTag` in the `kubeadm-config` ClusterConfiguration before `kubeadm upgrade apply`); empty removes the pin, so kubeadm deploys its default etcd for the target version. Only read during an upgrade | `3.6.17-0` |

To upgrade a running cluster, raise `K8S_VERSION` and `CRIO_VERSION` together by **one** minor version and run `setup-clusters.py`; repeat for each minor (e.g. 1.35 → 1.36 → 1.37). kubeadm cannot skip minor versions or downgrade, so the run stops before changing anything when `K8S_VERSION` is not the next minor of a node's kubelet. Each run:

1. Upgrades kubectl on the control machine (Play 1) and switches the kubeadm/kubelet and CRI-O repositories on every node (`setup_os`)
2. On `k8s-control-1`: upgrades kubeadm to the latest patch of `K8S_VERSION` and runs `kubeadm upgrade apply` (API server, controller manager, scheduler, etcd, CoreDNS; kube-proxy stays off because the ClusterConfiguration records `proxy.disabled`)
3. One node at a time, control planes first (Play 3), then workers (Play 4): cordon, `kubeadm upgrade node` (except on `k8s-control-1`), install the new kubelet and CRI-O with service restarts suppressed, on nodes running a Ceph mon or OSD move the pods with Ceph volumes to other nodes, **reboot**, wait for the node to be Ready on the new versions, uncordon, and wait up to 10 minutes for the node's pods before the next node

**etcd between minor versions**: kubeadm deploys a fixed etcd per Kubernetes minor, and an etcd minor upgrade can require a newer patch than that default. etcd 3.7 (kubeadm 1.37) needs a cluster on etcd 3.6.11 or later, while kubeadm 1.36 deploys 3.6.8. So when upgrading from 1.35, set `ETCD_IMAGE_TAG=3.6.17-0` for the 1.36 run and empty it for the 1.37 run. The pin only takes effect during an upgrade run, so a cluster that already runs 1.36 on etcd 3.6.8 keeps `ETCD_IMAGE_TAG=3.6.17-0` for its 1.37 run (it stays on etcd 3.6, which Kubernetes 1.37 supports) and empties it at the next minor upgrade. kubeadm backs up the etcd data directory under `/etc/kubernetes/tmp/` before it upgrades etcd. With two control planes, etcd has two members, and each etcd restart briefly costs quorum (API writes pause for a few seconds).

Why a reboot: on its first start, a new CRI-O minor removes every container of the node, one by one. On a node that runs Ceph daemons next to pods with RBD volumes, the daemons go first, the remaining containers hang in uninterruptible I/O and CRI-O never finishes starting (see [Troubleshooting](troubleshooting.md)). A `CRIO_VERSION` change alone goes through the same per-node reboot. Nodes are cordoned but not drained: single-replica workloads (CloudNativePG primaries, Ceph mons and OSDs) have disruption budgets that would block a drain. On a node that runs a Ceph mon or OSD, the pods with Ceph (RBD/CephFS) volumes are deleted before the reboot (grace period capped at 2 minutes), so they restart on other nodes while Ceph is up: otherwise the shutdown stops the node's Ceph daemons while it still unmounts their volumes, and on the node holding all mons that unmount never completes. On other nodes the pods stay and wait for the node, so a tier does not have to fit on its remaining nodes. Expect short outages: all Ceph mons run on one node, so its reboot pauses Ceph I/O, and with two control planes etcd loses quorum while either one reboots. Check the [compatibility of Cilium, Istio and the other platform components](../cicd/ansible-pipeline.md) with the new minor before upgrading. Patch releases inside the same minor are not applied to a running cluster.

---

## VM Configuration

### VM CPU Type

| Variable | Description | Example |
|----------|-------------|----------|
| `VM_CPU_TYPE` | Proxmox CPU emulation type | `host` |

Controls what CPU features are exposed to VMs. Set to `host` to expose the physical CPU's full instruction set (required for Istio Ambient, which needs x86-64-v2). Set to `kvm64` for baseline x86-64 emulation. This variable is also referenced in the Istio section below but affects all VMs regardless of Istio.

### Proxmox Storage and Node Sizing

| Variable | Description | Example |
|----------|-------------|---------|
| `PROXMOX_LOCAL_STORAGE` | Proxmox storage holding ISO images — the autoinstall ISO is uploaded here and attached from here | `local` |
| `PROXMOX_STORAGE` | Proxmox storage for VM OS disks (if it cannot hold disk images, `create_vm.py` falls back only to `local-lvm`, otherwise fails) | `local-lvm` |
| `PROXMOX_CA_CERT` | *Optional.* PEM bundle used to verify the Proxmox API's TLS certificate. Build it from each host's CA: `scp root@<host>:/etc/pve/pve-root-ca.pem` (concatenate both files for two hosts). Unset means no verification (the previous behaviour). Preflight fails if the file is missing | `~/.config/cluster-setup/pve-root-ca.pem` |
| `K8S_<HOST>_IP` / `_CPU` / `_MEM_MB` / `_DISK_GB` | One set per host in `inventory/k8s.yaml` (`CONTROL_1`, `CONTROL_2`, `NODE_1` … `NODE_4`) | `K8S_NODE_3_IP=192.168.1.191` |

**Disk size**: `_DISK_GB` applies when a VM is created; `setup-clusters.py` does not resize an existing one. Keep the sum of the VM disks on a host below its `local-lvm` pool: when a thin pool is full, every VM on it stops. A platform node needs about 15 GB free for each large image (PyTorch) it builds or runs. To grow a running VM (never shrink):

```bash
# on the Proxmox host
qm resize <VMID> scsi0 100G
# on the node
echo 1 | sudo tee /sys/class/block/sda/device/rescan
sudo growpart /dev/sda 3 && sudo pvresize /dev/sda3
sudo lvextend -r -l +100%FREE /dev/ubuntu-vg/ubuntu-lv
```

Then set the new size in `.env`.

**Sizing**: every worker spends about 1.5 GB on the OS and the DaemonSets (Cilium, Envoy, ztunnel, the Ceph CSI plugins, node-exporter, the OTel agent). The platform apps request about 5 GB of memory in total, with Thanos Receive alone allowed 4 GiB; the two platform nodes share them, so 9–10 GB each leaves room for one node to run them all. The infra nodes need 9–10 GB with one Ceph OSD (2 GiB requested, 4 GiB limit) and about 2 GB more per extra OSD; the node with the mons needs 1.5 GiB more. An infra node gets one OSD per spare disk of its Proxmox host.

### Removing a Node

`setup-clusters.py` does not remove nodes: a host taken out of `inventory/k8s.yaml` keeps running, unmanaged. Remove it from the cluster first. The remaining nodes of its role must have room for its pods, and an infra node running a Ceph OSD needs the OSD removed first (not covered here).

Worker:
1. `kubectl drain <node> --ignore-daemonsets --delete-emptydir-data`, then wait until `kubectl get volumeattachments | grep <node>` is empty.
2. Shut down the VM (`qm shutdown <vmid>` on the Proxmox host), then `kubectl delete node <node>` and `kubectl delete ciliuml2announcementpolicy cilium-<node>-l2announcement-policy`.
3. `qm destroy <vmid> --purge 1 --destroy-unreferenced-disks 1`.

Control plane (another control plane must remain):
1. If it holds the VIP (`kubectl -n kube-system get lease plndr-cp-lock`), move `/etc/kubernetes/manifests/kube-vip.yaml` out of the manifests folder on that node and wait until another control plane holds the lease.
2. `kubectl drain <node> --ignore-daemonsets`, then move `kube-apiserver.yaml`, `kube-controller-manager.yaml` and `kube-scheduler.yaml` out of its manifests folder, so the API, scheduler and controller-manager leases move to the remaining control planes.
3. Remove its etcd member from a remaining control plane. With two members both are needed for the removal, so do it while both run: `kubectl -n kube-system exec etcd-k8s-control-1 -- etcdctl --endpoints=https://127.0.0.1:2379 --cacert=/etc/kubernetes/pki/etcd/ca.crt --cert=/etc/kubernetes/pki/etcd/server.crt --key=/etc/kubernetes/pki/etcd/server.key member remove <id>` (IDs from `member list`).
4. On the node: `sudo kubeadm reset -f --skip-phases=remove-etcd-member`. Then shut down, delete the node and destroy the VM as for a worker (control planes have no L2 announcement policy).

Last, remove the host from `inventory/k8s.yaml` (under `proxmox` and its `k8s` group) and its `K8S_<HOST>_*` lines from `.env`.

---

## ArgoCD GitOps

### What It Does

ArgoCD watches your Git repository and automatically syncs Kubernetes manifests to the cluster. The automation handles the full setup: installing ArgoCD, generating SSH keys, registering deploy keys with your Git provider, and creating the AppProject.

### Environment Variables

| Variable | Description | Example |
|----------|-------------|---------|
| `ARGOCD_VERSION` | ArgoCD version to install | `3.6.7` |
| `ARGOCD_TARGET_REVISION` | Git branch for all ArgoCD Application CRs (required; normally `main`) | `main` |
| `REPOSITORY_SSH_URL` | Git repo SSH URL — must match the `repoURL` in the Application CRs | `git@gitlab.com:user/repo.git` |
| `REPOSITORY_TOKEN` | Personal Access Token with `api` scope | `glpat-xxxxxxxxxxxx` |

### Setup

1. Create a Personal Access Token:
   - **GitLab**: Settings → Access Tokens → scope: `api`
   - **GitHub**: Settings → Developer settings → Personal access tokens → scope: `repo`
2. Add the three variables above to your `.env`
3. The automation will:
   - Generate a 4096-bit RSA keypair for ArgoCD (only when the repository Secret or the public-key ConfigMap is missing)
   - Create an ArgoCD repository Secret with the private key (`data:` + b64), then store the public key in a ConfigMap — written last, so it marks a complete key pair
   - Register it as a read-only deploy key on GitLab (auto-detected from URL)

For the SSH key management architecture, see [GitOps](../cicd/gitops.md).

### Branch Testing

Set `ARGOCD_TARGET_REVISION` to override which Git branch all ArgoCD Application CRs sync from. This works for both the app-of-apps and Sveltos orchestration paths.

```bash
# In .env — point all apps at a feature branch
ARGOCD_TARGET_REVISION=feature/my-change

# Then deploy
python3 setup-applications.py
```

**How it works**:
- The `bootstrap_applications` role substitutes `targetRevision: main` → `targetRevision: <your-branch>` on the parent manifest, tier CRs, and all individual Application CRs before applying them (feature-flag excludes are kept, and excluded child CRs are not applied)
- The `bootstrap_sveltos` role does the same substitution when creating ConfigMaps from Application CRs
- The parent and tier Application CRs include `ignoreDifferences` with `RespectIgnoreDifferences` so ArgoCD won't revert the overridden `targetRevision` during auto-sync
- Helm chart version references (e.g., `1.20.0`, `v0.26.0`) are unaffected — only `targetRevision: main` is replaced
- Set back to `main` (or remove the variable) and re-run to restore normal operation

---

## CephFS Storage (External Ceph)

### What It Does

Connects the cluster to an existing external Ceph cluster via the CephFS CSI driver. Provides dynamic PersistentVolume provisioning backed by CephFS, with two StorageClasses for different retention needs.

### Environment Variables

| Variable | Description | Example |
|----------|-------------|---------|
| `ENABLE_CEPH` | Feature flag | `true` |
| `CEPH_CSI_VERSION` | CSI driver version | `3.18.2` |
| `CEPH_FSID` | Ceph cluster FSID (`ceph fsid`) | `a1b2c3d4-...` |
| `CEPH_MONITOR` | Monitor address | `192.168.1.100:6789` |
| `CEPH_FS_NAME` | CephFS filesystem name | `cephfs` |
| `CEPH_FS_POOL` | CephFS data pool name | `cephfs_data` |
| `CEPH_K8S_USER` | Kubernetes client name, plain text | `kubernetes` |
| `CEPH_K8S_KEY` | Client key (already base64-encoded) | `AQB...==` |
| `CEPH_ADMIN_KEY` | Admin key (already base64-encoded) | `AQA...==` |

### Setup

1. You need a running Ceph cluster (e.g., Proxmox built-in Ceph)
2. Create a CephFS filesystem with data and metadata pools
3. Create a Kubernetes client:
   ```bash
   ceph auth get-or-create client.kubernetes \
     mon 'allow r' \
     mds 'allow rw fsname=cephfs' \
     osd 'allow rw pool=cephfs_data, allow rw pool=cephfs_metadata, allow rw pool=.mgr' \
     mgr 'allow rw'
   ```
4. Gather the values:
   - Cluster FSID: `ceph fsid` → `CEPH_FSID`
   - Monitor: `ceph mon dump` → `CEPH_MONITOR`
   - Client key: `ceph auth get-key client.kubernetes | base64 -w 0` → `CEPH_K8S_KEY`
   - Admin key: `ceph auth get-key client.admin | base64 -w 0` → `CEPH_ADMIN_KEY`
5. Set `ENABLE_CEPH=true` and the variables above in `.env` (all are required when the flag is on — `validate_env` checks them)

External CephFS is an **add-on** to Rook-Ceph, not a replacement: the platform's block and object storage come from Rook.

The automation installs `ceph-common` on all nodes, loads the kernel module, deploys the CSI driver via Helm, and creates StorageClasses `cephfs` (default, Delete) and `cephfs-retain` (Retain).

For storage architecture details, see [Storage](storage.md).

---

## Rook-Ceph Storage (In-Cluster)

### What It Does

Runs a full Ceph cluster inside Kubernetes using raw block devices on infra-role worker VMs. No external storage infrastructure needed — Rook discovers attached disks and turns them into block, filesystem, and object storage.

**Rook-Ceph is required.** Harbor, Keycloak, Matrix, Loki, Alertmanager, Jaeger, Dragonfly and Thanos use the `rook-ceph-block` StorageClass, and Thanos stores its blocks in a Rook object bucket (`rook-ceph-bucket` ObjectBucketClaim). `validate_env` therefore fails unless `ENABLE_ROOK=true`.

### Environment Variables

| Variable | Description | Example |
|----------|-------------|---------|
| `ENABLE_ROOK` | Feature flag — must be `true` | `true` |

Rook uses the secondary disks automatically provisioned by the `setup_localhost` role. Disks are only attached to workers with `role: infra` — platform-role nodes do not receive secondary disks. Disks must be raw (no LVM signatures) — the automation handles this on fresh runs, but see [Troubleshooting](troubleshooting.md#rook-ceph) if re-provisioning.

### Setup

1. Ensure your Proxmox hosts have secondary disks available (beyond the OS disk)
2. Set `ENABLE_ROOK=true` in `.env`
3. The automation will:
   - Discover secondary disks on each Proxmox host independently (blank disks are new; disks already in a `<PROXMOX_SECONDARY_VG>-N` VG from an earlier run are recognised as existing)
   - Create LVM thin pools for new disks and attach virtual disks to infra-role worker VMs on the corresponding host
   - Deploy the Rook operator and CephCluster via ArgoCD (placement targets infra nodes)
   - Create three StorageClasses: `rook-ceph-block`, `rook-cephfs`, `rook-ceph-bucket`

For storage architecture details, see [Storage](storage.md).

---

## NVIDIA GPU Passthrough

### What It Does

Passes a physical GPU from the Proxmox host through to a worker VM, installs NVIDIA drivers, and makes the GPU available to Kubernetes pods via the NVIDIA device plugin.

### Environment Variables

| Variable | Description | Example |
|----------|-------------|---------|
| `ENABLE_CUDA` | Feature flag — gates GPU passthrough, NVIDIA driver install, the device plugin and dcgm-exporter | `true` |
| `GPU_PCI_ADDRESS` | PCI address of GPU on Proxmox host (required when `ENABLE_CUDA=true`) | `0000:01:00` |
| `NVIDIA_DEVICE_PLUGIN_VERSION` | Device plugin version | `v0.20.2` |

### Setup

1. Enable IOMMU on the Proxmox host and bind the GPU to the `vfio-pci` driver
   (GRUB, Intel CPU; the IDs come from `lspci -nn -s 01:00`, video and audio function):
   ```bash
   # In /etc/default/grub: GRUB_CMDLINE_LINUX_DEFAULT="quiet intel_iommu=on iommu=pt"
   printf 'vfio\nvfio_iommu_type1\nvfio_pci\n' > /etc/modules-load.d/vfio.conf
   printf 'options vfio-pci ids=10de:1c03,10de:10f1 disable_vga=1\nsoftdep nouveau pre: vfio-pci\nsoftdep snd_hda_intel pre: vfio-pci\n' > /etc/modprobe.d/vfio.conf
   printf 'blacklist nouveau\nblacklist nvidiafb\nblacklist nvidia\n' > /etc/modprobe.d/blacklist-gpu.conf
   update-grub && update-initramfs -u && reboot
   lspci -nnk -s 01:00   # after the reboot: "Kernel driver in use: vfio-pci" on both functions
   ```
2. Find the PCI address:
   ```bash
   lspci -D | grep -i vga | awk '{print $1}' | cut -d'.' -f1
   # Output: 0000:01:00
   ```
3. Ensure the target node has `compute: cuda` in its labels in `inventory/k8s.yaml`
4. Set `ENABLE_CUDA=true` and the variables above in `.env` — with `ENABLE_CUDA=false`, `compute: cuda` hosts get no passthrough and no drivers, and the dcgm-exporter Application is excluded

The automation handles everything else: Q35 machine type, PCI passthrough during VM creation, driver selection (second-latest LTS server), Container Toolkit for CRI-O, RuntimeClass `nvidia`, and the device plugin DaemonSet.

For GPU architecture, monitoring, and stress testing, see [GPU Support](gpu-support.md).

### Using GPUs in Pods

Pods must request GPU access explicitly with both fields:

```yaml
spec:
  runtimeClassName: nvidia          # Enables GPU library injection
  containers:
  - name: cuda-container
    image: nvidia/cuda:12.2.0-base-ubuntu22.04
    resources:
      limits:
        nvidia.com/gpu: 1           # Requests GPU allocation from scheduler
```

Without `runtimeClassName: nvidia`, the pod won't see the GPU libraries. Without the resource limit, the scheduler won't assign a GPU. This two-layer model prevents unauthorized GPU access.

---

## Istio Ambient Service Mesh

### What It Does

Adds transparent mTLS encryption between all pods in enrolled namespaces, without sidecars. Istio's ztunnel (zero-trust tunnel) runs as a DaemonSet and handles L4 encryption using HBONE tunneling on port 15008.

### Environment Variables

| Variable | Description | Example |
|----------|-------------|---------|
| `ENABLE_ISTIO` | Feature flag | `true` |
| `ISTIO_VERSION` | Istio version (upgrade one minor at a time) | `1.32.1` |
| `ISTIO_MESH_ID` | Mesh ID (same across federated clusters) | `mesh1` |
| `ISTIO_CLUSTER_NAME` | Unique cluster name within mesh | `cluster-1` |
| `ISTIO_NETWORK` | Network identifier | `network-1` |
| `VM_CPU_TYPE` | Proxmox CPU type — **must be `host`** | `host` |

### Setup

1. **CPU requirement**: Istio 1.23+ needs x86-64-v2 (SSE4.1, SSE4.2, POPCNT). Set `VM_CPU_TYPE=host` in `.env` to expose the host CPU features to VMs. Using `kvm64` will cause ztunnel to crash.
2. Set the variables above in `.env`
3. The automation will:
   - Configure Cilium with three Istio compatibility settings (masquerade, socketLB, CNI chaining)
   - Deploy four Helm charts: istio-base, istio-cni, istiod, ztunnel
   - Verify all components are healthy post-install

### Enrolling Namespaces

Istio Ambient uses namespace-level opt-in. Label a namespace and all pods in it automatically get mTLS — no restart needed:

```bash
# Add namespace to mesh
kubectl label namespace <namespace> istio.io/dataplane-mode=ambient

# Remove from mesh
kubectl label namespace <namespace> istio.io/dataplane-mode-

# Check enrollment
kubectl get namespaces -L istio.io/dataplane-mode
```

**Recommendations**:
- ✅ Enroll application namespaces (backend, frontend, api-gateway)
- ❌ Keep platform namespaces out (kube-system, istio-system, monitoring, argocd) to avoid circular dependencies

### mTLS Modes

| Mode | Behavior |
|------|----------|
| **PERMISSIVE** (default) | Mesh-to-mesh uses mTLS, external traffic still allowed |
| **STRICT** | All traffic must be mTLS (blocks non-mesh sources) |

Start with PERMISSIVE. Use `AuthorizationPolicy` for fine-grained access control rather than jumping to STRICT mode.

For networking internals and Cilium integration, see [Networking](networking.md).

---

## Dragonfly P2P Image Distribution

### What It Does

Deploys [Dragonfly](https://d7y.io/) as a peer-to-peer layer between CRI-O and Harbor. A DaemonSet client on every node intercepts image pulls via a local proxy (port 4001), coordinates piece-based P2P transfer through a scheduler, and caches layers on a seed client. Reduces bandwidth and speeds up multi-node image pulls.

### Environment Variables

| Variable | Description | Example |
|----------|-------------|---------|
| `ENABLE_DRAGONFLY` | Feature flag | `true` |

No version variables — the Helm chart version (`1.11.3`) and all image tags are pinned in the ArgoCD Application CR (`argocd_applications/cluster-apps/infra/dragonfly.yaml`).

### Monitoring Stack

`ENABLE_MONITORING=true` deploys Alertmanager, dcgm-exporter (with `ENABLE_CUDA`), Grafana, Jaeger, kube-state-metrics, Loki, Matrix with its bridge, node-exporter, the OTel collectors and Thanos. They reserve about 7 GB of memory over six nodes. Any other value leaves them out, except Jaeger with `ENABLE_JAEGER=true`. `metrics-server` is always deployed, so `kubectl top` works.

Without the stack there are no alerts and no history. Harbor's vulnerability reports have nowhere to go, and the Jaeger, Loki and Thanos addresses behind OAuth2 Proxy answer with an error after login.

Setting the flag to `false` on a running cluster only stops Ansible from creating the apps. To remove them, run the last three commands for each app (without Sveltos, skip the `clusterprofile` line). The first command keeps the volumes and the Thanos bucket; without it part of the data is deleted. The Matrix database is always deleted.

```bash
kubectl -n monitoring annotate pvc,obc --all argocd.argoproj.io/sync-options=Delete=false
kubectl -n argocd patch application <app> --type merge -p '{"metadata":{"finalizers":["resources-finalizer.argocd.argoproj.io"]}}'
kubectl delete clusterprofile <app> && kubectl -n projectsveltos delete configmap sveltos-app-<app>
kubectl -n argocd delete application <app> --ignore-not-found
```

What stays behind: `kubectl -n monitoring get pvc,obc`.

### What Changes

When `ENABLE_DRAGONFLY=true`:

- The `bootstrap_pki_secret` role pre-creates the `dragonfly-system` namespace and `dragonfly-ca-cert` Secret (root CA for TLS trust with Harbor)
- The `distribute_pki` role configures CRI-O registry mirrors to route pulls through `127.0.0.1:4001` (the local Dragonfly client)
- The `bootstrap_applications` role leaves `dragonfly.yaml` in the infra tier (it is excluded via a kustomize patch otherwise)
- The `bootstrap_sveltos` role (if Sveltos is enabled) includes the Dragonfly ClusterProfile with `dependsOn: [cert-manager, trust-manager, rook-ceph-cluster]`
- The Harbor bootstrap Job registers Dragonfly as a preheat provider and creates event-based preheat policies on all proxy cache projects

When `ENABLE_DRAGONFLY=false` (default):

- No Dragonfly components are deployed: the `dragonfly` Application is excluded from the infra tier (`spec.source.directory.exclude`) and its Sveltos profile is not applied
- The CRI-O mirror file is removed, so nodes pull directly from upstream registries (pods still reference Harbor cache paths such as `harbor.k8s.local/dockerhub-cache/...` in their manifests)
- Harbor preheat configuration is skipped

### Setup

1. Set `ENABLE_DRAGONFLY=true` in `.env`
2. Run `setup-clusters.py` — the automation will provision the CA Secret and CRI-O mirrors
3. Run `setup-applications.py` — deploys the Dragonfly ArgoCD Application (app-of-apps or Sveltos)

For architecture, proxy rules, and tuning details, see [Dragonfly](../applications/infrastructure/dragonfly.md).

---

## Sveltos Orchestration Layer

### What It Does

Replaces the ArgoCD app-of-apps pattern with [Project Sveltos](https://projectsveltos.github.io/sveltos/) ClusterProfiles for fine-grained dependency ordering. ArgoCD remains the deployment engine — Sveltos only controls **when** each ArgoCD Application CR is created, using `dependsOn` chains and `validateHealths` Lua scripts.

### Environment Variables

| Variable | Description | Example |
|----------|-------------|---------|
| `ENABLE_SVELTOS` | Feature flag | `true` |
| `SVELTOS_VERSION` | Sveltos Helm chart version (not the app version: chart 1.18.3 ships Sveltos v1.18.0) | `1.18.3` |

### What Changes

When `ENABLE_SVELTOS=true`:

- The Lua health-check hack in `argocd-cm` is **skipped** (Sveltos handles ordering, not sync waves)
- The `bootstrap_applications` role is **skipped** (no app-of-apps parent CR needed)
- The `bootstrap_rook_ceph` Ansible role is **skipped** (Rook ordering handled by Sveltos `dependsOn`)
- The `bootstrap_sveltos` role installs Sveltos via Helm, creates ConfigMaps from all Application CRs, and applies ClusterProfile manifests

When `ENABLE_SVELTOS=false` (default):

- The existing app-of-apps pattern with sync waves is used unchanged
- No Sveltos components are installed

### Setup

1. Set `ENABLE_SVELTOS=true` in `.env`
2. Run `setup-clusters.py` — the automation will:
   - Install Sveltos via Helm chart into the `projectsveltos` namespace
   - Label the management cluster SveltosCluster with `cluster: homelab`
   - Create ConfigMaps from each Application CR in `argocd_applications/cluster-apps/infra/` and `platform/`
   - Apply ClusterProfile manifests from `sveltos_profiles/` with dependency ordering
   - Conditionally include/exclude profiles for `ENABLE_ROOK`, `ENABLE_CUDA`, and `ENABLE_DRAGONFLY`

### Directory Structure

Application CRs are organized by node placement:

```
argocd_applications/cluster-apps/
├── infra.yaml                    ← Parent CR for infra tier (wave 1)
├── infra/                        ← Infra-node apps (9 CRs, tolerate role=infra)
│   ├── cert-manager.yaml
│   ├── trust-manager.yaml
│   ├── cloudnative-pg.yaml
│   ├── dragonfly.yaml
│   ├── harbor.yaml
│   ├── keycloak.yaml
│   ├── argocd-oidc.yaml
│   ├── rook-ceph-operator.yaml
│   └── rook-ceph-cluster.yaml
├── platform.yaml                 ← Parent CR for platform tier (wave 4)
└── platform/                     ← Platform-node apps (12 CRs, tolerate role=platform)
    ├── alertmanager.yaml
    ├── grafana.yaml
    ├── thanos.yaml
    └── ... (9 more monitoring apps)
```

ClusterProfile manifests live in `sveltos_profiles/` (one per Application CR, 21 total).

---

## API Server HA (kube-vip)

### What It Does

Deploys a [kube-vip](https://kube-vip.io/) static pod on each control plane node to provide a floating Virtual IP (VIP) for the Kubernetes API server. This enables API server high availability — if the active control plane node goes down, another control plane node takes over the VIP via ARP leader election, transparently redirecting `kubectl` and in-cluster API traffic.

### Environment Variables

| Variable | Description | Example |
|----------|-------------|---------|
| `K8S_VIP` | Floating VIP address for the API server | `XXX.XXX.XXX.210` |
| `KUBE_VIP_VERSION` | kube-vip container image version (required when `K8S_VIP` is set) | `1.3.2` |

### Setup

1. Choose a VIP address on your LAN subnet that is:
   - **Outside your DHCP range** (so no device gets assigned this IP)
   - **Outside your `CILIUM_LOADBALANCER_IPPOOL`** (so it doesn't conflict with LoadBalancer IPs)
   - **Routable from your workstation** (same L2 subnet as nodes)
2. Set `K8S_VIP` and `KUBE_VIP_VERSION` in `.env`
3. The automation will:
   - Deploy a kube-vip static pod manifest to `/etc/kubernetes/manifests/kube-vip.yaml` on each control plane node
   - Pass `--control-plane-endpoint=<VIP>:6443` to `kubeadm init`
   - Upload certificates so additional control plane nodes can join with `kubeadm join --control-plane`
   - Configure Cilium to use the VIP as `k8sServiceHost` (Cilium agents connect to the API via the VIP)

### How It Works

- **ARP mode**: kube-vip announces the VIP via gratuitous ARP on the local network. Only the leader node responds to ARP requests for the VIP address.
- **Leader election**: Uses a Kubernetes Lease object (`plndr-cp-lock` in `kube-system`) to elect a single owner. Lease duration is 5 seconds with a 3-second renew deadline and 1-second retry period.
- **Static pod**: Deployed as a static pod (not managed by the API server) so it can start before the cluster is initialized. Uses `hostNetwork: true` and requires `NET_ADMIN` + `NET_RAW` capabilities.
- **Metrics**: Exposes Prometheus metrics on port 2112.

### Existing Cluster Guard

kube-vip is only deployed when the primary control plane (`k8s-control-1`) does **not** yet have `/etc/kubernetes/admin.conf`. This prevents kube-vip from being retroactively added to an existing cluster that was initialized without a VIP — which would cause a mismatch between the `controlPlaneEndpoint` in the kubeadm config and the actual VIP. On a cluster that already runs kube-vip, re-running `setup-clusters.py` updates it in place (new `KUBE_VIP_VERSION`, template changes), one control plane at a time. kube-vip v0.9 renamed `vip_cidr` to `vip_subnet`; the template uses the new name.

If `K8S_VIP` is set but the cluster already exists, the VIP is ignored and Cilium continues using the primary control plane IP directly.

---

## cert-manager (TLS Certificates)

### What It Does

Automates TLS certificate provisioning for all Ingress endpoints using an Ansible-generated CA chain. Deployed as an ArgoCD Application — no feature flag required (always-on).

### Configuration

cert-manager has no `.env` variables. The version is pinned directly in the Kustomize resource URL at `argocd_applications/security/cert-manager/kustomization.yaml`. All ingresses reference the `homelab-ca-issuer` ClusterIssuer via annotation.

### How It Works

1. The `setup_pki` role generates a two-tier PKI chain on the control plane (Root CA → Intermediate CA)
2. The `distribute_pki` role installs the root CA certificate on all cluster nodes (system trust + CRI-O)
3. The `bootstrap_pki_secret` role pre-creates the `homelab-ca-secret` Secret in the `cert-manager` namespace (intermediate cert+key, root CA)
4. cert-manager deploys from upstream static manifest via ArgoCD (sync wave 1)
5. The `homelab-ca-issuer` ClusterIssuer references the pre-existing `homelab-ca-secret` and immediately starts signing leaf certificates
6. Every Ingress annotated with `cert-manager.io/cluster-issuer: homelab-ca-issuer` gets an automatic TLS certificate
7. ArgoCD runs in insecure mode with TLS terminated at the Cilium Ingress

For full details, see [cert-manager](../applications/security/cert-manager.md). For networking integration, see [Networking — TLS Certificate Management](networking.md#tls-certificate-management).

---

## Node Role Isolation (Taints & Tolerations)

### What It Does

Worker nodes are divided into two roles — **infra** and **platform** — using both labels and `NoSchedule` taints. This ensures workloads only schedule on nodes designated for their tier, preventing resource contention between infrastructure services (storage, PKI, registry) and application workloads (monitoring, alerting, dashboards).

### How It Works

Each worker node in `inventory/k8s.yaml` has a `role` label and a matching taint:

| Node | Role | Label | Taint |
|------|------|-------|-------|
| k8s-node-1 | Infra | `role: infra` | `role=infra:NoSchedule` |
| k8s-node-2 | Platform | `role: platform` | `role=platform:NoSchedule` |
| k8s-node-3 | Infra | `role: infra` | `role=infra:NoSchedule` |
| k8s-node-4 | Platform | `role: platform` | `role=platform:NoSchedule` |

Control-plane nodes are already tainted by kubeadm with `node-role.kubernetes.io/control-plane:NoSchedule`.

### Inventory Definition

Taints are defined per-host in `inventory/k8s.yaml`:

```yaml
k8s-node-1:
  labels:
    role: infra
  taints:
    - key: role
      value: infra
      effect: NoSchedule
```

The `provision_infra` role aggregates taints from inventory (similar to label aggregation). The `setup_cluster_master` and `setup_cluster_node` roles apply taints declaratively — adding missing taints, removing stale user-managed taints, and preserving system-managed taints (`kubernetes.io/*`, `k8s.io/*`, `nvidia.com/*`).

### Toleration Strategy

Every application manifest includes a toleration matching its target node role:

| Tier | Toleration | Applications |
|------|-----------|-------------|
| **Infra** | `role=infra:NoSchedule` | ArgoCD, cert-manager, trust-manager, CloudNativePG, Harbor, Keycloak, Rook (operator + cluster), istiod, Sveltos, CephFS CSI provisioner |
| **Platform** | `role=platform:NoSchedule` | Prometheus, Grafana, Thanos, Alertmanager, Loki, Jaeger, Matrix, matrix-bridge, OTel Collector, kube-state-metrics, metrics-server, dcgm-exporter |
| **All nodes** | `operator: Exists` | node-exporter, istio-cni, ztunnel, CephFS CSI nodeplugin, NVIDIA device plugin (DaemonSets on every node including control-plane) |

**Upstream application patching**: Applications installed from upstream manifests (not authored in this repo) receive tolerations via Kustomize strategic-merge patches or Helm values:

| Application | Patching Method |
|-------------|----------------|
| cert-manager | Kustomize patch (`tolerations-patch.yaml`) for 3 Deployments |
| Rook operator | Kustomize patch (`operator-tolerations-patch.yaml`) |
| CloudNativePG | Extended existing Kustomize patch (`operator-monitoring-patch.yaml`) |
| Harbor | Helm `valuesObject` tolerations for all components |
| ArgoCD | Ansible `kubernetes.core.k8s` strategic-merge patches after install |
| Istio (istiod) | Helm `tolerations` value — `role=infra:NoSchedule` |
| Istio (CNI, ztunnel) | Helm `tolerations` values — `role operator: Exists` + `control-plane operator: Exists` |
| CephFS CSI | Helm `tolerations` values — provisioner: `role=infra`, nodeplugin: `role operator: Exists` |
| NVIDIA device plugin | Inline DaemonSet manifest — `role operator: Exists` alongside `nvidia.com/gpu` |
| Sveltos | Helm `tolerations` value — `role=infra:NoSchedule` |

### Storage Isolation

Secondary disks for Rook-Ceph OSDs are only attached to infra-role nodes during VM provisioning. The CephCluster CR uses `useAllNodes: true` with placement affinity restricting OSD pods to `role: infra` nodes, so Ceph storage services don't consume resources on platform nodes.

---

## Feature Flag Summary

| Feature | Variable | Default | Dependencies |
|---------|----------|---------|-------------|
| CephFS CSI | `ENABLE_CEPH` | `false` | External Ceph cluster; add-on to Rook |
| Rook-Ceph | `ENABLE_ROOK` | `true` (required) | Secondary disks on Proxmox |
| GPU passthrough | `ENABLE_CUDA` | `false` | IOMMU + vfio-pci on host, `compute: cuda` label, `GPU_PCI_ADDRESS` |
| Istio Ambient | `ENABLE_ISTIO` | `false` | `VM_CPU_TYPE=host` |
| Sveltos | `ENABLE_SVELTOS` | `false` | None (replaces app-of-apps when enabled) |
| Monitoring | `ENABLE_MONITORING` | `true` | `ENABLE_ROOK` (bucket and PVCs), Harbor, Keycloak |
| Dragonfly | `ENABLE_DRAGONFLY` | `false` | `ENABLE_ROOK` (Rook-Ceph for PVCs), Harbor, cert-manager |
| Gateway API | `ENABLE_GATEWAY_API` | `false` | `GATEWAY_API_VERSION`; adds Gateway API on top of the always-on Cilium Ingress controller |
| API Server HA | `K8S_VIP` + `KUBE_VIP_VERSION` | unset / `1.3.2` | VIP must be outside DHCP range and LB pool |

---

## Troubleshooting

```bash
# Verify all .env variables are set (compare against example.env)
diff <(grep -oP '^[A-Z_]+' example.env | sort) <(grep -oP '^[A-Z_]+' .env | sort)

# Verify feature flags and versions
grep -E 'ENABLE_|_VERSION' .env

# Test Proxmox API connectivity (use PROXMOX_API_HOST_1 or _2)
curl -k "https://${PROXMOX_API_HOST_1}:8006/api2/json/access/ticket" \
  -d "username=${PROXMOX_API_USER}&password=${PROXMOX_API_PASSWORD}"

# Check if a variable is empty (common with env lookups) — validate_env reports
# the same thing at the start of a run
.venv/bin/python -c "from dotenv import dotenv_values; v=dotenv_values('.env'); [print(f'EMPTY: {k}') for k,v in v.items() if not v]"
```

**Feature flag not taking effect**: Ensure the variable name in `.env` matches exactly what the inventory or role looks up, and that the value is exactly `true` (`validate_env` rejects `True`/`yes`/`1`). Check `inventory/k8s.yaml` and `inventory/localhost.yaml` for the expected variable names.

**Preflight lists missing variables you don't use**: variables of a feature are only required when its flag is `true`; per-host variables are required for every host listed in `inventory/k8s.yaml` — remove a host from the inventory rather than leaving its variables empty.

**CephFS credentials rejected**: `CEPH_K8S_KEY` and `CEPH_ADMIN_KEY` must be pre-encoded in base64 from the Ceph side. Don't double-encode — the automation passes them through as-is.

**Istio pods crashing on start**: If you see "CPU does not support x86-64-v2", set `VM_CPU_TYPE=host` in `.env` and recreate the VMs.
