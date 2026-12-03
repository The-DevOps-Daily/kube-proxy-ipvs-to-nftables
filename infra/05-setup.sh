#!/usr/bin/env bash
# From the workstation: copy the repo to the droplet and install docker, kind, kubectl and
# the inspection tools (ipvsadm, ipset, nftables, conntrack), load the kernel modules the
# three modes need, and build the probe image.
#   infra/05-setup.sh <droplet-ip>
set -euo pipefail
IP=${1:?droplet ip}
cd "$(dirname "$0")/.."
SSH="ssh -o StrictHostKeyChecking=accept-new root@$IP"
until $SSH true 2>/dev/null; do sleep 5; done
$SSH 'cloud-init status --wait >/dev/null; mkdir -p /root/kpm'
tar --exclude=.git --exclude=results/raw -cz . | $SSH 'tar -xz -C /root/kpm'
$SSH bash -s <<'REMOTE'
set -euo pipefail
export DEBIAN_FRONTEND=noninteractive
apt-get update -q
apt-get install -y -q docker.io ipvsadm ipset nftables conntrack jq python3 >/dev/null
curl -fsSLo /usr/local/bin/kind https://kind.sigs.k8s.io/dl/v0.33.0/kind-linux-amd64
curl -fsSLo /usr/local/bin/kubectl https://dl.k8s.io/release/v1.37.0/bin/linux/amd64/kubectl
chmod +x /usr/local/bin/kind /usr/local/bin/kubectl
for m in ip_vs ip_vs_rr ip_vs_wrr ip_vs_sh nf_conntrack nf_tables br_netfilter; do modprobe $m; done
sysctl -qw fs.inotify.max_user_watches=524288 fs.inotify.max_user_instances=512
sysctl -qw net.netfilter.nf_conntrack_max=1048576
cd /root/kpm/tools/probe && docker build -q -t probe:local . >/dev/null
docker pull -q kindest/node:v1.37.0@sha256:a1ed56cfb0e7b93589bdf97c8cd566405a265939e3620fc4f5de89adff580ae5 >/dev/null
echo "setup done: $(kind version), kernel $(uname -r)"
REMOTE
