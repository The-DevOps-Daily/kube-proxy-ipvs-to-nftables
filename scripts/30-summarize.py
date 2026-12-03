#!/usr/bin/env python3
"""Tables from results/raw/<mode>-r<n>/step-*.json.

  scripts/30-summarize.py results/raw > results/summary.md   (also writes results/summary.json)

Refuses a batch with mixed code stamps, a missing step, or a run directory whose
kube-proxy ConfigMap does not match its mode. Errors are counted and printed, never
dropped: rate errors, failed program trials, failed churn patches.
"""
import json
import pathlib
import re
import statistics
import sys

MODES = ["iptables", "ipvs", "nftables"]
STEPS = [1000, 5000, 10000]


def pct(xs, p):
    xs = sorted(xs)
    if not xs:
        return None
    k = (len(xs) - 1) * p / 100
    f = int(k)
    c = min(f + 1, len(xs) - 1)
    return xs[f] + (xs[c] - xs[f]) * (k - f)


def mval(snap, name):
    """Sum of every series of a metric (labels ignored), from a snapshot."""
    return sum(v for k, v in snap["m"].items() if k == name or k.startswith(name + "{"))


def hist_delta(a, b, base, family="IPv4"):
    """Bucket deltas of a histogram between two snapshots -> [(le, count)] sorted by le.
    Only the given IP family: kube-proxy runs one proxier per family and the workload is IPv4."""
    out = {}
    for k, v in b["m"].items():
        if not k.startswith(base + "_bucket") or f'ip_family="{family}"' not in k:
            continue
        le = re.search(r'le="([^"]+)"', k).group(1)
        le = float("inf") if le == "+Inf" else float(le)
        out[le] = out.get(le, 0) + v - a["m"].get(k, 0)
    return sorted(out.items())


def hist_quantile(buckets, q):
    if not buckets or buckets[-1][1] <= 0:
        return None
    total = buckets[-1][1]
    rank = q * total
    prev_le, prev_c = 0.0, 0.0
    for le, c in buckets:
        if c >= rank:
            if le == float("inf"):
                return prev_le
            return prev_le + (le - prev_le) * ((rank - prev_c) / (c - prev_c) if c > prev_c else 0)
        prev_le, prev_c = le, c
    return prev_le


def cg_seconds(a, b):
    """CPU seconds of the whole kube-proxy container (kube-proxy plus the iptables-restore,
    nft and ipset processes it runs) between two snapshots."""
    if a["cg"]["pid"] != b["cg"]["pid"]:
        sys.exit("kube-proxy restarted between two snapshots")
    d = (b["cg"]["usage_usec"] - a["cg"]["usage_usec"]) / 1e6
    if d < 0:
        sys.exit("cgroup CPU went backwards")
    return d


def proc_seconds(a, b):
    """CPU seconds of the kube-proxy process alone, from its own /metrics."""
    return mval(b, "process_cpu_seconds_total") - mval(a, "process_cpu_seconds_total")


def cpu_cores(a, b):
    return cg_seconds(a, b) / ((b["t_ns"] - a["t_ns"]) / 1e9)


def load(raw):
    runs = {}
    stamps = set()
    for d in sorted(pathlib.Path(raw).glob("*-r[0-9]*")):
        m = re.match(r"(iptables|ipvs|nftables)-r(\d+)$", d.name)
        if not m or m.group(2) == "0":
            continue  # smoke runs are r0
        mode, rnd = m.group(1), int(m.group(2))
        conf = (d / "kube-proxy-config.yaml").read_text()
        if not re.search(rf"^mode: {mode}$", conf, re.M):
            sys.exit(f"{d}: kube-proxy-config.yaml is not mode {mode}")
        steps = {}
        for n in STEPS:
            f = d / f"step-{n:05d}.json"
            if not f.exists():
                sys.exit(f"{d}: missing {f.name}: incomplete run")
            rec = json.loads(f.read_text())
            if rec["mode"] != mode or rec["round"] != rnd:
                sys.exit(f"{f}: mode/round mismatch")
            stamps.add(rec["stamp"])
            steps[n] = rec
        runs[(mode, rnd)] = steps
    if len(stamps) != 1:
        sys.exit(f"expected one code stamp, found {sorted(stamps)}")
    return runs, stamps.pop()


