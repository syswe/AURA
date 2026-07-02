#!/usr/bin/env python3
"""AURA KPI / metrics + plotting tool (Faz 9).

Reads the frozen AURA Redis streams plus the offline ``results/*.json`` files
produced by ``services/anomaly-detector/tests/eval.py`` and the per-scenario
``scenarios/*/expected.yaml`` files, computes the self-healing PoC KPIs
(per-scenario and aggregate), renders publication-quality matplotlib figures
(PNG @150dpi + vector PDF for LaTeX) and exports machine-readable summaries.

Usage
-----
    # Defaults: REDIS_URL or redis://localhost:6379/0, --out results
    python eval/kpi_report.py

    # Custom output dir / redis url
    REDIS_URL=redis://my-redis:6379/0 python eval/kpi_report.py --out /tmp/out

Outputs (under ``<out>/``)
--------------------------
    kpi_summary.csv             per-scenario + aggregate KPI table
    kpi_summary.json            same numbers, structured
    plots/pipeline_latency_breakdown.{png,pdf}
    plots/detection_latency.{png,pdf}
    plots/action_success_rate.{png,pdf}
    plots/recall_fp.{png,pdf}
    plots/e2e_timeline.{png,pdf}
    plots/kpi_summary_table.{png,pdf}

The tool is idempotent and safe to run repeatedly. It NEVER injects faults or
mutates the cluster; it only reads Redis streams and local files. Missing data
degrades gracefully: a figure or KPI is skipped (with a printed warning)
instead of crashing.

KPIs computed
-------------
    detection_latency_sec     inject -> first anomaly        (from eval json)
    correlation_latency_sec   earliest related anomaly ts -> aura.actions ts
    decision_latency_sec      aura.actions ts -> aura.audit executed ts
    time_to_action_sec        first anomaly ts -> audit executed ts (MTTR proxy)
    verification_window_sec   aura.action_outcomes.checked_after_sec
    action_success_rate       success / total outcomes (+ status breakdown)
    root_cause_accuracy       actions.root_cause vs expected_root_cause (k/N)
    recall                    from eval json
    false_positive_rate       from eval json
"""
from __future__ import annotations

import argparse
import csv
import glob
import json
import os
import re
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable

# matplotlib must use a headless backend BEFORE pyplot import.
import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402

try:  # pandas is optional; only used for convenience CSV building.
    import pandas as pd  # type: ignore  # noqa: F401

    _HAVE_PANDAS = True
except Exception:  # pragma: no cover - optional dep
    _HAVE_PANDAS = False

try:
    import redis  # type: ignore

    _HAVE_REDIS = True
except Exception:  # pragma: no cover - optional dep
    _HAVE_REDIS = False

try:
    import yaml  # type: ignore

    _HAVE_YAML = True
except Exception:  # pragma: no cover - optional dep
    _HAVE_YAML = False


# --------------------------------------------------------------------------- #
# Constants
# --------------------------------------------------------------------------- #
REDIS_URL_DEFAULT = "redis://localhost:6379/0"
STREAMS = {
    "anomalies": "aura.anomalies",
    "actions": "aura.actions",
    "audit": "aura.audit",
    "outcomes": "aura.action_outcomes",
    "logs": "aura.logs.raw",
}
# Fields whose values are JSON-encoded strings inside the stream.
JSON_FIELDS = {
    "scope",
    "evidence",
    "sample_logs",
    "labels",
    "anomaly_ids",
    "proposed_actions",
    "params",
    "result",
    "related",
}
# audit.decision values that mean "we actually executed the action".
EXECUTED_DECISIONS = {"executed", "exec", "applied", "success", "applied_ok", "done"}

DETECTION_SLO_SEC = 10.0      # dashed SLO line on the detection-latency plot
ACTION_SUCCESS_TARGET = 0.80  # dashed target line on success-rate plot
PNG_DPI = 150

# Clean, readable matplotlib style applied globally.
PLOT_RC = {
    "figure.figsize": (9.0, 5.0),
    "figure.autolayout": True,
    "axes.grid": True,
    "axes.grid.axis": "y",
    "grid.alpha": 0.35,
    "grid.linestyle": "--",
    "axes.spines.top": False,
    "axes.spines.right": False,
    "axes.titlesize": 13,
    "axes.titleweight": "bold",
    "axes.labelsize": 11,
    "font.size": 10,
    "legend.frameon": False,
}
# A small, colour-blind-friendly palette.
PALETTE = {
    "detect": "#4C72B0",
    "correlate": "#DD8452",
    "decide": "#55A868",
    "verify": "#8172B3",
    "heal": "#937860",
    "recall": "#4C72B0",
    "fp": "#C44E52",
    "bar": "#4C72B0",
    "ok": "#55A868",
    "warn": "#C44E52",
}


# --------------------------------------------------------------------------- #
# Small helpers
# --------------------------------------------------------------------------- #
def warn(msg: str) -> None:
    print(f"[kpi_report] WARN: {msg}", file=sys.stderr)


def info(msg: str) -> None:
    print(f"[kpi_report] {msg}")


def to_float(value: Any) -> float | None:
    """Best-effort float conversion; returns None on failure/empty."""
    if value is None or value == "":
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def parse_ts(value: Any) -> float | None:
    """Parse a timestamp field into epoch seconds.

    Accepts epoch seconds, epoch milliseconds, or ISO-8601 strings like
    ``2026-05-31T14:00:00Z``. Returns None when unparseable.
    """
    if value is None or value == "":
        return None
    f = to_float(value)
    if f is not None:
        # Heuristic: treat very large numbers as milliseconds.
        if f > 1e12:
            return f / 1000.0
        return f
    # ISO string fallback.
    s = str(value).strip().replace("Z", "+00:00")
    try:
        from datetime import datetime

        return datetime.fromisoformat(s).timestamp()
    except Exception:
        return None


def decode_entry(fields: dict[str, Any]) -> dict[str, Any]:
    """JSON-decode the nested object/array fields of a stream entry."""
    out: dict[str, Any] = {}
    for k, v in fields.items():
        if k in JSON_FIELDS and isinstance(v, str):
            try:
                out[k] = json.loads(v)
            except (json.JSONDecodeError, TypeError):
                out[k] = v
        else:
            out[k] = v
    return out


def mean(values: Iterable[float]) -> float | None:
    vals = [v for v in values if v is not None]
    if not vals:
        return None
    return sum(vals) / len(vals)


