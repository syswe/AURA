"""Eval harness: quiet baseline -> inject -> watch -> cleanup. Reports recall, FP, detection latency.

Assumes the detector is ALREADY running (past cold-start) and consuming aura.logs.raw.
Usage: uv run python services/anomaly-detector/tests/eval.py --scenario bad-config
"""
import argparse
import json
import os
import pathlib
import subprocess
import time

import redis
import yaml

STREAM = "aura.anomalies"
BASELINE_SEC = 25
WATCH_SEC = 60


def latest_id(r) -> str:
    try:
        last = r.xrevrange(STREAM, count=1)
        return last[0][0] if last else "0-0"
    except Exception:
        return "0-0"


def read_new(r, last_id, block_ms=1000):
    res = r.xread({STREAM: last_id}, count=200, block=block_ms)
    out = []
    if res:
        for _stream, entries in res:
            for eid, f in entries:
                last_id = eid
                out.append(f)
    return last_id, out


def matches(anom: dict, patterns) -> bool:
    ev = json.loads(anom.get("evidence", "{}"))
    hay = (ev.get("template", "") + " " + " ".join(ev.get("sample_logs", []))).lower()
    return any(p.lower() in hay for p in patterns)


def run(scenario: str) -> dict:
    sc = yaml.safe_load(open(f"scenarios/{scenario}/expected.yaml"))
    patterns = sc["patterns"]
    r = redis.from_url(os.environ.get("REDIS_URL", "redis://localhost:6379/0"), decode_responses=True)

    last_id = latest_id(r)
    print(f"[{scenario}] quiet baseline {BASELINE_SEC}s (no injection)...")
    t = time.time()
    baseline_fp = 0
    while time.time() - t < BASELINE_SEC:
        last_id, new = read_new(r, last_id, 1000)
        baseline_fp += len(new)

    print(f"[{scenario}] inject...")
    subprocess.run(["bash", f"scenarios/{scenario}/inject.sh"], capture_output=True)
    t_inject = time.time()

    tp = 0
    fp_post = 0
    latency = None
    end = time.time() + WATCH_SEC
    while time.time() < end:
        last_id, new = read_new(r, last_id, 1000)
        for f in new:
            if matches(f, patterns):
                tp += 1
                if latency is None:
                    latency = round(float(f["ts"]) - t_inject, 2)
            else:
                fp_post += 1

    print(f"[{scenario}] cleanup...")
    subprocess.run(["bash", f"scenarios/{scenario}/cleanup.sh"], capture_output=True)

    result = {
        "scenario": scenario,
        "baseline_fp": baseline_fp,
        "true_positives": tp,
        "unrelated_anomalies": fp_post,
        "recall": 1.0 if tp > 0 else 0.0,
        "detection_latency_sec": latency,
        "pass": tp > 0 and (latency is not None and latency < 10) and baseline_fp == 0,
    }
    pathlib.Path("results").mkdir(exist_ok=True)
    json.dump(result, open(f"results/{scenario}.json", "w"), indent=2)
    print(json.dumps(result, indent=2))
    return result


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--scenario", required=True)
    args = ap.parse_args()
    run(args.scenario)
