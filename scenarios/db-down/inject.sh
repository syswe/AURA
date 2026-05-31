#!/usr/bin/env bash
set -uo pipefail
echo "INJECTING db-down (scale postgres to 0)..."
kubectl scale statefulset/postgres -n demo --replicas=0
echo "DONE (order-api will log 'db connection failed: connection refused')"
