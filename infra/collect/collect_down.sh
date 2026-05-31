#!/usr/bin/env bash
# Stop the collectors. Killing the python readers makes stern/kubectl exit via SIGPIPE; we also pkill them directly.
pkill -f stern_to_redis.py 2>/dev/null || true
pkill -f events_to_redis.py 2>/dev/null || true
pkill -f pod_state_to_redis.py 2>/dev/null || true
pkill -f "stern . -A" 2>/dev/null || true
pkill -f "kubectl get events -A -w" 2>/dev/null || true
rm -f /tmp/aura-logs.pid /tmp/aura-events.pid /tmp/aura-podstate.pid
echo "collectors down"
