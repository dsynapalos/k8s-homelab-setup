# AGENTS.md — AI Coding Agent Instructions

> This file provides rules and context for any AI coding agent working in this repository.
> For the full documentation index, see [`docs/README.md`](docs/README.md).

**Trust these instructions.** Only search the codebase if the information here is incomplete or found to be in error.

## Project Overview

Homelab Kubernetes cluster automation — Python entry points drive Ansible Runner to provision VMs on Proxmox, initialize a kubeadm cluster with Cilium CNI, and deploy applications via ArgoCD GitOps. See [`README.md`](README.md) for the component summary and quick start.

- **Purpose**: Homelab/learning project — two Proxmox hosts, single-replica components, relaxed security
- **Nodes**: six VMs, three per Proxmox host. Host 1: `k8s-control-1`, `k8s-node-1` (infra), `k8s-node-2` (platform, GPU). Host 2: `k8s-control-2`, `k8s-node-3` (infra), `k8s-node-4` (platform). Two control planes are not HA (etcd quorum needs both); HA needs three
- **Stack**: Python + Ansible Runner + kubeadm + CRI-O + Cilium + ArgoCD
- **Storage**: Rook-Ceph (required)
- **Optional layers**: Istio Ambient, external CephFS CSI, NVIDIA GPU passthrough, Dragonfly P2P, Sveltos orchestration

**Key constraint**: Ansible is only invoked via `ansible_runner.run()` from Python. Never suggest `ansible-playbook`, `ansible-inventory`, or `ansible -m ping` commands.

---

## Setup & Validation

```bash
# 1. Bootstrap (one-time): Python venv + Ansible dependencies
sudo chmod +x init.sh && ./init.sh

# 2. Configure: copy and fill in all required values
cp example.env .env

# 3. Run full cluster provisioning (~26 min, destructive)
python3 setup-clusters.py

# 4. Run application deployment only (seconds, safe)
python3 setup-applications.py

# 5. Verify cluster health
kubectl get nodes
cilium status
kubectl get applications -n argocd
```

Always run `./init.sh` before first use (installs pinned deps from `requirements.txt` into `.venv`). Always populate `.env` before running any Python entry point. No need to activate the venv: the entry points (thin wrappers around `playbook_runner.py`) re-exec under `.venv/bin/python`, fail fast if `.env` is missing, and exit with the playbook's return code. Play 1 (`validate_env`) then checks `.env` before anything is provisioned.

→ Detailed onboarding: [`docs/getting-started.md`](docs/getting-started.md)

---

## Documentation Navigation

**Start with [`docs/README.md`](docs/README.md)** — it is the full index with catalog tables, folder structure, and conventions. Use it to locate the right document for any topic before searching source code.

| Question | Document |
|----------|----------|
| How do I run this? | [`docs/getting-started.md`](docs/getting-started.md) |
| What runs where and in what order? | [`docs/infrastructure/architecture.md`](docs/infrastructure/architecture.md) |
| What does each `.env` variable do? | [`docs/infrastructure/configuration.md`](docs/infrastructure/configuration.md) |
| How does the Ansible pipeline work? | [`docs/cicd/ansible-pipeline.md`](docs/cicd/ansible-pipeline.md) |
| How are apps deployed via ArgoCD? | [`docs/cicd/gitops.md`](docs/cicd/gitops.md) |
| How does a specific app work? | `docs/applications/<category>/<app>.md` (mirrors `argocd_applications/`) |
| Something is broken | [`docs/infrastructure/troubleshooting.md`](docs/infrastructure/troubleshooting.md) → links to per-component sections |

Troubleshooting is distributed: each doc has its own `## Troubleshooting` section. The cross-cutting [`troubleshooting.md`](docs/infrastructure/troubleshooting.md) links to all of them. Never duplicate troubleshooting content.

**Lookup order**: Check the per-component doc first (e.g., `docs/applications/monitoring/thanos.md`) before reading role source code. For configuration questions, go to [`docs/infrastructure/configuration.md`](docs/infrastructure/configuration.md).

---

## Entry Points

| Script | Playbook | Duration | Destructive? | Use case |
|--------|----------|----------|-------------|----------|
| `setup-clusters.py` | `setup_cluster.yaml` (16 plays) | ~26 min | Yes | New clusters, infra changes, adding nodes |
| `setup-applications.py` | `setup_applications.yaml` (2 plays, 1 conditional) — validate_env, app secrets, app-of-apps | Seconds | No | App manifest updates |
| `cleanup-clusters.py` | `cleanup_cluster.yaml` | ~2 min | Yes | Full teardown |
| `expose-ca.py` | `expose_ca.yaml` (1 play) | Seconds | No | Re-display CA trust scripts |

