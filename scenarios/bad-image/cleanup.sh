#!/usr/bin/env bash
set -euo pipefail

# bad-image cleanup: roll the deployment back to the last-good image and wait for the rollout.
NS=demo
DEPLOY=order-api

restore() {
  echo "CLEANUP bad-image (rollout undo order-api -> last-good image)..."
  kubectl -n ${NS} rollout undo deployment/${DEPLOY} || true
  kubectl -n ${NS} rollout status deployment/${DEPLOY} --timeout=90s || true
  echo "DONE"
}
trap restore EXIT INT

restore
trap - EXIT INT
