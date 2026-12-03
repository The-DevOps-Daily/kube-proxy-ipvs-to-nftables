#!/usr/bin/env bash
# On the droplet: the two migration runs at 10,000 Services, each on a fresh cluster.
# About 50 minutes.
#   nohup scripts/26-run-migrations.sh > results/migrations.log 2>&1 &
set -euo pipefail
cd "$(dirname "$0")/.."
echo "=== $(date -Is) migrate ipvs -> nftables"
scripts/10-cluster.sh ipvs results/migrate-ipvs
scripts/40-migrate.py --from ipvs --to nftables --out results/migrate-ipvs --services 10000 --gate-test 2>&1 | tee results/migrate-ipvs/run.log
echo "=== $(date -Is) migrate iptables -> nftables"
scripts/10-cluster.sh iptables results/migrate-iptables
scripts/40-migrate.py --from iptables --to nftables --out results/migrate-iptables --services 10000 2>&1 | tee results/migrate-iptables/run.log
kind delete cluster --name kpm
echo "=== $(date -Is) all done"
