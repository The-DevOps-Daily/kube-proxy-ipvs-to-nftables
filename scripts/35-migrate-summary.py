#!/usr/bin/env python3
"""Tables from results/migrate-*/migrate.json.

  scripts/35-migrate-summary.py results/migrate-ipvs results/migrate-iptables > results/migrate-summary.md
"""
import json
import pathlib
import sys

PHASES = lambda r: [k for k in r if k.startswith(("restart-", "switch", "rollback")) and isinstance(r[k], dict)]  # noqa: E731


def window(p):
    if not p["errors"]:
        return "none"
    end = " (still failing when the probe stopped)" if p["last_error_s"] > 270 else ""
    return f"{p['first_error_s']:.1f} to {p['last_error_s']:.1f} s ({p['errors']} failed){end}"


def main():
    print("# Migration runs\n")
    print("Times are seconds after the ConfigMap edit and `kubectl rollout restart ds/kube-proxy`. "
          "Two probes ran through one ClusterIP from 20 s before to 280 s after: `hold` is one keep-alive "
          "connection with a request 200 ms after the previous one finished (5 s timeout), `fresh` a new connection 200 ms after the previous attempt finished "
          "(1 s dial timeout). `first sync done` is the new worker kube-proxy's "
          "`kubeproxy_sync_proxy_rules_last_timestamp_seconds` the first time it was set.\n")
    for d in sys.argv[1:]:
        r = json.loads((pathlib.Path(d) / "migrate.json").read_text())
        print(f"## {r['from']} -> {r['to']} -> {r['from']}, {r['services']:,} Services\n")
        print("| Step | Mode after | Rollout s | New kube-proxy started s | First sync done s | New connections failing | Held connection | Held connection errors |")
        print("| --- | --- | ---: | ---: | ---: | --- | --- | --- |")
        for k in PHASES(r):
            x = r[k]
            fs = x.get("first_sync") or {}
            h = x["hold"]
            held = "survived" if h["connections"] == 1 and not h["errors"] else f"broke, {h['connections']} connections"
            print(f"| {k} | {x['mode']} | {x['rollout_seconds']:.1f} | {fs.get('process_start_s', '-')} | {fs.get('first_sync_done_s', '-')} | "
                  f"{window(x['fresh'])} | {held} | {', '.join(h['error_kinds']) or '-'} |")
        print("\n| Check | before | " + " | ".join(f"after {k}" for k in PHASES(r)) + " |")
        print("| --- | --- | " + " | ".join("---" for _ in PHASES(r)) + " |")
        cols = [r["before"]] + [r[k]["after"] for k in PHASES(r)]
        for key in cols[0]["behaviour"]:
            print(f"| {key} | " + " | ".join(str(c["behaviour"][key]) for c in cols) + " |")
        for key in ("iptables_kube_rules", "nft_rules", "ipvs_virtual_servers", "ipset_entries", "kube_ipvs0_addresses", "kube_ipvs0_link"):
            print(f"| {key} | " + " | ".join(str(c["leftovers"].get(key)) for c in cols) + " |")
        print("| ipsets left | " + " | ".join(str(len(c["leftovers"]["ipsets"])) for c in cols) + " |")
        if "gate_off" in r:
            g = r["gate_off"]
            pod, states, restarts = g["pods"][0]
            term = (states[0] or {}).get("terminated", {})
            ex = g["existing_service_while_crashlooping"][0]
            print(f"\nGate test (`KubeProxyIPVS: false`, mode ipvs): kube-proxy exit code {term.get('exitCode')}, "
                  f"{restarts[0]} restarts in 45 s. An existing Service while it was crash-looping: "
                  f"{sum(ex['backends'].values())} of {sum(ex['backends'].values()) + ex['errors']} requests answered, "
                  f"by {ex['distinct']} backends.")
        print()


if __name__ == "__main__":
    main()
