# Documentation Guide

This file is the index and style guide for everything in `docs/`. Use it to find the right document for a question, understand how the documentation is organized, and follow conventions when writing new pages.

> **Audience**: Humans learning the project _and_ AI agents navigating the codebase. Every section below is written to be useful to both.

---

## Folder Structure

```
docs/
├── README.md                        ← You are here (index & conventions)
├── getting-started.md               ← First-read onboarding guide
│
├── diagrams/                        ← Architecture diagrams (self-contained SVGs)
│   ├── README.md                    ← Diagram index, editing guide, style conventions
│   ├── AGENTS.md                    ← AI agent instructions for diagram workflows
│   ├── ansible-pipeline.svg
│   ├── gitops-app-of-apps.svg
│   ├── infrastructure-overview.svg
│   ├── networking-architecture.svg
│   └── storage-architecture.svg
│
├── infrastructure/                  ← Cluster-level concerns (not apps)
│   ├── architecture.md              ← Project structure, entry points, role map
│   ├── configuration.md             ← .env reference, feature flags
│   ├── networking.md                ← Cilium CNI, Istio Ambient, ingress
│   ├── storage.md                   ← Rook-Ceph (required) & optional external CephFS CSI
│   ├── gpu-support.md               ← NVIDIA PCI passthrough & drivers
│   ├── security.md                  ← Vulnerability scanning, CVE reporting, image signing
│   └── troubleshooting.md           ← Cross-cutting debug guide (links to app docs)
│
├── cicd/                            ← Automation & deployment pipeline
│   ├── ansible-pipeline.md          ← Python entry points, Ansible Runner, playbooks
│   └── gitops.md                    ← ArgoCD, app-of-apps, deploy keys, sync waves
│
└── applications/                    ← Per-application docs (mirrors argocd_applications/)
    ├── monitoring/
    │   ├── prometheus.md            ← (deprecated) Replaced by otel-collector
    │   ├── grafana.md               ← Dashboards, datasource provisioning
    │   ├── thanos.md                ← Long-term storage, Receive, Query, Compactor
    │   ├── alertmanager.md          ← Alert routing & deduplication
    │   ├── matrix.md                ← Matrix Synapse homeserver, bootstrap job
    │   ├── matrix-bridge.md              ← Webhook → Matrix message translation (Alertmanager + Harbor)
    │   ├── dcgm-exporter.md         ← NVIDIA GPU metrics exporter
    │   ├── kube-state-metrics.md    ← Kubernetes object state metrics
    │   ├── node-exporter.md         ← Host-level CPU/memory/disk metrics
    │   ├── otel-collector.md        ← Unified telemetry pipeline (metrics, logs, traces)
    │   ├── metrics-server.md        ← kubectl top / HPA metrics aggregator
    │   ├── loki.md                  ← Log aggregation backend (monolithic mode)
    │   └── jaeger.md                ← Distributed tracing backend (Jaeger v2 + Badger)
    ├── storage/
    │   ├── cloudnative-pg.md        ← PostgreSQL operator (CNPG) lifecycle & CRDs
    │   ├── rook-operator.md         ← Rook operator lifecycle & CRDs
    │   └── rook-cluster.md          ← CephCluster CR, pools, StorageClasses
    ├── security/
        ├── cert-manager.md          ← TLS certificate automation, CA chain, ingress integration
        ├── trust-manager.md         ← CA trust bundle distribution across namespaces
        ├── keycloak.md              ← Identity & access management, OIDC/SSO provider
        ├── oauth2-proxy.md          ← Keycloak login for Hubble, Jaeger, Loki, Thanos Query
        └── argocd-oidc.md           ← ArgoCD SSO via Keycloak (argocd-cm/rbac-cm, client secret wiring)
    └── infrastructure/
        ├── argo-workflows.md       ← Job API (REST + web UI), token login
        ├── dragonfly.md            ← P2P image distribution, CRI-O proxy, Harbor preheat
        └── harbor.md               ← Container registry, proxy cache, OIDC, image management
    └── workloads/
        └── trader.md               ← Job workspace of the trader project: operations, bucket, limits
```

