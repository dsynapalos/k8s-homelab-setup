# Node Exporter

## What It Does

Prometheus Node Exporter exposes hardware and OS-level metrics from every node in the cluster — CPU usage, memory pressure, disk I/O, network traffic, filesystem utilization, and more. It's the standard way to get host-level visibility in a Prometheus stack.

## Why It's Here

Kubernetes metrics (from kubelet/cAdvisor) tell you about containers, but not about the underlying host. Node Exporter fills this gap. When a node runs out of disk space, hits memory pressure, or has a failing NIC, Node Exporter metrics are how you detect it.

## How It's Configured

**Deployment**: DaemonSet (`prom/node-exporter`) that runs on every node in the cluster. `priorityClassName: system-node-critical` lets it displace a movable pod when a node's memory is fully reserved; otherwise it would stay Pending there.

**Manifests**: `kustomization.yaml` (namespace `monitoring`) with `daemonset.yaml` and `service.yaml`.

**Host namespaces**: `hostNetwork: true` and `hostPID: true` (with `dnsPolicy: ClusterFirstWithHostNet`). `/proc/net` is per network namespace, so in a pod network namespace `node_network_*` would only describe the pod's veth; in the host namespaces it describes the node's real NICs and processes. The container listens on host port 9100, which `setup_os` opens in ufw on every node.

**Host access**: Mounts `/sys` and `/` from the host (read-only) to collect OS metrics (`--path.sysfs=/host/sys`, `--path.rootfs=/host/root`, `--path.udev.data=/host/root/run/udev/data`):
```yaml
volumes:
  - hostPath: /sys   → /host/sys
  - hostPath: /      → /host/root
```

**Disabled collectors** (to reduce noise on Kubernetes nodes):
- `wifi` — not relevant for VMs
- `hwmon` — hardware monitoring (handled by DCGM for GPUs)

**Ignored paths**: Docker and kubelet internal mounts are excluded from filesystem metrics to avoid false alerts (`--collector.filesystem.mount-points-exclude`; the older `--collector.filesystem.ignored-mount-points` spelling is deprecated and will be removed in node-exporter 2.0).

**Metrics endpoint**: Port 9100, discovered by Prometheus via service annotation `prometheus.io/scrape: "true"` and EndpointSlice discovery.

## Key Metrics

| Metric | Description |
|--------|-------------|
| `node_cpu_seconds_total` | CPU time per mode (user, system, idle) |
| `node_memory_MemAvailable_bytes` | Available memory |
| `node_filesystem_avail_bytes` | Free disk space per mount |
| `node_disk_io_time_seconds_total` | Disk I/O utilization |
| `node_network_receive_bytes_total` | Network ingress |

## Integration Points

| Component | Relationship |
|-----------|-------------|
| [Prometheus](prometheus.md) | Scraped via `node-exporter` job (EndpointSlice discovery) |
| [Grafana](grafana.md) | Metrics rendered in K8s Cluster Dashboard |
| [Harbor](../infrastructure/harbor.md) | Container images pulled through Harbor proxy cache (`harbor.k8s.local`) |

## Troubleshooting

```bash
# Check DaemonSet status (should run on every node)
kubectl get ds -n monitoring node-exporter
kubectl get pods -n monitoring -l app=node-exporter -o wide

# Check logs for collector errors
kubectl logs -n monitoring -l app=node-exporter --tail=20

# Test metrics endpoint
kubectl port-forward -n monitoring svc/node-exporter 9100:9100
curl -s http://localhost:9100/metrics | grep node_cpu_seconds_total | head -5

# Verify Prometheus is scraping node-exporter
kubectl port-forward -n monitoring svc/prometheus 9090:9090
# Then check Status → Targets for node-exporter
```

**Pod not running on a node**: Check DaemonSet tolerations. Node Exporter should run on all nodes including the control plane. Because it uses `hostPort: 9100`, a pod stays Pending if something else on the node already binds port 9100.

**Target down / scrape timeout**: The scrape goes to `<node-ip>:9100`. Check the node firewall allows it: `ssh <node> sudo ufw status | grep 9100` (added by `setup_os`; re-run `setup-clusters.py` on nodes provisioned before this rule existed).

**`node_network_*` only shows `eth0`/veth**: the pod is not using the host network namespace — verify `kubectl get ds node-exporter -n monitoring -o jsonpath='{.spec.template.spec.hostNetwork}'` prints `true`.

**Filesystem metrics showing internal mounts**: Docker and kubelet paths are excluded via `--collector.filesystem.mount-points-exclude`. If you see unexpected mounts, add them to the ignore pattern.

**Metrics missing in Prometheus**: Verify the Service has `prometheus.io/scrape: "true"` annotation and the EndpointSlice discovery job is configured.

## Links

- [Node Exporter Documentation](https://prometheus.io/docs/guides/node-exporter/)
- [Node Exporter GitHub](https://github.com/prometheus/node_exporter)
- [Available Collectors](https://github.com/prometheus/node_exporter#collectors)
