# DCGM Exporter

## What It Does

NVIDIA DCGM (Data Center GPU Manager) Exporter collects GPU hardware metrics and exposes them in Prometheus format. It provides real-time visibility into GPU utilization, temperature, power draw, memory usage, clock speeds, and PCIe throughput.

## Why It's Here

When `ENABLE_CUDA=true`, GPUs are passed through to worker VMs for compute workloads (with `ENABLE_CUDA=false`, `bootstrap_applications` excludes `dcgm-exporter.yaml` from the platform tier, so the exporter is not deployed). Without DCGM Exporter, you'd have no visibility into whether the GPU is being used efficiently, overheating, or experiencing errors. This is the only way to get GPU metrics into the Prometheus/Grafana stack.

## How It's Configured

**Deployment**: DaemonSet (`nvcr.io/nvidia/k8s/dcgm-exporter:4.10.0`) that runs only on nodes with:
- `nodeSelector: compute: cuda` — targets GPU nodes
- `runtimeClassName: nvidia` — required for GPU library injection
- `NVIDIA_VISIBLE_DEVICES=all` — the nvidia runtime exposes every GPU to the container, so DCGM can read metrics **without** requesting `nvidia.com/gpu`. A GPU request would take the node's only GPU away from real workloads (no time-slicing is configured)

**Security context**: Runs as root with `privileged: true` and `SYS_ADMIN` capability (required for direct GPU access via NVML).

**Metrics endpoint**: Port 9400, discovered by Prometheus via service annotations:
```yaml
prometheus.io/scrape: "true"
prometheus.io/port: "9400"
```

**Collectors**: no `DCGM_EXPORTER_COLLECTORS` override — the image's built-in config uses `default-counters.csv` (the `dcp-metrics-included.csv` override used before is deprecated since 4.9.0).

**Key metrics exposed** (names and units since dcgm-exporter 4.9.0):

| Metric | Unit | Replaces |
|--------|------|----------|
| `DCGM_FI_DEV_GPU_TEMP_CELSIUS` | °C | `DCGM_FI_DEV_GPU_TEMP` |
| `DCGM_FI_DEV_GPU_UTIL_RATIO` | ratio 0–1 | `DCGM_FI_DEV_GPU_UTIL` (%) |
| `DCGM_FI_DEV_FB_USED_BYTES` / `DCGM_FI_DEV_FB_FREE_BYTES` | bytes | `DCGM_FI_DEV_FB_USED` / `_FREE` (MiB) |
| `DCGM_FI_DEV_SM_CLOCK_HERTZ` / `DCGM_FI_DEV_MEMORY_CLOCK_HERTZ` | Hz | `DCGM_FI_DEV_SM_CLOCK` / `DCGM_FI_DEV_MEM_CLOCK` (MHz) |
| `DCGM_FI_DEV_BOARD_POWER_WATTS` | W | `DCGM_FI_DEV_POWER_USAGE` |

The host label is now `hostname` (was `Hostname`, since 4.6). The NVIDIA GPU dashboard (utilization panels use `percentunit` with 0–1 thresholds, memory in bytes, clocks without the old `* 1000000`) and the Thanos Ruler `GPUHighTemperature` rule were updated with the 4.10.0 bump. **Not live-tested**: the test cluster runs without a GPU (`ENABLE_CUDA=false`).

**Metric deduplication**: Prometheus scrapes only the Service endpoint (not pod annotations) to prevent duplicate time series. Grafana dashboards aggregate by hardware labels `max() by (gpu, hostname)`.

## Prerequisites

- `ENABLE_CUDA=true` in `.env`
- NVIDIA drivers installed on node (handled by `setup_os` role)
- Kubernetes RuntimeClass `nvidia` exists (handled by `bootstrap_nvidia_device_plugin` role)

## Integration Points

| Component | Relationship |
|-----------|-------------|
| [Prometheus](prometheus.md) | Scrapes `/metrics` on port 9400 via service discovery |
| [Grafana](grafana.md) | NVIDIA GPU Dashboard visualizes DCGM metrics |
| [Alertmanager](alertmanager.md) | `GPUHighTemperature` alert fires on `DCGM_FI_DEV_GPU_TEMP > 60` |
| [Harbor](../infrastructure/harbor.md) | Container images pulled through Harbor proxy cache (`harbor.k8s.local`) |

## Troubleshooting

```bash
# Check DaemonSet and pod status
kubectl get ds -n monitoring dcgm-exporter
kubectl get pods -n monitoring -l app=dcgm-exporter -o wide
kubectl logs -n monitoring -l app=dcgm-exporter --tail=30

# Verify pod is on a GPU node
kubectl describe pod -n monitoring -l app=dcgm-exporter | grep -E 'Node:|nvidia.com/gpu'

# Test metrics endpoint directly
kubectl port-forward -n monitoring svc/dcgm-exporter 9400:9400
curl -s http://localhost:9400/metrics | head -20

# Check if Prometheus is scraping it
kubectl port-forward -n monitoring svc/prometheus 9090:9090
# Then check Status → Targets for dcgm-exporter
```

**Pod not scheduled**: The DaemonSet requires `nodeSelector: compute: cuda` and `runtimeClassName: nvidia` (the RuntimeClass is created by `bootstrap_nvidia_device_plugin`). It does not request `nvidia.com/gpu`, so it does not wait for — or consume — a device-plugin GPU.

**No GPU metrics / "no NVIDIA devices"**: Check the container sees the GPU through the runtime: `kubectl exec -n monitoring <pod> -- env | grep NVIDIA_VISIBLE_DEVICES` should print `all`, and the pod must use `runtimeClassName: nvidia`.

**Pod CrashLoopBackOff**: Usually means the GPU isn't accessible. Verify `nvidia-smi` works on the node. Since 4.9.0, `DCGM_EXPORTER_KUBERNETES=true` means *required*: the exporter exits if it cannot reach the kubelet pod-resources socket (`/var/lib/kubelet/pod-resources`, mounted by the DaemonSet). See [GPU Support — Troubleshooting](../../infrastructure/gpu-support.md#troubleshooting).

**Metrics show in Prometheus but duplicated in Grafana**: Only the Service endpoint should be scraped (not pod annotations). Dashboard queries should use `max() by (gpu, hostname)` aggregation.

## Links

- [DCGM Exporter Documentation](https://docs.nvidia.com/datacenter/cloud-native/gpu-telemetry/latest/dcgm-exporter.html)
- [DCGM Metrics Reference](https://docs.nvidia.com/datacenter/dcgm/latest/dcgm-api/dcgm-api-field-ids.html)
- [NVIDIA Container Toolkit](https://docs.nvidia.com/datacenter/cloud-native/container-toolkit/latest/overview.html)
