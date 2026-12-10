#!/usr/bin/env bash
# Prepare a GitHub-hosted runner for the privileged DinD deploy tests.
#
# We run the target with the PRIVILEGED runtime, not sysbox: sysbox cannot program IPVS for
# Docker Swarm service VIPs from a user namespace, and this platform is a swarm stack that
# relies on overlay service discovery (prefect -> db, -> redis, etc.). Privileged DinD on an
# ephemeral runner handles overlay VIPs correctly.
#
# All this script does is load the kernel modules swarm's overlay networking needs - the
# inner privileged dockerd shares the host kernel, and GitHub runners don't preload ip_vs.
set -euo pipefail

echo "=== host kernel ==="
uname -r

echo "=== loading swarm overlay kernel modules ==="
for mod in br_netfilter nf_conntrack overlay vxlan ip_vs ip_vs_rr ip_vs_wrr ip_vs_sh; do
    sudo modprobe "$mod" 2>/dev/null && echo "  loaded $mod" || echo "  (skipped $mod)"
done
lsmod | grep -E "ip_vs|br_netfilter" || true
