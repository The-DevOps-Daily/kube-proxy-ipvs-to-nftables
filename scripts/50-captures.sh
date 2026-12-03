#!/usr/bin/env bash
# On the droplet: the command outputs quoted in the post, from small clusters (200 Services),
# plus the conntrack clash check. Writes results/captures/<mode>.txt.
#   scripts/50-captures.sh ipvs; scripts/50-captures.sh nftables; scripts/50-captures.sh iptables
set -uo pipefail
MODE=${1:?mode}
cd "$(dirname "$0")/.."
OUT=results/captures
mkdir -p "$OUT"
scripts/10-cluster.sh "$MODE" "$OUT/cluster-$MODE" > /dev/null 2>&1
python3 - <<'PY'
import sys
sys.path.insert(0, "scripts/lib")
import kapi, node
kapi.ensure_namespace()
b = node.backend_ips()
kapi.bulk_create([(f"svc-{i:05d}", kapi.service_ip(i), [b[(i + j) % 10] for j in range(3)], node.WORKER) for i in range(200)])
PY
sleep 20
PID=$(docker inspect -f '{{.State.Pid}}' kpm-worker)
KP=$(kubectl -n kube-system get pod -l k8s-app=kube-proxy --field-selector spec.nodeName=kpm-worker -o jsonpath='{.items[0].metadata.name}')
cap() { echo "\$ $1"; eval "$1" 2>&1; echo; }
KX="kubectl -n kube-system exec $KP --"
{
  echo "# $MODE, $(date -Is), 200 Services. Node commands run with nsenter -t <worker pid> -n; nft, iptables via the kube-proxy pod."
  cap "kubectl -n kube-system get configmap kube-proxy -o jsonpath='{.data.config\\.conf}' | grep '^mode:'"
  cap "kubectl -n kube-system logs -l k8s-app=kube-proxy --tail=-1 | grep -E 'deprecated|Proxier'"
  cap "kubectl -n kube-system get configmap kube-proxy -o yaml | sed 's/^    mode: $MODE\$/    mode: nftables/' | grep '^    mode:'"
  cap "nsenter -t $PID -n ip -br link show kube-ipvs0"
  cap "nsenter -t $PID -n ip -o -4 addr show dev kube-ipvs0 | wc -l"
  cap "nsenter -t $PID -n ipvsadm -Ln -t 10.96.16.1:80"
  cap "nsenter -t $PID -n ipvsadm -Ln | grep -c '^TCP'"
  cap "nsenter -t $PID -n cat /proc/sys/net/ipv4/vs/conntrack"
  cap "nsenter -t $PID -n ipset list -n | grep -c KUBE"
  cap "$KX iptables-save | grep -c '^-A KUBE-'"
  cap "$KX iptables-save | grep '^-A KUBE-' | grep -v -E 'KUBE-(SVC|SEP|EXT)-' | head -40"
  cap "$KX iptables -t nat -S KUBE-SERVICES | grep -c -- '--dport'"
  cap "$KX iptables -t nat -S | grep 'scale/svc-00000' | head -8"
  cap "$KX nft list tables"
  cap "$KX nft list map ip kube-proxy service-ips | grep -c ' : goto '"
  cap "$KX nft list map ip kube-proxy service-ips | grep '10.96.16.1 ' | head -3"
  cap "$KX nft list table ip kube-proxy | grep -A8 'chain service-.*scale/svc-00000/tcp' | head -20"
} > "$OUT/$MODE.txt"

# conntrack clash: ClusterIP handshakes and then direct pod-IP handshakes from the same pod
{
  echo "# conntrack clash check, $MODE"
  echo "## conntrack -S before"; nsenter -t "$PID" -n conntrack -S
  seq 0 199 | awk '{printf "10.96.%d.%d:80\n", 16+int($1/250), 1+$1%250}' > /tmp/targets
  kubectl -n bench get pod -l app=backend -o jsonpath='{range .items[*]}{.status.podIP}:8080{"\n"}{end}' > /tmp/pods
  echo "## ClusterIP handshakes from client"; kubectl -n bench exec -i client -- probe connect --n 3000 --warmup 0 < /tmp/targets | python3 -c 'import json,sys; d=json.load(sys.stdin); print({k: d[k] for k in ("errors","error_kinds")})'
  echo "## pod IP handshakes from the same client, right after"; kubectl -n bench exec -i client -- probe connect --n 3000 --warmup 0 < /tmp/pods | python3 -c 'import json,sys; d=json.load(sys.stdin); print({k: d[k] for k in ("errors","error_kinds")})'
  echo "## pod IP handshakes from client-base (never used a ClusterIP)"; kubectl -n bench exec -i client-base -- probe connect --n 3000 --warmup 0 < /tmp/pods | python3 -c 'import json,sys; d=json.load(sys.stdin); print({k: d[k] for k in ("errors","error_kinds")})'
  echo "## conntrack -S after"; nsenter -t "$PID" -n conntrack -S
} > "$OUT/$MODE-clash.txt" 2>&1
kind delete cluster --name kpm > /dev/null 2>&1
echo "captured $MODE"
