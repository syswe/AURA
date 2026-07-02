#!/usr/bin/env bash
# node-pressure cleanup: delete the greedy mem-hog Deployment so the Pending
# pod and its FailedScheduling events go away.
set -euo pipefail

NS="demo"
MANIFEST="infra/manifests/scenarios/hog.yaml"

GREEN='\033[0;32m'; YELLOW='\033[1;33m'; NC='\033[0m'

restore() {
  echo -e "${YELLOW}CLEANUP node-pressure (deleting mem-hog from ${NS})...${NC}"
  kubectl -n "$NS" delete -f "$MANIFEST" --ignore-not-found
}
trap restore EXIT INT

restore
trap - EXIT INT
echo -e "${GREEN}DONE${NC}"
