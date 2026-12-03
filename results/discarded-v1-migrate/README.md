# Discarded: first migration runs (2026-12-03, 16:55 to 17:20 UTC)

`ipvs -> nftables -> ipvs` and `iptables -> nftables -> iptables` at 10,000 Services, run
by the first version of `scripts/40-migrate.py`. Kept as evidence, not used in the post.

Why they were discarded:

- The behaviour checks ran 20 s after the 10,000 Services were created. In ipvs mode the
  control-plane node's kube-proxy had not caught up yet, so NodePort on the control-plane
  node answered `000` before the switch and `200` after it: a timing artefact, not a
  difference between modes. The rerun waits until both kube-proxies report nothing
  pending and a sync newer than the last queued change.
- The probes ran for 100 s after the switch. In three of the four switches new connections
  were still failing when they stopped (last error at 99 to 100 s), so the length of the
  outage was cut off. The rerun probes for 280 s and also reads the time of the new
  kube-proxy's first completed sync from its metrics.
- The log capture picked whichever kube-proxy pod came first in the list, which was
  sometimes the old, terminating one (`migrate-iptables/switch-kube-proxy.log` is empty).
- There was no control: a plain restart in the same mode. The rerun restarts kube-proxy
  in place before and after the switch, so a mode switch can be compared with a restart.

What they already showed, and the rerun checks: with 10,000 Services, switching an
ipvs or iptables node to nftables broke new connections through a ClusterIP for at
least 95 s; the held connection broke on the ipvs switch and survived the iptables one.
