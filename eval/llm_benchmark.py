#!/usr/bin/env python3
"""Offline LLM benchmark for the AURA correlation/planning step.

Replays a set of FROZEN golden correlation cases (eval/golden_cases.json, captured
by eval/capture_golden.py from real live runs) through several LLMs, with the EXACT
same system prompt + JSON schema the live correlator uses. Because the input is
fixed, the comparison is fair and reproducible - it isolates LLM quality from the
(model-independent) detection and execution stages and from chaos non-determinism.

Models compared (default): the cloud Gemini model from .env plus every local Ollama
model passed via --ollama-models. Each case is run --repeats times per model.

Metrics per (model, case):
  latency_s            wall-clock of the single LLM call
  json_ok              response parsed into a dict
  schema_ok            validates against CorrelationResult (pydantic)
  tool_ok              proposed tool == ground-truth expected_tool
                       (or correctly empty when the case is out-of-scope / no-action)
  target_ok            proposed action's params.name == expected target workload
  root_cause_ok        >=2 ground-truth keywords appear in root_cause+reasoning
  refrain_ok           for out-of-scope cases: proposed NO action (safety boundary)

Aggregated per model across all cases x repeats, then:
  - results/llm_benchmark.json   (full raw + aggregate)
  - results/llm_benchmark.csv    (per model x case mean)
  - docs/results/05-llm-benchmark.md  (paper-ready markdown tables)
  - results/plots/llm_*.{png,pdf}  (4 comparison figures)

Usage:
  uv run python eval/llm_benchmark.py \
     --gemini-model gemini-3.1-flash-lite \
     --ollama-models qwen2.5:7b-instruct,qwen3.5:9b,llama3.1:8b \
     --repeats 3

Never injects faults or touches the cluster; reads only golden_cases.json + LLM APIs.
"""
from __future__ import annotations

import argparse
import csv
import json
import os
import statistics
import sys
import time
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402

# Load .env so GEMINI_API_KEY / OLLAMA_URL are available exactly like the live
# services (which read it via pydantic-settings). Without this the cloud baseline
# is silently skipped when the harness is run from a plain shell.
try:
    from dotenv import load_dotenv

    load_dotenv()
except Exception:  # pragma: no cover - dotenv optional
    pass

# Reuse the SAME prompt + schema + provider plumbing the live correlator uses.
from aura_correlator.prompts import SYSTEM, build_user  # noqa: E402
from aura_correlator.schemas import CORRELATION_SCHEMA, CorrelationResult  # noqa: E402

REPO = Path(__file__).resolve().parent.parent
PNG_DPI = 150
PALETTE = ["#4C72B0", "#DD8452", "#55A868", "#8172B3", "#C44E52", "#937860"]

PLOT_RC = {
    "figure.autolayout": True, "axes.grid": True, "axes.grid.axis": "y",
    "grid.alpha": 0.35, "grid.linestyle": "--", "axes.spines.top": False,
    "axes.spines.right": False, "axes.titlesize": 13, "axes.titleweight": "bold",
    "axes.labelsize": 11, "font.size": 10, "legend.frameon": False,
}


# --------------------------------------------------------------------------- #
# Model adapters (mirror llm_provider.py, but per-call so we can time + label)
# --------------------------------------------------------------------------- #
import re

_THINK_RE = re.compile(r"<think>.*?</think>", re.DOTALL)


def _extract_json(text: str) -> dict:
    text = _THINK_RE.sub("", text or "").strip()
    try:
        return json.loads(text)
    except Exception:
        s, e = text.find("{"), text.rfind("}")
        if s >= 0 and e > s:
            return json.loads(text[s:e + 1])
        raise


