#!/usr/bin/env python3
"""One mode, one round: grow the cluster to each Service count and measure.

Run on the droplet after scripts/10-cluster.sh <mode>, with `kubectl proxy` on :8001.

  scripts/20-run-scale.py --mode nftables --round 1 --out results/raw/nftables-r1

Per step (1000, 5000, 10000 Services, 3 endpoints each):
  bulk      create the new Services, then one sentinel Service; time until the sentinel answers
  rules     rule/object counts on the worker
  idle      kube-proxy CPU over 60 s with nothing changing
  program   15 x: give an existing Service its endpoints, time until its ClusterIP answers from
            the client pod; then 5 x the same for a brand-new Service
  connect   3000 TCP handshakes to random ClusterIPs, then 3000 to the backend pod IPs directly
            (from another client pod, see manifests/bench.yaml)
  rate      15 s of new-connection HTTP GETs to random ClusterIPs, 16 workers, a third client pod
  churn     60 s of 20 EndpointSlice updates per second, 10 program trials during it
"""
import argparse
import fcntl
import hashlib
import json
import os
import pathlib
import random
import subprocess
import sys
import threading
import time

sys.path.insert(0, str(pathlib.Path(__file__).parent / "lib"))
import kapi  # noqa: E402
import node  # noqa: E402

ROOT = pathlib.Path(__file__).resolve().parent.parent
STEPS = [1000, 5000, 10000]
EPS_PER_SVC = 3


def code_stamp():
    h = hashlib.sha256()
    for p in sorted([ROOT / "scripts/20-run-scale.py", ROOT / "tools/probe/main.go",
                     *(ROOT / "scripts/lib").glob("*.py")]):
        h.update(p.name.encode())
        h.update(p.read_bytes())
    return h.hexdigest()[:16]


def log(*a):
    print(time.strftime("%H:%M:%S"), *a, flush=True)


def program_trial(ip, name, backends, rng, kind="endpoints"):
    """Time from just before an API write until the first successful dial started
    (5 ms resolution), measured from the client pod.

    kind="endpoints": the Service exists with an empty EndpointSlice (created 2.5 s
      earlier); the write adds 3 endpoints. One change for kube-proxy: this is what a
      rollout or scale-up does.
    kind="service": the write creates the EndpointSlice and then the Service. Two
      changes ~30 ms apart, so kube-proxy's minSyncPeriod decides when the second
      one lands (as with a real new Service, whose slice follows it)."""
    picks = rng.sample(backends, EPS_PER_SVC)
    if kind == "endpoints":
        kapi.create_service(name, ip, [], node.WORKER)
        time.sleep(2.5)
    p = subprocess.Popen(["kubectl", "-n", "bench", "exec", "client", "--", "probe", "program", "--ip", ip],
                         stdout=subprocess.PIPE, text=True)
    first = json.loads(p.stdout.readline())
    assert first["event"] == "ready", first
    time.sleep(0.3)
    t0 = time.time_ns()
    if kind == "endpoints":
        kapi.patch_slice_endpoints(name, picks, node.WORKER)
    else:
        kapi.create_service(name, ip, picks, node.WORKER)
    t_api = time.time_ns()
    res = json.loads(p.stdout.readline())
    p.wait()
    if res["event"] != "ok":
        return {"ip": ip, "kind": kind, "ok": False, "res": res}
    return {"ip": ip, "kind": kind, "ok": True, "ms": (res["start_ns"] - t0) / 1e6, "api_ms": (t_api - t0) / 1e6,
            "attempts": res["attempts"], "refused": res["refused"], "timeouts": res["timeouts"]}


def snap():
    return {"t_ns": time.time_ns(), "m": node.metrics(), "cg": node.kube_proxy_cgroup()}


