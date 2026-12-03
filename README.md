# kube-proxy-ipvs-to-nftables

```bash
# from a workstation with doctl (one 8 vCPU / 16 GB droplet, about $0.14 an hour while it exists)
SSH_KEY_ID=<your DigitalOcean key id> REGION=ams3 infra/00-provision.sh   # tag k8s-ipvs, SSH from your IP only
infra/05-setup.sh <droplet-ip>                                           # docker, kind v0.33.0, kubectl, ipvsadm, ipset, the probe image
# on the droplet, as root, in /root/kpm
nohup scripts/25-run-all.sh > results/run-all.log 2>&1 &                 # about 2 hours
nohup scripts/26-run-migrations.sh > results/migrations.log 2>&1 &       # about 1 hour, after the first one
for m in ipvs nftables iptables; do scripts/50-captures.sh $m; done
# anywhere with Python 3, after copying results/ back
scripts/30-summarize.py results/raw > results/summary.md
scripts/35-migrate-summary.py results/migrate-ipvs results/migrate-iptables > results/migrate-summary.md
infra/90-destroy.sh
```

kube-proxy's `ipvs` mode is disabled by default in Kubernetes 1.40 and removed in 1.43 (SIG Network's post of 16 November 2026). Disabled by default means the `KubeProxyIPVS` feature gate turns off and kube-proxy refuses to start in `ipvs` mode unless you turn it back on; in 1.43 the code is deleted ([KEP-5495](https://github.com/kubernetes/enhancements/tree/master/keps/sig-network/5495-deprecate-ipvs-mode-in-kube-proxy)). This repo measures the three Linux proxy modes side by side at 1,000, 5,000 and 10,000 Services, then switches a running cluster from `ipvs` to `nftables` and back, and rehearses the 1.40 behaviour on 1.37.

The claim and what would prove it wrong are in [CLAIM.md](CLAIM.md), written before the first run.

## What each script does

| Script | Where | What it records |
| --- | --- | --- |
| `infra/00-provision.sh` | workstation | One droplet tagged `k8s-ipvs` and a firewall that allows SSH from your IP only. |
| `infra/05-setup.sh` | workstation | Copies the repo, installs docker, kind, kubectl and the inspection tools, loads the IPVS and nftables kernel modules, raises `nf_conntrack_max`, builds `probe:local`. |
| `infra/sync.sh` | workstation | Copies local changes to the droplet and rebuilds the probe image. |
| `scripts/10-cluster.sh <mode> <dir>` | droplet | A fresh 2-node kind cluster (Kubernetes 1.37.0) with kube-proxy in that mode; 10 backend pods and 3 client pods on the worker. Saves versions, the kube-proxy ConfigMap, its effective config (`/configz`) and its startup log. |
| `scripts/20-run-scale.py` | droplet | One mode, one round. Grows the cluster to 1k, 5k and 10k Services (3 endpoints each, hand-written EndpointSlices pointing at the real backend pods) and at each size records: rule counts, kube-proxy CPU idle and under 20 EndpointSlice updates per second, the time from an API write until a ClusterIP answers (endpoints added to an existing Service, and a brand-new Service), 3,000 TCP handshakes to random ClusterIPs and 3,000 to pod IPs, and 15 s of new-connection HTTP requests. Every step file carries a hash of the code. `results/raw/<mode>-r<n>/step-*.json` |
| `scripts/25-run-all.sh` | droplet | Two rounds of every mode, order reversed in round 2, a new cluster per run. About 2 hours. |
| `scripts/26-run-migrations.sh` | droplet | The two migration runs (`ipvs` and `iptables` to `nftables` and back) at 10,000 Services, each on a fresh cluster. About an hour. |
| `scripts/30-summarize.py` | anywhere | The tables. Refuses mixed code stamps, missing steps, or a run whose ConfigMap does not match its mode. Counts every error. `results/summary.{md,json}` |
| `scripts/40-migrate.py` | droplet | With 10,000 Services: behaviour checks (session affinity, NodePort with `externalTrafficPolicy` Local and Cluster, NodePort on 127.0.0.1), what each mode leaves on the node, then four kube-proxy restarts with a keep-alive connection and a new-connection loop running through a ClusterIP: a plain restart (the control), the switch the upstream post describes (edit the ConfigMap, restart kube-proxy), a plain restart in the new mode, and the rollback. After each: the time of the new kube-proxy's first completed sync (from its metrics) and the same checks again. Then, and with `--gate-test` kube-proxy in `ipvs` mode with `KubeProxyIPVS: false`. `results/migrate-*/` |
| `scripts/35-migrate-summary.py` | anywhere | Tables from the migration runs. `results/migrate-summary.md` |
| `scripts/50-captures.sh <mode>` | droplet | The command outputs quoted in the post, on a 200-Service cluster, and the conntrack clash check. `results/captures/` |
| `tools/probe` | in the pods | One Go binary: the backend HTTP server and every client test. |

## Results

Post: [Kubernetes 1.40 Disables IPVS by Default: iptables vs IPVS vs nftables at up to 10,000 Services, Measured](https://devops-daily.com/posts/kube-proxy-ipvs-removal-1-40-iptables-vs-ipvs-vs-nftables). Full tables: [scale runs](results/summary.md), [migration runs](results/migrate-summary.md).

Setup: one DigitalOcean droplet, 8 vCPU / 16 GB (shared vCPU), Ubuntu 24.04, kernel 6.8.0-149; kind v0.33.0 with `kindest/node:v1.37.0`, one control-plane node and one worker; kube-proxy defaults from kind/kubeadm. Two rounds per mode, mode order reversed in round 2, a fresh cluster per run. Medians pool both rounds.

| At 10,000 Services | iptables | ipvs | nftables |
| --- | ---: | ---: | ---: |
| TCP handshake to a ClusterIP, p50 | 453 us | 279 us | 184 us |
| TCP handshake straight to a pod IP, p50 | 662 us | 235 us | 171 us |
| Endpoints added to a Service until the ClusterIP answers, p50 | 3,360 ms | 2,727 ms | 517 ms |
| Same, during 20 EndpointSlice updates/s | 5,588 ms | 2,580 ms | 1,124 ms |
| kube-proxy container CPU during that churn | 0.80 to 0.84 cores | 1.32 to 1.34 cores | 0.48 to 0.51 cores |
| kube-proxy CPU with nothing changing | under 0.01 cores | 0.13 to 0.16 cores | 0 |
| Rules on the node | 110,722 iptables rules | 10,064 IPVS services, 30,187 real servers, 20,136 ipset entries | 10,089 nft rules, 20,143 set/map elements |

Migration at 10,000 Services (seconds after the ConfigMap edit and `kubectl rollout restart ds/kube-proxy`; `rollout status` reported success after 3 to 7 s every time):

| Step | First sync of the new kube-proxy done | New connections through a ClusterIP | Keep-alive connection |
| --- | ---: | --- | --- |
| ipvs, plain restart | 9 s | no failures | survived |
| ipvs to nftables | 116 s | failed from 3 s to 116 s (7 more refused up to 138 s) | broke |
| nftables, plain restart | 183 s | no failures | survived |
| nftables back to ipvs | 65 s | failed from 3.3 to 5.7 s | survived |
| iptables, plain restart | 501 s | no failures | survived |
| iptables to nftables | 268 s | failed from 6 s to 267 s | survived |
| nftables, plain restart | 189 s | no failures | survived |
| nftables back to iptables | 509 s | failed from 2 s until the probe stopped at 280 s | survived |

On 1.37, ipvs mode with `KubeProxyIPVS: false` (what 1.40 does by default): kube-proxy exits with `Invalid value: "ipvs": must be iptables, nftables or blank`, and existing Services keep working from the state left in the kernel.

What we could not conclude: tail latency (p99 moved up to 5x between rounds on this shared-vCPU host), anything about real multi-node clusters, other Kubernetes or kernel versions, or tuned `minSyncPeriod` values. See the post.

## Code stamps

The scale results (`results/raw`) carry code stamp `a61795583b712db4`, a hash of `scripts/20-run-scale.py`, `scripts/lib/*.py` and `tools/probe/main.go` as committed. `results/discarded-v1` and `results/discarded-v1-migrate` are runs we threw away, with the reason in each README.

## License

MIT
