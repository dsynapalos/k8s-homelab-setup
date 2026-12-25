# Trader Workspace

## What It Does

Gives the trader project (a separate repository, running outside the cluster) a place to run jobs, a bucket and a private image project, without cluster access of its own. It starts predefined operations through a web API with one token.

## Why It's Here

Backtest batches and spare GPU trainings compete with live programs for one workstation. Kubeflow was considered and left out: only job submission was needed, and its dashboard and Pipelines expect an Istio ingress gateway and L7 policies this cluster does not have (see issue 28).

## How It's Configured

| Part | Where |
|---|---|
| Operations `cpu-job`, `gpu-job` (WorkflowTemplates) | `argocd_applications/workloads/trader/operations.yaml` |
| Slots, quota, priority, network policy | `limits.yaml` |
| Bucket `trader` (300 GB cap) | `bucket.yaml`, StorageClass `rook-ceph-bucket-retain` |
| Identities: `trader-api` (client token), `trader-job` (job pods) | `rbac.yaml` |
| Job logs and `/results` stored in the bucket | `artifact-repository.yaml` |
| Harbor project `trader`, robots `push` and `pull` | `roles/bootstrap_harbor_secret`, Harbor bootstrap Job |

The API itself is [Argo Workflows](../infrastructure/argo-workflows.md).

### Operations

| | `cpu-job` | `gpu-job` |
|---|---|---|
| Parameters | `image`, `command`, `tasks` | `image`, `command` |
| Task size | 1 CPU, 1.5 GiB | 1 CPU, 4 GiB (limit 6 GiB), 1 GPU |
| At once (`job-slots`) | 4 | 1 |

Sizes are fixed: a size taken from a parameter would need `podSpecPatch`, which a crafted value could use to change the rest of the pod. To offer another size, add a template. Slot counts are the ConfigMap `job-slots`.

Jobs run at PriorityClass `batch-low` (-10, never preempts), so platform apps displace them, not the other way round.

### Data safety

The bucket and namespace carry `Prune=false,Delete=false`, and the StorageClass retains the bucket when its claim goes. None of that survives a cluster rebuild: `cleanup-clusters.py` destroys Ceph. Nothing may exist only here.

### Access

| Need | How |
|---|---|
| Client setup and token refresh | skill `cluster-jobs` in the trader repository |
| Token | Secret `trader/trader-api-token`; delete or replace it to revoke |
| Bucket keys | Secret `trader/trader-bucket`, `https://s3.k8s.local/trader` (path-style) |
| Image push | `robot$trader+push`, Secret `harbor/trader-robots` |

## Integration Points

- [Argo Workflows](../infrastructure/argo-workflows.md), [Harbor](../infrastructure/harbor.md), [Rook-Ceph](../storage/rook-cluster.md)
- GPU: [`gpu-support.md`](../../infrastructure/gpu-support.md)

## Troubleshooting

```bash
kubectl -n trader get workflows,pods
kubectl -n trader describe resourcequota trader
```

**Tasks stay Pending with "Waiting for ... lock"**: all slots are taken; they start when one frees up.

**`workflows must use workflowTemplateRef`**: the job was not built from an operation. This is the restriction working.

**Private image not pulled**: the Harbor bootstrap Job sets the robot passwords. It is a sync hook, so ArgoCD does not rerun it when only the Job changed; sync `harbor` by hand.
