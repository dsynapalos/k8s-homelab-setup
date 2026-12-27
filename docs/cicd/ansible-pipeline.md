# Ansible Pipeline

## What It Does

Python entry points drive all cluster automation through Ansible Runner. Each one is a thin wrapper around `playbook_runner.py`, which loads `.env`, cleans the `artifacts/` directory, executes a specific playbook, and exits with the playbook's return code. There is no CI server — you run these scripts from your workstation and they orchestrate everything from VM creation to application deployment.

![Ansible Pipeline](../diagrams/ansible-pipeline.svg)

## Why It's Structured This Way

The pipeline is split into two independent lifecycles:

- **Infrastructure** (`setup-clusters.py`): Destructive, ~26 minutes, touches VMs and the Kubernetes cluster. You run this when building or rebuilding.
- **Applications** (`setup-applications.py`): Non-destructive, seconds, only uploads ArgoCD manifests. You run this during day-to-day development.

This separation means you can iterate on application configs without ever risking infrastructure state.

A third entry point, **`cleanup-clusters.py`**, reverses everything — destroying VMs, wiping storage, and removing this cluster's kubeconfig.

A utility script, **`expose-ca.py`**, re-displays the root CA trust setup instructions (the same output shown at the end of a full `setup-clusters.py` run) — useful if you missed the output or need to import the CA on another machine.

## Entry Points

### `setup-clusters.py` — Full Provisioning

Executes `setup_cluster.yaml` — the 16-play playbook that builds everything from scratch.

```bash
python3 setup-clusters.py    # ~26 minutes
```

All four entry points share `playbook_runner.py`, which:

- Re-executes under `.venv/bin/python` when started with a Python that lacks `ansible_runner` (no need to activate the venv)
- Loads `.env` via `python-dotenv` — and stops immediately if `.env` does not exist
- Adds `.venv/bin` to `PATH` (so `ansible_runner` can locate Ansible internally)
- Cleans `artifacts/` and any stale `env/envvars` for fresh debug logs
- Runs the playbook with `suppress_env_files=True` (the environment, which holds `.env` secrets, is not written to `env/envvars`) and afterwards strips the `env` block from `artifacts/*/command`
- Prints execution stats and total time on completion
- Exits with the playbook's return code (non-zero on any failure)

### `setup-applications.py` — Application Deployment

Executes `setup_applications.yaml` — two plays that upload ArgoCD manifests and optionally deploy Sveltos profiles.

```bash
python3 setup-applications.py    # Seconds
```

