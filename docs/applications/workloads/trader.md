# Trader Workspace

## What It Does

Gives the trader project (a separate repository, running outside the cluster) a place to run jobs, a bucket and a private image project, without cluster access of its own. It starts predefined operations through a web API with one token.

## Why It's Here

Backtest batches and spare GPU trainings compete with live programs for one workstation. Kubeflow was considered and left out: only job submission was needed, and its dashboard and Pipelines expect an Istio ingress gateway and L7 policies this cluster does not have (see issue 28).

## How It's Configured

| Part | Where |
|---|---|
| Operations `cpu-job`, `gpu-job`, `build-image` (WorkflowTemplates) | `argocd_applications/workloads/trader/operations.yaml` |
| Slots, quota, priority, network policy | `limits.yaml` |
| Files for a task: input, data cache, scratch | `stage.py` (init container), `work.yaml` (CephFS, 50 GiB) |
| Removes `/scratch` and `/shared` of jobs that are over, every 5 minutes | `scratch-tidy.yaml` (CronJob), `tidy.py` |
| Bucket `trader` (300 GB cap); deletes `inputs/` and `partial/` after 7 days and `job-logs/` after 30 | `bucket.yaml`, StorageClass `rook-ceph-bucket-retain` |
| Identities: `trader-api` (client token), `trader-job` (job pods) | `rbac.yaml` |
| Job logs and `/results` stored in the bucket | `artifact-repository.yaml` |
| Harbor project `trader`, robots `push` and `pull` | `roles/bootstrap_harbor_secret`, Harbor bootstrap Job |

The API itself is [Argo Workflows](../infrastructure/argo-workflows.md).

### Operations

| | `cpu-job` | `gpu-job` | `build-image` |
|---|---|---|---|
| Parameters | `image`, `command`, `tasks`, `memory-mib`, `input`, `input-path`, `data` | the same without `tasks` and `memory-mib` | `name`, `input` |
| Task size | 0.75 CPU, limit 1.5 GiB (`memory-mib`, at most 6 GiB), all of it reserved | 0.5 CPU reserved (it starts next to a CPU task), 4 GiB (limit 6 GiB), 1 GPU | 0.5 CPU, 1 GiB (limit 6 GiB) |
| At once (`job-slots`) | 8, if the nodes have room | 1 | 1 |

`memory-mib` is the only size a caller chooses. It reaches `podSpecPatch` through `asInt()` alone, so a crafted value fails instead of changing the pod. CPU tasks reserve their full memory limit. Reserving half was tried on 2026-12-25: six tasks filled `k8s-node-4`, which hung before the kubelet could evict anything.

`build-image` runs [kaniko](https://github.com/osscontainertools/kaniko) without privileges and pushes to the Harbor project `trader` with the push robot (Secret `trader/harbor-push`).

### Files of a task

| Path | Content |
|---|---|
| `/input` or `input-path` | the `.tgz` named by `input`, unpacked |
| `/data` (read-only) | bucket files named by `data`, under their keys |
| `/scratch` | kept between attempts of the same task, on whichever node; removed within 5 minutes after the job is over or cancelled |
| `/shared` | one folder for all tasks of the job, kept like `/scratch` |
| `/results` | stored in the bucket when the task ends; finished files also every minute under `partial/JOB/TASK/` (sidecar `partial.py`; `*.tmp`, `*.part` and `.*` are left out) |
| `/tools/next_item.py` | `next_item.py N` hands out 0 to N-1 among the tasks, so a fast node does more; claims are hard links in `/shared/items` |

The cache behind `/data` holds up to 12 GB (`CACHE_LIMIT`), longest unused first out. It is on CephFS rather than on each node's disk: `hostPath` would need the namespace's `baseline` pod security lifted.

The cache, `/scratch` and `/shared` of all jobs together have 50 GiB. From 90 % on the sidecar logs a notice each minute, which the client's `status` shows.

`/results` is packed and uploaded by Argo's helper container `wait` after the command has ended. With its default of 4 upload threads that took 1.1 GiB of memory for 1.5 GB of files and 2.4 GiB for 4.6 GB. The job templates set 1 thread (`ARTIFACT_S3_UPLOAD_THREADS`): 56 MiB for 4.6 GB, 86 s instead of 75 s, with a limit of 512 MiB. When the helper is killed (`wait: OOMKilled`), the whole task is repeated although its command succeeded.

Tests: `python3 tests/test_trader_stage.py`, `test_trader_partial.py`, `test_trader_next_item.py`, `test_trader_tidy.py`.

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

**The client says "no place on the cluster now" (exit 3)**: wanted. A job that cannot start within seconds is cancelled instead of queued, so the caller runs it elsewhere. The check is in the client; a job submitted by other means queues.

**Tasks stay Pending without a message**: no node has room; `kubectl -n trader get events --field-selector reason=FailedScheduling`.

**`stage: Error`**: preparing the files failed, usually a `data` key that is not in the bucket. `kubectl -n trader logs POD -c stage`.

**`workflows must use workflowTemplateRef`**: the job was not built from an operation. This is the restriction working.

**Private image not pulled**: the Harbor bootstrap Job sets the robot passwords. It is a sync hook, so ArgoCD does not rerun it when only the Job changed; sync `harbor` by hand.
