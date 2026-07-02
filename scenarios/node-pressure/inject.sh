#!/usr/bin/env bash
# node-pressure scenario: apply a greedy mem-hog Deployment (64Gi request) that
# can never be scheduled on a 16GB node -> pod Pending + kube-scheduler emits
# "FailedScheduling: ... Insufficient memory". The k8s_event collector XADDs it
# to aura.logs.raw as a NOVEL severe template (node-capacity problem).
set -euo pipefail

NS="demo"
MANIFEST="infra/manifests/scenarios/hog.yaml"

RED='\033[0;31m'; GREEN='\033[0;32m'; YELLOW='\033[1;33m'; NC='\033[0m'

restore() {
  echo -e "${YELLOW}Restoring: deleting mem-hog from ${NS}...${NC}"
  kubectl -n "$NS" delete -f "$MANIFEST" --ignore-not-found >/dev/null 2>&1 || true
}
trap restore EXIT INT

echo -e "${RED}INJECTING node-pressure (mem-hog requests 64Gi -> Pending + FailedScheduling)...${NC}"
kubectl apply -f "$MANIFEST"

echo -e "${YELLOW}Waiting ~25s for the scheduler to emit FailedScheduling / Insufficient memory...${NC}"
sleep 25

echo -e "${GREEN}DONE${NC}"
# Clear the trap so the fault PERSISTS after this script returns (cleanup.sh owns
# mem-hog removal). Without this, restore() fires on EXIT and deletes mem-hog
# before the detector ever sees the FailedScheduling event.
trap - EXIT INT
