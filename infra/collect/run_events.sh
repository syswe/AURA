#!/usr/bin/env bash
# Resilient k8s events -> aura.logs.raw. `kubectl get events -w` terminates
# periodically (watch timeout / apiserver hiccup); when it does the pipe closes
# and events_to_redis.py exits. This wrapper restarts the watch forever so
# event-only signals (FailedScheduling, OOMKilled, ImagePull...) are never lost.
set -uo pipefail
cd "$(dirname "$0")/../.." || exit 1

JSONPATH='{.metadata.namespace}{"|"}{.involvedObject.kind}{"|"}{.involvedObject.name}{"|"}{.type}{"|"}{.reason}{"|"}{.message}{"\n"}'

while true; do
  kubectl get events -A -w -o jsonpath="$JSONPATH" 2>/dev/null | uv run python infra/collect/events_to_redis.py
  echo "[run_events] kubectl watch exited; restarting in 2s..." >&2
  sleep 2
done
