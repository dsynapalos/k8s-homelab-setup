# OAuth2 Proxy

## What It Does

[OAuth2 Proxy](https://oauth2-proxy.github.io/oauth2-proxy/) puts a Keycloak login in front of the web UIs that have no login of their own:

| Host | Upstream |
|------|----------|
| `https://hubble.k8s.local` | `hubble-ui.kube-system:80` |
| `https://jaeger.k8s.local` | `jaeger.monitoring:16686` |
| `https://loki.k8s.local` | `loki.monitoring:3100` |
| `https://thanos.k8s.local` | `thanos-query.monitoring:9090` |

A visitor without a session is sent to the `homelab` realm's login page, comes back to `/oauth2/callback`, and from then on the proxy passes every request to the UI. Keycloak's own session makes it single sign-on: after one password, the other three hosts (and Grafana, Argo CD, Harbor) only bounce through Keycloak.

## Why It's Here

Hubble shows every network flow, Loki every log line, Thanos every metric and Jaeger every trace. Before this app their Ingresses served them to anyone on the network. Grafana, Argo CD and Harbor already log in through Keycloak; these four cannot, so a proxy does it for them.

## How It's Configured

### One pod, one container per UI

oauth2-proxy chooses its upstream by path, never by host, so one instance cannot serve four hostnames. The Deployment (`argocd_applications/security/oauth2-proxy/deployment.yaml`) runs one container per UI in a single pod in the `security` namespace, each on its own port (4180–4183) of the `oauth2-proxy` Service. All four read the shared settings from `oauth2-proxy.cfg` (a `configMapGenerator` ConfigMap, so a change rolls the pod) and add only their `--http-address`, `--redirect-url` and `--upstream`.

The pod runs in the platform tier (`role=platform` toleration) as UID 65532 with a read-only root filesystem. Each container requests 24Mi and is limited to 96Mi.

### Ingresses

The app owns the four Ingresses and their cert-manager certificates (`hubble-tls`, `jaeger-tls`, `loki-tls`, `thanos-tls` in `security`). An Ingress can only send traffic to a Service in its own namespace, so the Ingresses moved here from the Jaeger, Loki and Thanos apps, and from `roles/bootstrap_cillium` for Hubble. That role now removes the `kube-system/hubble-ui-ingress` older versions created.

In-cluster clients are not affected: Grafana and the OTel Collector use the internal Services, not the public hostnames.

### Keycloak client

The `oauth2-proxy` client in `homelab-realm.json` has the four callback URLs as redirect URIs, PKCE (`S256`), an `audience` mapper that puts `oauth2-proxy` into `aud` (required by the `keycloak-oidc` provider), and the `basic` scope, which carries `sub` since Keycloak 25. On a running cluster the client is created by the `keycloak-client-sync` Job (see [Keycloak](keycloak.md)).

### Who may log in

`allowed_roles = ["cluster-reviewers"]`. That role is part of `cluster-users` and `cluster-admins`, and the realm also gives it to every user through its default roles, so in practice every enabled user of the `homelab` realm gets in: the same users who see these data sources as Viewers in Grafana. To keep a user out, remove `default-roles-homelab` (and any cluster role) from the user in the Admin Console; they get a 403 after the login.

Access is decided by role, not by e-mail address, so `email_domains = ["*"]` and unverified addresses are accepted (`insecure_oidc_allow_unverified_email`). Keycloak's default user profile still asks a user without an address to enter one at the first login.

### Sessions

Each host gets its own cookie (`_oauth2_proxy`, no cookie domain), encrypted with the shared cookie secret. `session_cookie_minimal` keeps Keycloak's tokens out of the cookie, so there is no refresh: a session lasts `cookie_expire` (12h), then the proxy sends the browser back to Keycloak, which logs it in again while the Keycloak session lasts.

### Secrets

`roles/bootstrap_oidc_secrets` generates both values once and re-uses them on every run:

| Secret | Keys | Used by |
|--------|------|---------|
| `security/keycloak-oidc-clients` | `OAUTH2_PROXY_OIDC_CLIENT_SECRET` | Keycloak (realm import and client sync) |
| `security/oauth2-proxy` | `client-secret`, `cookie-secret` (32 bytes) | the four proxies (`OAUTH2_PROXY_CLIENT_SECRET`, `OAUTH2_PROXY_COOKIE_SECRET`) |

### Key Settings

| Setting | Value | Why |
|---------|-------|-----|
| `provider` | `keycloak-oidc` | Reads realm roles for `allowed_roles` |
| `oidc_issuer_url` | `https://keycloak.k8s.local/realms/homelab` | Resolved in-cluster by the CoreDNS `*.k8s.local` rewrite |
| `provider_ca_files` | `/etc/ssl/certs/homelab/ca-certificates.crt` | `homelab-ca-bundle` from trust-manager; no TLS verification is skipped |
| `skip_provider_button` | `true` | Straight to Keycloak, no intermediate sign-in page |
| `cookie_secure`, `cookie_samesite` | `true`, `lax` | HTTPS-only cookie, sent on the redirect back from Keycloak |
| `ping_path`, `ready_path` | `/oauth2/ping`, `/oauth2/ready` | The defaults (`/ping`, `/ready`) would hide the upstream's own paths, e.g. Loki's `/ready` |

### Image

`harbor.k8s.local/quay-cache/oauth2-proxy/oauth2-proxy:v7.15.6` (distroless), pinned in `deployment.yaml` for all four containers.

### Adding a UI

1. Add a container to `deployment.yaml` (next free port, its own `--redirect-url` and `--upstream`), a port to `service.yaml` and an Ingress to `ingress.yaml`; remove the app's own Ingress.
2. Add `https://<host>/oauth2/callback` to the `oauth2-proxy` client's `redirectUris` in `homelab-realm.json`.
3. On a running cluster, also add that URI in the Admin Console (homelab → Clients → oauth2-proxy → Valid redirect URIs): the client-sync Job creates missing clients but never changes existing ones.

## Integration Points

| Direction | Component | Purpose |
|-----------|-----------|---------|
| → Keycloak | OIDC provider | Login, `oauth2-proxy` client, realm roles |
| → trust-manager | CA bundle | Verifies Keycloak's certificate |
| → cert-manager | Certificates | TLS for the four hostnames |
| → Hubble UI, Jaeger, Loki, Thanos Query | Upstreams | Receive the requests after login |
| ← Cilium Ingress | Ingress | Sends the four hostnames to the proxy |

## Troubleshooting

### Login ends with HTTP 403

The user has no `cluster-reviewers` role (directly, through `cluster-users`/`cluster-admins`, or through `default-roles-homelab`). The proxy log names the reason:

```bash
kubectl -n security logs deploy/oauth2-proxy -c jaeger | grep -i -E "denied|role|error"
```

### Login fails with `invalid_client` or "Invalid parameter: redirect_uri"

The `oauth2-proxy` client is missing in Keycloak, or its secret differs from `security/oauth2-proxy`. Check that the client exists (Admin Console → homelab → Clients) and read the client-sync log: see [Keycloak](keycloak.md#troubleshooting). A redirect URI error means the host is missing from the client's redirect URIs; the sync Job does not change an existing client, so add the URI in the Admin Console.

### Pod in CrashLoopBackOff

Each container fetches Keycloak's OIDC discovery document at startup and exits if it cannot (`Performing OIDC Discovery...` is the last log line, followed by the error). Keycloak must be up and its certificate must verify against the homelab CA bundle:

```bash
kubectl -n security logs deploy/oauth2-proxy -c hubble | head
kubectl -n security get pods -l app=keycloak
```

### Long-running streams

Streams pass through: the upstream timeout (30s) only limits the wait for the upstream's response headers, not how long the body streams, websockets are proxied without a timeout, and streamed responses are flushed at least every second. Hubble's live flow view therefore keeps running behind the proxy.

## Links

- [OAuth2 Proxy documentation](https://oauth2-proxy.github.io/oauth2-proxy/)
- [Keycloak OIDC provider](https://oauth2-proxy.github.io/oauth2-proxy/configuration/providers/keycloak_oidc)
- [Configuration options](https://oauth2-proxy.github.io/oauth2-proxy/configuration/overview)
