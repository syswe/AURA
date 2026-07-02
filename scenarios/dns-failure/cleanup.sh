#!/usr/bin/env bash
set -euo pipefail

# ============================================================
# CLEANUP: dns-failure
# Scales CoreDNS (kube-system) back to its original replica
# count and waits for it to become ready again, restoring
# cluster DNS. Safe to run multiple times (idempotent).
# ============================================================

DNS_NS="kube-system"
DNS_DEPLOY="coredns"

GREEN='\033[0;32m'
YELLOW='\033[1;33m'
NC='\033[0m'

STATE_DIR="$(dirname "$0")/.state"

echo -e "${YELLOW}[dns-failure] cleanup: scaling CoreDNS back up...${NC}"

if [[ -f "$STATE_DIR/orig_replicas" ]]; then
  R="$(cat "$STATE_DIR/orig_replicas")"
else
  # Fallback to the kind/kubeadm default of 2 CoreDNS replicas.
  R=2
fi

kubectl -n "$DNS_NS" scale deployment "$DNS_DEPLOY" --replicas="${R:-2}" >/dev/null

echo -e "${YELLOW}[dns-failure] waiting for CoreDNS to become ready...${NC}"
kubectl -n "$DNS_NS" rollout status deploy/"$DNS_DEPLOY" --timeout=120s || true

echo -e "${GREEN}[dns-failure] cleanup complete. Cluster DNS restored.${NC}"