### Key principle: `applications/` mirrors `argocd_applications/`

The folder layout under `docs/applications/` matches the manifest directory `argocd_applications/` so you can map any deployed application to its documentation by following the same path:

| Manifest directory | Documentation |
|---|---|
| `argocd_applications/monitoring/prometheus/` | `docs/applications/monitoring/prometheus.md` |
| `argocd_applications/monitoring/jaeger/` | `docs/applications/monitoring/jaeger.md` |
| `argocd_applications/storage/cloudnative-pg/` | `docs/applications/storage/cloudnative-pg.md` |
| `argocd_applications/storage/rook-cluster/` | `docs/applications/storage/rook-cluster.md` |
| `argocd_applications/security/cert-manager/` | `docs/applications/security/cert-manager.md` |
| `argocd_applications/security/argocd-oidc/` | `docs/applications/security/argocd-oidc.md` |
| `argocd_applications/security/keycloak/` | `docs/applications/security/keycloak.md` |
| `argocd_applications/security/oauth2-proxy/` | `docs/applications/security/oauth2-proxy.md` |
| `argocd_applications/security/trust-manager/` | `docs/applications/security/trust-manager.md` |
| `argocd_applications/infrastructure/harbor/` | `docs/applications/infrastructure/harbor.md` |
| `argocd_applications/infrastructure/dragonfly/` | `docs/applications/infrastructure/dragonfly.md` |
| `argocd_applications/workloads/trader/` | `docs/applications/workloads/trader.md` |

---

## How to Find Information

### By question type

| I want to… | Start here |
|---|---|
| Set up the project from scratch | [getting-started.md](getting-started.md) |
| Understand how pieces fit together | [infrastructure/architecture.md](infrastructure/architecture.md) |
| Change a `.env` variable or enable a feature | [infrastructure/configuration.md](infrastructure/configuration.md) |
| Debug a failing component | [infrastructure/troubleshooting.md](infrastructure/troubleshooting.md) → links to per-app sections |
| Understand how Ansible runs | [cicd/ansible-pipeline.md](cicd/ansible-pipeline.md) |
| Understand how apps get deployed | [cicd/gitops.md](cicd/gitops.md) |
| Learn how a specific application works | `applications/<category>/<app>.md` |
| Add a new application to the cluster | [cicd/gitops.md](cicd/gitops.md) (app-of-apps pattern), then create a matching app doc |

### By layer

```
┌─────────────────────────────────────┐
│  getting-started.md                 │  ← "How do I run this?"
├─────────────────────────────────────┤
│  cicd/                              │  ← "How does automation work?"
│    ansible-pipeline.md              │
│    gitops.md                        │
├─────────────────────────────────────┤
│  infrastructure/                    │  ← "How is the cluster built?"
│    architecture, configuration,     │
│    networking, storage, gpu-support,│
│    security                         │
├─────────────────────────────────────┤
│  applications/                      │  ← "What runs inside the cluster?"
│    monitoring/*, storage/*          │
├─────────────────────────────────────┤
│  infrastructure/troubleshooting.md  │  ← "Something broke"
└─────────────────────────────────────┘
```

Reading order for a newcomer: **getting-started → architecture → configuration → ansible-pipeline → gitops**, then dive into whichever infrastructure or application topic is relevant.

---

## Document Catalog

### Root

| Document | Purpose |
|---|---|
| [getting-started.md](getting-started.md) | First-read onboarding. Prerequisites, `init.sh`, `.env` setup, running the cluster, verifying it works. |

### Infrastructure (`infrastructure/`)

Platform-level concerns that exist regardless of which applications are deployed.

