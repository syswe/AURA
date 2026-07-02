#!/usr/bin/env bash
set -euo pipefail

# bad-image: a bad container image tag causes a failed rollout.
# New ReplicaSet pods go ErrImageNeverPull/ImagePullBackOff (IfNotPresent + missing image).
# The pod-state watcher + k8s events surface this -> AURA must roll back autonomously.

NS=demo
DEPLOY=order-api
CONTAINER=order-api
BAD_IMAGE="aura/order-api:does-not-exist-broken"

# Snapshot current (good) image so the EXIT trap / cleanup can restore it even if rollout undo lags.
GOOD_IMAGE="$(kubectl get deploy/${DEPLOY} -n ${NS} -o jsonpath="{.spec.template.spec.containers[?(@.name=='${CONTAINER}')].image}")"

restore() {
  echo "RESTORING bad-image (rollout undo order-api -> last-good image ${GOOD_IMAGE})..."
  kubectl -n ${NS} rollout undo deployment/${DEPLOY} || \
    kubectl -n ${NS} set image deployment/${DEPLOY} ${CONTAINER}="${GOOD_IMAGE}" || true
  kubectl -n ${NS} rollout status deployment/${DEPLOY} --timeout=90s || true
  echo "DONE"
}
trap restore EXIT INT

echo "INJECTING bad-image (good image was ${GOOD_IMAGE})..."
echo "INJECTING bad-image (set image deployment/${DEPLOY} ${CONTAINER}=${BAD_IMAGE} -> ErrImageNeverPull)..."
kubectl -n ${NS} set image deployment/${DEPLOY} ${CONTAINER}="${BAD_IMAGE}"

# Give the new ReplicaSet time to schedule pods that fail to pull -> k8s events fire.
sleep 20
echo "DONE (new pods ErrImageNeverPull/ImagePullBackOff; k8s_event 'Failed to pull image' / 'Back-off pulling image')"

# eval.py runs inject.sh then cleanup.sh separately; clear the trap so this script
# does not roll back immediately and let cleanup.sh own restoration.
trap - EXIT INT
