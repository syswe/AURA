#!/usr/bin/env bash
set -uo pipefail
echo "INJECTING oom-kill (mem limit 200Mi + 300MB startup balloon -> OOMKilled)..."
kubectl set resources deploy/order-api -n demo --limits=memory=200Mi
kubectl set env deploy/order-api -n demo STARTUP_BALLOON_MB=300
echo "DONE"
