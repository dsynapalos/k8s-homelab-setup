# Argo Workflows

## What It Does

Runs jobs that clients submit over a REST API at `https://workflows.k8s.local`, and shows them in a web UI.

## Why It's Here

Lets projects outside the cluster start jobs without `kubectl` or cluster credentials. First user: the [trader workspace](../workloads/trader.md).

## How It's Configured

Helm chart 2.0.23 (v4.1.8), inline values in `argocd_applications/cluster-apps/platform/argo-workflows.yaml`, namespace `argo-workflows`, platform nodes.

- **Login**: people sign in through Keycloak (client `argo-workflows`): `cluster-admins` manage jobs (ServiceAccount `ui-admin`), `cluster-users` only watch (`ui-viewer`), `cluster-reviewers` alone are refused. API clients send a ServiceAccount's bearer token instead; the UI also accepts that token, as `Bearer <token>`. A request has exactly the rights of its ServiceAccount.
- **Secrets**: `sso.rbac.secretWhitelist` limits which Secrets the server itself may read. A new UI ServiceAccount needs its token Secret on that list.
- **Restriction**: `templateReferencing: Strict`. Only WorkflowTemplates stored in the cluster run; submissions can set arguments, not pods.
- **CRDs**: the minimal set (`crds.full: false`); the full one is applied by a hook Job.
- **Workspaces** bring their own ServiceAccounts, RBAC, templates and artifact repository, including a Role that lets the UI accounts read stored logs.

### Using the API

```bash
curl -H "Authorization: Bearer $TOKEN" https://workflows.k8s.local/api/v1/workflows/trader/submit \
  -d '{"resourceKind":"WorkflowTemplate","resourceName":"cpu-job","submitOptions":{"parameters":["image=alpine","command=echo hi"]}}'
```

Status: `GET /api/v1/workflows/<ns>/<name>`. Cancel: `PUT .../<name>/terminate`. Stored files: `GET /artifact-files/<ns>/workflows/<name>/<node id>/outputs/<results|main-logs>`.

### ArgoCD and WorkflowTemplates

Do not set `ServerSideApply=true` on an app that holds WorkflowTemplates: ArgoCD then reported changed templates as Synced and never applied them (seen 2026-12-25; the minimal CRDs have no schema for `spec`).

## Troubleshooting

```bash
kubectl -n argo-workflows logs deploy/argo-workflows-workflow-controller
kubectl -n argo-workflows logs deploy/argo-workflows-server
```

**HTTP 401**: token missing or revoked. **HTTP 403**: the ServiceAccount lacks the right, usually the wrong namespace.

## Links

- [REST API](https://argo-workflows.readthedocs.io/en/latest/rest-api/)
- [Workflow restrictions](https://argo-workflows.readthedocs.io/en/latest/workflow-restrictions/)
