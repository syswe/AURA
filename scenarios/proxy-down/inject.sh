#!/usr/bin/env bash
# proxy-down: an edge reverse-proxy (nginx) fronts order-api and a web-checker
# probes it every 2s. Scaling edge-proxy to zero makes the checker log the novel
# "ERROR edge-proxy upstream unreachable" template (novelty signal). AURA should
# scale edge-proxy back up. Returns once the fault is live (the fault persists;
# run cleanup.sh to remove the scenario resources).
set -uo pipefail

RED='\033[0;31m'; GREEN='\033[0;32m'; YELLOW='\033[1;33m'; NC='\033[0m'
NS=demo
DEPLOY=edge-proxy
MANIFEST=infra/manifests/scenarios/proxy.yaml

# Only restore on an interrupted setup (Ctrl+C before the fault is injected);
# a clean exit leaves the fault live for the detector / eval window.
interrupted() {
  echo -e "${YELLOW}Interrupted before fault was live; tearing down...${NC}"
  kubectl -n "$NS" delete -f "$MANIFEST" --ignore-not-found >/dev/null 2>&1 || true
  exit 130
}
trap interrupted INT

echo -e "${YELLOW}INJECTING proxy-down: applying edge-proxy + web-checker...${NC}"
kubectl apply -f "$MANIFEST" >/dev/null

echo -e "${YELLOW}Waiting for edge-proxy + web-checker to become Ready...${NC}"
kubectl -n "$NS" rollout status deploy/"$DEPLOY" --timeout=60s || true
kubectl -n "$NS" rollout status deploy/web-checker --timeout=60s || true

# Let the checker log a clean baseline (healthy upstream) before faulting (~15s).
echo -e "${YELLOW}Letting web-checker log a clean baseline (~15s)...${NC}"
sleep 15

# Past the interactive setup; from here a clean exit must keep the fault live.
trap - INT

echo -e "${RED}INJECTING proxy-down: scaling edge-proxy to 0 replicas...${NC}"
kubectl -n "$NS" scale deploy/"$DEPLOY" --replicas=0 >/dev/null

echo -e "${GREEN}DONE (web-checker will log 'ERROR edge-proxy upstream unreachable')${NC}"
