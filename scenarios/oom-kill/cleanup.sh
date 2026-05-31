#!/usr/bin/env bash
echo "CLEANUP oom-kill (remove balloon, restore mem limit)..."
kubectl set env deploy/order-api -n demo STARTUP_BALLOON_MB=0
kubectl set resources deploy/order-api -n demo --limits=memory=512Mi
kubectl rollout status deploy/order-api -n demo --timeout=90s || true
echo "DONE"
