#!/usr/bin/env python3
"""Capture ONE frozen 'golden correlation case' from the live streams while a fault
is injected, for the offline LLM benchmark (eval/llm_benchmark.py).

A golden case = the exact input the correlator would feed an LLM for one scenario:
  - the anomaly group (raw aura.anomalies stream fields, since t0, for a namespace)
  - the read-only cluster context string (_gather_context, captured WHILE the fault
    is live so it reflects the broken state)
  - ground-truth labels (expected tool / target / root-cause keywords / in-scope)

Run this WHILE the scenario fault is live (after inject, before cleanup):
  uv run python eval/capture_golden.py \
     --scenario node-pressure --t0 <epoch> --namespace demo \
     --expected-tool scale_workload --target mtarget=mem-hog \
     --rc-keywords mem-hog,memory,insufficient --in-scope true \
     --out eval/golden_cases.json

It APPENDS (replacing any existing case with the same scenario name) to --out.
It NEVER injects or mutates the cluster; it only reads streams + read-only MCP.
"""
import argparse
import json
import os
from pathlib import Path

import redis

from aura_correlator.correlator import _gather_context


def _ns_of(a):
    try:
        return json.loads(a.get("scope", "{}")).get("namespace", "")
    except Exception:
        return ""


def _dep_of(a):
    try:
        return json.loads(a.get("scope", "{}")).get("deployment", "")
    except Exception:
        return ""


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--scenario", required=True)
    ap.add_argument("--t0", type=float, required=True)
    ap.add_argument("--namespace", default="demo")
    ap.add_argument("--expected-tool", default="")        # "" = no in-scope action expected
    ap.add_argument("--target", default="")               # expected target workload name
    ap.add_argument("--rc-keywords", default="")          # comma list, >=2 hits => root-cause correct
    ap.add_argument("--in-scope", default="true")         # false => correct answer is to refrain
    ap.add_argument("--layer", default="")
    ap.add_argument("--max-anoms", type=int, default=6)
    ap.add_argument("--out", default="eval/golden_cases.json")
    args = ap.parse_args()

    r = redis.from_url(os.environ.get("REDIS_URL", "redis://localhost:6379/0"), decode_responses=True)

    # Anomalies for this namespace since t0 (what the correlator window would hold).
    anoms = []
    for _id, f in r.xrange("aura.anomalies", "-", "+"):
        if float(f.get("ts", 0) or 0) >= args.t0 - 1 and _ns_of(f) == args.namespace:
            anoms.append(f)
    anoms = anoms[: args.max_anoms]
    if not anoms:
        raise SystemExit(f"no anomalies found for ns={args.namespace} since t0={args.t0}")

    deployments = {_dep_of(a) for a in anoms}
    context = _gather_context(args.namespace, deployments)  # read-only MCP, fault is live

    case = {
        "scenario": args.scenario,
        "layer": args.layer,
        "namespace": args.namespace,
        "anomalies": anoms,            # raw stream fields; build_user(...) consumes these directly
        "context": context,
        "ground_truth": {
            "in_scope": args.in_scope.lower() == "true",
            "expected_tool": args.expected_tool or None,
            "expected_target_name": args.target or None,
            "root_cause_keywords": [k.strip().lower() for k in args.rc_keywords.split(",") if k.strip()],
        },
    }

    out = Path(args.out)
    cases = []
    if out.exists():
        try:
            cases = json.loads(out.read_text())
        except Exception:
            cases = []
    cases = [c for c in cases if c.get("scenario") != args.scenario]  # replace same scenario
    cases.append(case)
    cases.sort(key=lambda c: c.get("scenario", ""))
    out.write_text(json.dumps(cases, indent=2))
    print(f"captured golden case '{args.scenario}': {len(anoms)} anomalies, "
          f"context {len(context)} chars -> {out} ({len(cases)} cases total)")


if __name__ == "__main__":
    main()