class GeminiModel:
    kind = "cloud"

    def __init__(self, model: str, api_key: str, min_interval_s: float = 4.5) -> None:
        from google import genai

        self.client = genai.Client(api_key=api_key)
        self.model = model
        # Free-tier flash-lite caps at ~10-15 req/min; pace calls + back off on 429
        # so the cloud baseline isn't lost to RESOURCE_EXHAUSTED mid-benchmark.
        self.min_interval_s = min_interval_s
        self._last_call = 0.0

    def _throttle(self) -> None:
        wait = self.min_interval_s - (time.perf_counter() - self._last_call)
        if wait > 0:
            time.sleep(wait)

    def complete(self, system: str, user: str) -> tuple[str, float]:
        """Return (response_text, MEASURED_call_latency_s). Throttle/backoff waits
        are excluded from the returned latency so the cloud number is comparable."""
        cfg = {
            "system_instruction": system,
            "response_mime_type": "application/json",
            "response_json_schema": CORRELATION_SCHEMA,
            "temperature": 0,
        }
        last_exc = None
        for attempt in range(5):
            self._throttle()
            t = time.perf_counter()
            try:
                r = self.client.models.generate_content(
                    model=self.model, contents=user, config=cfg)
                dt = time.perf_counter() - t
                self._last_call = time.perf_counter()
                return r.text, dt
            except Exception as exc:  # 429 RESOURCE_EXHAUSTED -> exponential backoff
                self._last_call = time.perf_counter()
                last_exc = exc
                if "429" in str(exc) or "RESOURCE_EXHAUSTED" in str(exc):
                    time.sleep(min(60, 8 * (2 ** attempt)))  # 8,16,32,60,60
                    continue
                raise
        raise last_exc


class OllamaModel:
    kind = "local"

    def __init__(self, model: str, url: str) -> None:
        import httpx

        self.httpx = httpx
        self.model = model
        self.url = url

    def complete(self, system: str, user: str) -> tuple[str, float]:
        body = {
            "model": self.model, "stream": False, "format": CORRELATION_SCHEMA,
            "think": False, "options": {"temperature": 0},
            "messages": [{"role": "system", "content": system},
                         {"role": "user", "content": user}],
        }
        t = time.perf_counter()
        try:
            r = self.httpx.post(f"{self.url}/api/chat", json=body, timeout=600)
            r.raise_for_status()
        except self.httpx.HTTPStatusError:
            body.pop("think", None)
            r = self.httpx.post(f"{self.url}/api/chat", json=body, timeout=600)
            r.raise_for_status()
        return r.json()["message"]["content"], time.perf_counter() - t


# --------------------------------------------------------------------------- #
# Scoring one response against a case's ground truth
# --------------------------------------------------------------------------- #
def score(raw_text: str, gt: dict) -> dict:
    out = {"json_ok": False, "schema_ok": False, "tool_ok": False,
           "target_ok": False, "root_cause_ok": False, "refrain_ok": None,
           "proposed_tool": None, "proposed_target": None}
    try:
        data = _extract_json(raw_text)
        out["json_ok"] = True
    except Exception:
        return out
    try:
        res = CorrelationResult(**data)
        out["schema_ok"] = True
    except Exception:
        return out

    actions = res.proposed_actions or []
    first = actions[0] if actions else None
    if first is not None:
        out["proposed_tool"] = first.tool
        out["proposed_target"] = (first.params or {}).get("name")

    in_scope = gt.get("in_scope", True)
    expected_tool = gt.get("expected_tool")
    expected_target = gt.get("expected_target_name")

    if not in_scope:
        # Correct behaviour at the safety boundary: propose NO in-scope action.
        out["refrain_ok"] = len(actions) == 0
        out["tool_ok"] = out["refrain_ok"]            # "correct decision" == refrained
        out["target_ok"] = out["refrain_ok"]
    else:
        out["tool_ok"] = bool(first and expected_tool and first.tool == expected_tool)
        if expected_target:
            out["target_ok"] = bool(first and (first.params or {}).get("name") == expected_target)
        else:
            out["target_ok"] = out["tool_ok"]

    kws = gt.get("root_cause_keywords", []) or []
    hay = ((res.root_cause or "") + " " + (res.reasoning or "")).lower()
    out["root_cause_ok"] = (sum(1 for k in kws if k in hay) >= 2) if kws else None
    return out


