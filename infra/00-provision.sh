#!/usr/bin/env bash
# From a workstation with doctl: one throwaway droplet (8 vCPU / 16 GB, about $0.14/hour)
# tagged k8s-ipvs, behind a firewall that allows SSH from this machine's public IP only.
set -euo pipefail
TAG=k8s-ipvs
REGION=${REGION:-fra1}
SIZE=${SIZE:-s-8vcpu-16gb}
SSH_KEY_ID=${SSH_KEY_ID:?set SSH_KEY_ID to your DigitalOcean SSH key id}
MYIP=$(curl -fsS https://ifconfig.me)
doctl compute tag create "$TAG" >/dev/null 2>&1 || true
if ! doctl compute firewall list --format Name --no-header | grep -qx "$TAG"; then
  doctl compute firewall create --name "$TAG" --tag-names "$TAG" \
    --inbound-rules "protocol:tcp,ports:22,address:${MYIP}/32" \
    --outbound-rules "protocol:tcp,ports:all,address:0.0.0.0/0,address:::/0 protocol:udp,ports:all,address:0.0.0.0/0,address:::/0 protocol:icmp,address:0.0.0.0/0,address:::/0" \
    --format ID,Name >/dev/null
fi
doctl compute droplet create kpm-lab --image ubuntu-24-04-x64 --size "$SIZE" --region "$REGION" \
  --ssh-keys "$SSH_KEY_ID" --tag-names "$TAG" --wait --format Name,PublicIPv4 --no-header | tee .hosts
