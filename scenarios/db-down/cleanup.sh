#!/usr/bin/env bash
echo "CLEANUP db-down (scale postgres back to 1)..."
kubectl scale statefulset/postgres -n demo --replicas=1
kubectl rollout status statefulset/postgres -n demo --timeout=90s || true
echo "DONE"
