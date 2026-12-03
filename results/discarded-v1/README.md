# Discarded: first full round (2026-12-03, 13:52 to 14:53 UTC)

Round 1 of every mode and the start of round 2 (`nftables-r2`, incomplete), code stamp
`e822dddefac42535`. Kept as evidence, not used in the post.

Why it was discarded: kube-proxy CPU came from its own `process_cpu_seconds_total`. That
metric counts the kube-proxy process only, not the helpers it execs for every sync:
`iptables-restore` (iptables and ipvs modes), `nft` (nftables mode) and `ipset` (ipvs mode).
In iptables mode at 10,000 Services it reported 117 millicores under churn while syncs
took 3.2 s each, back to back: most of the work was in `iptables-restore`, which the
metric did not see. The rerun reads the whole container's cgroup `cpu.stat` as well.

Everything else (latency, programming time, rule counts) was measured the same way as in
the rerun, so the two can be compared, but only the rerun is summarized.
