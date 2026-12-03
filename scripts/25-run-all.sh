#!/usr/bin/env bash
# On the droplet: the whole matrix, two rounds, mode order reversed in round 2, a fresh
# cluster for every run. About 2 hours. The migrations are scripts/26-run-migrations.sh.
#   nohup scripts/25-run-all.sh > results/run-all.log 2>&1 &
set -euo pipefail
cd "$(dirname "$0")/.."
for spec in "1 iptables" "1 ipvs" "1 nftables" "2 nftables" "2 ipvs" "2 iptables"; do
  set -- $spec
  out=results/raw/$2-r$1
  echo "=== $(date -Is) $2 round $1"
  scripts/10-cluster.sh "$2" "$out"
  scripts/20-run-scale.py --mode "$2" --round "$1" --out "$out" 2>&1 | tee "$out/run.log"
done
kind delete cluster --name kpm
echo "=== $(date -Is) all done"