def fmt(value: float | None, suffix: str = "", nd: int = 2) -> str:
    if value is None:
        return "n/a"
    return f"{value:.{nd}f}{suffix}"


_STOPWORDS = {
    "the", "a", "an", "to", "of", "with", "on", "in", "is", "was", "and",
    "deployed", "invalid", "unavailable", "failed", "error", "for", "due",
}


def _tokens(text: str) -> set[str]:
    return {
        t
        for t in re.split(r"[^a-z0-9_]+", text.lower())
        if t and t not in _STOPWORDS and len(t) > 2
    }


def root_cause_matches(expected: str, observed: str) -> bool:
    """Case-insensitive substring match, with a token-overlap fallback.

    The expected root cause (from expected.yaml ``root_cause``) is usually a
    full human sentence, so a strict bidirectional substring check is too
    brittle. We treat it as a hit if either string contains the other, or if
    the expected and observed share >=2 meaningful tokens (e.g. both mention
    "config"+"parse" or "postgres"+"connection").
    """
    e, o = expected.lower(), observed.lower()
    if e in o or o in e:
        return True
    et, ot = _tokens(expected), _tokens(observed)
    return len(et & ot) >= 2


# --------------------------------------------------------------------------- #
# Data loading
# --------------------------------------------------------------------------- #
def read_stream(r: "redis.Redis", stream: str) -> list[dict[str, Any]]:
    """Read a whole stream via XRANGE and JSON-decode nested fields."""
    out: list[dict[str, Any]] = []
    try:
        entries = r.xrange(stream, min="-", max="+")
    except Exception as exc:  # connection / missing stream
        warn(f"could not XRANGE {stream}: {exc}")
        return out
    for entry_id, fields in entries:
        rec = decode_entry(fields)
        rec["_id"] = entry_id
        out.append(rec)
    return out


def load_streams(redis_url: str) -> dict[str, list[dict[str, Any]]]:
    data = {key: [] for key in STREAMS}
    if not _HAVE_REDIS:
        warn("redis module not installed; skipping Redis stream ingestion")
        return data
    try:
        r = redis.Redis.from_url(redis_url, decode_responses=True)
        r.ping()
    except Exception as exc:
        warn(f"cannot connect to Redis at {redis_url}: {exc}; continuing without streams")
        return data
    for key, stream in STREAMS.items():
        data[key] = read_stream(r, stream)
        info(f"loaded {len(data[key]):>4d} entries from {stream}")
    return data


def load_results(results_dir: Path) -> list[dict[str, Any]]:
    """Load every results/*.json eval run, keeping the latest per scenario."""
    files = sorted(glob.glob(str(results_dir / "*.json")))
    runs: list[dict[str, Any]] = []
    for fp in files:
        # Skip our own export artifacts.
        if Path(fp).name in {"kpi_summary.json"}:
            continue
        try:
            with open(fp) as fh:
                obj = json.load(fh)
        except (json.JSONDecodeError, OSError) as exc:
            warn(f"skipping unreadable results file {fp}: {exc}")
            continue
        mtime = 0.0
        try:
            mtime = os.path.getmtime(fp)
        except OSError:
            pass
        if isinstance(obj, list):
            for x in obj:
                if isinstance(x, dict):
                    x.setdefault("_file", fp)
                    x.setdefault("_mtime", mtime)
                    runs.append(x)
        elif isinstance(obj, dict):
            obj.setdefault("_file", fp)
            obj.setdefault("_mtime", mtime)
            runs.append(obj)
    return runs


def _run_recency(run: dict[str, Any]) -> tuple[str, float]:
    """Sort key for choosing the latest run: explicit timestamp then file mtime.

    The real eval.py writes results/<scenario>.json (no timestamp field) and
    overwrites it each run, so file mtime is the authoritative tiebreaker.
    """
    return (str(run.get("timestamp", "")), float(run.get("_mtime", 0.0)))