| Document | Purpose |
|---|---|
| [architecture.md](infrastructure/architecture.md) | High-level project map — entry points, Ansible roles, execution phases, node role isolation (taints/tolerations), data flow between components. |
| [configuration.md](infrastructure/configuration.md) | Reference for every `.env` variable. Preflight validation (`validate_env`), then variables organized by feature flag (`ENABLE_*`) with required values. Includes node role isolation (taint/toleration strategy). |
| [networking.md](infrastructure/networking.md) | Cilium CNI (eBPF, WireGuard, L2 announcements, Gateway API), Istio Ambient (ztunnel, HBONE, mTLS), ingress routing. |
| [storage.md](infrastructure/storage.md) | Two storage layers: in-cluster Rook-Ceph (required) and the optional external CephFS CSI driver. Secondary-disk discovery by LVM VG membership. Comparison, configuration, infra-node-only storage isolation, kernel module setup. |
| [gpu-support.md](infrastructure/gpu-support.md) | NVIDIA PCI passthrough from Proxmox, LTS driver selection logic, CRI-O runtime handler, RuntimeClass, device plugin. |
| [security.md](infrastructure/security.md) | Vulnerability scanning (Trivy), signature verification (Cosign), CVE reporting CronJob (weekly CSV to Matrix), real-time webhook notifications. |
| [troubleshooting.md](infrastructure/troubleshooting.md) | Cross-cutting debug guide. Owns General Debugging, VM Provisioning, Kubernetes Cluster, and ArgoCD sections. Links to per-app troubleshooting sections for everything else. |

### CI/CD (`cicd/`)

How code and configuration get from your machine into the cluster.

| Document | Purpose |
|---|---|
| [ansible-pipeline.md](cicd/ansible-pipeline.md) | Python entry points (`setup-clusters.py`, `setup-applications.py`, `cleanup-clusters.py`, `expose-ca.py`), Ansible Runner mechanics, playbook structure, artifact debugging. |
| [gitops.md](cicd/gitops.md) | ArgoCD setup — app-of-app-of-apps deployment ordering, SSH deploy keys, sync waves, Application health checks. Sveltos orchestration alternative (`ENABLE_SVELTOS`). |

### Applications (`applications/`)

One doc per deployed application. Each follows the same internal structure (see conventions below).

#### Monitoring (`applications/monitoring/`)

| Document | Purpose |
|---|---|
| [prometheus.md](applications/monitoring/prometheus.md) | *(Deprecated)* Standalone Prometheus deployment. Replaced by [OTel Collector](applications/monitoring/otel-collector.md). Manifests kept for reference. |
| [grafana.md](applications/monitoring/grafana.md) | Dashboard visualization. Datasource provisioning (uid: prometheus), dashboard ConfigMaps, ingress. |
| [thanos.md](applications/monitoring/thanos.md) | Long-term metric storage and alerting. Receive, Query, Store, Compactor, Ruler. S3 via Rook-Ceph ObjectStore. Ruler evaluates alert rules and fires to Alertmanager. |
| [alertmanager.md](applications/monitoring/alertmanager.md) | Alert routing. Deduplication, grouping, webhook delivery to matrix-bridge. |
| [matrix.md](applications/monitoring/matrix.md) | Matrix Synapse homeserver. PostgreSQL sidecar, bootstrap job (bot user + Alerts room), Element client access. |
| [matrix-bridge.md](applications/monitoring/matrix-bridge.md) | Generic webhook → Matrix bridge. Alertmanager receiver (metio/matrix-alertmanager-receiver) + Harbor vulnerability scan handler (Critical-only filter). |
| [dcgm-exporter.md](applications/monitoring/dcgm-exporter.md) | NVIDIA GPU metrics. Requires RuntimeClass nvidia + GPU allocation. Metric deduplication via `max() by (gpu, Hostname)`. |
| [kube-state-metrics.md](applications/monitoring/kube-state-metrics.md) | Kubernetes object state metrics. Deployment/pod/node/job counts, conditions, resource requests. |
| [node-exporter.md](applications/monitoring/node-exporter.md) | Host metrics DaemonSet. CPU, memory, disk I/O, network, filesystem utilization from every node. |
| [otel-collector.md](applications/monitoring/otel-collector.md) | Metrics collection pipeline. Prometheus receiver, remote write to Thanos, expandable for traces/logs. |
| [metrics-server.md](applications/monitoring/metrics-server.md) | Kubernetes Metrics API aggregator. Enables `kubectl top`, HPA, and VPA via kubelet metric collection. |
| [loki.md](applications/monitoring/loki.md) | Log aggregation backend. Monolithic mode, filesystem storage, LogQL queries, Grafana datasource integration. |
| [jaeger.md](applications/monitoring/jaeger.md) | Distributed tracing backend. Jaeger v2 with Badger storage, OTLP ingestion from OTel Collector, Grafana datasource integration. |

