#!/usr/bin/env python3
"""Capture a clean one-block summary of one scenario's live run from the Redis streams.

Usage: uv run python eval/capture.py <scenario> <t0_epoch> [outfile]
Appends a human-readable block to outfile (default /tmp/campaign_results.txt).
Only considers stream entries with ts >= t0 so each scenario is isolated.
"""
import json
import os
import sys
import time

import redis

scenario = sys.argv[1]
t0 = float(sys.argv[2])
outfile = sys.argv[3] if len(sys.argv) > 3 else "/tmp/campaign_results.txt"

r = redis.from_url(os.environ.get("REDIS_URL", "redis://localhost:6379/0"), decode_responses=True)


def since(stream):
    out = []
    for _id, f in r.xrange(stream, min="-", max="+"):
        if float(f.get("ts", 0) or 0) >= t0 - 1:
            out.append(f)
    return out


anoms = since("aura.anomalies")
actions = since("aura.actions")
audits = since("aura.audit")
outcomes = since("aura.action_outcomes")

lines = []
lines.append(f"\n========== {scenario} ==========")
lines.append(f"anomalies: {len(anoms)}")
if anoms:
    ev = json.loads(anoms[0].get("evidence", "{}"))
    first_ts = float(anoms[0].get("ts", 0))
    lines.append(f"  first_anomaly  method={anoms[0].get('method')} det_latency={round(first_ts - t0, 2)}s")
    lines.append(f"  template       {ev.get('template','')[:110]}")

if not actions:
    lines.append("ACTION: (none produced)")
for a in actions:
    pa = json.loads(a.get("proposed_actions", "[]"))
    tools = [f"{x.get('tool')}({json.dumps(x.get('params',{}))})" for x in pa]
    corr_lat = round(float(a.get("ts", 0)) - t0, 2)
    lines.append(f"ACTION cid={a.get('correlation_id')} corr_latency={corr_lat}s conf={a.get('confidence')}")
    lines.append(f"  root_cause: {a.get('root_cause','')[:140]}")
    lines.append(f"  proposed  : {tools}")

for au in audits:
    lines.append(f"AUDIT tool={au.get('tool')} tier={au.get('tier')} decision={au.get('decision')} result={str(au.get('result',''))[:80]}")

for o in outcomes:
    lines.append(f"OUTCOME tool={o.get('tool')} status={o.get('status')} checked_after={o.get('checked_after_sec')}s")

block = "\n".join(lines) + "\n"
with open(outfile, "a") as fh:
    fh.write(block)
print(block)