### Playbook Execution Order (`setup_cluster.yaml`)

```
Play  1: localhost     → validate_env (preflight) + setup_localhost
Play  2: proxmox       → provision_infra              (strategy: free)
Play  3: k8s-control   → setup_cluster_master         (includes setup_os)
Play  4: k8s-nodes     → setup_cluster_node           (includes setup_os)
Play  5: k8s-control-1 → setup_pki             (primary only: one root CA)
Play  6: k8s (all)     → distribute_pki
Play  7: k8s (all)     → bootstrap_cillium
Play  8: k8s-control   → reserve_node_memory (once) + bootstrap_istio_ambient (ENABLE_ISTIO)
Play  9: localhost      → bootstrap_nvidia_device_plugin (ENABLE_CUDA)
Play 10: localhost      → bootstrap_argocd
Play 11: localhost      → bootstrap_sveltos            (ENABLE_SVELTOS)
Play 12: localhost      → bootstrap_pki_secret
Play 13: localhost      → bootstrap_harbor_secret + bootstrap_oidc_secrets
Play 14: localhost      → bootstrap_cephfs_storage_class / bootstrap_rook_ceph (ENABLE_CEPH / ENABLE_ROOK)
Play 15: localhost      → bootstrap_applications
Play 16: localhost      → display root CA trust instructions
```

Plays 9–16 target `localhost` for K8s API calls via kubeconfig. Full execution flow: [`docs/cicd/ansible-pipeline.md`](docs/cicd/ansible-pipeline.md).

---

## Configuration

**Single source of truth**: `.env` file (copy from `example.env`). All Ansible variables use `{{ lookup("env", "VAR_NAME") }}`.

- **No defaults in roles or inventory** — missing vars fail fast. `lookup('env', X)` returns `''` for an unset variable, so `| default(...)` never applies to it; the `validate_env` role (Play 1) asserts every required variable (incl. per-host `<HOST>_IP/_CPU/_MEM_MB/_DISK_GB` and per-cluster `PROXMOX_API_HOST_<n>`/`PROXMOX_NODE_<n>`) instead
- **Feature flags** — exactly `true` or `false` (`True`/`yes`/`1` are rejected by `validate_env`, because roles test both `== 'true'` and `| bool`):
  - `ENABLE_ROOK` — Rook-Ceph in-cluster storage. **Must be `true`** (Harbor, Keycloak, Matrix, Dragonfly use `rook-ceph-block`; Thanos uses a Rook object bucket)
  - `ENABLE_CEPH` — External CephFS CSI driver (optional add-on to Rook, not a replacement)
  - `ENABLE_CUDA` — NVIDIA GPU passthrough + drivers + device plugin + dcgm-exporter (only on `compute: cuda` hosts)
  - `ENABLE_ISTIO` — Istio Ambient service mesh (+ Istio-compatible Cilium values)
  - `ENABLE_GATEWAY_API` — adds Gateway API (CRDs + Cilium `gatewayAPI`) on top of the always-on Cilium Ingress controller
  - `ENABLE_DRAGONFLY` — Dragonfly P2P image distribution (+ CRI-O registry mirrors)
  - `ENABLE_MONITORING` — metrics, logs, traces, dashboards, alerts and Matrix (11 apps; `metrics-server` is always deployed)
  - `ENABLE_JAEGER` — keeps Jaeger alone when `ENABLE_MONITORING` is not `true`
  - `ENABLE_SVELTOS` — Sveltos orchestration layer (replaces app-of-apps hierarchy)
- **Pinned versions** (`K8S_VERSION`, `CRIO_VERSION`, `CILIUM_VERSION`, `ISTIO_VERSION`, `CEPH_CSI_VERSION`, `SVELTOS_VERSION`, `GATEWAY_API_VERSION`, `ARGOCD_TARGET_REVISION`, etc.) — never hardcode in roles. Versions of ArgoCD-deployed apps (Loki, Jaeger, Rook, Dragonfly, …) are pinned in their manifests, not in `.env`
- **Multi-Proxmox**: `PROXMOX_API_HOST_1`/`_2`, `PROXMOX_NODE_1`/`_2` — each host in inventory maps to a cluster via `vm_provision.proxmox_cluster`
- **API server HA**: `K8S_VIP` + `KUBE_VIP_VERSION` for kube-vip floating VIP