#### Storage (`applications/storage/`)

| Document | Purpose |
|---|---|
| [cloudnative-pg.md](applications/storage/cloudnative-pg.md) | CloudNativePG operator. Kubernetes-native PostgreSQL management — HA, backups, cert-manager TLS, metrics, Rook integration. |
| [rook-operator.md](applications/storage/rook-operator.md) | Rook operator deployment. CRDs, RBAC, CSI drivers, operator ConfigMap patches (discovery daemon disabled). |
| [rook-cluster.md](applications/storage/rook-cluster.md) | CephCluster CR definition. MON/MGR/OSD/MDS/RGW components, block/filesystem/object pools, StorageClasses, health status. |

#### Security (`applications/security/`)

| Document | Purpose |
|---|---|
| [cert-manager.md](applications/security/cert-manager.md) | TLS certificate automation. Self-signed CA chain, ingress-shim integration, ArgoCD TLS termination, Istio mTLS boundary. |
| [trust-manager.md](applications/security/trust-manager.md) | CA trust bundle distribution. Propagates homelab CA certificate to all namespaces via Bundle CRs, enabling proper TLS verification for OIDC backchannel calls. |
| [keycloak.md](applications/security/keycloak.md) | Identity & access management. OIDC/OAuth 2.0 provider, SSO for cluster services, CloudNativePG-managed PostgreSQL, three-tier role model (cluster-admins/users/reviewers), configMapGenerator-based realm import with Ansible-generated admin and OIDC client secrets. |
| [oauth2-proxy.md](applications/security/oauth2-proxy.md) | Keycloak login for UIs without their own. One pod with an oauth2-proxy container per UI (Hubble, Jaeger, Loki, Thanos Query), owning their Ingresses; any realm role may log in. |
| [argocd-oidc.md](applications/security/argocd-oidc.md) | ArgoCD SSO via Keycloak. Patches `argocd-cm` (OIDC config, `$argocd-oidc-keycloak:clientSecret`), `argocd-rbac-cm` (realm role → ArgoCD role) and mounts the homelab CA into `argocd-server`. |

#### Infrastructure (`applications/infrastructure/`)

| Document | Purpose |
|---|---|
| [argo-workflows.md](applications/infrastructure/argo-workflows.md) | Job API: predefined operations started over REST with a token. |
| [trader.md](applications/workloads/trader.md) | Trader workspace: CPU and GPU job operations, bucket, Harbor project, limits. |
| [dragonfly.md](applications/infrastructure/dragonfly.md) | P2P image distribution. CRI-O registry mirror proxy, peer-to-peer layer transfer, Harbor preheat integration. Seed client → Harbor → upstream pull chain. |
| [harbor.md](applications/infrastructure/harbor.md) | Container registry & proxy cache. Pull-through cache for Docker Hub, Quay.io, registry.k8s.io, and NVCR. Rook-Ceph storage, cert-manager TLS, Keycloak OIDC, Trivy scanning. CRI-O mirror integration. |

---

## Conventions

### Document structure (application docs)

Every application doc follows this skeleton:

```markdown
# Application Name

## What It Does
One-paragraph explanation of internal behavior, data flow, and purpose.

## Why It's Here
What problem this component solves in the stack.

## How It's Configured
Relevant `.env` variables, ConfigMaps, Secrets, Helm values.

## Integration Points
Table showing what this component connects to (direction, target, purpose).

## Troubleshooting
kubectl commands to check health, plus common failure modes and fixes.

## Links
Official documentation and upstream references.
```