def main():
    raw = sys.argv[1] if len(sys.argv) > 1 else "results/raw"
    runs, stamp = load(raw)
    rounds = sorted({r for _, r in runs})
    summary = {"stamp": stamp, "rounds": rounds, "rows": []}
    for mode in MODES:
        for n in STEPS:
            recs = [runs[(mode, r)][n] for r in rounds if (mode, r) in runs]
            if not recs:
                continue
            row = {"mode": mode, "services": n, "rounds": len(recs)}
            ci = [s for r in recs for s in r["connect_clusterip"]["samples_us"]]
            pi = [s for r in recs for s in r["connect_podip"]["samples_us"]]
            row["connect_p50_us"] = pct(ci, 50)
            row["connect_p90_us"] = pct(ci, 90)
            row["connect_p99_us"] = pct(ci, 99)
            row["connect_p50_us_per_round"] = [pct(r["connect_clusterip"]["samples_us"], 50) for r in recs]
            row["podip_p50_us"] = pct(pi, 50)
            row["podip_p99_us"] = pct(pi, 99)
            row["connect_errors"] = sum(r["connect_clusterip"]["errors"] for r in recs)
            row["rate_rps_per_round"] = [round(r["rate"]["rps"]) for r in recs]
            row["rate_errors"] = sum(r["rate"]["errors"] for r in recs)
            kinds = {}
            for r in recs:
                for k, v in (r["rate"].get("error_kinds") or {}).items():
                    kinds[k.strip()] = kinds.get(k.strip(), 0) + v
            row["rate_error_kinds"] = kinds
            prog = [t for r in recs for t in r["program"]]
            ok = [t["ms"] for t in prog if t["ok"]]
            row["program_trials"] = len(prog)
            row["program_failed"] = len(prog) - len(ok)
            row["program_p50_ms"] = pct(ok, 50)
            row["program_p90_ms"] = pct(ok, 90)
            row["program_max_ms"] = max(ok) if ok else None
            row["program_api_p50_ms"] = pct([t["api_ms"] for t in prog if t["ok"]], 50)
            nprog = [t for r in recs for t in r["program_new_service"]]
            nok = [t["ms"] for t in nprog if t["ok"]]
            row["newsvc_trials"] = len(nprog)
            row["newsvc_failed"] = len(nprog) - len(nok)
            row["newsvc_p50_ms"] = pct(nok, 50)
            row["newsvc_max_ms"] = max(nok) if nok else None
            cprog = [t for r in recs for t in r["churn"]["program"]]
            cok = [t["ms"] for t in cprog if t["ok"]]
            row["churn_program_trials"] = len(cprog)
            row["churn_program_failed"] = len(cprog) - len(cok)
            row["churn_program_p50_ms"] = pct(cok, 50)
            row["churn_program_max_ms"] = max(cok) if cok else None
            row["sentinel_ms_per_round"] = [r["bulk"]["sentinel"].get("ms") for r in recs]
            row["bulk_api_seconds_per_round"] = [round(r["bulk"]["api_seconds"], 1) for r in recs]
            row["bulk_cpu_seconds_per_round"] = [round(cg_seconds(r["bulk"]["before"], r["bulk"]["after"]), 2) for r in recs]
            row["churn_process_share_per_round"] = [
                round(proc_seconds(r["churn"]["before"], r["churn"]["after"]) / max(cg_seconds(r["churn"]["before"], r["churn"]["after"]), 1e-9), 2)
                for r in recs]
            row["container_mib_per_round"] = [round(r["idle"]["after"]["cg"]["memory_current"] / 2**20) for r in recs]
            row["idle_millicores_per_round"] = [round(1000 * cpu_cores(r["idle"]["before"], r["idle"]["after"]), 1) for r in recs]
            row["rss_mib_per_round"] = [round(mval(r["idle"]["after"], "process_resident_memory_bytes") / 2**20) for r in recs]
            row["churn_patches"] = sum(r["churn"]["patches"] for r in recs)
            row["churn_patch_errors"] = sum(len(r["churn"]["errors"]) for r in recs)
            row["churn_millicores_per_round"] = [round(1000 * cpu_cores(r["churn"]["before"], r["churn"]["after"])) for r in recs]
            syncs, p50s, p95s = [], [], []
            for r in recs:
                b = hist_delta(r["churn"]["before"], r["churn"]["after"], "kubeproxy_sync_proxy_rules_duration_seconds")
                syncs.append(round(b[-1][1]) if b else 0)
                p50s.append(hist_quantile(b, 0.5))
                p95s.append(hist_quantile(b, 0.95))
            row["churn_syncs_per_round"] = syncs
            row["churn_seconds_per_round"] = [round(r["churn"]["seconds"], 1) for r in recs]
            row["churn_syncs_per_min_per_round"] = [round(60 * sy / r["churn"]["seconds"]) for sy, r in zip(syncs, recs)]
            row["churn_patches_per_s_per_round"] = [round(r["churn"]["patches"] / r["churn"]["seconds"], 1) for r in recs]
            # The endpoints trial assumes the empty Service was programmed before the endpoints were added.
            # An early dial refused by the no-endpoints REJECT rule shows it was (ICMP rate limiting keeps that
            # count small). A refusal is a sign it was; none suggests, but does not prove, that it was not.
            row["program_precondition_seen"] = sum(1 for r in recs for t in r["program"] if t["ok"] and t["refused"] > 0)
            row["churn_sync_p50_ms_per_round"] = [round(1000 * x, 1) if x is not None else None for x in p50s]
            row["churn_sync_p95_ms_per_round"] = [round(1000 * x, 1) if x is not None else None for x in p95s]
            row["rules"] = recs[0]["rules"]
            row["rules_per_round_equal"] = all(r["rules"] == recs[0]["rules"] for r in recs)
            summary["rows"].append(row)

    pathlib.Path(raw).parent.joinpath("summary.json").write_text(json.dumps(summary, indent=1))

    def f(x, nd=0):
        if x is None:
            return "-"
        if isinstance(x, list):
            return " / ".join(f(v, nd) for v in x)
        return f"{x:,.{nd}f}"

    print(f"# Summary\n\nCode stamp `{stamp}`, rounds {rounds}. Percentiles pool every round's samples; "
          "`a / b` columns are round 1 / round 2.\n")
    print("## Data plane: new TCP connection to a random ClusterIP (3,000 per round)\n")
    print("| Mode | Services | p50 us | p90 us | p99 us | p50 per round | pod IP p50 / p99 us | errors | HTTP req/s, 16 workers (per round) | rate errors |")
    print("| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |")
    for r in summary["rows"]:
        print(f"| {r['mode']} | {r['services']:,} | {f(r['connect_p50_us'])} | {f(r['connect_p90_us'])} | {f(r['connect_p99_us'])} | "
              f"{f(r['connect_p50_us_per_round'])} | {f(r['podip_p50_us'])} / {f(r['podip_p99_us'])} | {r['connect_errors']} | "
              f"{f(r['rate_rps_per_round'])} | {r['rate_errors']} |")
    for r in summary["rows"]:
        if r["rate_error_kinds"]:
            print(f"\nRate errors, {r['mode']} at {r['services']:,}: {r['rate_error_kinds']}")
    print("\n## Control plane: time from the API write until the ClusterIP answers\n")
    print("Endpoints = an existing Service gets its 3 endpoints (one change). New Service = EndpointSlice then Service "
          "(two changes). Sentinel = a new Service created right after the bulk add.\n")
    print("\"trials with a refused dial\" counts the endpoints trials in which a dial was refused by the "
          "no-endpoints rule, a sign (not proof) that the empty Service was programmed before its endpoints were added.\n")
    print("| Mode | Services | endpoints idle: p50 ms | p90 ms | max ms | failed | trials with a refused dial | endpoints during churn: p50 ms | max ms | failed | new Service p50 ms | max ms | failed | sentinel ms | API write p50 ms |")
    print("| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |")
    for r in summary["rows"]:
        print(f"| {r['mode']} | {r['services']:,} | {f(r['program_p50_ms'])} | {f(r['program_p90_ms'])} | {f(r['program_max_ms'])} | "
              f"{r['program_failed']}/{r['program_trials']} | {r['program_precondition_seen']}/{r['program_trials']} | {f(r['churn_program_p50_ms'])} | {f(r['churn_program_max_ms'])} | "
              f"{r['churn_program_failed']}/{r['churn_program_trials']} | {f(r['newsvc_p50_ms'])} | {f(r['newsvc_max_ms'])} | "
              f"{r['newsvc_failed']}/{r['newsvc_trials']} | {f(r['sentinel_ms_per_round'])} | {f(r['program_api_p50_ms'], 1)} |")
    print("\n## kube-proxy cost\n")
    print("CPU is the whole kube-proxy container (cgroup `cpu.stat`), which includes the iptables-restore, nft and ipset "
          "processes kube-proxy runs. \"process share\" is how much of the churn CPU kube-proxy's own `process_cpu_seconds_total` saw.\n")
    print("Churn windows ran 60 to 70 s (the last programming trial could overrun 60 s); sync counts are per minute and "
          "the sync histogram is the IPv4 proxier's only.\n")
    print("| Mode | Services | idle millicores | RSS MiB | container MiB | churn millicores | churn window s | slice updates/s | process share | IPv4 syncs per minute | sync p50 ms | sync p95 ms | CPU s for bulk add | bulk API s | patch errors |")
    print("| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |")
    for r in summary["rows"]:
        print(f"| {r['mode']} | {r['services']:,} | {f(r['idle_millicores_per_round'])} | {f(r['rss_mib_per_round'])} | {f(r['container_mib_per_round'])} | "
              f"{f(r['churn_millicores_per_round'])} | {f(r['churn_seconds_per_round'], 1)} | {f(r['churn_patches_per_s_per_round'], 1)} | {f(r['churn_process_share_per_round'], 2)} | {f(r['churn_syncs_per_min_per_round'])} | {f(r['churn_sync_p50_ms_per_round'], 1)} | "
              f"{f(r['churn_sync_p95_ms_per_round'], 1)} | {f(r['bulk_cpu_seconds_per_round'], 1)} | {f(r['bulk_api_seconds_per_round'], 1)} | {r['churn_patch_errors']} |")
    print("\n## What kube-proxy wrote on the worker (round 1)\n")
    print("| Mode | Services | iptables rules | of them KUBE-* | nft rules | nft set/map elements | IPVS virtual servers | IPVS real servers | ipset entries | kube-ipvs0 addresses | same in every round |")
    print("| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | --- |")
    for r in summary["rows"]:
        x = r["rules"]
        print(f"| {r['mode']} | {r['services']:,} | {f(x['iptables_rules'])} | {f(x['iptables_kube_rules'])} | {f(x.get('nft_rules'))} | "
              f"{f(x.get('nft_set_map_elements'))} | {f(x['ipvs_virtual_servers'])} | {f(x['ipvs_real_servers'])} | {f(x['ipset_entries'])} | "
              f"{f(x['kube_ipvs0_addresses'])} | {'yes' if r['rules_per_round_equal'] else 'no'} |")


if __name__ == "__main__":
    main()
