# Migration runs

Times are seconds after the ConfigMap edit and `kubectl rollout restart ds/kube-proxy`. Two probes ran through one ClusterIP from 20 s before to 280 s after: `hold` is one keep-alive connection with a request 200 ms after the previous one finished (5 s timeout), `fresh` a new connection 200 ms after the previous attempt finished (1 s dial timeout). `first sync done` is the new worker kube-proxy's `kubeproxy_sync_proxy_rules_last_timestamp_seconds` the first time it was set.

## ipvs -> nftables -> ipvs, 10,000 Services

| Step | Mode after | Rollout s | New kube-proxy started s | First sync done s | New connections failing | Held connection | Held connection errors |
| --- | --- | ---: | ---: | ---: | --- | --- | --- |
| restart-ipvs | ipvs | 3.8 | 3.02 | 8.99 | none | survived | - |
| switch | nftables | 3.0 | 2.21 | 116.49 | 3.4 to 137.7 s (105 failed) | broke, 2 connections | i/o timeout, network is unreachable |
| restart-nftables | nftables | 7.0 | 6.07 | 182.61 | none | survived | - |
| rollback | ipvs | 3.1 | 2.31 | 65.28 | 3.3 to 5.7 s (3 failed) | survived | - |

| Check | before | after restart-ipvs | after switch | after restart-nftables | after rollback |
| --- | --- | --- | --- | --- | --- |
| affinity_clientip_distinct_backends | 1 | 1 | 1 | 1 | 1 |
| affinity_errors | 0 | 0 | 0 | 0 | 0 |
| no_affinity_distinct_backends | 3 | 3 | 3 | 3 | 3 |
| no_affinity_errors | 0 | 0 | 0 | 0 | 0 |
| nodeport_local_worker | 200 | 200 | 200 | 200 | 200 |
| nodeport_local_controlplane | 000 | 000 | 000 | 000 | 000 |
| nodeport_cluster_worker | 200 | 200 | 200 | 200 | 200 |
| nodeport_cluster_controlplane | 200 | 200 | 200 | 200 | 200 |
| nodeport_cluster_localhost_in_worker | 000 | 000 | 000 | 000 | 000 |
| iptables_kube_rules | 34 | 34 | 3 | 3 | 34 |
| nft_rules | None | None | 10046 | 10046 | None |
| ipvs_virtual_servers | 10012 | 10012 | 0 | 0 | 10012 |
| ipset_entries | 20027 | 20027 | 0 | 0 | 20027 |
| kube_ipvs0_addresses | 10006 | 10006 | 0 | 0 | 10006 |
| kube_ipvs0_link | True | True | False | False | True |
| ipsets left | 34 | 34 | 17 | 17 | 34 |

Gate test (`KubeProxyIPVS: false`, mode ipvs): kube-proxy exit code 1, 3 restarts in 45 s. An existing Service while it was crash-looping: 20 of 20 requests answered, by 3 backends.

## iptables -> nftables -> iptables, 10,000 Services

| Step | Mode after | Rollout s | New kube-proxy started s | First sync done s | New connections failing | Held connection | Held connection errors |
| --- | --- | ---: | ---: | ---: | --- | --- | --- |
| restart-iptables | iptables | 3.6 | 2.79 | 501.32 | none | survived | - |
| switch | nftables | 2.7 | 1.87 | 267.65 | 5.6 to 266.9 s (226 failed) | survived | - |
| restart-nftables | nftables | 4.6 | 3.66 | 189.21 | none | survived | - |
| rollback | iptables | 2.8 | 0.86 | 509.13 | 2.0 to 280.1 s (240 failed) (still failing when the probe stopped) | survived | - |

| Check | before | after restart-iptables | after switch | after restart-nftables | after rollback |
| --- | --- | --- | --- | --- | --- |
| affinity_clientip_distinct_backends | 1 | 1 | 1 | 1 | 1 |
| affinity_errors | 0 | 0 | 0 | 0 | 0 |
| no_affinity_distinct_backends | 3 | 3 | 3 | 3 | 3 |
| no_affinity_errors | 0 | 0 | 0 | 0 | 0 |
| nodeport_local_worker | 200 | 200 | 200 | 200 | 200 |
| nodeport_local_controlplane | 000 | 000 | 000 | 000 | 000 |
| nodeport_cluster_worker | 200 | 200 | 200 | 200 | 200 |
| nodeport_cluster_controlplane | 200 | 200 | 200 | 200 | 200 |
| nodeport_cluster_localhost_in_worker | 200 | 200 | 000 | 000 | 200 |
| iptables_kube_rules | 110112 | 110112 | 3 | 3 | 110112 |
| nft_rules | None | None | 10046 | 10046 | None |
| ipvs_virtual_servers | 0 | 0 | 0 | 0 | 0 |
| ipset_entries | 0 | 0 | 0 | 0 | 0 |
| kube_ipvs0_addresses | 0 | 0 | 0 | 0 | 0 |
| kube_ipvs0_link | False | False | False | False | False |
| ipsets left | 0 | 0 | 0 | 0 | 0 |