- Same runner behaviour as above
- No infrastructure changes, safe to run repeatedly
- Play 1: `validate_env` (applications scope: `ARGOCD_TARGET_REVISION`, `REPOSITORY_SSH_URL` vs the Application CRs' `repoURL`, `SVELTOS_VERSION` when Sveltos is on), `bootstrap_harbor_secret` and `bootstrap_oidc_secrets` (idempotent — ensure the Secrets the manifests reference exist), then applies the app-of-apps parent manifest; ArgoCD handles all downstream syncing
- Play 2 (conditional): Deploys Sveltos ClusterProfiles when `ENABLE_SVELTOS=true`

### `cleanup-clusters.py` — Teardown

Executes `cleanup_cluster.yaml` — destroys all VMs and cleans up Proxmox storage.

```bash
python3 cleanup-clusters.py
```

- Destroys VMs via Proxmox API
- Removes LVM thin pools, volume groups, physical volumes
- Wipes disk signatures for clean re-provisioning
- Removes `/etc/kubernetes/new_cluster_admin.conf`, and `~/.kube/config` only if it is identical to it
- Deletes `artifacts/` afterwards so the next run starts from `.env` only

### `expose-ca.py` — Root CA Trust Scripts

Executes `expose_ca.yaml` — fetches the root CA from the running cluster and prints copy-paste ready import scripts.

```bash
python3 expose-ca.py    # Seconds, requires running cluster
```

- Reads `homelab-ca-secret` from cert-manager namespace via the Kubernetes API
- Prints the certificate in PEM format with OS-specific import scripts (Windows PowerShell, Linux, macOS)
- Useful when the `setup-clusters.py` output has scrolled away or importing the CA on a different machine
- Requires a running cluster with cert-manager deployed

---

## Playbook: `setup_cluster.yaml`

This is the main playbook. It runs 16 plays in sequence, each targeting specific host groups and executing one or more roles.

### Execution Flow

```
Play  1: localhost          → validate_env + setup_localhost
Play  2: proxmox            → provision_infra
Play  3: k8s-control        → setup_cluster_master (includes setup_os)
Play  4: k8s-nodes          → setup_cluster_node (includes setup_os)
Play  5: k8s-control-1      → setup_pki
Play  6: k8s (all nodes)    → distribute_pki
Play  7: k8s (all nodes)    → bootstrap_cillium
Play  8: k8s-control        → reserve_node_memory (once) + bootstrap_istio_ambient
Play  9: localhost           → bootstrap_nvidia_device_plugin
Play 10: localhost           → bootstrap_argocd
Play 11: localhost           → bootstrap_sveltos
Play 12: localhost           → bootstrap_pki_secret
Play 13: localhost           → bootstrap_harbor_secret + bootstrap_oidc_secrets
Play 14: localhost           → bootstrap_cephfs_storage_class / bootstrap_rook_ceph
Play 15: localhost           → bootstrap_applications
Play 16: localhost           → display root CA trust instructions
```

### Phase 1 — Local Preparation

**Hosts**: `localhost` · **Roles**: `validate_env`, `setup_localhost`

Validates `.env` (`validate_env`, scope `cluster`), then prepares the control machine. The preflight fails with one message when:

- any required variable is missing or empty (versions, SSH, Proxmox credentials/storage, `VM_GATEWAY`/`VM_NAMESERVER`, repository settings, plus the variables of each enabled feature — e.g. `ISTIO_*`, `GATEWAY_API_VERSION`, `GPU_PCI_ADDRESS`, `CEPH_*`, `KUBE_VIP_VERSION` when `K8S_VIP` is set)
- a host in `inventory/k8s.yaml` lacks its IP / CPU / memory / disk variables, or a Proxmox cluster in use lacks `PROXMOX_API_HOST_<n>` / `PROXMOX_NODE_<n>`
- a feature flag is ambiguous (`True`, `yes`, `1`, …) — flags must be exactly `true` or `false`
- `ENABLE_ROOK` is not `true` (the platform requires Rook block + object storage)
- `REPOSITORY_SSH_URL` differs from the `repoURL` in the Application CRs (a fork that has not updated the manifests)

`setup_localhost` then:

- Installs CLI tools: kubectl, Helm, Cilium CLI, Hubble CLI, and optionally istioctl (kubectl and Helm are installed from APT repositories via the `install_repo` utility role; Cilium CLI and Hubble CLI are downloaded from GitHub as tarballs via `unarchive` with `remote_src`, only when the installed version differs from upstream stable; istioctl uses a `get_url` + `unarchive` split; all downloads retry)
- Creates a Python venv (`venv_proxmox`) with `proxmoxer` for Proxmox API access
- Downloads the Ubuntu Server ISO and remasters it with cloud-init autoinstall configuration (injects GRUB menu entry, creates hybrid BIOS+UEFI bootable ISO using xorriso). The autoinstall includes `early-commands` that stabilize the virtio NIC before subiquity probes (NIC carrier wait, DHCP lease via `dhclient`, DNS verification), apt retry config for both the live installer (`early-commands` writes `Acquire::Retries` to the live system) and target system (`apt.conf` + `late-commands`)
- Pre-checks all configured Proxmox hosts, builds the ISO locally only if at least one host is missing it, then uploads to each host that needs it
- Discovers secondary disks on each Proxmox host independently (for Rook-Ceph OSDs, only when `ENABLE_ROOK=true`): disks are classified by LVM VG membership, so disks already turned into `<PROXMOX_SECONDARY_VG>-N` VGs on an earlier run are recognised as existing secondary storage and the per-node spec is identical on re-runs
- Creates LVM thin pools from new blank secondary disks and calculates per-node disk allocation for each cluster (see [Storage](../infrastructure/storage.md))

The ISO remaster is idempotent — if the autoinstall ISO already exists on all Proxmox hosts, the entire block is skipped.

### Phase 2 — VM Provisioning

**Hosts**: `proxmox` · **Role**: `provision_infra` · **Strategy**: `free` (parallel)

Creates VMs on Proxmox for every host defined in inventory:

- Resolves Proxmox API connection details from the `proxmox_cluster` map — each host's `vm_provision.proxmox_cluster` field (e.g., `cluster_1`) is used to look up the correct API host, user, password, node name, and storage
- Staggers VM creation with cluster-interleaved delays to avoid Proxmox VMID conflicts (e.g., cluster_1 hosts at 0s, 10s, 20s; cluster_2 hosts at 5s, 15s, 25s — ensuring same-cluster VMs are always well-separated). The `create_vm.py` script also retries with exponential backoff on VMID collision.
- Calls `create_vm.py` with full environment (CPU, memory, disk, network bridge, ISO storage = `PROXMOX_LOCAL_STORAGE`, GPU PCI address for cuda nodes when `ENABLE_CUDA=true`, secondary disk spec for infra-role worker nodes). The script waits for the Proxmox create and start tasks to finish and fails if either does not end `OK` / `WARNINGS: n`.
- Polls for IP assignment (`poll_for_ip.py`, 1200s timeout; fails fast on auth errors, unknown node/VMID, or a VM that is not running) — the VM boots from the autoinstall ISO and gets a DHCP address. If the poll times out for a VM **created in this run** (autoinstall failed or no DHCP lease), a `block/rescue` triggers an automatic retry: `reinstall_vm.py` sets `boot=ide2;scsi0` (ISO first) and `reboot=0` (VM halts on guest reboot instead of rebooting), stops the VM, starts it to re-run the autoinstall, waits for the VM to halt when the installer finishes, then reverts `boot=scsi0;ide2` and `reboot=1` while the VM is stopped (so changes apply immediately — Proxmox only applies config changes to stopped VMs, not as pending changes on running ones), and starts the VM from disk (on any failure the boot order is restored to disk-first). A second 1200s IP poll follows the retry. A VM that **already existed** is never reinstalled — the autoinstall wipes `/dev/sda` — so the rescue fails the run with a message instead.
- Configures the OS: sets hostname, creates SSH user with passwordless sudo, deploys authorized keys
- Applies static IP via netplan template, waits for reconnection
- Cleans up (idempotent, runs on every pass so an interrupted earlier run is repaired): disables DHCP, removes the bootstrap `ubuntu` user if it still exists, disables password SSH via `/etc/ssh/sshd_config.d/00-disable-password-auth.conf` (read before cloud-init's `50-cloud-init.conf`)

GPU passthrough is automatic for nodes with `labels.compute: cuda` when `ENABLE_CUDA=true` — the VM is created with `hostpci0` pointing to the configured PCI address and the machine type is set to Q35.

### Phase 3 — Control Plane Initialization

**Hosts**: `k8s-control` · **Role**: `setup_cluster_master`

Prepares the OS (via included `setup_os` role) and initializes the Kubernetes control plane:

**OS preparation** (`setup_os`):
- Disables swap, enables IP forwarding, reduces `net.ipv4.tcp_syn_retries` to 3 (faster mirror fallback during bootstrap)
- Installs CRI-O (container runtime) and kubeadm/kubelet (Kubernetes), both version-pinned
- `CRIO_VERSION` should match the Kubernetes minor (`K8S_VERSION`). When it changes, the old CRI-O repository line is removed; on a joined node the held `cri-o` package is then upgraded by `upgrade_kubernetes` (below), not here: on its first start, a new CRI-O minor removes every container of the node
- Runs the full `apt dist-upgrade` only on first provisioning (marker `/var/lib/homelab/initial-upgrade-done`)
- Configures UFW firewall rules for Kubernetes ports, Cilium VXLAN/WireGuard, node-exporter (9100), and node ports
- Optionally loads Ceph kernel module (`ENABLE_CEPH`) or installs NVIDIA drivers (`ENABLE_CUDA=true` and `compute: cuda` nodes)

**Cluster initialization**:
- Optionally deploys kube-vip static pods for API server HA (only on new clusters when `K8S_VIP` is set — guarded by checking `admin.conf` on the primary control plane). The primary control plane mounts `super-admin.conf` (has `system:masters` in the client cert, works without RBAC during init); secondary control planes mount `admin.conf` (ClusterRoleBinding exists by the time they join). Either file is mounted at `/etc/kubernetes/admin.conf`, kube-vip's default kubeconfig, since static pods don't have service accounts. On an existing cluster, nodes that already run kube-vip get their manifest re-rendered (e.g. after a `KUBE_VIP_VERSION` bump) one control plane at a time: the role waits for the new kube-vip pod to be ready and the VIP to answer before moving to the next node. kube-vip is never added to a cluster that was initialized without it.
- Runs `kubeadm init --skip-phases=addon/kube-proxy --control-plane-endpoint=<VIP>:6443 --upload-certs --ignore-preflight-errors=NumCPU` on the primary control plane (falls back to control-1 IP if no VIP is configured)
- Secondary control planes join via `kubeadm join --control-plane --ignore-preflight-errors=NumCPU` using a certificate key from the primary — the cert upload and join token are only created when the node has no `admin.conf` yet, and run with `no_log`
- Fetches the admin kubeconfig to `/etc/kubernetes/new_cluster_admin.conf` on localhost (used explicitly by every role) and copies it to `~/.kube/config` (mode `0600`, a different existing file is kept as a timestamped backup)
- Waits for the node to report Ready
- Applies declarative node labels and taints from inventory (removes stale labels/taints, adds missing ones)

**Node maintenance** (`upgrade_kubernetes`, running cluster with a new `K8S_VERSION` and/or `CRIO_VERSION`): before `setup_os`, every node checks that `K8S_VERSION` is the next minor of its kubelet (kubeadm cannot skip minors or downgrade) and fails otherwise. After the kubeadm bootstrap tasks, `k8s-control-1` upgrades kubeadm to the latest patch and runs `kubeadm upgrade apply`. Then, one control plane at a time: cordon, `kubeadm upgrade node` (secondaries), install the new kubelet and CRI-O with service (re)starts suppressed (`/usr/sbin/policy-rc.d`, a runtime mask of `crio.service`, `NEEDRESTART_SUSPEND`), on a node running a Ceph mon or OSD move the pods with Ceph volumes to other nodes and wait until their volumes are detached, reboot, wait until the node is Ready on the new versions, uncordon, and give the node's pods up to 10 minutes to become ready before the next node. The reboot replaces CRI-O's own container wipe, which deadlocks on nodes running Ceph daemons next to pods with RBD volumes; moving those pods first keeps the shutdown from unmounting RBD volumes after the node's own mons and OSDs have stopped. The polling waits use `kubectl --request-timeout`, because the Kubernetes Python client can wait forever on a request sent just before the VIP moves. The kubelets only move once the control plane version in `kubeadm-config` has reached `K8S_VERSION`, and workers only once every control-plane kubelet runs it. A node cordoned by an interrupted run is uncordoned by the next run. Workers follow the same per-node steps in Phase 4. See [Configuration — Kubernetes Version and Upgrades](../infrastructure/configuration.md#kubernetes-version-and-upgrades).

Idempotent via `creates: /etc/kubernetes/admin.conf` — re-running skips the init if the cluster already exists. kube-vip deployment is guarded with `delegate_to: k8s-control-1` + `run_once: true` to ensure all nodes check the primary's state.

### Phase 4 — Worker Node Join

**Hosts**: `k8s-nodes` · **Role**: `setup_cluster_node`

Same OS preparation as the control plane, then joins each worker to the cluster:

- On a running cluster with a new `K8S_VERSION` and/or `CRIO_VERSION`, maintains each worker in turn (cordon, `kubeadm upgrade node`, new kubelet and CRI-O, move the pods with Ceph volumes off Ceph mon/OSD nodes, reboot, wait for Ready, uncordon) once every control plane is upgraded (see Phase 3)
- Skips the join entirely when `/etc/kubernetes/kubelet.conf` exists; otherwise generates a join token from the control plane (`kubeadm token create --print-join-command`, `no_log`)
- Runs the join command on each worker with `--ignore-preflight-errors=NumCPU`
- Waits for the node to report Ready
- Applies node labels, protecting system-managed labels (`kubernetes.io/*`, `nvidia.com/*`, `accelerator`, `gpu-type`)
- Applies node taints from inventory (e.g., `role=infra:NoSchedule`, `role=platform:NoSchedule`), removing stale user-managed taints while preserving system taints (`kubernetes.io/*`, `k8s.io/*`, `nvidia.com/*`)

### Phase 5 — PKI Generation

**Hosts**: `k8s-control-1` (primary only — the root CA must be generated exactly once) · **Role**: `setup_pki`

Generates a two-tier CA hierarchy on the control plane node:

- **Root CA**: ECC secp384r1 key, self-signed certificate with 10-year validity. Private key stays on the control node filesystem and never leaves.
- **Intermediate CA**: ECC secp384r1 key, signed by root CA with 5-year validity and `pathlen:0` (cannot sign further sub-CAs).
- Fetches root CA certificate, intermediate certificate, and intermediate key to the Ansible controller (`/tmp/homelab-pki/`) for downstream plays.

All key generation uses `force: false` — re-runs skip generation if the files already exist.

### Phase 6 — PKI Distribution & Registry Mirrors

**Hosts**: `k8s` (all nodes) · **Role**: `distribute_pki`

Distributes the root CA and configures CRI-O registry mirrors on all cluster nodes:

- Copies the root CA certificate to `/usr/local/share/ca-certificates/` and runs `update-ca-certificates` so CRI-O and all system tools trust the homelab CA chain
- When `ENABLE_DRAGONFLY=true`, writes a CRI-O registry mirror configuration (`/etc/containers/registries.conf.d/harbor-mirror.conf`) that routes image pulls through Dragonfly (`127.0.0.1:4001`) to Harbor’s proxy cache projects (otherwise the file is removed, so pulls don't try a dead mirror first):
  - `docker.io` → `harbor.k8s.local/dockerhub-cache`
  - `quay.io` → `harbor.k8s.local/quay-cache`
  - `registry.k8s.io` → `harbor.k8s.local/k8s-registry-cache`
  - `nvcr.io` → `harbor.k8s.local/nvcr-cache`
  - **No mirror** (longest prefix wins, pulled straight from upstream) for Harbor's own images and the storage stack Harbor's volumes depend on: `docker.io/goharbor`, `docker.io/rook`, `quay.io/ceph`, `quay.io/cephcsi`, `registry.k8s.io/sig-storage`. Pulling these through Harbor could deadlock when Harbor or Ceph restarts (see [Harbor — CRI-O Registry Mirrors](../applications/infrastructure/harbor.md#cri-o-registry-mirrors))
- Writes a CRI-O drop-in (`/etc/crio/crio.conf.d/10-pull-timeouts.conf`) setting `pull_progress_timeout = "2m"` — cancels stalled image pulls that make no progress for 2 minutes, preventing indefinite hangs when Harbor mirrors are unreachable during initial bootstrap
- Restarts CRI-O only when the CA, mirror config (written or removed), or pull timeout config actually changes

### Phase 7 — Cilium Networking

**Hosts**: `k8s` (all nodes) · **Role**: `bootstrap_cillium`

Deploys Cilium CNI via Helm with full kube-proxy replacement:

- Detects the API server endpoint dynamically: checks whether kube-vip is deployed on the primary control plane (`/etc/kubernetes/manifests/kube-vip.yaml`). If present, sets `cilium_api_host` to the floating VIP; otherwise falls back to the primary control plane IP. This ensures Cilium works correctly on both new clusters (with kube-vip) and existing clusters (without it).
- One Helm release whose values are composed from feature flags:
  - **Always**: Cilium Ingress Controller (shared LoadBalancer, default IngressClass — every app ships an `Ingress`, and the CoreDNS `*.k8s.local` rewrite targets `cilium-ingress`), WireGuard encryption, Hubble observability with TLS, L2 announcements
  - **`ENABLE_GATEWAY_API=true`** adds Gateway API support on top: Gateway API CRDs (`GATEWAY_API_VERSION`), `gatewayAPI.enabled`, Envoy
  - **`ENABLE_ISTIO=true`** adds the Istio Ambient compatibility settings (`bpf.masquerade=false`, `socketLB.hostNamespaceOnly=true`, `cni.exclusive=false`); without Istio, `bpf.masquerade=true`
- Helm `wait` is disabled (`wait: false`) and Helm hooks are skipped (`disable_hook: true`) — the chart's only hook (`hubble-generate-certs` post-install Job) cannot schedule during first boot because only the control plane node exists and it has a `NoSchedule` taint. Two targeted wait tasks then poll for readiness:
  - **Cilium DaemonSet**: All agent pods Ready across all nodes (retries 60 × 10s = 10 min max)
  - **Cilium operator Deployment**: At least 1 ready replica (retries 30 × 10s = 5 min max)
  - Hubble Relay is **not** waited on — its TLS cert is generated by a CronJob that may not have run yet. It comes up on its own once the `hubble-relay-client-certs` secret exists.
- After the targeted waits, the role manually triggers the `hubble-generate-certs` CronJob (`kubectl create job hubble-generate-certs-initial --from=cronjob/hubble-generate-certs`) so Hubble Relay gets its TLS certs without waiting for the next CronJob schedule. This Job also needs a schedulable node, so it stays Pending until the worker joins in Phase 4.
- Creates a `CiliumLoadBalancerIPPool` from the configured CIDR
- Creates per-node `CiliumL2AnnouncementPolicy` on worker nodes (ARP/NDP for LoadBalancer IPs)
- Patches CoreDNS with a `*.k8s.local` rewrite rule to resolve Ingress hostnames to the Cilium Ingress ClusterIP internally (enables OIDC backchannel calls without separate internal URLs)
- Removes the Hubble UI Ingress that older versions created in `kube-system` (`hubble.k8s.local` is now published by oauth2-proxy, behind a Keycloak login)
- When Cilium was installed for the first time (no release existed before): restarts CRI-O on every node and restarts all non-hostNetwork pods to pick up Cilium networking. Upgrades leave running pods alone

**Bootstrap timing**: During first boot, Harbor mirrors are unreachable (CoreDNS needs Cilium, Cilium needs images). Two OS-level tunings prevent this from stalling the install:
- `net.ipv4.tcp_syn_retries=3` (set in `setup_os`) — TCP connections to unreachable mirrors fail in ~15s instead of ~130s, so CRI-O falls back to upstream registries quickly
- `pull_progress_timeout="2m"` (set in `distribute_pki`) — safety net that cancels any pull making zero progress for 2 minutes

### Phase 8 — Istio Ambient (Optional)

**Hosts**: `k8s-control` · **Role**: `bootstrap_istio_ambient` · **Condition**: `ENABLE_ISTIO=true`

Installs the sidecar-less Istio Ambient service mesh via four Helm charts, pulled from the official repository `https://blob.istio.io/istio-release/charts` (the older `istio-release.storage.googleapis.com/charts` repo and `oci://gcr.io/istio-release/charts` no longer serve anonymous requests; the role force-updates any stale `istio` repo entry):

1. **istio-base**: CRDs and foundational resources
2. **istiod**: Control plane (`profile: ambient`, one replica) with multi-cluster identity config. Tolerates `role=infra:NoSchedule` (schedules on infra nodes). The role waits for its rollout before the next chart.
3. **istio-cni**: CNI plugin with `profile: ambient` for transparent traffic redirection. Tolerates `role` and `control-plane` taints (DaemonSet, must run on all nodes). Installed after istiod: CNI and ztunnel are only supported with an istiod of the same or a newer minor.
4. **ztunnel**: Per-node L4 proxy DaemonSet with matching mesh identity settings. Tolerates `role` and `control-plane` taints (must run on all nodes).

Includes post-install verification whenever an Istio Helm release changed: waits for istiod to be Available, then for the `istio-cni-node` and `ztunnel` DaemonSets to be scheduled and ready on every node (uses `kubernetes.core.k8s_info`; no `jq` needed).

### Phase 9 — NVIDIA Device Plugin (Optional)

**Hosts**: `localhost` · **Role**: `bootstrap_nvidia_device_plugin` · **Condition**: `ENABLE_CUDA=true`

Creates the `nvidia` RuntimeClass and deploys the NVIDIA device plugin:

- Creates RuntimeClass `nvidia` (pods must opt-in to GPU access)
- Deploys device plugin DaemonSet targeting `compute: cuda` nodes with `system-node-critical` priority. Tolerates both `nvidia.com/gpu` and `role` taints (GPU nodes have role taints like `role=platform:NoSchedule`).
- Waits for pods to be Running, verifies `nvidia.com/gpu` resource appears on nodes
- Labels GPU nodes with `accelerator: nvidia-gpu` and `gpu-type: gtx-1060`

### Phase 10 — ArgoCD

**Hosts**: `localhost` · **Role**: `bootstrap_argocd`

Installs ArgoCD and configures Git repository access:

- Deploys ArgoCD from upstream manifests (version `ARGOCD_VERSION`)
- Configures ArgoCD server in insecure mode (`server.insecure: "true"` via `argocd-cmd-params-cm`)
- Creates a single Ingress with cert-manager TLS termination and `ingress.cilium.io/force-https` for HTTP→HTTPS redirect
- Removes legacy dual-ingress resources (HTTP + HTTPS passthrough) if they exist
- Patches all ArgoCD Deployments and the StatefulSet with infra taint tolerations (`role=infra:NoSchedule`) via strategic-merge patches
- Generates an SSH keypair when the private-key Secret (`argocd-repo-ssh-key`, `data:` + b64) or the public-key ConfigMap is missing (Secret written first, ConfigMap last), registers it as deploy key on GitLab (token-bearing API calls run with `no_log`)
- Creates the `homelab` AppProject allowing all repos, namespaces, and resource types
- Enables the Application health check in `argocd-cm` (Lua script that reports child Application health status, required for app-of-apps sync wave ordering)

See [GitOps](gitops.md) for the full SSH key management flow.

### Phase 11 — Sveltos Orchestration (Optional)

**Hosts**: `localhost` · **Role**: `bootstrap_sveltos` · **Condition**: `ENABLE_SVELTOS=true`

Installs the Sveltos orchestration layer to replace the app-of-apps sync wave pattern with explicit dependency ordering:

- Installs Sveltos via Helm chart (`projectsveltos/projectsveltos`) into `projectsveltos` namespace with `role=infra:NoSchedule` toleration
- Waits for the `addon-controller` Deployment to become Available
- Labels the management cluster (`SveltosCluster/mgmt`) with `cluster: homelab`
- Replaces the registration's short-lived token in `mgmt/mgmt-sveltos-kubeconfig` with a non-expiring service-account token and turns off Sveltos' hourly token renewal (`tokenRequestRenewalOption`), which would otherwise overwrite it (and expire while the cluster is powered off). The addon-controller and sc-manager are restarted only when the kubeconfig actually changed
- Creates ConfigMaps from each Application CR file in `argocd_applications/cluster-apps/infra/` and `platform/`
- Applies all ClusterProfile manifests from `sveltos_profiles/`

When enabled, the `bootstrap_applications` role (Phase 15) skips the app-of-apps parent manifest — Sveltos owns deployment ordering instead. See [GitOps](gitops.md) for the full Sveltos integration architecture.

### Phase 12 — PKI Secret for cert-manager

**Hosts**: `localhost` · **Role**: `bootstrap_pki_secret`

Pre-creates the `homelab-ca-secret` Secret in the `cert-manager` namespace before ArgoCD deploys cert-manager:

- Creates the `cert-manager` namespace
- Creates a `kubernetes.io/tls` Secret containing the intermediate CA certificate, intermediate CA private key, and root CA certificate (as `ca.crt`)
- When cert-manager deploys (via ArgoCD), the `homelab-ca-issuer` ClusterIssuer immediately finds its signing material — no self-signed bootstrap chain needed

This Secret is the same one that trust-manager reads to distribute the CA across namespaces.

### Phase 13 — Application Secrets (Harbor admin, OIDC clients)

**Hosts**: `localhost` · **Roles**: `bootstrap_harbor_secret`, `bootstrap_oidc_secrets`

`bootstrap_harbor_secret` pre-creates a randomly generated admin password for Harbor before ArgoCD deploys it:

- Creates the `harbor` namespace
- Checks if the `harbor-admin-password` Secret already exists (idempotent)
- If missing, generates a 32-character random password and stores it in an Opaque Secret with key `HARBOR_ADMIN_PASSWORD`
- The Harbor Helm chart reads this via `existingSecretAdminPassword`, and the bootstrap Job reads it via `secretKeyRef` to authenticate API calls
- Nobody needs to know this password — all human access goes through Keycloak OIDC

`bootstrap_oidc_secrets` replaces credentials that used to be committed in plaintext. On the first run it generates the Keycloak bootstrap admin password, one OIDC client secret per client (Grafana, ArgoCD, Synapse, Harbor) and a Grafana admin password; on later runs it reads them back and re-uses them. It creates the namespaces `security`, `monitoring`, `harbor`, `argocd` if needed and the Secrets each consumer reads:

| Secret | Consumer |
|--------|----------|
| `security/keycloak-oidc-clients` (`*_OIDC_CLIENT_SECRET`) | Keycloak `envFrom`; fills `${..._OIDC_CLIENT_SECRET}` placeholders in `homelab-realm.json` at realm import |
| `security/keycloak-admin` | Keycloak `KC_BOOTSTRAP_ADMIN_USERNAME/PASSWORD` |
| `argocd/argocd-oidc-keycloak` (label `app.kubernetes.io/part-of: argocd`) | `argocd-cm` `clientSecret: $argocd-oidc-keycloak:clientSecret` |
| `monitoring/grafana-oidc-keycloak`, `monitoring/grafana-admin` | Grafana OAuth client secret and break-glass admin |
| `monitoring/synapse-oidc-keycloak` | Synapse init container renders `/data/oidc.yaml` |
| `harbor/harbor-oidc-config` (`CONFIG_OVERWRITE_JSON`) | Harbor core OIDC settings |

In Sveltos mode the apps may start before this play; pods referencing a missing Secret wait in `CreateContainerConfigError` and start once it exists.

### Phase 14 — Storage

**Hosts**: `localhost` · **Roles**: `bootstrap_cephfs_storage_class`, `bootstrap_rook_ceph`

Rook-Ceph is required (`validate_env` enforces `ENABLE_ROOK=true`); external CephFS is an optional add-on:

**CephFS CSI** (`ENABLE_CEPH=true`):
- Deploys ceph-csi-cephfs Helm chart connecting to an external Ceph cluster
- Creates Ceph credentials Secret with base64-encoded IDs and pre-encoded keys
- Scales provisioner replicas based on worker node count
- Provisioner tolerates `role=infra:NoSchedule`; nodeplugin DaemonSet tolerates all `role` taints (must run on every node)
- Creates StorageClasses: `cephfs` (default, Delete) and `cephfs-retain` (Retain)

**Rook-Ceph** (`ENABLE_ROOK=true`):
- Deploys ArgoCD Application manifests for the Rook operator and cluster
- Waits for operator Deployment to be Available (5 min timeout)
- Waits for CephCluster CR to reach `phase: Ready` (15 min timeout)

### Phase 15 — Applications

**Hosts**: `localhost` · **Role**: `bootstrap_applications`

Uploads the ArgoCD app-of-apps parent manifest:

- Applies `roles/bootstrap_applications/files/cluster-apps_manifest.yaml` to Kubernetes via `kubernetes.core.k8s`
- This single Application CR (`cluster-apps`) points to `argocd_applications/cluster-apps/` — a Kustomize source (`kustomization.yaml` lists `infra.yaml`, `platform.yaml`) — and renders two second-order Applications: `cluster-infra` (sync wave 1) and `cluster-platform` (sync wave 4)
- Feature-flagged child apps are excluded via kustomize patches on `cluster-apps` that set `spec.source.directory.exclude` on the tiers: `dragonfly.yaml` unless `ENABLE_DRAGONFLY=true`, `dcgm-exporter.yaml` unless `ENABLE_CUDA=true`. The branch-override path (`ARGOCD_TARGET_REVISION` ≠ `main`) applies the same excludes and skips the excluded child CRs
- ArgoCD then cascades through the hierarchy, deploying infra apps in dependency order before platform apps
- When `ENABLE_SVELTOS=true`, the app-of-apps manifest is skipped — Sveltos handles deployment ordering via ClusterProfiles instead
- See [GitOps](../cicd/gitops.md) for the full app-of-app-of-apps architecture and sync wave ordering

### Phase 16 — Root CA Trust Instructions

**Hosts**: `localhost`

Displays the homelab root CA certificate in PEM format along with copy-paste ready import scripts for each OS (Windows PowerShell, Linux, macOS). Each script embeds the certificate inline, writes it to a temp file, imports it into the OS trust store, and cleans up. This enables browsers to trust `*.k8s.local` Ingress endpoints without certificate warnings.

---

## Playbook: `setup_applications.yaml`

A two-play subset of the main playbook — runs `validate_env` (applications scope), Phase 13 (application secrets), Phase 15 (bootstrap_applications) and optionally Phase 11 (bootstrap_sveltos).

```yaml
- name: setup applications
  hosts: localhost
  roles:
    - role: validate_env
      vars:
        validate_env_scope: applications
    - bootstrap_harbor_secret
    - bootstrap_oidc_secrets
    - bootstrap_applications

- name: setup Sveltos orchestration
  hosts: localhost
  roles:
    - bootstrap_sveltos
  when: lookup('env', 'ENABLE_SVELTOS') == 'true'
```

Use this for fast iteration on application manifests without touching infrastructure. The first play applies the app-of-apps parent manifest; the second play (when `ENABLE_SVELTOS=true`) deploys Sveltos ClusterProfiles. ArgoCD picks up any changes from the Git repository.

---

## Playbook: `cleanup_cluster.yaml`

Reverses the provisioning pipeline:

- Iterates over each Proxmox cluster defined in the `proxmox_cluster` map from `inventory/localhost.yaml`
- For each cluster:
  - Builds a list of VM names that belong to that cluster (by matching `vm_provision.proxmox_cluster`)
  - Destroys VMs via `destroy_vms.py` (Proxmox API)
  - Removes Proxmox storage pool registrations via `cleanup_storage.py`
  - SSHs to the Proxmox host to discover and clean LVM structures (thin pools, VGs, PVs) — only VGs whose name exactly matches `^<PROXMOX_SECONDARY_VG>-[0-9]+$` with a `/dev/` PV are touched
  - Wipes disk signatures (`wipefs -a`) so disks are discovered as raw on next run
  - Fails the run if a storage pool cannot be removed (before any LVM is torn down under it)
- Removes `/etc/kubernetes/new_cluster_admin.conf`; removes `~/.kube/config` only if it is identical to it (otherwise it is left in place and reported)

---

## Utility Role: `install_repo`

A reusable role called by `setup_localhost` and `setup_os` to add APT repositories:

- Downloads a GPG signing key
- Adds a signed APT repository
- Installs the specified package
- Holds the package version with `dpkg_selections`

Used for: kubectl (control machine), kubelet, kubeadm, CRI-O (cluster nodes), Helm (control machine).

---

## Inventory Structure

Two inventory files serve different target groups:

**`inventory/k8s.yaml`** — Cluster nodes:
- Host groups: `proxmox`, `k8s-control`, `k8s-nodes` (all inherit from `k8s` parent)
- All variables sourced from `.env` via `{{ lookup("env", "VAR_NAME") }}` (no `| default(...)` — an unset variable is `''`; `validate_env` reports it)
- Per-host `proxmox_cluster` field (e.g., `cluster_1`, `cluster_2`) maps each VM to its Proxmox host
- Per-host node labels (e.g., `role: infra`, `role: platform`, `compute: cuda` for GPU nodes)
- Per-host taints (e.g., `role=infra:NoSchedule`, `role=platform:NoSchedule`)
- Group-level vars include `k8s_vip` and `kube_vip_version` for API server HA

**`inventory/localhost.yaml`** — Control machine:
- Used for Kubernetes API operations (ArgoCD, CephFS, GPU device plugin)
- Uses venv Python interpreter: `{{ playbook_dir }}/.venv/bin/python`
- Contains a `proxmox_cluster` dict map with entries for each Proxmox host (API host, user, password, node name, storage names)
- Contains all localhost-specific variables (Ceph config, GPU settings)

---

## Troubleshooting

Every run cleans `artifacts/` before execution. After a run, check:

| File | Contents |
|------|----------|
| `artifacts/*/stdout` | Full playbook output |
| `artifacts/*/stderr` | Error messages |
| `artifacts/*/job_events/*.json` | Per-task execution details with timing |
| `artifacts/*/command` | Command line and cwd (the environment block is stripped after the run) |

The entry point's exit code is the playbook's: `echo $?` after a run tells you whether it failed. Tasks that handle credentials show `output has been hidden due to the fact that 'no_log: true'` — that is expected.

**Preflight failed (`validate_env`)**: fix the `.env` values named in the message; nothing has been provisioned yet.

**`Fail instead of reinstalling pre-existing VM`**: an existing VM reported no IP within the poll timeout. Start the VM / check `qemu-guest-agent` in Proxmox and re-run — it is deliberately not reinstalled, because the autoinstall wipes its disk.

## Links

- [Ansible Runner Documentation](https://ansible-runner.readthedocs.io/)
- [Ansible Roles](https://docs.ansible.com/ansible/latest/playbook_guide/playbooks_reuse_roles.html)
- [kubeadm Documentation](https://kubernetes.io/docs/reference/setup-tools/kubeadm/)
- [Proxmox API Reference](https://pve.proxmox.com/pve-docs/api-viewer/)
