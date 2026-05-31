#!/usr/bin/env bash
set -uo pipefail
echo "INJECTING bad-config (invalid ORDER_API_CONFIG -> CrashLoop)..."
kubectl set env deploy/order-api -n demo ORDER_API_CONFIG='{bozuk'
echo "DONE"
