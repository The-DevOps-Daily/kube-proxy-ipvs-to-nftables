#!/usr/bin/env python3
"""Switch a running cluster's kube-proxy mode, the way the upstream blog post says to:
edit the kube-proxy ConfigMap, restart the DaemonSet. Then switch back (the rollback).

Run on the droplet right after scripts/10-cluster.sh <from-mode> <out>:

  scripts/40-migrate.py --from ipvs --to nftables --out results/migrate-ipvs

Records, before and after each switch:
  behaviour  session affinity (ClientIP), NodePort with externalTrafficPolicy Local/Cluster
             on each node, NodePort on 127.0.0.1 inside the node
  leftovers  rules and objects each mode leaves on the worker (kube-ipvs0, IPVS, ipsets,
             iptables KUBE-* rules, the nftables kube-proxy table)
During each switch:
  hold       one keep-alive connection through a ClusterIP, a request 200 ms after the last one finished
  fresh      a new connection 200 ms after the last attempt finished, same ClusterIP
"""
import argparse
import json
import pathlib
import re
import subprocess
import sys
import time

sys.path.insert(0, str(pathlib.Path(__file__).parent / "lib"))
import kapi  # noqa: E402
import node  # noqa: E402

CP = "kpm-control-plane"


def log(*a):
    print(time.strftime("%H:%M:%S"), *a, flush=True)


def node_ip(name):
    return node.sh(["docker", "inspect", "-f", "{{range .NetworkSettings.Networks}}{{.IPAddress}}{{end}}", name]).strip()


def curl(where, url):
    """HTTP GET with a 2 s timeout, from the host or from inside a node container."""
    cmd = ["curl", "-s", "-m", "2", "-o", "/dev/null", "-w", "%{http_code}", url]
    if where != "host":
        cmd = ["docker", "exec", where] + cmd
    p = subprocess.run(cmd, capture_output=True, text=True)
    return p.stdout.strip() or f"exit {p.returncode}"


def behaviour():
    w, c = node_ip(node.WORKER), node_ip(CP)
    aff = node.probe(["affinity", "--ip", "10.96.250.1", "--n", "60"])[0]
    plain = node.probe(["affinity", "--ip", "10.96.250.2", "--n", "60"])[0]
    return {
        "affinity_clientip_distinct_backends": aff["distinct"], "affinity_errors": aff["errors"],
        "no_affinity_distinct_backends": plain["distinct"], "no_affinity_errors": plain["errors"],
        "nodeport_local_worker": curl("host", f"http://{w}:30080/"),
        "nodeport_local_controlplane": curl("host", f"http://{c}:30080/"),
        "nodeport_cluster_worker": curl("host", f"http://{w}:30081/"),
        "nodeport_cluster_controlplane": curl("host", f"http://{c}:30081/"),
        "nodeport_cluster_localhost_in_worker": curl(node.WORKER, "http://127.0.0.1:30081/"),
    }


def live_kube_proxy_pod(name=node.WORKER, timeout=120):
    """Wait until exactly one kube-proxy pod (none terminating) is on the node; return it.
    node.rule_counts() and the log capture look the pod up by node, so an old pod that
    is still terminating must be gone first."""
    t = time.time()
    while time.time() - t < timeout:
        pods = json.loads(node.sh(["kubectl", "-n", "kube-system", "get", "pod", "-l", "k8s-app=kube-proxy",
                                   "--field-selector", f"spec.nodeName={name}", "-o", "json"]))["items"]
        if len(pods) == 1 and not pods[0]["metadata"].get("deletionTimestamp"):
            return pods[0]["metadata"]["name"]
        time.sleep(1)
    raise RuntimeError(f"more than one kube-proxy pod on {name}")


def leftovers():
    live_kube_proxy_pod()
    r = node.rule_counts("any")
    pid = node.worker_pid()
    r["kube_ipvs0_link"] = bool(node.nsenter(pid, ["ip", "link", "show", "kube-ipvs0"]).strip())
    r["ipsets"] = sorted(node.nsenter(pid, ["ipset", "list", "-n"]).split())
    return r


def set_config(mode=None, ipvs_gate=None):
    cm = json.loads(node.sh(["kubectl", "-n", "kube-system", "get", "cm", "kube-proxy", "-o", "json"]))
    conf = cm["data"]["config.conf"]
    if mode:
        conf = re.sub(r"^mode: .*$", f"mode: {mode}", conf, flags=re.M)
    if ipvs_gate is not None:
        conf = re.sub(r"^featureGates:.*\n(  .*\n)*", "", conf, flags=re.M)
        conf += f"\nfeatureGates:\n  KubeProxyIPVS: {'true' if ipvs_gate else 'false'}\n"
    cm["data"]["config.conf"] = conf
    for k in ("resourceVersion", "uid", "creationTimestamp", "managedFields"):
        cm["metadata"].pop(k, None)
    node.sh(["kubectl", "replace", "-f", "-"], input=json.dumps(cm))