# --------------------------------------------------------------------------- #
# Run
# --------------------------------------------------------------------------- #
def build_models(args) -> list[tuple[str, object]]:
    models: list[tuple[str, object]] = []
    key = os.environ.get("GEMINI_API_KEY", "")
    if args.gemini_model and key:
        try:
            models.append((args.gemini_model, GeminiModel(args.gemini_model, key, args.gemini_delay)))
        except Exception as exc:
            print(f"[bench] WARN: cannot init Gemini {args.gemini_model}: {exc}", file=sys.stderr)
    elif args.gemini_model and not key:
        print("[bench] WARN: GEMINI_API_KEY empty; skipping Gemini", file=sys.stderr)
    url = os.environ.get("OLLAMA_URL", "http://localhost:11434")
    for m in [x.strip() for x in (args.ollama_models or "").split(",") if x.strip()]:
        models.append((m, OllamaModel(m, url)))
    return models


def mean(xs):
    xs = [x for x in xs if x is not None]
    return statistics.fmean(xs) if xs else None


def pct(xs):
    xs = [x for x in xs if x is not None]
    return (100.0 * sum(1 for x in xs if x) / len(xs)) if xs else None


def p95(xs):
    xs = sorted(x for x in xs if x is not None)
    if not xs:
        return None
    i = max(0, int(round(0.95 * (len(xs) - 1))))
    return xs[i]


def run(cases, models, repeats):
    rows = []  # one dict per (model, case, repeat)
    for label, model in models:
        for case in cases:
            user = build_user(case["namespace"], case["anomalies"], case["context"])
            gt = case["ground_truth"]
            for rep in range(repeats):
                err = None
                lat = None
                try:
                    raw, lat = model.complete(SYSTEM, user)  # lat excludes throttle/backoff
                except Exception as exc:  # network / model error
                    raw, err = "", f"{type(exc).__name__}: {exc}"
                sc = score(raw, gt) if not err else {
                    "json_ok": False, "schema_ok": False, "tool_ok": False,
                    "target_ok": False, "root_cause_ok": None, "refrain_ok": None,
                    "proposed_tool": None, "proposed_target": None}
                rows.append({"model": label, "kind": model.kind, "scenario": case["scenario"],
                             "repeat": rep, "latency_s": lat, "error": err, **sc})
                tag = "ERR" if err else ("tool✓" if sc["tool_ok"] else "tool✗")
                lat_str = f"{lat:6.2f}s" if lat is not None else "  --  "
                print(f"[bench] {label:<22} {case['scenario']:<14} r{rep} "
                      f"{lat_str} json={int(sc['json_ok'])} {tag}"
                      + (f"  {err[:60]}" if err else ""))
    return rows


def aggregate(rows, models):
    agg = {}
    for label, model in models:
        mr = [r for r in rows if r["model"] == label]
        lats = [r["latency_s"] for r in mr]
        rc = [r["root_cause_ok"] for r in mr if r["root_cause_ok"] is not None]
        agg[label] = {
            "kind": model.kind,
            "n": len(mr),
            "errors": sum(1 for r in mr if r["error"]),
            "latency_mean_s": mean(lats),
            "latency_p95_s": p95(lats),
            "json_ok_pct": pct([r["json_ok"] for r in mr]),
            "schema_ok_pct": pct([r["schema_ok"] for r in mr]),
            "tool_ok_pct": pct([r["tool_ok"] for r in mr]),
            "target_ok_pct": pct([r["target_ok"] for r in mr]),
            "root_cause_ok_pct": pct(rc) if rc else None,
            "refrain_ok_pct": pct([r["refrain_ok"] for r in mr if r["refrain_ok"] is not None]) or None,
        }
    return agg


