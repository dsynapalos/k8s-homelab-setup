# ArgoCD OIDC

## What It Does

The `argocd-oidc` Application switches ArgoCD from its built-in local `admin` login to single sign-on through Keycloak. It patches ArgoCD's own configuration — `argocd-cm`, `argocd-rbac-cm` and the `argocd-server` Deployment — so that users log in with their Keycloak account and get ArgoCD permissions from their Keycloak realm roles.

## Why It's Here

ArgoCD is installed on day 0 by the `bootstrap_argocd` Ansible role, before Keycloak exists. Keeping the OIDC settings in a separate GitOps Application means:

- **No day-0 dependency on Keycloak** — ArgoCD starts with local auth and gains OIDC once Keycloak is available (sync wave 3, same wave as Keycloak)
- **One identity for every UI** — the same `cluster-admins` / `cluster-users` / `cluster-reviewers` roles drive ArgoCD, Grafana, Harbor and Matrix
- **Configuration as code** — the OIDC and RBAC settings are versioned in git instead of edited in the ArgoCD UI

## How It's Configured

### Manifests

```
argocd_applications/security/argocd-oidc/
├── kustomization.yaml            # namespace: argocd
├── argocd-cm.yaml                # url, oidc.config, Application health Lua check
├── argocd-rbac-cm.yaml           # Keycloak realm roles → ArgoCD roles
└── argocd-server-ca-patch.yaml   # Mounts homelab-ca-bundle into argocd-server
```

The Application CR is `argocd_applications/cluster-apps/infra/argocd-oidc.yaml` (infra tier, sync wave 3, `ServerSideApply=true`, `prune: false`, `selfHeal: true`, retry with exponential backoff). With `ENABLE_SVELTOS=true` it is deployed by the `argocd-oidc` ClusterProfile, which `dependsOn: keycloak`.

Server-side apply lets this Application own only the fields it declares, on top of the ConfigMaps and Deployment that the upstream ArgoCD install created.

### OIDC Settings (`argocd-cm`)

| Key | Value |
|-----|-------|
| `url` | `https://argocd.k8s.local` |
| `oidc.config` → `issuer` | `https://keycloak.k8s.local/realms/homelab` |
| `oidc.config` → `clientID` | `argocd` (client defined in `homelab-realm.json`) |
| `oidc.config` → `clientSecret` | `$argocd-oidc-keycloak:clientSecret` |
| `oidc.config` → `requestedScopes` | `openid`, `profile`, `email`, `roles` |