def restart_kube_proxy(wait=True):
    node.sh(["kubectl", "-n", "kube-system", "rollout", "restart", "ds/kube-proxy"])
    if wait:
        node.sh(["kubectl", "-n", "kube-system", "rollout", "status", "ds/kube-proxy", "--timeout=180s"])


def v4(m, name):
    """A kube-proxy metric's IPv4 series (timestamps are per IP family), or the unlabelled one."""
    return m.get(name + '{ip_family="IPv4"}', m.get(name, 0.0))


def synced(name):
    """True when this node's kube-proxy has nothing pending and its last sync is newer
    than the last change it queued."""
    try:
        m = node.metrics(name)
    except RuntimeError:
        return False
    g = lambda k: v4(m, k)  # noqa: E731
    return (g("kubeproxy_sync_proxy_rules_service_changes_pending") == 0
            and g("kubeproxy_sync_proxy_rules_endpoint_changes_pending") == 0
            and g("kubeproxy_sync_proxy_rules_last_timestamp_seconds") > 0
            and g("kubeproxy_sync_proxy_rules_last_timestamp_seconds") >= g("kubeproxy_sync_proxy_rules_last_queued_timestamp_seconds"))


def wait_synced(timeout=600):
    """Both nodes' kube-proxies synced, three checks in a row, then 5 s more."""
    t = time.time()
    ok = 0
    while time.time() - t < timeout:
        ok = ok + 1 if synced(node.WORKER) and synced(CP) else 0
        if ok >= 3:
            time.sleep(5)
            return round(time.time() - t, 1)
        time.sleep(1)
    raise RuntimeError("kube-proxy did not settle")


def first_sync(t0_ns, timeout=600):
    """Poll the worker's new kube-proxy until it has finished its first sync after t0.
    Returns seconds from t0 to process start and to the end of that first sync."""
    t = time.time()
    while time.time() - t < timeout:
        try:
            m = node.metrics()
        except RuntimeError:
            time.sleep(0.5)
            continue
        start = m.get("process_start_time_seconds", 0)
        last = v4(m, "kubeproxy_sync_proxy_rules_last_timestamp_seconds")
        if start * 1e9 > t0_ns and last > 0:
            return {"process_start_s": round(start - t0_ns / 1e9, 2), "first_sync_done_s": round(last - t0_ns / 1e9, 2),
                    "full_sync_count": sum(v for k, v in m.items() if k.startswith("kubeproxy_sync_full_proxy_rules_duration_seconds_count")),
                    "full_sync_sum_s": sum(v for k, v in m.items() if k.startswith("kubeproxy_sync_full_proxy_rules_duration_seconds_sum"))}
        time.sleep(0.5)
    return None


def switch(to_mode, out, tag):
    """Edit the ConfigMap (or not, for a plain restart) and restart kube-proxy while two
    probes run through 10.96.250.2."""
    hold = subprocess.Popen(["kubectl", "-n", "bench", "exec", "client", "--", "probe", "hold", "--ip", "10.96.250.2",
                             "--duration", "300s"], stdout=subprocess.PIPE, text=True)
    fresh = subprocess.Popen(["kubectl", "-n", "bench", "exec", "client", "--", "probe", "hold", "--fresh", "--ip",
                              "10.96.250.2", "--duration", "300s"], stdout=subprocess.PIPE, text=True)
    time.sleep(20)
    t0 = time.time_ns()
    set_config(mode=to_mode)
    restart_kube_proxy()
    t1 = time.time_ns()
    log(f"  {tag}: {to_mode} rolled out in {(t1 - t0) / 1e9:.1f}s")
    fs = first_sync(t0)
    log(f"  {tag}: first sync {fs}")
    ev_hold = [json.loads(l) for l in hold.communicate()[0].splitlines() if l.startswith("{")]
    ev_fresh = [json.loads(l) for l in fresh.communicate()[0].splitlines() if l.startswith("{")]
    for e in ev_hold + ev_fresh:
        if "ns" in e:
            e["t_rel_s"] = round((e["ns"] - t0) / 1e9, 3)
    pod = live_kube_proxy_pod()
    logs = node.sh(["kubectl", "-n", "kube-system", "logs", pod], check=False)
    (out / f"{tag}-kube-proxy.log").write_text(logs)
    return {"to": to_mode, "t_switch_ns": t0, "rollout_seconds": (t1 - t0) / 1e9, "first_sync": fs,
            "hold": ev_hold, "fresh": ev_fresh}


