#!/usr/bin/env bash
# Copy local changes to the droplet and rebuild the probe image (results/raw stays on the droplet).
set -euo pipefail
IP=${1:?droplet ip}
cd "$(dirname "$0")/.."
tar --exclude=.git --exclude=results/raw -cz . | ssh root@$IP 'tar -xz -C /root/kpm && cd /root/kpm/tools/probe && docker build -q -t probe:local . >/dev/null 2>&1 && echo synced'
