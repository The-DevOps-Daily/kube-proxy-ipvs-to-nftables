# Claim

Written on 2026-12-03, before the first run.

## Context

SIG Network's blog post of 2026-11-16 says the kube-proxy `ipvs` backend is to be
removed in Kubernetes 1.40. KEP-5495 gives the mechanics: in 1.40 the `KubeProxyIPVS`
feature gate defaults to `false` and kube-proxy in `ipvs` mode exits at startup unless
you turn the gate back on; in 1.43 the gate is locked and the code is deleted.

## What the reader should believe afterwards

1. On the same node, kube-proxy's `nftables` mode is at least as good as `ipvs` at
   1k, 5k and 10k Services: new-connection latency within 10% of `ipvs`, and a new
   Service reachable at least as fast.
2. `iptables` mode is the one that degrades with Service count: its new-connection
   latency and its kube-proxy CPU under endpoint churn grow with the number of
   Services, and at 10k Services it is measurably slower than both.
3. Switching a running cluster from `ipvs` to `nftables` is a ConfigMap change and a
   kube-proxy restart, but it is not invisible: we expect established connections
   through a ClusterIP to break during the switch, and some behaviour to change
   (NodePort on 127.0.0.1).
4. You can rehearse 1.40 today on 1.37 by setting `KubeProxyIPVS: false`.

## What would prove it wrong

- nftables p50 or p99 connect latency more than 10% above ipvs at any scale, or
  nftables programming latency (time from creating a Service until its ClusterIP
  answers) above ipvs at any scale. Then claim 1 is wrong and the post says so.
- iptables within 10% of nftables on connect latency at 10k Services. Then claim 2 is
  wrong for the data plane at this scale.
- Established connections surviving the ipvs to nftables switch with no errors. Then
  the "plan a drain" advice in claim 3 is wrong.
- kube-proxy on 1.37 ignoring `KubeProxyIPVS: false`. Then claim 4 is wrong.

## Predictions we are unsure about

- ipvs programming latency under endpoint churn: the blog says ipvs is slower than
  iptables for large batches of changes because the IPVS API has no batch updates.
  We may or may not see this at 10k Services.
- Whether kube-proxy in nftables mode cleans up the ipvs leftovers (the `kube-ipvs0`
  dummy interface with every ClusterIP on it, IPVS virtual servers, ipsets) by itself.
- Whether rolling back from nftables to ipvs works without a node reboot.

## Limits we know about before starting

- kind runs every node as a container on one host kernel. The proxy rules are real
  (each node has its own network namespace), but there is one host, one kernel, and
  no physical network between nodes.
- Endpoints are hand-written EndpointSlices that point at a pool of real backend
  pods, so 10k Services do not need 10k pods. kube-proxy does not tell the difference.
- One droplet size, one kernel, one Kubernetes version.