def summarize_probe(evs):
    errs = [e for e in evs if e["event"] in ("error", "dial_error")]
    end = [e for e in evs if e["event"] == "end"]
    return {"errors": len(errs), "first_error_s": errs[0]["t_rel_s"] if errs else None,
            "last_error_s": errs[-1]["t_rel_s"] if errs else None,
            "error_kinds": sorted({e["err"].split(":")[-1].strip() for e in errs}),
            "ok": end[0]["ok"] if end else None, "connections": end[0]["connections"] if end else None}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--from", dest="src", required=True)
    ap.add_argument("--to", dest="dst", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--services", type=int, default=1000)
    ap.add_argument("--gate-test", action="store_true", help="also rehearse 1.40: KubeProxyIPVS=false in ipvs mode")
    args = ap.parse_args()
    out = pathlib.Path(args.out)
    out.mkdir(parents=True, exist_ok=True)

    kapi.ensure_namespace()
    backends = node.backend_ips()
    log(f"creating {args.services} Services and the test Services")
    kapi.bulk_create([(f"svc-{i:05d}", kapi.service_ip(i), [backends[(i + j) % 10] for j in range(3)], node.WORKER)
                      for i in range(args.services)])
    three = backends[:3]
    kapi.create_service("aff", "10.96.250.1", three, node.WORKER, extra_spec={"sessionAffinity": "ClientIP"})
    kapi.create_service("plain", "10.96.250.2", three, node.WORKER)
    kapi.create_service("np-local", "10.96.250.3", three, node.WORKER, extra_spec={
        "type": "NodePort", "externalTrafficPolicy": "Local",
        "ports": [{"port": 80, "targetPort": 8080, "nodePort": 30080, "protocol": "TCP"}]})
    kapi.create_service("np-cluster", "10.96.250.4", three, node.WORKER, extra_spec={
        "type": "NodePort", "externalTrafficPolicy": "Cluster",
        "ports": [{"port": 80, "targetPort": 8080, "nodePort": 30081, "protocol": "TCP"}]})
    rec = {"from": args.src, "to": args.dst, "services": args.services}
    rec["settle_s"] = wait_synced()
    rec["before"] = {"behaviour": behaviour(), "leftovers": leftovers()}
    log("before", json.dumps(rec["before"]))

    # restart (same mode) is the control: it shows what a kube-proxy restart alone costs
    for tag, mode in (("restart-" + args.src, args.src), ("switch", args.dst),
                      ("restart-" + args.dst, args.dst), ("rollback", args.src)):
        r = switch(mode, out, tag)
        rec[tag] = {"mode": mode, "rollout_seconds": r["rollout_seconds"], "first_sync": r["first_sync"],
                    "hold": summarize_probe(r["hold"]), "fresh": summarize_probe(r["fresh"]), "raw": r}
        rec[tag]["settle_s"] = wait_synced()
        rec[tag]["after"] = {"behaviour": behaviour(), "leftovers": leftovers()}
        log(tag, json.dumps({k: v for k, v in rec[tag].items() if k not in ("raw", "after")}))
        log(tag, "after", json.dumps(rec[tag]["after"])[:1500])

    if args.gate_test:
        # What 1.40 does by default, rehearsed on 1.37: ipvs mode with the gate off.
        set_config(ipvs_gate=False)
        restart_kube_proxy(wait=False)
        time.sleep(45)
        pod = node.sh(["kubectl", "-n", "kube-system", "get", "pod", "-l", "k8s-app=kube-proxy", "--field-selector",
                       f"spec.nodeName={node.WORKER}", "-o", "json"])
        st = json.loads(pod)["items"]
        status = [(p["metadata"]["name"], [c.get("state") for c in p["status"].get("containerStatuses", [])],
                   [c.get("restartCount") for c in p["status"].get("containerStatuses", [])]) for p in st]
        logs = "\n".join(node.sh(["kubectl", "-n", "kube-system", "logs", p[0]], check=False) +
                         node.sh(["kubectl", "-n", "kube-system", "logs", p[0], "--previous"], check=False)
                         for p in status)
        (out / "gate-off-kube-proxy.log").write_text(logs)
        plain = node.probe(["affinity", "--ip", "10.96.250.2", "--n", "20"], check=False)
        rec["gate_off"] = {"pods": status, "existing_service_while_crashlooping": plain}
        log("gate off", json.dumps(rec["gate_off"])[:800])
        set_config(ipvs_gate=True)
        restart_kube_proxy()
    (out / "migrate.json").write_text(json.dumps(rec, indent=1))
    log("done")


if __name__ == "__main__":
    main()