Infrastructure docs are longer-form and may have additional sections (e.g., subsections for Cilium vs. Istio in networking.md, or CephFS vs. Rook in storage.md), but they follow the same general pattern: context first, configuration reference, troubleshooting at the end.

### Troubleshooting pattern

- Each application and infrastructure doc has its own `## Troubleshooting` section with component-specific diagnostics.
- [infrastructure/troubleshooting.md](infrastructure/troubleshooting.md) is the **cross-cutting entry point**. It owns topics that don't belong to a single application (General Debugging, VM Provisioning, Kubernetes Cluster, ArgoCD) and **links to** per-doc troubleshooting sections for everything else. Content is never duplicated between troubleshooting.md and the individual docs.

### Writing style

| Convention | Example |
|---|---|
| Present tense, active voice | "Prometheus scrapes targets every 15 seconds" |
| Concrete values over abstractions | "Port 9090", not "the configured port" |
| `kubectl` commands, not prose descriptions | Show how to verify, not just what to verify |
| No `ansible-*` CLI commands | The project uses Ansible Runner (Python library), not the ansible binary |
| Link to other docs instead of duplicating | `See [networking.md](infrastructure/networking.md#istio-ambient)` |
| Placeholders marked explicitly | *(Placeholder)* tag in catalog and in the doc itself |

### Naming

- **File names** match the component name in lowercase with hyphens: `matrix-bridge.md`, `rook-cluster.md`.
- **Folder names** match the ArgoCD application category: `monitoring/`, `storage/`.
- **Anchors** for cross-doc linking use the `## Section Name` heading converted to lowercase with hyphens: `#troubleshooting`, `#rook-ceph`, `#istio-ambient`.

### When to create a new doc

1. A new ArgoCD application is added → create `docs/applications/<category>/<app>.md` following the skeleton above, add the Application manifest to the appropriate tier in `argocd_applications/cluster-apps/infra/` or `argocd_applications/cluster-apps/platform/`.
2. A new infrastructure concern is added (e.g., a backup system) → create `docs/infrastructure/<topic>.md`.
3. A new CI/CD mechanism is added → create `docs/cicd/<mechanism>.md`.
4. Update this index (`docs.md`) with the new entry in the catalog table.

---

## For AI Agents

If you are an AI agent navigating this repository:

1. **Start here** (`docs/docs.md`) to understand what documentation exists and where.
2. **Use the catalog tables** above to locate the right file for a topic. The "Purpose" column tells you what each doc covers without opening it.
3. **Follow the folder convention**: `docs/applications/` mirrors `argocd_applications/`, so manifest locations map directly to doc locations.
4. **Troubleshooting lives in two places**: component-specific sections inside each doc, and the cross-cutting [troubleshooting.md](infrastructure/troubleshooting.md) for cluster-wide issues. Check the per-component doc first, fall back to troubleshooting.md.
5. **Configuration is centralized**: All environment variables are documented in [configuration.md](infrastructure/configuration.md). The `.env` file is the single source of truth at runtime; the doc is the reference for what each variable does.
6. **Deprecated docs** (`prometheus.md`) are marked with a banner and kept for reference.
7. **The project does not use `ansible` CLI** — only `ansible_runner.run()` from Python. Never suggest `ansible-playbook`, `ansible-inventory`, or `ansible -m ping` commands.
8. **Agent skills** live in `.agents/skills/`. Each skill has a `SKILL.md` with YAML frontmatter (`name`, `description`) and Markdown instructions. Copilot loads a skill automatically when the task matches its `description`. Available skills:
   - `onboard-project` — research and onboard an external project before implementing (fetches docs, GitHub source, reviews local patterns).
   - `render-drawio-diagram` — generates valid draw.io/mxGraph XML from architecture descriptions (layout rules, style guide, structural conventions).
9. **Architecture diagrams** live in `docs/diagrams/`. See [`docs/diagrams/AGENTS.md`](diagrams/AGENTS.md) for the editing workflow, renderer script, and diagram inventory.