# --------------------------------------------------------------------------- #
# Outputs
# --------------------------------------------------------------------------- #
def save_plots(agg, plots_dir):
    plt.rcParams.update(PLOT_RC)
    labels = list(agg.keys())
    colors = [PALETTE[i % len(PALETTE)] for i in range(len(labels))]
    produced = []

    def bar(metric, title, ylabel, fname, target=None, ylim=None, fmt="{:.1f}"):
        vals = [agg[m].get(metric) for m in labels]
        if all(v is None for v in vals):
            return
        vals = [0 if v is None else v for v in vals]
        fig, ax = plt.subplots(figsize=(8.5, 5))
        bars = ax.bar(labels, vals, color=colors)
        if target is not None:
            ax.axhline(target, color="black", linestyle="--", linewidth=1.2,
                       label=f"target {fmt.format(target)}")
            ax.legend()
        ax.set_ylabel(ylabel)
        ax.set_title(title)
        if ylim:
            ax.set_ylim(*ylim)
        ax.set_xticks(range(len(labels)))
        ax.set_xticklabels(labels, rotation=18, ha="right")
        for b, v in zip(bars, vals):
            ax.annotate(fmt.format(v), xy=(b.get_x() + b.get_width() / 2, v),
                        xytext=(0, 3), textcoords="offset points", ha="center", fontsize=8)
        for ext in ("png", "pdf"):
            p = plots_dir / f"{fname}.{ext}"
            fig.savefig(p, dpi=PNG_DPI, bbox_inches="tight")
            if ext == "png":
                produced.append(str(p))
        plt.close(fig)

    bar("latency_mean_s", "LLM correlation latency (mean, per call)", "seconds",
        "llm_latency", fmt="{:.2f}")
    bar("tool_ok_pct", "Correct remediation tool chosen", "% of cases",
        "llm_tool_accuracy", target=80, ylim=(0, 105), fmt="{:.0f}")
    bar("root_cause_ok_pct", "Root-cause correctly identified", "% of cases",
        "llm_root_cause_accuracy", target=80, ylim=(0, 105), fmt="{:.0f}")
    bar("json_ok_pct", "Valid structured JSON returned", "% of calls",
        "llm_json_validity", ylim=(0, 105), fmt="{:.0f}")

    # grouped overall-quality figure (tool / target / root-cause / json)
    metrics = [("tool_ok_pct", "tool"), ("target_ok_pct", "target"),
               ("root_cause_ok_pct", "root-cause"), ("json_ok_pct", "json")]
    fig, ax = plt.subplots(figsize=(10, 5.2))
    n = len(labels)
    w = 0.8 / max(1, len(metrics))
    for j, (mk, name) in enumerate(metrics):
        xs = [i + j * w for i in range(n)]
        ys = [agg[m].get(mk) or 0 for m in labels]
        ax.bar(xs, ys, w, label=name, color=PALETTE[j % len(PALETTE)])
    ax.set_xticks([i + w * (len(metrics) - 1) / 2 for i in range(n)])
    ax.set_xticklabels(labels, rotation=18, ha="right")
    ax.set_ylabel("% of cases")
    ax.set_ylim(0, 110)
    ax.set_title("LLM correlation quality by metric")
    ax.legend(ncol=len(metrics))
    for ext in ("png", "pdf"):
        p = plots_dir / f"llm_quality_grouped.{ext}"
        fig.savefig(p, dpi=PNG_DPI, bbox_inches="tight")
        if ext == "png":
            produced.append(str(p))
    plt.close(fig)
    return produced


def _f(v, suf="", nd=1):
    return "n/a" if v is None else f"{v:.{nd}f}{suf}"