Full variable reference: [`docs/infrastructure/configuration.md`](docs/infrastructure/configuration.md).

---

## Code Patterns

### Ansible tasks

- `kubernetes.core.k8s` with `state: present` — never shell out to `kubectl apply`
- `kubernetes.core.helm` for Helm charts
- Register command outputs to conditionally skip tasks (idempotency)
- `when:` clauses for optional features (not `is defined` checks)
- `include_tasks` with conditionals for optional task sets
- `creates:` parameter for idempotent file/command operations
- `delegate_to: localhost` for all K8s API calls, always with `kubeconfig: /etc/kubernetes/new_cluster_admin.conf` (`kubectl --kubeconfig ...` for the few `command` tasks) — never the user's `~/.kube/config`
- `no_log: true` on any task that handles Proxmox passwords, join tokens, certificate keys, generated app credentials, or API tokens in request headers
- **Network resilience**: All network-dependent tasks (`apt`, `get_url`, `helm_repository`, `helm`, `kubernetes.core.k8s` with remote URLs) must include `retries: 5`, `delay: 10-15`, `register: result`, `until: result is success`

### K8s resources

- Secrets: `data:` field with `b64encode` filter, not `stringData`
- ConfigMaps for public data, Secrets for private data
- Kubeconfig: fetched to `/etc/kubernetes/new_cluster_admin.conf` (what every role uses) and copied to `~/.kube/config` (mode `0600`, previous file kept as a timestamped backup)
- App credentials (OIDC client secrets, Keycloak/Grafana admin, Harbor admin) are generated by Ansible into Secrets (`bootstrap_harbor_secret`, `bootstrap_oidc_secrets`) — never committed in manifests

### ArgoCD applications

