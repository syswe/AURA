#!/usr/bin/env bash
set -euo pipefail

# ----------------------------------------------------------------------------
# traffic-spike cleanup: remove the burst pod and reset order-api to 1 replica.
# Idempotent -- safe to run even if inject.sh already cleaned up via its trap,
# and safe to run after AURA has scaled the deployment out to 3.
# ----------------------------------------------------------------------------

GREEN='\033[0;32m'; YELLOW='\033[1;33m'; NC='\033[0m'

NS="demo"
APP="order-api"
BURST_POD="traffic-spike-burst"

cleanup() {
  echo -e "${YELLOW}EXIT trap: ensuring burst pod is gone and replicas reset...${NC}"
  kubectl -n "$NS" delete pod "$BURST_POD" --ignore-not-found --now >/dev/null 2>&1 || true
  kubectl -n "$NS" scale deploy/"$APP" --replicas=1 >/dev/null 2>&1 || true
}
trap cleanup EXIT INT TERM

echo -e "${GREEN}CLEANUP traffic-spike (delete burst pod, scale order-api back to 1)...${NC}"

kubectl -n "$NS" delete pod "$BURST_POD" --ignore-not-found --now || true
kubectl -n "$NS" scale deploy/"$APP" --replicas=1
kubectl rollout status deploy/"$APP" -n "$NS" --timeout=90s || true

echo -e "${GREEN}DONE${NC}"