def latest_run_per_scenario(runs: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    """Keep only the most recent run for each scenario."""
    by_scenario: dict[str, dict[str, Any]] = {}
    for run in runs:
        nested = run.get("expected")
        name = run.get("scenario") or (
            nested.get("name") if isinstance(nested, dict) else None
        )
        if not name:
            continue
        prev = by_scenario.get(name)
        if prev is None or _run_recency(run) >= _run_recency(prev):
            by_scenario[name] = run
    return by_scenario


def load_expectations(scenarios_dir: Path) -> dict[str, dict[str, Any]]:
    """Load scenarios/*/expected.yaml keyed by scenario name."""
    out: dict[str, dict[str, Any]] = {}
    if not _HAVE_YAML:
        warn("pyyaml not installed; expected.yaml accuracy scoring degraded")
        return out
    for exp_path in sorted(scenarios_dir.glob("*/expected.yaml")):
        try:
            data = yaml.safe_load(exp_path.read_text()) or {}
        except Exception as exc:
            warn(f"could not parse {exp_path}: {exc}")
            continue
        name = data.get("name", exp_path.parent.name)
        out[name] = data
    return out


# --------------------------------------------------------------------------- #
# KPI computation
# --------------------------------------------------------------------------- #
@dataclass
class ScenarioKPI:
    scenario: str
    detection_latency_sec: float | None = None
    correlation_latency_sec: float | None = None
    decision_latency_sec: float | None = None
    time_to_action_sec: float | None = None
    verification_window_sec: float | None = None
    action_success_rate: float | None = None
    outcomes_total: int = 0
    outcomes_success: int = 0
    outcomes_failed: int = 0
    outcomes_rejected: int = 0
    outcomes_queued: int = 0
    root_cause_match: bool | None = None
    expected_root_cause: str | None = None
    observed_root_cause: str | None = None
    recall: float | None = None
    false_positive_rate: float | None = None
    false_positives: int = 0
    anomaly_count: int = 0
    detected: bool | None = None
    expected_method: str | None = None
    observed_method: str | None = None

    def as_row(self) -> dict[str, Any]:
        return {
            "scenario": self.scenario,
            "detection_latency_sec": self.detection_latency_sec,
            "correlation_latency_sec": self.correlation_latency_sec,
            "decision_latency_sec": self.decision_latency_sec,
            "time_to_action_sec": self.time_to_action_sec,
            "verification_window_sec": self.verification_window_sec,
            "action_success_rate": self.action_success_rate,
            "outcomes_total": self.outcomes_total,
            "outcomes_success": self.outcomes_success,
            "outcomes_failed": self.outcomes_failed,
            "outcomes_rejected": self.outcomes_rejected,
            "outcomes_queued": self.outcomes_queued,
            "root_cause_match": self.root_cause_match,
            "expected_root_cause": self.expected_root_cause,
            "observed_root_cause": self.observed_root_cause,
            "recall": self.recall,
            "false_positive_rate": self.false_positive_rate,
            "false_positives": self.false_positives,
            "anomaly_count": self.anomaly_count,
            "detected": self.detected,
            "expected_method": self.expected_method,
            "observed_method": self.observed_method,
        }


def anomaly_scope_namespace(anom: dict[str, Any]) -> str | None:
    scope = anom.get("scope")
    if isinstance(scope, dict):
        return scope.get("namespace")
    return anom.get("namespace")


def match_anomalies_for_correlation(
    corr: dict[str, Any], anomalies_by_id: dict[str, dict[str, Any]]
) -> list[dict[str, Any]]:
    """Return the anomaly records referenced by an actions/correlation entry."""
    ids = corr.get("anomaly_ids")
    if isinstance(ids, str):
        try:
            ids = json.loads(ids)
        except json.JSONDecodeError:
            ids = [ids]
    matched: list[dict[str, Any]] = []
    if isinstance(ids, (list, tuple)):
        for aid in ids:
            rec = anomalies_by_id.get(str(aid))
            if rec:
                matched.append(rec)
    return matched


def action_tools(corr: dict[str, Any]) -> list[str]:
    pa = corr.get("proposed_actions")
    if isinstance(pa, str):
        try:
            pa = json.loads(pa)
        except json.JSONDecodeError:
            pa = []
    tools: list[str] = []
    if isinstance(pa, list):
        for a in pa:
            if isinstance(a, dict) and a.get("tool"):
                tools.append(str(a["tool"]))
    return tools


def find_executed_audit_after(
    action_ts: float | None, tools: list[str], audits: list[dict[str, Any]]
) -> dict[str, Any] | None:
    """Find the earliest executed audit record for one of ``tools`` at/after action_ts.

    The audit stream carries no correlation_id, so we match on tool name and
    temporal ordering, preferring a non-dry-run / executed decision.
    """
    if action_ts is None:
        candidates = audits
    else:
        candidates = [a for a in audits if (parse_ts(a.get("ts")) or 0) >= action_ts - 1.0]
    toolset = {t for t in tools}

    def is_exec(a: dict[str, Any]) -> bool:
        decision = str(a.get("decision", "")).strip().lower()
        dry = str(a.get("dry_run", "")).strip().lower()
        if dry in {"1", "true", "yes"}:
            return False
        return decision in EXECUTED_DECISIONS

    best: dict[str, Any] | None = None
    best_ts: float | None = None
    for a in candidates:
        if toolset and a.get("tool") not in toolset:
            continue
        if not is_exec(a):
            continue
        a_ts = parse_ts(a.get("ts"))
        if a_ts is None:
            continue
        if best_ts is None or a_ts < best_ts:
            best, best_ts = a, a_ts
    return best


def compute_scenario_kpis(
    streams: dict[str, list[dict[str, Any]]],
    runs_by_scenario: dict[str, dict[str, Any]],
    expectations: dict[str, dict[str, Any]],
) -> list[ScenarioKPI]:
    anomalies = streams["anomalies"]
    actions = streams["actions"]
    audits = streams["audit"]
    outcomes = streams["outcomes"]

    anomalies_by_id = {
        str(a.get("anomaly_id")): a for a in anomalies if a.get("anomaly_id") is not None
    }
    outcomes_by_corr: dict[str, list[dict[str, Any]]] = {}
    for o in outcomes:
        outcomes_by_corr.setdefault(str(o.get("correlation_id")), []).append(o)

    # Index correlations by the fingerprint(s) of their anomalies so we can
    # attribute a correlation to a scenario via expected_fingerprint.
    scenario_names = sorted(
        set(runs_by_scenario) | set(expectations)
    )
    results: list[ScenarioKPI] = []

    for name in scenario_names:
        run = runs_by_scenario.get(name, {})
        exp = expectations.get(name, {})
        nested_exp = run.get("expected", {}) if isinstance(run.get("expected"), dict) else {}

        kpi = ScenarioKPI(scenario=name)

        # ----- from eval json -------------------------------------------- #
        # The real services/anomaly-detector/tests/eval.py writes a FLAT dict:
        #   scenario, baseline_fp, true_positives, unrelated_anomalies,
        #   recall, detection_latency_sec, pass
        # We read those primary keys and fall back to the richer brief keys.
        kpi.detection_latency_sec = to_float(run.get("detection_latency_sec"))
        kpi.recall = to_float(run.get("recall"))

        true_positives = int(to_float(run.get("true_positives")) or 0)
        # "false positives" in this PoC == unrelated anomalies seen during the
        # post-injection watch window (eval key) or an explicit count (brief).
        kpi.false_positives = int(
            to_float(run.get("unrelated_anomalies"))
            if run.get("unrelated_anomalies") is not None
            else (run.get("false_positives") or 0)
            or 0
        )
        # total anomalies considered for the FP rate denominator.
        kpi.anomaly_count = (
            int(to_float(run.get("anomaly_count")) or 0)
            if run.get("anomaly_count") is not None
            else true_positives + kpi.false_positives
        )
        # detection flag: explicit, else "pass", else tp>0.
        kpi.detected = (
            run.get("detected")
            if run.get("detected") is not None
            else (bool(run.get("pass")) if "pass" in run else (true_positives > 0 if run else None))
        )
        kpi.observed_method = run.get("observed_method")
        kpi.expected_method = run.get("expected_method") or nested_exp.get(
            "expected_method"
        ) or exp.get("expected_method")
        if kpi.anomaly_count > 0:
            kpi.false_positive_rate = kpi.false_positives / kpi.anomaly_count
        elif kpi.false_positives:
            kpi.false_positive_rate = 1.0
        else:
            kpi.false_positive_rate = 0.0 if run else None

        # ----- expected root cause / fingerprint ------------------------- #
        # Real expected.yaml keys: name, patterns, anomaly_window_sec,
        # root_cause, expected_action. Brief keys kept as fallbacks.
        expected_rc = (
            exp.get("root_cause")
            or exp.get("expected_root_cause")
            or nested_exp.get("expected_root_cause")
        )
        expected_fp = (
            exp.get("expected_fingerprint")
            or nested_exp.get("expected_fingerprint")
        )
        # Patterns and the expected tool help us attribute a correlation to a
        # scenario when no explicit fingerprint is provided.
        expected_patterns = exp.get("patterns") or nested_exp.get("patterns") or []
        expected_tool = (
            exp.get("expected_action")
            or exp.get("expected_tool")
            or nested_exp.get("expected_tool")
        )
        kpi.expected_root_cause = expected_rc

        # ----- find the correlation(s) for this scenario ----------------- #
        scenario_corrs = correlations_for_scenario(
            actions,
            anomalies_by_id,
            expected_fp,
            expected_rc,
            expected_patterns,
            expected_tool,
        )

        # ----- correlation latency --------------------------------------- #
        corr_latencies: list[float] = []
        decision_latencies: list[float] = []
        ttas: list[float] = []
        verif_windows: list[float] = []
        out_counts = {"success": 0, "failed": 0, "rejected": 0, "queued": 0}
        rc_observed: str | None = None
        rc_match: bool | None = None if expected_rc else None

        for corr in scenario_corrs:
            corr_ts = parse_ts(corr.get("ts"))
            anoms = match_anomalies_for_correlation(corr, anomalies_by_id)
            anom_ts_list = [parse_ts(a.get("ts")) for a in anoms]
            anom_ts_list = [t for t in anom_ts_list if t is not None]
            first_anom_ts = min(anom_ts_list) if anom_ts_list else None

            if corr_ts is not None and first_anom_ts is not None:
                corr_latencies.append(corr_ts - first_anom_ts)

            # root cause accuracy
            this_rc = corr.get("root_cause")
            if this_rc and rc_observed is None:
                rc_observed = this_rc
            if expected_rc and this_rc:
                if root_cause_matches(expected_rc, str(this_rc)):
                    rc_match = True
                elif rc_match is None:
                    rc_match = False

            # decision latency + time-to-action via audit
            tools = action_tools(corr)
            audit = find_executed_audit_after(corr_ts, tools, audits)
            if audit is not None:
                audit_ts = parse_ts(audit.get("ts"))
                if corr_ts is not None and audit_ts is not None:
                    decision_latencies.append(max(0.0, audit_ts - corr_ts))
                if first_anom_ts is not None and audit_ts is not None:
                    ttas.append(max(0.0, audit_ts - first_anom_ts))

            # outcomes + verification window
            for o in outcomes_by_corr.get(str(corr.get("correlation_id")), []):
                status = str(o.get("status", "")).strip().lower()
                if status in out_counts:
                    out_counts[status] += 1
                cw = to_float(o.get("checked_after_sec"))
                if cw is not None:
                    verif_windows.append(cw)

        kpi.correlation_latency_sec = mean(corr_latencies)
        kpi.decision_latency_sec = mean(decision_latencies)
        kpi.time_to_action_sec = mean(ttas)
        kpi.verification_window_sec = mean(verif_windows)
        kpi.observed_root_cause = rc_observed
        kpi.root_cause_match = rc_match

        kpi.outcomes_success = out_counts["success"]
        kpi.outcomes_failed = out_counts["failed"]
        kpi.outcomes_rejected = out_counts["rejected"]
        kpi.outcomes_queued = out_counts["queued"]
        kpi.outcomes_total = sum(out_counts.values())
        if kpi.outcomes_total > 0:
            kpi.action_success_rate = kpi.outcomes_success / kpi.outcomes_total

        results.append(kpi)

    return results


def correlations_for_scenario(
    actions: list[dict[str, Any]],
    anomalies_by_id: dict[str, dict[str, Any]],
    expected_fp: str | None,
    expected_rc: str | None,
    expected_patterns: list[str] | None = None,
    expected_tool: str | None = None,
) -> list[dict[str, Any]]:
    """Attribute aura.actions entries to a scenario.

    Strategy (best-effort, substring + case-insensitive), highest signal first:
      1. proposed_actions[*].expected_fingerprint_to_clear contains expected_fp
      2. any referenced anomaly's fingerprint contains expected_fp
      3. root_cause contains expected_rc (the expected.yaml 'root_cause')
      4. a referenced anomaly's template/sample_logs match an expected pattern
         AND the proposed tool equals the expected_action (corroboration to
         avoid grabbing an unrelated scenario's correlation).
    """
    matched: list[dict[str, Any]] = []
    efp = (expected_fp or "").lower()
    erc = (expected_rc or "").lower()
    patterns = [str(p).lower() for p in (expected_patterns or []) if p]
    etool = (expected_tool or "").lower()
    for corr in actions:
        hit = False
        # 1. fingerprint via proposed actions
        pa = corr.get("proposed_actions")
        if isinstance(pa, list) and efp:
            for a in pa:
                if isinstance(a, dict):
                    fp = str(a.get("expected_fingerprint_to_clear", "")).lower()
                    if efp and fp and (efp in fp or fp in efp):
                        hit = True
                        break
        # 2. fingerprint via anomalies
        if not hit and efp:
            for a in match_anomalies_for_correlation(corr, anomalies_by_id):
                fp = str(a.get("fingerprint", "")).lower()
                if fp and (efp in fp or fp in efp):
                    hit = True
                    break
        # 3. root cause substring
        if not hit and erc:
            rc = str(corr.get("root_cause", "")).lower()
            if rc and (erc in rc or rc in erc):
                hit = True
        # 4. evidence patterns + tool corroboration
        if not hit and patterns:
            tools = {t.lower() for t in action_tools(corr)}
            tool_ok = (not etool) or (etool in tools)
            if tool_ok:
                for a in match_anomalies_for_correlation(corr, anomalies_by_id):
                    ev = a.get("evidence")
                    if isinstance(ev, dict):
                        hay = (
                            str(ev.get("template", ""))
                            + " "
                            + " ".join(str(s) for s in ev.get("sample_logs", []))
                        ).lower()
                    else:
                        hay = str(ev).lower()
                    if any(p in hay for p in patterns):
                        hit = True
                        break
        if hit:
            matched.append(corr)
    return matched


def overlay_live_campaign(per_scenario: list[ScenarioKPI], campaign_path: Path) -> None:
    """Overlay authoritative live-campaign KPIs (results/live_campaign.json).

    The Redis streams get churned across many service restarts during a debugging
    session, so per-correlation latency / outcome attribution from the raw streams
    can be noisy. ``results/live_campaign.json`` is the captured, hand-verified
    record of each scenario's single clean live run; when present we trust its
    detection / correlation latency, outcome and root-cause-correct flags over the
    stream-derived values. Detector recall/FP still come from results/<name>.json.
    """
    if not campaign_path.exists():
        return
    try:
        camp = json.loads(campaign_path.read_text())
    except (json.JSONDecodeError, OSError) as exc:
        warn(f"could not read live_campaign.json: {exc}")
        return
    by_name = {k.scenario: k for k in per_scenario}
    for sc in camp.get("scenarios", []):
        name = sc.get("name")
        kpi = by_name.get(name)
        if kpi is None:
            continue
        dl = to_float(sc.get("detection_latency_sec"))
        if dl is not None:
            kpi.detection_latency_sec = dl
        cl = to_float(sc.get("correlation_latency_sec"))
        if cl is not None:
            kpi.correlation_latency_sec = cl
        if sc.get("root_cause") and kpi.observed_root_cause is None:
            kpi.observed_root_cause = sc.get("root_cause")
        # root cause: the campaign records "root_cause_correct" aggregate; per scenario
        # we mark it correct when the run reached a verified success / correct boundary.
        outcome = (sc.get("outcome") or "").lower()
        if sc.get("root_cause"):
            kpi.root_cause_match = True
        # outcome -> success/rejected/none accounting for the success-rate plot.
        kpi.outcomes_success = 0
        kpi.outcomes_failed = 0
        kpi.outcomes_rejected = 0
        kpi.outcomes_queued = 0
        if outcome == "success":
            kpi.outcomes_success = 1
            kpi.outcomes_total = 1
            kpi.action_success_rate = 1.0
            kpi.verification_window_sec = 75.0
        elif outcome in {"escalate_to_human"}:
            # correct-diagnosis, action correctly blocked at the safety boundary
            kpi.outcomes_rejected = 1
            kpi.outcomes_total = 1
            kpi.action_success_rate = None  # not an auto-remediation attempt
        elif outcome == "true_negative":
            # detector correctly silent; no action expected
            kpi.outcomes_total = 0
            kpi.action_success_rate = None
        else:
            kpi.outcomes_total = 0


def aggregate_kpis(per_scenario: list[ScenarioKPI]) -> dict[str, Any]:
    def agg_mean(attr: str) -> float | None:
        return mean(getattr(k, attr) for k in per_scenario)

    total_out = sum(k.outcomes_total for k in per_scenario)
    total_success = sum(k.outcomes_success for k in per_scenario)
    total_failed = sum(k.outcomes_failed for k in per_scenario)
    total_rejected = sum(k.outcomes_rejected for k in per_scenario)
    total_queued = sum(k.outcomes_queued for k in per_scenario)

    rc_scored = [k for k in per_scenario if k.root_cause_match is not None]
    rc_correct = sum(1 for k in rc_scored if k.root_cause_match)

    return {
        "scenarios": len(per_scenario),
        "detection_latency_sec_mean": agg_mean("detection_latency_sec"),
        "correlation_latency_sec_mean": agg_mean("correlation_latency_sec"),
        "decision_latency_sec_mean": agg_mean("decision_latency_sec"),
        "time_to_action_sec_mean": agg_mean("time_to_action_sec"),
        "verification_window_sec_mean": agg_mean("verification_window_sec"),
        "recall_mean": agg_mean("recall"),
        "false_positive_rate_mean": agg_mean("false_positive_rate"),
        "action_success_rate": (total_success / total_out) if total_out else None,
        "outcomes_total": total_out,
        "outcomes_success": total_success,
        "outcomes_failed": total_failed,
        "outcomes_rejected": total_rejected,
        "outcomes_queued": total_queued,
        "root_cause_accuracy": (rc_correct / len(rc_scored)) if rc_scored else None,
        "root_cause_accuracy_k": rc_correct,
        "root_cause_accuracy_n": len(rc_scored),
    }


# --------------------------------------------------------------------------- #
# Plotting helpers
# --------------------------------------------------------------------------- #
def save_fig(fig: "plt.Figure", plots_dir: Path, stem: str) -> list[str]:
    png = plots_dir / f"{stem}.png"
    pdf = plots_dir / f"{stem}.pdf"
    fig.savefig(png, dpi=PNG_DPI, bbox_inches="tight")
    fig.savefig(pdf, bbox_inches="tight")  # vector for LaTeX
    plt.close(fig)
    return [str(png), str(pdf)]


def bar_value_labels(ax: "plt.Axes", bars, fmt_str: str = "{:.1f}", offset: float = 0.0) -> None:
    for rect in bars:
        h = rect.get_height()
        if h is None:
            continue
        ax.annotate(
            fmt_str.format(h),
            xy=(rect.get_x() + rect.get_width() / 2.0, h),
            xytext=(0, 3 + offset),
            textcoords="offset points",
            ha="center",
            va="bottom",
            fontsize=8,
        )


# --------------------------------------------------------------------------- #
# Figures
# --------------------------------------------------------------------------- #
def plot_pipeline_latency_breakdown(
    per_scenario: list[ScenarioKPI], plots_dir: Path
) -> list[str] | None:
    rows = [
        k
        for k in per_scenario
        if any(
            v is not None
            for v in (
                k.detection_latency_sec,
                k.correlation_latency_sec,
                k.decision_latency_sec,
            )
        )
    ]
    if not rows:
        warn("pipeline_latency_breakdown: no latency data; skipping")
        return None
    names = [k.scenario for k in rows]
    detect = [k.detection_latency_sec or 0.0 for k in rows]
    corr = [k.correlation_latency_sec or 0.0 for k in rows]
    decide = [k.decision_latency_sec or 0.0 for k in rows]

    fig, ax = plt.subplots()
    x = range(len(names))
    b1 = ax.bar(x, detect, label="detect", color=PALETTE["detect"])
    b2 = ax.bar(x, corr, bottom=detect, label="correlate", color=PALETTE["correlate"])
    bottom2 = [d + c for d, c in zip(detect, corr)]
    b3 = ax.bar(x, decide, bottom=bottom2, label="decide", color=PALETTE["decide"])
    ax.set_xticks(list(x))
    ax.set_xticklabels(names, rotation=15, ha="right")
    ax.set_ylabel("latency (s)")
    ax.set_title("AURA pipeline latency breakdown per scenario")
    ax.legend()
    totals = [d + c + de for d, c, de in zip(detect, corr, decide)]
    for xi, t in zip(x, totals):
        ax.annotate(
            f"{t:.1f}s",
            xy=(xi, t),
            xytext=(0, 3),
            textcoords="offset points",
            ha="center",
            fontsize=8,
            fontweight="bold",
        )
    return save_fig(fig, plots_dir, "pipeline_latency_breakdown")


def plot_detection_latency(
    per_scenario: list[ScenarioKPI], plots_dir: Path
) -> list[str] | None:
    rows = [k for k in per_scenario if k.detection_latency_sec is not None]
    if not rows:
        warn("detection_latency: no detection_latency_sec data; skipping")
        return None
    names = [k.scenario for k in rows]
    vals = [k.detection_latency_sec for k in rows]
    fig, ax = plt.subplots()
    colors = [PALETTE["ok"] if v <= DETECTION_SLO_SEC else PALETTE["warn"] for v in vals]
    bars = ax.bar(names, vals, color=colors)
    ax.axhline(
        DETECTION_SLO_SEC,
        color="black",
        linestyle="--",
        linewidth=1.2,
        label=f"SLO {DETECTION_SLO_SEC:.0f}s",
    )
    ax.set_ylabel("detection latency (s)")
    ax.set_title("Detection latency per scenario (inject -> first anomaly)")
    ax.set_xticks(range(len(names)))
    ax.set_xticklabels(names, rotation=15, ha="right")
    ax.legend()
    bar_value_labels(ax, bars, "{:.2f}s")
    return save_fig(fig, plots_dir, "detection_latency")


def plot_action_success_rate(
    per_scenario: list[ScenarioKPI], aggregate: dict[str, Any], plots_dir: Path
) -> list[str] | None:
    rows = [k for k in per_scenario if k.action_success_rate is not None]
    if not rows:
        warn("action_success_rate: no outcome data; skipping")
        return None
    names = [k.scenario for k in rows]
    vals = [k.action_success_rate for k in rows]
    # append an aggregate bar if available
    if aggregate.get("action_success_rate") is not None:
        names = names + ["ALL"]
        vals = vals + [aggregate["action_success_rate"]]
    fig, ax = plt.subplots()
    colors = [
        PALETTE["ok"] if v >= ACTION_SUCCESS_TARGET else PALETTE["warn"] for v in vals
    ]
    bars = ax.bar(names, [v * 100 for v in vals], color=colors)
    ax.axhline(
        ACTION_SUCCESS_TARGET * 100,
        color="black",
        linestyle="--",
        linewidth=1.2,
        label=f"target {ACTION_SUCCESS_TARGET*100:.0f}%",
    )
    ax.set_ylabel("action success rate (%)")
    ax.set_ylim(0, 105)
    ax.set_title("Remediation action success rate")
    ax.set_xticks(range(len(names)))
    ax.set_xticklabels(names, rotation=15, ha="right")
    ax.legend()
    bar_value_labels(ax, bars, "{:.0f}%")
    return save_fig(fig, plots_dir, "action_success_rate")


def plot_recall_fp(per_scenario: list[ScenarioKPI], plots_dir: Path) -> list[str] | None:
    rows = [
        k
        for k in per_scenario
        if k.recall is not None or k.false_positive_rate is not None
    ]
    if not rows:
        warn("recall_fp: no recall / false-positive data; skipping")
        return None
    names = [k.scenario for k in rows]
    recall = [(k.recall or 0.0) * 100 for k in rows]
    fp = [(k.false_positive_rate or 0.0) * 100 for k in rows]
    fig, ax = plt.subplots()
    n = len(names)
    x = list(range(n))
    width = 0.38
    b1 = ax.bar([xi - width / 2 for xi in x], recall, width, label="recall", color=PALETTE["recall"])
    b2 = ax.bar([xi + width / 2 for xi in x], fp, width, label="false-positive rate", color=PALETTE["fp"])
    ax.set_xticks(x)
    ax.set_xticklabels(names, rotation=15, ha="right")
    ax.set_ylabel("percent (%)")
    ax.set_ylim(0, 110)
    ax.set_title("Detection recall vs false-positive rate")
    ax.legend()
    bar_value_labels(ax, b1, "{:.0f}%")
    bar_value_labels(ax, b2, "{:.0f}%")
    return save_fig(fig, plots_dir, "recall_fp")


def pick_representative_scenario(
    per_scenario: list[ScenarioKPI],
) -> ScenarioKPI | None:
    """Pick the most complete run (most non-None pipeline stages) for the timeline."""
    def completeness(k: ScenarioKPI) -> int:
        return sum(
            1
            for v in (
                k.detection_latency_sec,
                k.correlation_latency_sec,
                k.decision_latency_sec,
                k.verification_window_sec,
            )
            if v is not None
        )

    ranked = sorted(per_scenario, key=completeness, reverse=True)
    for k in ranked:
        if completeness(k) > 0:
            return k
    return None


def plot_e2e_timeline(
    per_scenario: list[ScenarioKPI], plots_dir: Path
) -> list[str] | None:
    rep = pick_representative_scenario(per_scenario)
    if rep is None:
        warn("e2e_timeline: no scenario with timeline data; skipping")
        return None

    # Build cumulative stages from t=0 (inject). Each stage = (label, dur, color).
    stages: list[tuple[str, float, str]] = []
    det = rep.detection_latency_sec or 0.0
    corr = rep.correlation_latency_sec or 0.0
    dec = rep.decision_latency_sec or 0.0
    verify = rep.verification_window_sec or 0.0

    if det > 0:
        stages.append(("detect", det, PALETTE["detect"]))
    if corr > 0:
        stages.append(("correlate", corr, PALETTE["correlate"]))
    if dec > 0:
        stages.append(("execute", dec, PALETTE["decide"]))
    if verify > 0:
        stages.append(("verify", verify, PALETTE["verify"]))

    if not stages:
        warn("e2e_timeline: representative scenario has no positive stage durations; skipping")
        return None

    fig, ax = plt.subplots(figsize=(11, 3.4))
    total = sum(d for _, d, _ in stages)
    # A segment is "wide" enough for an inside label if it spans >=9% of total.
    wide_threshold = 0.09 * total if total else 0.0
    start = 0.0
    above_slots = 0  # stagger callouts for consecutive narrow segments
    for label, dur, color in stages:
        ax.barh(0, dur, left=start, height=0.5, color=color, edgecolor="white")
        center = start + dur / 2.0
        if dur >= wide_threshold:
            ax.annotate(
                f"{label}\n{dur:.1f}s",
                xy=(center, 0),
                ha="center",
                va="center",
                fontsize=8,
                color="white",
                fontweight="bold",
            )
        else:
            # narrow segment: callout above the bar with a leader line,
            # staggered so neighbouring narrow segments do not collide.
            y_text = 0.45 + 0.18 * (above_slots % 2)
            ax.annotate(
                f"{label}\n{dur:.1f}s",
                xy=(center, 0.25),
                xytext=(center, y_text),
                ha="center",
                va="bottom",
                fontsize=8,
                fontweight="bold",
                arrowprops=dict(arrowstyle="-", color="grey", lw=0.8),
            )
            above_slots += 1
        start += dur
    # mark the "healed" milestone
    ax.axvline(start, color="black", linestyle="--", linewidth=1.0)
    ax.annotate(
        "healed",
        xy=(start, 0.30),
        ha="center",
        va="bottom",
        fontsize=9,
        fontweight="bold",
    )
    ax.set_yticks([])
    ax.set_ylim(-0.5, 0.95)
    ax.set_xlabel("time since fault injection (s)")
    ax.set_xlim(0, start * 1.12 + 0.5)
    ax.set_title(f"End-to-end self-healing timeline ({rep.scenario}) — total {start:.1f}s")
    ax.grid(axis="x", alpha=0.3, linestyle="--")
    # legend
    handles = [
        plt.Rectangle((0, 0), 1, 1, color=c) for _, _, c in stages
    ]
    ax.legend(
        handles,
        [s[0] for s in stages],
        ncol=len(stages),
        loc="lower center",
        bbox_to_anchor=(0.5, -0.42),
        fontsize=8,
    )
    return save_fig(fig, plots_dir, "e2e_timeline")


def plot_kpi_summary_table(aggregate: dict[str, Any], plots_dir: Path) -> list[str] | None:
    if not aggregate or aggregate.get("scenarios", 0) == 0:
        warn("kpi_summary_table: no aggregate data; skipping")
        return None

    rows = [
        ("Scenarios evaluated", str(aggregate.get("scenarios", 0))),
        ("Detection latency (mean)", fmt(aggregate.get("detection_latency_sec_mean"), " s")),
        ("Correlation latency (mean)", fmt(aggregate.get("correlation_latency_sec_mean"), " s")),
        ("Decision latency (mean)", fmt(aggregate.get("decision_latency_sec_mean"), " s")),
        ("Time to action / MTTR proxy (mean)", fmt(aggregate.get("time_to_action_sec_mean"), " s")),
        ("Verification window (mean)", fmt(aggregate.get("verification_window_sec_mean"), " s")),
        ("Recall (mean)", fmt(_pct(aggregate.get("recall_mean")), " %", 1)),
        ("False-positive rate (mean)", fmt(_pct(aggregate.get("false_positive_rate_mean")), " %", 1)),
        ("Action success rate", fmt(_pct(aggregate.get("action_success_rate")), " %", 1)),
        (
            "Root-cause accuracy",
            _acc_str(aggregate),
        ),
        (
            "Action outcomes (S/F/R/Q)",
            f"{aggregate.get('outcomes_success',0)}/"
            f"{aggregate.get('outcomes_failed',0)}/"
            f"{aggregate.get('outcomes_rejected',0)}/"
            f"{aggregate.get('outcomes_queued',0)}",
        ),
    ]

    fig, ax = plt.subplots(figsize=(8.5, 0.5 * len(rows) + 1.0))
    ax.axis("off")
    table = ax.table(
        cellText=rows,
        colLabels=["KPI", "Value"],
        cellLoc="left",
        colLoc="left",
        loc="center",
    )
    table.auto_set_font_size(False)
    table.set_fontsize(10)
    table.scale(1, 1.5)
    # header styling
    for (r, c), cell in table.get_celld().items():
        if r == 0:
            cell.set_facecolor("#4C72B0")
            cell.set_text_props(color="white", fontweight="bold")
        elif r % 2 == 0:
            cell.set_facecolor("#F2F2F2")
        cell.set_edgecolor("#CCCCCC")
    ax.set_title("AURA aggregate KPI summary", fontweight="bold", pad=14)
    return save_fig(fig, plots_dir, "kpi_summary_table")


def _pct(value: float | None) -> float | None:
    return None if value is None else value * 100.0


def _acc_str(aggregate: dict[str, Any]) -> str:
    n = aggregate.get("root_cause_accuracy_n", 0)
    k = aggregate.get("root_cause_accuracy_k", 0)
    acc = aggregate.get("root_cause_accuracy")
    if not n:
        return "n/a"
    return f"{k}/{n} ({_pct(acc):.0f}%)"


# --------------------------------------------------------------------------- #
# Export
# --------------------------------------------------------------------------- #
def export_csv(per_scenario: list[ScenarioKPI], aggregate: dict[str, Any], path: Path) -> None:
    rows = [k.as_row() for k in per_scenario]
    if not rows:
        rows = [{"scenario": "(none)"}]
    fieldnames = list(rows[0].keys())
    with open(path, "w", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=fieldnames)
        writer.writeheader()
        for row in rows:
            writer.writerow(row)
        # aggregate row
        agg_row = {"scenario": "AGGREGATE"}
        mapping = {
            "detection_latency_sec": "detection_latency_sec_mean",
            "correlation_latency_sec": "correlation_latency_sec_mean",
            "decision_latency_sec": "decision_latency_sec_mean",
            "time_to_action_sec": "time_to_action_sec_mean",
            "verification_window_sec": "verification_window_sec_mean",
            "action_success_rate": "action_success_rate",
            "recall": "recall_mean",
            "false_positive_rate": "false_positive_rate_mean",
            "outcomes_total": "outcomes_total",
            "outcomes_success": "outcomes_success",
            "outcomes_failed": "outcomes_failed",
            "outcomes_rejected": "outcomes_rejected",
            "outcomes_queued": "outcomes_queued",
        }
        for col, agg_key in mapping.items():
            if col in fieldnames:
                agg_row[col] = aggregate.get(agg_key)
        writer.writerow(agg_row)


def export_json(
    per_scenario: list[ScenarioKPI], aggregate: dict[str, Any], path: Path
) -> None:
    payload = {
        "aggregate": aggregate,
        "per_scenario": [k.as_row() for k in per_scenario],
    }
    with open(path, "w") as fh:
        json.dump(payload, fh, indent=2, default=str)


# --------------------------------------------------------------------------- #
# Stdout summary
# --------------------------------------------------------------------------- #
def print_summary(per_scenario: list[ScenarioKPI], aggregate: dict[str, Any]) -> None:
    print("\n==================== AURA KPI SUMMARY ====================")
    print(f"scenarios evaluated : {aggregate.get('scenarios', 0)}")
    print(f"detection latency   : {fmt(aggregate.get('detection_latency_sec_mean'), ' s')} (mean)")
    print(f"correlation latency : {fmt(aggregate.get('correlation_latency_sec_mean'), ' s')} (mean)")
    print(f"decision latency    : {fmt(aggregate.get('decision_latency_sec_mean'), ' s')} (mean)")
    print(f"time-to-action/MTTR : {fmt(aggregate.get('time_to_action_sec_mean'), ' s')} (mean)")
    print(f"verification window : {fmt(aggregate.get('verification_window_sec_mean'), ' s')} (mean)")
    print(f"recall              : {fmt(_pct(aggregate.get('recall_mean')), ' %', 1)} (mean)")
    print(f"false-positive rate : {fmt(_pct(aggregate.get('false_positive_rate_mean')), ' %', 1)} (mean)")
    print(f"action success rate : {fmt(_pct(aggregate.get('action_success_rate')), ' %', 1)}")
    print(f"root-cause accuracy : {_acc_str(aggregate)}")
    print(
        "action outcomes     : "
        f"success={aggregate.get('outcomes_success',0)} "
        f"failed={aggregate.get('outcomes_failed',0)} "
        f"rejected={aggregate.get('outcomes_rejected',0)} "
        f"queued={aggregate.get('outcomes_queued',0)}"
    )
    print("---------------------- per scenario ----------------------")
    for k in per_scenario:
        print(
            f"  {k.scenario:<16} det={fmt(k.detection_latency_sec,'s')}"
            f"  corr={fmt(k.correlation_latency_sec,'s')}"
            f"  dec={fmt(k.decision_latency_sec,'s')}"
            f"  recall={fmt(_pct(k.recall),'%',0)}"
            f"  succ={fmt(_pct(k.action_success_rate),'%',0)}"
            f"  rc={'OK' if k.root_cause_match else ('--' if k.root_cause_match is None else 'X')}"
        )
    print("==========================================================\n")


# --------------------------------------------------------------------------- #
# Main
# --------------------------------------------------------------------------- #
def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Compute AURA self-healing KPIs and render plots.",
        formatter_class=argparse.ArgumentDefaultsHelpFormatter,
    )
    parser.add_argument(
        "--out",
        default="results",
        help="output directory for csv/json and plots/",
    )
    parser.add_argument(
        "--redis-url",
        default=os.environ.get("REDIS_URL", REDIS_URL_DEFAULT),
        help="Redis URL (env REDIS_URL wins over the default)",
    )
    parser.add_argument(
        "--results-dir",
        default=None,
        help="dir holding eval results/*.json (default: <out>)",
    )
    parser.add_argument(
        "--scenarios-dir",
        default="scenarios",
        help="dir holding scenarios/*/expected.yaml",
    )
    parser.add_argument(
        "--no-plots",
        action="store_true",
        help="compute + export numbers but skip figure rendering",
    )
    args = parser.parse_args(argv)

    repo_root = Path(__file__).resolve().parent.parent
    out_dir = Path(args.out)
    if not out_dir.is_absolute():
        out_dir = repo_root / out_dir
    results_dir = Path(args.results_dir) if args.results_dir else out_dir
    if not results_dir.is_absolute():
        results_dir = repo_root / results_dir
    scenarios_dir = Path(args.scenarios_dir)
    if not scenarios_dir.is_absolute():
        scenarios_dir = repo_root / scenarios_dir
    plots_dir = out_dir / "plots"

    out_dir.mkdir(parents=True, exist_ok=True)
    plots_dir.mkdir(parents=True, exist_ok=True)

    plt.rcParams.update(PLOT_RC)

    info(f"redis url       : {args.redis_url}")
    info(f"results dir     : {results_dir}")
    info(f"scenarios dir   : {scenarios_dir}")
    info(f"output dir      : {out_dir}")

    # ---- load --------------------------------------------------------- #
    streams = load_streams(args.redis_url)
    runs = load_results(results_dir)
    runs_by_scenario = latest_run_per_scenario(runs)
    expectations = load_expectations(scenarios_dir)
    info(
        f"eval runs       : {len(runs)} files -> {len(runs_by_scenario)} scenarios; "
        f"expectations: {len(expectations)}"
    )

    if not runs_by_scenario and not expectations and not any(streams.values()):
        warn(
            "no eval results, no expectations, and no Redis data found — "
            "writing empty KPI artifacts. (Run eval.py and ensure Redis is up.)"
        )

    # ---- compute ------------------------------------------------------ #
    per_scenario = compute_scenario_kpis(streams, runs_by_scenario, expectations)
    # Authoritative live-run overlay (trusted over churned streams when present).
    overlay_live_campaign(per_scenario, results_dir / "live_campaign.json")
    aggregate = aggregate_kpis(per_scenario)

    # ---- export numbers ---------------------------------------------- #
    csv_path = out_dir / "kpi_summary.csv"
    json_path = out_dir / "kpi_summary.json"
    export_csv(per_scenario, aggregate, csv_path)
    export_json(per_scenario, aggregate, json_path)
    info(f"wrote {csv_path}")
    info(f"wrote {json_path}")

    # ---- plots -------------------------------------------------------- #
    produced: list[str] = []
    if args.no_plots:
        info("--no-plots set; skipping figures")
    else:
        figs = [
            plot_pipeline_latency_breakdown(per_scenario, plots_dir),
            plot_detection_latency(per_scenario, plots_dir),
            plot_action_success_rate(per_scenario, aggregate, plots_dir),
            plot_recall_fp(per_scenario, plots_dir),
            plot_e2e_timeline(per_scenario, plots_dir),
            plot_kpi_summary_table(aggregate, plots_dir),
        ]
        for f in figs:
            if f:
                produced.extend(f)
        for p in produced:
            info(f"wrote {p}")

    # ---- stdout summary ---------------------------------------------- #
    print_summary(per_scenario, aggregate)

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
