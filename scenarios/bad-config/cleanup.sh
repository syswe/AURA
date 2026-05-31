#!/usr/bin/env bash
echo "CLEANUP bad-config (restore good config)..."
kubectl set env deploy/order-api -n demo ORDER_API_CONFIG='{"rate": 5}'
kubectl rollout status deploy/order-api -n demo --timeout=90s || true
echo "DONE"