def churn(stop, names, backends, rng, counter, errors):
    """20 EndpointSlice patches per second: each swaps a Service's 3 endpoints for 3 others."""
    while not stop.is_set():
        tick = time.time()
        for _ in range(20):
            try:
                kapi.patch_slice_endpoints(rng.choice(names), rng.sample(backends, EPS_PER_SVC), node.WORKER)
                counter[0] += 1
            except Exception as e:  # counted, never silently dropped
                errors.append(str(e)[:200])
        time.sleep(max(0, 1 - (time.time() - tick)))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--mode", required=True, choices=["iptables", "ipvs", "nftables"])
    ap.add_argument("--round", type=int, required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--steps", default=",".join(map(str, STEPS)))
    ap.add_argument("--program-trials", type=int, default=15)
    args = ap.parse_args()

    out = pathlib.Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    lock = open(out / ".lock", "w")
    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)  # one writer per run directory
    stamp = code_stamp()
    steps = [int(s) for s in args.steps.split(",")]

    cm = node.sh(["kubectl", "-n", "kube-system", "get", "cm", "kube-proxy", "-o", "jsonpath={.data.config\\.conf}"])
    actual_mode = [l.split(":", 1)[1].strip().strip('"') for l in cm.splitlines() if l.startswith("mode:")]
    if actual_mode != [args.mode]:
        sys.exit(f"kube-proxy ConfigMap says mode {actual_mode}, expected {args.mode}")

    kapi.ensure_namespace()
    if kapi.count_services() != 0:
        sys.exit("namespace 'scale' is not empty: start from a fresh cluster")
    backends = node.backend_ips()
    rng = random.Random(f"round-{args.round}")  # same endpoint picks in every mode
    created = 0
    for si, n in enumerate(steps):
        rec = {"stamp": stamp, "mode": args.mode, "round": args.round, "services": n,
               "endpoints_per_service": EPS_PER_SVC, "backends": backends}
        log(f"[{args.mode} r{args.round}] step {n}: bulk create {n - created}")

        # bulk: the new Services, then a sentinel created after the last of them
        s0 = snap()
        items = [(f"svc-{i:05d}", kapi.service_ip(i), rng.sample(backends, EPS_PER_SVC), node.WORKER)
                 for i in range(created, n)]
        t_bulk0 = time.time_ns()
        kapi.bulk_create(items)
        t_bulk1 = time.time_ns()
        created = n
        sent = program_trial(f"10.96.199.{si + 1}", f"sentinel-{si}", backends, rng, kind="service")
        time.sleep(10)
        s1 = snap()
        rec["bulk"] = {"created": len(items), "api_seconds": (t_bulk1 - t_bulk0) / 1e9, "sentinel": sent,
                       "before": s0, "after": s1}
        log(f"  bulk api {rec['bulk']['api_seconds']:.1f}s sentinel {sent.get('ms')} ms")
        time.sleep(20)

        rec["rules"] = node.rule_counts(args.mode)
        log(f"  rules {rec['rules']}")

        i0 = snap()
        time.sleep(60)
        rec["idle"] = {"before": i0, "after": snap()}

        trials = []
        for k in range(args.program_trials):
            trials.append(program_trial(f"10.96.{200 + si}.{k + 1}", f"prog-{si}-{k}", backends, rng))
            time.sleep(2)
        rec["program"] = trials
        newsvc = []
        for k in range(5):
            newsvc.append(program_trial(f"10.96.{220 + si}.{k + 1}", f"newsvc-{si}-{k}", backends, rng, kind="service"))
            time.sleep(3)
        rec["program_new_service"] = newsvc
        log(f"  new service ms {[round(t.get('ms', -1)) for t in newsvc]}")
        log(f"  program ms {[round(t.get('ms', -1)) for t in trials]}")

        targets = "\n".join(f"{kapi.service_ip(i)}:80" for i in range(n)) + "\n"
        pods = "\n".join(f"{ip}:8080" for ip in backends) + "\n"
        rec["connect_clusterip"] = node.probe(["connect", "--n", "3000", "--seed", str(si + 1)], input=targets)[0]
        rec["connect_podip"] = node.probe(["connect", "--n", "3000", "--seed", str(si + 1)], input=pods,
                                          pod="client-base")[0]
        rec["rate"] = node.probe(["rate", "--duration", "15s", "--concurrency", "16", "--seed", str(si + 1)],
                                 input=targets, pod="client-rate")[0]
        log(f"  rate {rec['rate']['rps']:.0f} rps, errors {rec['rate']['errors']}")
        time.sleep(10)

        names = [f"svc-{i:05d}" for i in range(n)]
        stop, counter, errors = threading.Event(), [0], []
        c0 = snap()
        th = threading.Thread(target=churn, args=(stop, names, backends, random.Random(si), counter, errors))
        th.start()
        ctrials = []
        t_end = time.time() + 60
        k = 0
        while time.time() < t_end and k < 10:
            ctrials.append(program_trial(f"10.96.{210 + si}.{k + 1}", f"churnprog-{si}-{k}", backends, rng))
            k += 1
            time.sleep(3)
        while time.time() < t_end:
            time.sleep(0.5)
        stop.set()
        th.join()
        c1 = snap()
        rec["churn"] = {"patches": counter[0], "errors": errors, "seconds": (c1["t_ns"] - c0["t_ns"]) / 1e9,
                        "before": c0, "after": c1, "program": ctrials}
        log(f"  churn {counter[0]} patches, {len(errors)} errors, program ms {[round(t.get('ms', -1)) for t in ctrials]}")

        (out / f"step-{n:05d}.json").write_text(json.dumps(rec))
        time.sleep(15)
    log("done")


if __name__ == "__main__":
    main()
