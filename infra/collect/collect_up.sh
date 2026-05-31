#!/usr/bin/env bash
# Start the two host-side collectors detached (survive the launching shell). Logs -> /tmp/aura-*.out
set -uo pipefail
cd "$(dirname "$0")/../.." || exit 1   # repo root

EVENTS_JSONPATH='{.metadata.namespace}{"|"}{.involvedObject.kind}{"|"}{.involvedObject.name}{"|"}{.type}{"|"}{.reason}{"|"}{.message}{"\n"}'

nohup bash -c "stern . -A --output json --max-log-requests 50 2>/dev/null | uv run python infra/collect/stern_to_redis.py" >/tmp/aura-logs.out 2>&1 &
echo $! > /tmp/aura-logs.pid
disown 2>/dev/null || true

nohup bash -c "kubectl get events -A -w -o jsonpath='$EVENTS_JSONPATH' 2>/dev/null | uv run python infra/collect/events_to_redis.py" >/tmp/aura-events.out 2>&1 &
echo $! > /tmp/aura-events.pid
disown 2>/dev/null || true

nohup uv run python infra/collect/pod_state_to_redis.py >/tmp/aura-podstate.out 2>&1 &
echo $! > /tmp/aura-podstate.pid
disown 2>/dev/null || true

sleep 1
echo "collectors up (logs=$(cat /tmp/aura-logs.pid), events=$(cat /tmp/aura-events.pid), podstate=$(cat /tmp/aura-podstate.pid))"
