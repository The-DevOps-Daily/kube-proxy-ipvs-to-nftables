#!/usr/bin/env bash
# On the droplet: (re)create the 2-node kind cluster with kube-proxy in MODE, load the
# probe image, start the backends and the client, and record versions, the kube-proxy
# config and its startup log.
#   scripts/10-cluster.sh ipvs results/raw/ipvs-r1
set -euo pipefail
MODE=${1:?mode: iptables|ipvs|nftables}
OUT=${2:?output dir}
cd "$(dirname "$0")/.."
NODE_IMAGE=${NODE_IMAGE:-kindest/node:v1.37.0@sha256:a1ed56cfb0e7b93589bdf97c8cd566405a265939e3620fc4f5de89adff580ae5}
mkdir -p "$OUT"
pkill -f "kubectl proxy --port=8001" || true
kind delete cluster --name kpm >/dev/null 2>&1 || true
sed "s/MODE/$MODE/" manifests/kind.yaml.tmpl | kind create cluster --config - --image "$NODE_IMAGE" --wait 180s
kind load docker-image probe:local --name kpm
kubectl apply -f manifests/bench.yaml
kubectl -n bench rollout status deploy/backend --timeout=180s
kubectl -n bench wait pod/client pod/client-base pod/client-rate --for=condition=Ready --timeout=180s
kubectl -n kube-system rollout status ds/kube-proxy --timeout=180s
sleep 20
{
  echo "date: $(date -Is)"
  echo "kind: $(kind version)"
  echo "node image: $NODE_IMAGE"
  kubectl version 2>/dev/null
  echo "host kernel: $(uname -r)"
  echo "host: $(nproc) vCPU, $(free -g | awk '/Mem/{print $2}') GiB"
  . /etc/os-release && echo "host os: $PRETTY_NAME"
} > "$OUT/cluster.txt"
kubectl -n kube-system get cm kube-proxy -o jsonpath='{.data.config\.conf}' > "$OUT/kube-proxy-config.yaml"
POD=$(kubectl -n kube-system get pod -l k8s-app=kube-proxy --field-selector spec.nodeName=kpm-worker -o jsonpath='{.items[0].metadata.name}')
kubectl -n kube-system logs "$POD" > "$OUT/kube-proxy-startup.log"
docker exec kpm-worker curl -s 127.0.0.1:10249/configz > "$OUT/kube-proxy-configz.json"
kubectl -n kube-system get pod "$POD" -o jsonpath='{.spec.containers[0].image}{"\n"}' >> "$OUT/cluster.txt"
grep -i -E 'deprecat|ipvs|nftables|iptables' "$OUT/kube-proxy-startup.log" | head -20 || true
(kubectl proxy --port=8001 >/dev/null 2>&1 &)
sleep 2
curl -sf 127.0.0.1:8001/version >/dev/null && echo "cluster ready ($MODE)"