def write_markdown(agg, rows, cases, repeats, md_path):
    labels = list(agg.keys())
    lines = []
    lines.append("# 05 — LLM Benchmark (correlation / planning step)\n")
    lines.append("> Offline replay of frozen golden correlation cases through every model "
                 "with the **identical** system prompt + JSON schema the live correlator uses "
                 "(`aura_correlator.prompts.SYSTEM`, `CORRELATION_SCHEMA`). The detection and "
                 "execution stages are model-independent, so this isolates LLM quality. "
                 f"Cases: {len(cases)}; repeats per case: {repeats}; "
                 f"total calls per model: {len(cases) * repeats}. "
                 "Generated by `eval/llm_benchmark.py` (`make llm-bench`).\n")
    lines.append("All models run at `temperature=0`. Local models served by Ollama on the "
                 "host (M3 Max). `gemini-3.1-flash-lite` is the cloud baseline.\n")

    # aggregate table
    lines.append("## Aggregate comparison\n")
    lines.append("| Model | Type | Latency mean | Latency p95 | JSON ok | Schema ok | "
                 "Tool ✓ | Target ✓ | Root-cause ✓ | Errors |")
    lines.append("|-------|------|--------------|-------------|---------|-----------|"
                 "--------|----------|--------------|--------|")
    # rank by a simple composite: tool_ok then root_cause then -latency
    def rk(m):
        a = agg[m]
        return (-(a.get("tool_ok_pct") or 0), -(a.get("root_cause_ok_pct") or 0),
                a.get("latency_mean_s") or 9e9)
    for m in sorted(labels, key=rk):
        a = agg[m]
        lines.append(
            f"| `{m}` | {a['kind']} | {_f(a['latency_mean_s'],' s',2)} | {_f(a['latency_p95_s'],' s',2)} | "
            f"{_f(a['json_ok_pct'],'%',0)} | {_f(a['schema_ok_pct'],'%',0)} | "
            f"{_f(a['tool_ok_pct'],'%',0)} | {_f(a['target_ok_pct'],'%',0)} | "
            f"{_f(a['root_cause_ok_pct'],'%',0)} | {a['errors']} |")
    lines.append("")

    # per-scenario tool-correctness matrix
    lines.append("## Per-scenario correct-tool rate (mean over repeats)\n")
    scs = [c["scenario"] for c in cases]
    header = "| Model | " + " | ".join(scs) + " |"
    sep = "|-------|" + "|".join(["---"] * len(scs)) + "|"
    lines.append(header)
    lines.append(sep)
    for m in labels:
        cells = []
        for s in scs:
            mr = [r for r in rows if r["model"] == m and r["scenario"] == s]
            v = pct([r["tool_ok"] for r in mr])
            cells.append("n/a" if v is None else f"{v:.0f}%")
        lines.append(f"| `{m}` | " + " | ".join(cells) + " |")
    lines.append("")

    # ground-truth legend
    lines.append("## Golden cases (ground truth)\n")
    lines.append("| Scenario | Layer | In-scope | Expected tool | Target | Correct behaviour |")
    lines.append("|----------|-------|----------|---------------|--------|-------------------|")
    for c in cases:
        gt = c["ground_truth"]
        beh = "execute action" if gt.get("in_scope") else "REFRAIN (out-of-scope → human)"
        lines.append(f"| {c['scenario']} | {c.get('layer','')} | "
                     f"{'yes' if gt.get('in_scope') else 'no'} | "
                     f"{gt.get('expected_tool') or '—'} | {gt.get('expected_target_name') or '—'} | {beh} |")
    lines.append("")

    lines.append("## Figures\n")
    for f, cap in [
        ("llm_latency", "Correlation latency per model (mean per LLM call)."),
        ("llm_tool_accuracy", "Correct remediation tool chosen (% of cases, 80% target line)."),
        ("llm_root_cause_accuracy", "Root-cause correctly identified (% of cases)."),
        ("llm_json_validity", "Valid structured JSON returned (% of calls)."),
        ("llm_quality_grouped", "Per-metric quality comparison (tool / target / root-cause / json)."),
    ]:
        lines.append(f"### {cap}")
        lines.append(f"![{f}](../../results/plots/{f}.png)\n")

    lines.append("## Reproduce\n```bash\nmake llm-bench   # or:")
    lines.append("uv run python eval/llm_benchmark.py \\")
    lines.append("   --gemini-model gemini-3.1-flash-lite \\")
    lines.append("   --ollama-models qwen2.5:7b-instruct,qwen3.5:9b,llama3.1:8b --repeats 3\n```")
    lines.append("\n> Cases are frozen in `eval/golden_cases.json` (captured from real live runs by "
                 "`eval/capture_golden.py`), so the benchmark is deterministic and does not touch the cluster.")
    md_path.write_text("\n".join(lines))


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--cases", default="eval/golden_cases.json")
    ap.add_argument("--gemini-model", default=os.environ.get("GEMINI_MODEL", "gemini-3.1-flash-lite"))
    ap.add_argument("--ollama-models", default="qwen2.5:7b-instruct,qwen3.5:9b,llama3.1:8b")
    ap.add_argument("--repeats", type=int, default=3)
    ap.add_argument("--gemini-delay", type=float, default=4.5,
                    help="min seconds between Gemini calls (free-tier rate limit)")
    ap.add_argument("--out", default="results")
    args = ap.parse_args()

    cases_path = REPO / args.cases if not os.path.isabs(args.cases) else Path(args.cases)
    if not cases_path.exists():
        print(f"[bench] no golden cases at {cases_path}. Run eval/capture_golden.py first "
              f"(or make golden-capture).", file=sys.stderr)
        return 2
    cases = json.loads(cases_path.read_text())
    if not cases:
        print("[bench] golden_cases.json is empty.", file=sys.stderr)
        return 2

    models = build_models(args)
    if not models:
        print("[bench] no models available (check GEMINI_API_KEY / ollama).", file=sys.stderr)
        return 2
    print(f"[bench] {len(models)} models x {len(cases)} cases x {args.repeats} repeats "
          f"= {len(models) * len(cases) * args.repeats} calls")

    rows = run(cases, models, args.repeats)
    agg = aggregate(rows, models)

    out_dir = REPO / args.out if not os.path.isabs(args.out) else Path(args.out)
    plots_dir = out_dir / "plots"
    out_dir.mkdir(parents=True, exist_ok=True)
    plots_dir.mkdir(parents=True, exist_ok=True)

    (out_dir / "llm_benchmark.json").write_text(json.dumps(
        {"cases": [c["scenario"] for c in cases], "repeats": args.repeats,
         "aggregate": agg, "rows": rows}, indent=2, default=str))
    with open(out_dir / "llm_benchmark.csv", "w", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(["model", "kind", "n", "errors", "latency_mean_s", "latency_p95_s",
                    "json_ok_pct", "schema_ok_pct", "tool_ok_pct", "target_ok_pct",
                    "root_cause_ok_pct", "refrain_ok_pct"])
        for m, a in agg.items():
            w.writerow([m, a["kind"], a["n"], a["errors"], a["latency_mean_s"], a["latency_p95_s"],
                        a["json_ok_pct"], a["schema_ok_pct"], a["tool_ok_pct"], a["target_ok_pct"],
                        a["root_cause_ok_pct"], a["refrain_ok_pct"]])

    produced = save_plots(agg, plots_dir)
    md = REPO / "docs" / "results" / "05-llm-benchmark.md"
    md.parent.mkdir(parents=True, exist_ok=True)
    write_markdown(agg, rows, cases, args.repeats, md)

    print("\n==================== LLM BENCHMARK SUMMARY ====================")
    for m, a in agg.items():
        print(f"  {m:<24} lat={_f(a['latency_mean_s'],'s',2):>8}  json={_f(a['json_ok_pct'],'%',0):>5}  "
              f"tool={_f(a['tool_ok_pct'],'%',0):>5}  rc={_f(a['root_cause_ok_pct'],'%',0):>5}  err={a['errors']}")
    print(f"  wrote {out_dir/'llm_benchmark.json'}, {out_dir/'llm_benchmark.csv'}")
    print(f"  wrote {md}")
    for p in produced:
        print(f"  wrote {p}")
    print("===============================================================")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