`argocd-cm` also carries the `resource.customizations.health.argoproj.io_Application` Lua check that makes app-of-apps sync waves wait for child Applications (see [GitOps — Application Health Check](../../cicd/gitops.md#application-health-check)).

### Client Secret Wiring

The client secret is never committed. `$argocd-oidc-keycloak:clientSecret` is ArgoCD's syntax for "key `clientSecret` of the Secret `argocd-oidc-keycloak` in the `argocd` namespace"; ArgoCD only resolves Secrets labelled `app.kubernetes.io/part-of: argocd`.

| Step | Where | What |
|------|-------|------|
| 1 | `roles/bootstrap_oidc_secrets` (Play 13, also in `setup_applications.yaml`) | Generates `ARGOCD_OIDC_CLIENT_SECRET` once (random, 40 chars) into `security/keycloak-oidc-clients`; re-uses it on later runs |
| 2 | same role | Creates `argocd/argocd-oidc-keycloak` (key `clientSecret`, label `app.kubernetes.io/part-of: argocd`) from the same value |
| 3 | Keycloak | Imports `homelab-realm.json`, whose `argocd` client has `"secret": "${ARGOCD_OIDC_CLIENT_SECRET}"`, resolved from the Keycloak container's environment (`envFrom: keycloak-oidc-clients`) |
| 4 | ArgoCD | Resolves `$argocd-oidc-keycloak:clientSecret` when it reads `oidc.config` |

### RBAC (`argocd-rbac-cm`)

| Keycloak realm role | ArgoCD role |
|---------------------|-------------|
| `cluster-admins` | `role:admin` |
| `cluster-users` | `role:readonly` |
| `cluster-reviewers` | `role:readonly` |
| (anyone else) | `role:readonly` (`policy.default`) |

`scopes: '[groups, roles]'` tells ArgoCD to match policy subjects against both the `groups` and `roles` claims (the `argocd` client maps realm roles into both).

### CA Trust (`argocd-server` patch)

`argocd-server` calls Keycloak's backchannel endpoints over HTTPS (`keycloak.k8s.local`, resolved in-cluster by the CoreDNS rewrite). The patch mounts the `homelab-ca-bundle` ConfigMap from [trust-manager](trust-manager.md) at `/etc/ssl/certs/homelab` and sets `SSL_CERT_DIR=/etc/ssl/certs:/etc/ssl/certs/homelab`, so the homelab CA is trusted without disabling TLS verification.

## Integration Points

| Component | Relationship |
|-----------|-------------|
| [Keycloak](keycloak.md) | OIDC provider — `argocd` client in the `homelab` realm |
| [trust-manager](trust-manager.md) | `homelab-ca-bundle` ConfigMap for Keycloak TLS verification |
| [cert-manager](cert-manager.md) | TLS certificate for `argocd.k8s.local` (Ingress created by `bootstrap_argocd`) |
| [GitOps](../../cicd/gitops.md) | ArgoCD install, repository access and app-of-apps hierarchy |

## Troubleshooting

```bash
# Is the Application synced and healthy?
kubectl get application argocd-oidc -n argocd

# Does the client Secret exist and carry the label ArgoCD requires?
kubectl get secret argocd-oidc-keycloak -n argocd --show-labels

# What OIDC config is ArgoCD using?
kubectl get configmap argocd-cm -n argocd -o jsonpath='{.data.oidc\.config}'

# ArgoCD server logs (OIDC errors are logged here)
kubectl logs -n argocd deploy/argocd-server --tail=50 | grep -i oidc

# Can argocd-server reach Keycloak over TLS?
kubectl exec -n argocd deploy/argocd-server -- \
  curl -s https://keycloak.k8s.local/realms/homelab/.well-known/openid-configuration | head -c 200
```

**"LOG IN VIA KEYCLOAK" button missing**: `argocd-cm` has no `oidc.config` — check that the `argocd-oidc` Application synced (it waits for wave 3 / the Keycloak ClusterProfile).

**`invalid_client` / `unauthorized_client` after redirecting to Keycloak**: the secret in `argocd-oidc-keycloak` differs from the `argocd` client's secret in Keycloak, or the Secret is missing or lacks the `app.kubernetes.io/part-of: argocd` label (ArgoCD then sends the literal `$argocd-oidc-keycloak:clientSecret`). Re-run `python3 setup-applications.py` to recreate the Secret. If Keycloak imported the realm with a different value, see [Keycloak troubleshooting](keycloak.md#troubleshooting).

**`x509: certificate signed by unknown authority`**: the `homelab-ca-bundle` ConfigMap is missing in `argocd` or the `argocd-server` patch was not applied — check trust-manager and `kubectl get deploy argocd-server -n argocd -o yaml | grep -A2 SSL_CERT_DIR`.

**Logged in but read-only**: your Keycloak user lacks `cluster-admins`. Check the token's `groups`/`roles` claims in the ArgoCD UI (User Info) and the mappings in `argocd-rbac-cm`.

**Locked out**: the local `admin` account still works — `kubectl -n argocd get secret argocd-initial-admin-secret -o jsonpath='{.data.password}' | base64 -d`.

## Links

- [ArgoCD OIDC configuration](https://argo-cd.readthedocs.io/en/stable/operator-manual/user-management/#existing-oidc-provider)
- [ArgoCD sensitive data in SSO config](https://argo-cd.readthedocs.io/en/stable/operator-manual/user-management/#sensitive-data-and-sso-client-secrets)
- [ArgoCD RBAC](https://argo-cd.readthedocs.io/en/stable/operator-manual/rbac/)
