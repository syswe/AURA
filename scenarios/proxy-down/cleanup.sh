#!/usr/bin/env bash
# proxy-down cleanup: remove the edge-proxy + web-checker scenario resources.
set -euo pipefail

GREEN='\033[0;32m'; YELLOW='\033[1;33m'; NC='\033[0m'
MANIFEST=infra/manifests/scenarios/proxy.yaml

echo -e "${YELLOW}Cleaning up proxy-down: deleting edge-proxy + web-checker...${NC}"
kubectl -n demo delete -f "$MANIFEST" --ignore-not-found >/dev/null 2>&1 || true
echo -e "${GREEN}proxy-down cleanup complete.${NC}"
