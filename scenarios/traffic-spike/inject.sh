#!/usr/bin/env bash
set -euo pipefail

# ----------------------------------------------------------------------------
# traffic-spike: drive high concurrency at the single order-api replica so its DB
# access saturates and "ERROR db connection failed: ..." log lines spike above
# baseline => FREQUENCY_SPIKE (preferred) or NOVELTY.
#
# MECHANISM (see services/demo-app/src/order_api/app.py): order-api holds ONE
# shared module-level psycopg connection (get_conn()/_conn, autocommit=True).
# Under concurrent requests the handlers contend on that single connection, so
# psycopg raises ("connection already executing" / "connection is closed" /
# timeout); every handler catches it as  logger.error("db connection failed: %s")
# -> stdout "ERROR db connection failed: ...". A burst of parallel /orders calls
# (plus the background /load-test insert loop) multiplies those ERROR lines.
#
# BEST-EFFORT: concurrency/duration below is tuned for a single small replica on
# a kind/Docker-Desktop cluster. If errors do NOT spike, the scenario instead
# demonstrates GRACEFUL HANDLING under load and the detector simply stays quiet
# -- bump BURST_PARALLEL / BURST_SECONDS to push harder. Do NOT crank this so
# high you wedge the node.
# ----------------------------------------------------------------------------

GREEN='\033[0;32m'; YELLOW='\033[1;33m'; NC='\033[0m'

NS="demo"
APP="order-api"
SVC="order-api:8000"
BURST_POD="traffic-spike-burst"
BURST_PARALLEL="${BURST_PARALLEL:-40}"   # concurrent wget workers inside the burst pod
BURST_SECONDS="${BURST_SECONDS:-30}"     # how long the burst hammers /orders
WAIT_SECONDS="${WAIT_SECONDS:-30}"       # let error logs accumulate past the spike threshold

# Restore single-replica state and tear down the burst pod no matter how we exit.
cleanup() {
  echo -e "${YELLOW}Restoring state (delete burst pod, reset replicas=1)...${NC}"
  kubectl -n "$NS" delete pod "$BURST_POD" --ignore-not-found --now >/dev/null 2>&1 || true
  kubectl -n "$NS" scale deploy/"$APP" --replicas=1 >/dev/null 2>&1 || true
}
trap cleanup EXIT INT TERM

echo -e "${GREEN}INJECTING traffic-spike (saturate single order-api replica with concurrent load)...${NC}"

# 1) Kick the built-in background insert loop on the existing replica so it is
#    already busy writing to the DB when the external burst lands.
kubectl -n "$NS" exec deploy/"$APP" -- \
  python -c "import urllib.request as u; u.urlopen(u.Request('http://localhost:8000/load-test', method='POST'), timeout=5)" \
  >/dev/null 2>&1 || echo -e "${YELLOW}WARN: /load-test kick failed (continuing with external burst only)${NC}"

# 2) Launch a short-lived busybox that hammers POST /orders concurrently.
#    POST /orders takes "item" as a QUERY param (FastAPI), so we post to
#    /orders?item=spike with an empty body. BURST_PARALLEL background wget loops
#    for BURST_SECONDS contend on the single shared DB connection -> order-api
#    logs "ERROR db connection failed: ..." for every contended/failed request.
kubectl -n "$NS" delete pod "$BURST_POD" --ignore-not-found --now >/dev/null 2>&1 || true
kubectl -n "$NS" run "$BURST_POD" \
  --image=busybox:1.36 \
  --restart=Never \
  --env="BURST_PARALLEL=${BURST_PARALLEL}" \
  --env="BURST_SECONDS=${BURST_SECONDS}" \
  --env="TARGET=http://${SVC}/orders?item=spike" \
  --command -- /bin/sh -c '
    end=$(( $(date +%s) + BURST_SECONDS ));
    i=0;
    while [ "$i" -lt "$BURST_PARALLEL" ]; do
      (
        while [ "$(date +%s)" -lt "$end" ]; do
          wget -q -O /dev/null --timeout=2 --post-data="" "$TARGET" || true;
        done
      ) &
      i=$(( i + 1 ));
    done;
    wait;
    echo burst-done;
  '

echo -e "${GREEN}Burst pod '${BURST_POD}' started: ${BURST_PARALLEL} workers x ${BURST_SECONDS}s against http://${SVC}/orders${NC}"

# 3) Let the severe-log count build up in the detector window.
echo -e "${GREEN}Waiting ${WAIT_SECONDS}s for error/pool logs to spike above baseline...${NC}"
sleep "${WAIT_SECONDS}"

echo -e "${GREEN}DONE (expect FREQUENCY_SPIKE on 'db connection failed'/pool/timeout; AURA should scale_workload order-api -> 3)${NC}"
echo -e "${YELLOW}NOTE: best-effort. If no spike fired, order-api handled the load gracefully -- raise BURST_PARALLEL/BURST_SECONDS and retry.${NC}"
