"""Read-only helpers for the kind worker node: kube-proxy metrics, rule counts, probe runs."""
import json
import re
import subprocess

CLUSTER = "kpm"
WORKER = "kpm-worker"


def sh(cmd, input=None, check=True):
    p = subprocess.run(cmd, shell=isinstance(cmd, str), input=input, capture_output=True, text=True)
    if check and p.returncode != 0:
        raise RuntimeError(f"{cmd!r} exit {p.returncode}: {p.stderr.strip()[:500]}")
    return p.stdout


def worker_pid():
    return sh(["docker", "inspect", "-f", "{{.State.Pid}}", WORKER]).strip()


def kube_proxy_pod(node=WORKER):
    out = sh(["kubectl", "-n", "kube-system", "get", "pod", "-l", "k8s-app=kube-proxy",
              "--field-selector", f"spec.nodeName={node}", "-o", "jsonpath={.items[0].metadata.name}"])
    return out.strip()


METRIC_RE = re.compile(r"^([a-zA-Z_:][a-zA-Z0-9_:]*)(\{[^}]*\})?\s+(\S+)$")


def metrics(node=WORKER):
    """kube-proxy's /metrics on the node, as {'name{labels}': float}, kubeproxy_* and process_* only."""
    txt = sh(["docker", "exec", node, "curl", "-s", "127.0.0.1:10249/metrics"])
    out = {}
    for line in txt.splitlines():
        if line.startswith("#"):
            continue
        m = METRIC_RE.match(line)
        if not m:
            continue
        name = m.group(1)
        if not (name.startswith("kubeproxy_") or name.startswith("process_")):
            continue
        try:
            out[name + (m.group(2) or "")] = float(m.group(3))
        except ValueError:
            pass
    return out


def kube_proxy_cgroup(node=WORKER):
    """CPU and memory of the whole kube-proxy container, read from the host's cgroup v2 tree.

    kube-proxy's own process_cpu_seconds_total misses the helpers it execs:
    iptables-restore (iptables and ipvs modes), nft (nftables mode), ipset (ipvs mode).
    They run in the same container cgroup, so cpu.stat counts them."""
    pids = sh(["pgrep", "-f", f"^/usr/local/bin/kube-proxy .*--hostname-override={node}$"]).split()
    if len(pids) != 1:
        raise RuntimeError(f"expected one kube-proxy for {node}, got {pids}")
    path = open(f"/proc/{pids[0]}/cgroup").read().strip().split("::", 1)[1]
    base = "/sys/fs/cgroup" + path
    stat = dict(l.split() for l in open(base + "/cpu.stat").read().splitlines())
    return {"pid": int(pids[0]), "cgroup": path, "usage_usec": int(stat["usage_usec"]),
            "memory_current": int(open(base + "/memory.current").read())}


def nsenter(pid, args):
    return sh(["nsenter", "-t", pid, "-n"] + args, check=False)


def rule_counts(mode):
    """Size of what kube-proxy wrote on the worker, in each mode's own units."""
    pod = kube_proxy_pod()
    pid = worker_pid()
    kx = ["kubectl", "-n", "kube-system", "exec", pod, "--"]
    res = {}
    ipt = sh(kx + ["iptables-save"], check=False)
    res["iptables_save_lines"] = len(ipt.splitlines())
    res["iptables_rules"] = sum(1 for l in ipt.splitlines() if l.startswith("-A "))
    res["iptables_kube_rules"] = sum(1 for l in ipt.splitlines() if l.startswith("-A ") and "KUBE" in l)
    nft = sh(kx + ["nft", "list", "table", "ip", "kube-proxy"], check=False)
    res["nft_table_lines"] = len(nft.splitlines())
    res["nft_chains"] = sum(1 for l in nft.splitlines() if l.strip().startswith("chain "))
    nj = sh(kx + ["nft", "-j", "list", "table", "ip", "kube-proxy"], check=False)
    try:
        objs = json.loads(nj)["nftables"]
        res["nft_rules"] = sum(1 for o in objs if "rule" in o)
        res["nft_set_map_elements"] = sum(len((o.get("map") or o.get("set") or {}).get("elem", []))
                                          for o in objs if "map" in o or "set" in o)
    except (ValueError, KeyError):
        res["nft_rules"] = None
    ipvs = nsenter(pid, ["ipvsadm", "-Ln"])
    res["ipvs_virtual_servers"] = sum(1 for l in ipvs.splitlines() if l.startswith(("TCP", "UDP", "SCTP")))
    res["ipvs_real_servers"] = sum(1 for l in ipvs.splitlines() if l.strip().startswith("->") and "RemoteAddress" not in l)
    ipset = nsenter(pid, ["ipset", "list", "-t"])
    res["ipset_entries"] = sum(int(m) for m in re.findall(r"Number of entries: (\d+)", ipset))
    addrs = nsenter(pid, ["ip", "-o", "-4", "addr", "show", "dev", "kube-ipvs0"])
    res["kube_ipvs0_addresses"] = len(addrs.splitlines())
    return res


def probe(args, input=None, check=True, pod="client"):
    """Run the probe binary in a client pod; returns the parsed JSON lines."""
    out = sh(["kubectl", "-n", "bench", "exec", "-i", pod, "--", "probe"] + args, input=input, check=check)
    return [json.loads(l) for l in out.splitlines() if l.startswith("{")]


def backend_ips():
    out = sh(["kubectl", "-n", "bench", "get", "pod", "-l", "app=backend", "-o",
              "jsonpath={range .items[*]}{.status.podIP}{\"\\n\"}{end}"])
    ips = sorted(l for l in out.split() if l)
    if len(ips) < 10:
        raise RuntimeError(f"expected 10 backend IPs, got {ips}")
    return ips