- Kustomize manifests in `argocd_applications/{category}/{app}/`
- Each app needs: `kustomization.yaml`, workload definition, service(s)
- Application CRs in `argocd_applications/cluster-apps/infra/` or `platform/`
- Three-tier hierarchy: parent → tiers (infra wave 1, platform wave 4) → individual apps. The parent `cluster-apps` is a Kustomize source (`cluster-apps/kustomization.yaml`); `bootstrap_applications` adds patches that set `spec.source.directory.exclude` on the tiers for disabled feature-flagged apps (`dragonfly.yaml` unless `ENABLE_DRAGONFLY=true`, `dcgm-exporter.yaml` unless `ENABLE_CUDA=true`)
- Sveltos ClusterProfiles (optional, `ENABLE_SVELTOS=true`) replace the app-of-apps hierarchy with explicit `dependsOn` ordering
- Sync waves enforce ordering within the infra tier (1 → CRDs/operators, 2 → Harbor, 3 → Keycloak/OIDC)
- Platform-tier apps deploy simultaneously after the entire infra tier is Healthy
- Application health check (Lua script in `argocd-cm`) required for sync waves to block on child apps
- **Every pod spec must include a taint toleration** matching its target tier (`role=infra:NoSchedule` for infra apps, `role=platform:NoSchedule` for platform apps)
- **Platform apps prefer nodes without a GPU**: copy the `affinity` block (`compute NotIn cuda`, preferred) from `monitoring/grafana/deployment.yaml`, so the GPU node keeps room for GPU jobs. Not for DaemonSets or GPU workloads
- DaemonSets that must run on all nodes (CNI, ztunnel, node-exporter, CSI nodeplugin) need `operator: Exists` tolerations for both `role` and `control-plane` taints
- Upstream apps without authored manifests get tolerations via Kustomize strategic-merge patches or Helm values
- A web UI without its own Keycloak (OIDC) login goes behind `security/oauth2-proxy`: a container, a Service port and an Ingress there, plus its callback URL in the `oauth2-proxy` client. On a running cluster add the URL in the Keycloak Admin Console too: the `keycloak-client-sync` Job only creates missing clients ([`oauth2-proxy.md`](docs/applications/security/oauth2-proxy.md#adding-a-ui))

### Environment variables

- `{{ lookup("env", "VAR_NAME") }}` — always
- Feature flags: `when: lookup('env', 'ENABLE_ROOK') == 'true'`
- No hardcoded defaults in roles

---

## Repository Structure

```
├── setup-clusters.py / setup-applications.py / cleanup-clusters.py / expose-ca.py  ← Python entry points
├── playbook_runner.py               ← Shared launcher (venv re-exec, .env, ansible_runner, exit code)
├── init.sh / requirements.txt       ← Control-machine bootstrap (pinned Python deps)
├── setup_cluster.yaml / setup_applications.yaml / cleanup_cluster.yaml / expose_ca.yaml  ← Ansible playbooks
├── .env (from example.env)          ← All configuration (not committed)
├── inventory/                       ← Ansible inventories (k8s.yaml, localhost.yaml)
├── roles/                           ← Ansible roles (one per function)
├── argocd_applications/             ← Kustomize manifests deployed via ArgoCD
│   ├── cluster-apps/                ← App-of-app-of-apps hierarchy (infra + platform tiers)
│   ├── monitoring/                  ← Prometheus, Grafana, Thanos, Alertmanager, OTel, Loki, Jaeger, Matrix, etc.
│   ├── security/                    ← cert-manager, trust-manager, Keycloak, ArgoCD OIDC
│   ├── infrastructure/              ← Harbor container registry, Dragonfly P2P cache, Argo Workflows (job API)
│   ├── workloads/                   ← Workspaces of other projects (trader)
│   └── storage/                     ← CloudNativePG, Rook operator + cluster
├── sveltos_profiles/                ← Sveltos ClusterProfile manifests
├── .agents/
│   └── skills/                      ← Agent skills (auto-loaded by description match)
│       ├── onboard-project/         ← Research external projects before implementing
│       └── render-drawio-diagram/   ← Creates/edits draw.io diagrams stored as self-contained SVGs
├── tests/                           ← Unit tests of code shipped in manifests (`python3 tests/test_*.py`)
├── library/                         ← Custom Ansible modules + scripts
├── artifacts/                       ← Ansible Runner output (auto-cleaned each run)
└── docs/                            ← Project documentation (mirrors argocd_applications/)
```

`argocd_applications/` mirrors `docs/applications/` — same folder layout, so manifest paths map directly to doc paths.

---

## Inventory Structure

Two files — described fully in [`docs/infrastructure/architecture.md`](docs/infrastructure/architecture.md#inventory-structure):

- **`inventory/k8s.yaml`**: Cluster nodes with host groups (`proxmox`, `k8s-control`, `k8s-nodes`), per-host `proxmox_cluster` field, node labels, node taints (`role=infra:NoSchedule` or `role=platform:NoSchedule`), `k8s_vip`/`kube_vip_version` group vars
- **`inventory/localhost.yaml`**: Control machine with `proxmox_cluster` dict map (one entry per Proxmox host), Ceph/GPU/ArgoCD credentials

---

## Naming Conventions

| Type | Convention | Examples |
|------|-----------|----------|
| Files | lowercase-hyphens | `matrix-bridge.md`, `rook-cluster.md` |
| Folders | ArgoCD category | `monitoring/`, `storage/` |
| Roles | snake_case | `bootstrap_cillium`, `setup_cluster_master` |
| Docs | same structure as `argocd_applications/` | `docs/applications/monitoring/thanos.md` |
| Node labels | inventory `labels:` dict → K8s node labels | `role: platform` |
| Node taints | inventory `taints:` list → K8s node taints | `role=infra:NoSchedule` |

---

## Idempotency Requirements

Every role must be safe to re-run. Key patterns:

- SSH keys: check both the public-key ConfigMap and the private-key Secret before generating (regenerate if either is missing; the Secret is written first)
- Generated credentials (Harbor admin, OIDC clients, Keycloak/Grafana admin): read the existing Secret and re-use it; generate only when absent
- Deploy keys: query Git provider API before registering
- Node labels: declarative (add missing, remove stale, protect system namespaces)
- Node taints: declarative (add missing, remove stale user-managed taints, protect system taints from `kubernetes.io/*`, `k8s.io/*`, `nvidia.com/*`)
- Packages: `apt: state=present` (the full `dist` upgrade runs only on first provisioning, guarded by `/var/lib/homelab/initial-upgrade-done`)
- Kernel modules: `modprobe: state=present` + persist to `/etc/modules-load.d/`
- K8s resources: `kubernetes.core.k8s: state=present`
- kubeadm init: `creates: /etc/kubernetes/admin.conf`
- kubeadm join: `stat` the node's `admin.conf` (control plane) / `kubelet.conf` (worker) first; join tokens and certificate keys are only minted for nodes that have not joined
- VM provisioning: the autoinstall reinstall rescue only runs for VMs created in the current run — a pre-existing VM that reports no IP fails the run instead of being wiped
- Kubernetes/CRI-O upgrade: `upgrade_kubernetes` acts only on joined nodes whose kubelet or CRI-O minor differs from `K8S_VERSION`/`CRIO_VERSION`; `kubeadm upgrade apply` is skipped once `kubeadm-config` reports the target version
- kube-vip: guarded by `admin_conf_stat` on primary control plane (`delegate_to: k8s-control-1`, `run_once: true`). Primary mounts `super-admin.conf` (K8s 1.29+ RBAC-free), secondaries mount `admin.conf`.

---

## Making Changes

| Change type | Steps |
|-------------|-------|
| New application | Create manifests in `argocd_applications/`, add Application CR to `cluster-apps/infra/` or `platform/`, add taint toleration matching the target tier (`role=infra` or `role=platform`), create Sveltos ClusterProfile in `sveltos_profiles/` (if using Sveltos), create doc in `docs/applications/`, update [`docs/README.md`](docs/README.md) catalog. Credentials: generate them in an Ansible role (see `bootstrap_oidc_secrets`) and reference the Secret — never commit them. A feature-flagged app also needs an exclude entry in `roles/bootstrap_applications` and a filter in `roles/bootstrap_sveltos` |
| New node | Update `.env` and `inventory/k8s.yaml`, run `setup-clusters.py` |
| Remove a node | Drain it and remove it from the cluster by hand ([`configuration.md`](docs/infrastructure/configuration.md#removing-a-node): etcd member and kube-vip first for a control plane), destroy the VM, then remove it from `inventory/k8s.yaml` and `.env`. `setup-clusters.py` never removes nodes |
| Kubernetes upgrade | Raise `K8S_VERSION` and `CRIO_VERSION` by one minor in `.env`, check platform component compatibility, run `setup-clusters.py`; repeat per minor (the `upgrade_kubernetes` role runs kubeadm upgrade, then cordons, upgrades and **reboots** one node at a time, control planes first). Never restart CRI-O into a new minor under running pods: it removes every container of the node |
| New optional feature | Add `ENABLE_*` to `example.env`, conditionals in roles (`lookup('env', 'ENABLE_X') == 'true'`), add the flag and its required variables to `roles/validate_env`, document in [`docs/infrastructure/configuration.md`](docs/infrastructure/configuration.md) |
| Config change | Update `.env`, choose entry point based on scope |

Always test idempotency: running the same script twice must not break anything.

---

## Security Considerations

- **Never commit `.env`** — it contains Proxmox passwords, API tokens, and repository credentials
- **`no_log: true`** on any Ansible task that handles Proxmox passwords, join tokens, or certificate keys
- **Secrets use `data:` with `b64encode`**, not `stringData` — prevents accidental plaintext in manifests
- **ConfigMaps for public data**, Secrets for private data
- **TLS everywhere** — cert-manager issues certificates, trust-manager distributes CA bundles
- **No hardcoded credentials** — all sensitive values come from `.env` via environment lookups

---

## Debugging

Check `artifacts/` after any run — see [`docs/infrastructure/troubleshooting.md`](docs/infrastructure/troubleshooting.md) for the full guide including per-component diagnostics.

- `artifacts/*/stdout` — full playbook output
- `artifacts/*/stderr` — error messages
- `artifacts/*/job_events/*.json` — per-task execution with timing
- `artifacts/*/command` — command line and cwd (the environment block, which would contain `.env` secrets, is stripped after each run; `env/envvars` is no longer written)

```bash
# Quick health checks
kubectl get nodes
cilium status
kubectl get applications -n argocd

# Environment loaded correctly?
grep -E "K8S_|PROXMOX_|ENABLE_" .env

# Last run output
cat artifacts/*/stdout | tail -50
cat artifacts/*/stderr
```

---

## Agent Skills

Skills live in `.agents/skills/<skill-name>/SKILL.md`. Each skill has YAML frontmatter (`name`, `description`) and Markdown instructions. Copilot loads a skill automatically when the task matches its `description`.

| Skill | Description |
|-------|-------------|
| `onboard-project` | Research and onboard an external project before implementing — fetches official docs and GitHub source, then reviews local codebase patterns |
| `render-drawio-diagram` | Creates or edits draw.io architecture diagrams stored as self-contained SVGs — includes workflows, edge routing rules, waypoint placement, and the pure-Python renderer |

Diagram-specific agent instructions are also available in [`docs/diagrams/AGENTS.md`](docs/diagrams/AGENTS.md) — covers the editing workflow, renderer usage, current diagram inventory, and key rules.
