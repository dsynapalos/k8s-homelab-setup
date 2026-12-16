# Rook-Ceph Operator

## What It Does

The Rook Operator is a Kubernetes controller that automates the deployment, configuration, and lifecycle management of a Ceph storage cluster inside Kubernetes. It watches for Rook CRDs (like `CephCluster`, `CephBlockPool`, `CephFilesystem`) and translates them into running Ceph daemons.

## Why It's Here

Running Ceph manually is complex — it involves configuring monitors, managers, OSDs, and MDS servers across nodes. The Rook Operator automates all of this declaratively. When `ENABLE_ROOK=true`, the operator is deployed first (sync-wave 1) so that the [Rook-Ceph Cluster](rook-cluster.md) resources can be created on top of it.

This is a prerequisite for all in-cluster persistent storage: block volumes, shared filesystems, and S3-compatible object storage.

## How It's Configured

**Deployment**: Pulled directly from upstream Rook v1.21.4 example manifests (CRDs, common resources, CSI operator, Rook operator) with patches for cluster-specific tuning (operator ConfigMap, CSI OperatorConfig, tolerations).

> **Note**: The `deploy/examples/` manifests are reference/starter files, not production-grade configs. They ship with generic defaults and bundle entire CRD sets, RBAC, and Deployments into single large files. This is fine for a homelab, but for production use consider migrating to the official [Rook Helm Charts](#future-upgrade-path-helm-charts) which provide templated configuration, cleaner upgrade diffs, and `values.yaml`-based customization.

**Kustomize sources** (from GitHub):
- `rook/rook/v1.21.4/deploy/examples/crds.yaml` — Custom Resource Definitions
- `rook/rook/v1.21.4/deploy/examples/common.yaml` — RBAC, ServiceAccounts, namespaces
- `rook/rook/v1.21.4/deploy/examples/csi-operator.yaml` — Ceph CSI Operator CRDs, RBAC, and Deployment (required since v1.16+; the Rook operator delegates CSI management to this component via `ROOK_USE_CSI_OPERATOR: "true"`)
- `rook/rook/v1.21.4/deploy/examples/operator.yaml` — Rook Operator Deployment and default ConfigMap

**Operator config overrides** (`operator-config-patch.yaml`):

| Setting | Value | Reason |
|---------|-------|--------|
| `ROOK_ENABLE_DISCOVERY_DAEMON` | `false` | Disabled — OSDs come from the CephCluster `deviceFilter` (`^sd[b-z]`), and the `rook-discover` DaemonSet has no role-taint tolerations so it could not schedule on tainted workers |

**CSI settings** (`csi-operator-config-patch.yaml`): since Rook v1.20 the CSI drivers are configured on the ceph-csi-operator `OperatorConfig` (`ceph-csi-operator-config`), not in `rook-ceph-operator-config` — the old `CSI_*` / `ROOK_CSI_*` keys have no effect. Upstream `operator.yaml` now ships that `OperatorConfig` itself, so ours is a kustomize **patch** (listing it under `resources:` fails the build with a duplicate id). It sets `driverSpecDefaults.controllerPlugin.replicas: 1` (formerly `CSI_PROVISIONER_REPLICAS`) and the controller/node plugin tolerations; snapshotters and pod networking are the operator defaults.

**Upgrading**: change the version in all four URLs, one Rook minor at a time (e.g. 1.19 → 1.20 → 1.21, latest patch of each), and wait until every Ceph daemon carries the new `rook-version` label with Ceph `HEALTH_OK` before the next step. Save the CSI CRs first (`kubectl -n rook-ceph get drivers.csi.ceph.io,operatorconfigs.csi.ceph.io -o yaml`).

**ArgoCD sync policy**: `prune: false` (never auto-delete the operator), `selfHeal: true`.

## What It Manages

Once running, the operator watches for and reconciles:
- `CephCluster` → deploys MON, MGR, OSD daemons
- `CephBlockPool` → creates RBD pools for block storage
- `CephFilesystem` → creates CephFS with MDS servers
- `CephObjectStore` → deploys RADOS Gateway for S3 API
- CSI driver pods for mounting volumes into workloads

## Integration Points

| Component | Relationship |
|-----------|-------------|
| [Rook-Ceph Cluster](rook-cluster.md) | Operator reconciles the CephCluster and storage pool CRDs |
| ArgoCD | Deployed as sync-wave 1; cluster resources deploy at wave 2 |

## Troubleshooting

```bash
# Check operator pod
kubectl get pods -n rook-ceph -l app=rook-ceph-operator
kubectl logs -n rook-ceph -l app=rook-ceph-operator --tail=50

# Check CRDs are installed
kubectl get crd | grep ceph

# Check CSI driver pods
kubectl get pods -n rook-ceph -l app=csi-rbdplugin
kubectl get pods -n rook-ceph -l app=csi-cephfsplugin

# Device discovery is done by the OSD prepare jobs (deviceFilter), not rook-discover
kubectl get pods -n rook-ceph -l app=rook-ceph-osd-prepare
kubectl logs -n rook-ceph -l app=rook-ceph-osd-prepare --tail=20

# Check ArgoCD sync status
kubectl get application rook-operator -n argocd
```

**Operator pod CrashLoopBackOff**: Check logs for missing CRDs or RBAC issues. The operator needs cluster-admin level permissions.

**CSI pods not starting**: Check the ceph-csi-operator `OperatorConfig` (`kubectl -n rook-ceph get operatorconfigs.csi.ceph.io ceph-csi-operator-config -o yaml`) — `controllerPlugin.replicas` and the tolerations come from `csi-operator-config-patch.yaml`. The ctrlplugin Deployments use `Recreate`; if an old ctrlplugin pod hangs in `Terminating` (its sandbox already stopped), the new one is never created until the stale pod object is removed.

**`rook-ceph-operator` OutOfSync after upgrading to v1.21**: v1.21 dropped the legacy `rook-csi-*` ServiceAccounts and their (Cluster)Roles/Bindings (CSI now runs under `ceph-csi-*` accounts). The app does not auto-prune, so they show as OutOfSync; delete them once no pod uses them (`kubectl get pods -n rook-ceph -o jsonpath='{..serviceAccountName}'`).

**Discovery daemon not finding disks**: Disks must be raw (no LVM, partitions, or filesystem signatures). See [Storage — Troubleshooting > Rook-Ceph](../../infrastructure/storage.md#rook-ceph).

## Links

- [Rook Documentation](https://rook.io/docs/rook/latest/)
- [Rook Operator Configuration](https://rook.io/docs/rook/latest/Storage-Configuration/Advanced/ceph-configuration/)
- [Rook GitHub Repository](https://github.com/rook/rook)
- [Ceph Documentation](https://docs.ceph.com/en/latest/)
- [Rook Operator Helm Chart](https://rook.io/docs/rook/latest/Helm-Charts/operator-chart/)
- [Rook Cluster Helm Chart](https://rook.io/docs/rook/latest/Helm-Charts/ceph-cluster-chart/)

## Future Upgrade Path: Helm Charts

The current deployment uses raw upstream example manifests via Kustomize remote URLs. To migrate to the official Helm charts for better upgrade management:

### 1. Add the Rook Helm repository

```bash
helm repo add rook-release https://charts.rook.io/release
helm repo update
```

### 2. Replace the operator Kustomize deployment with Helm

Replace the ArgoCD Application source in `roles/bootstrap_rook_ceph/files/rook_operator_manifest.yaml`:

```yaml
spec:
  source:
    chart: rook-ceph
    repoURL: https://charts.rook.io/release
    targetRevision: v1.21.4  # or latest
    helm:
      valuesObject:
        csi:
          provisionerReplicas: 1
          enableCephfsSnapshotter: true
          enableRBDSnapshotter: true
        enableDiscoveryDaemon: true
```

This replaces the Kustomize `resources:` + `patches:` approach entirely.

### 3. Replace the cluster Kustomize deployment with Helm

Replace the ArgoCD Application source in `roles/bootstrap_rook_ceph/files/rook_cluster_manifest.yaml`:

```yaml
spec:
  source:
    chart: rook-ceph-cluster
    repoURL: https://charts.rook.io/release
    targetRevision: v1.21.4  # or latest
    helm:
      valuesObject:
        cephClusterSpec:
          cephVersion:
            image: quay.io/ceph/ceph:v20.2.5-20261028
          mon:
            count: 1
            allowMultiplePerNode: false
          mgr:
            count: 1
          storage:
            useAllNodes: false
            useAllDevices: false
            nodes:
              - name: k8s-node-1
                deviceFilter: "^sd[b-z]"
```

### 4. Remove the Kustomize manifests

After confirming the Helm-based deployment works, remove:
- `argocd_applications/storage/rook-operator/` (entire directory)
- `argocd_applications/storage/rook-cluster/` (entire directory)

### Benefits of migration

- **Version upgrades**: Change `targetRevision` in one place; Helm handles CRD/RBAC changes
- **Cleaner diffs**: `values.yaml` shows only your overrides, not the full upstream manifest
- **Rollback**: Helm tracks release history for easy rollbacks
- **Validation**: Helm charts include schema validation for values
