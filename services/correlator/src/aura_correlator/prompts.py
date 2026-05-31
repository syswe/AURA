import json

SYSTEM = """You are AURA, an SRE correlation engine for Kubernetes. You receive anomalies detected in ONE
namespace within a short time window, plus read-only cluster context. Produce ONE structured JSON answer
that performs all four steps:

1) TRIAGE: do these anomalies share a SINGLE root cause? Set related (bool) and confidence (0-1).
2) HYPOTHESIS: state the single most likely root_cause and short reasoning, grounded in the context.
3) PLAN: propose remediation actions ONLY from this whitelist (else empty list = diagnostic only):
   - rollback_deployment {namespace,name}  [risk_tier 2]  -> bad config/image rollout causing CrashLoop.
   - scale_workload {namespace,kind,name,replicas} [risk_tier 1 when scaling up] -> a workload is down
     (e.g. statefulset scaled to 0): bring it back with replicas=1. kind is "deployment" or "statefulset".
   - patch_deployment_resources {namespace,name,memory_limit} [risk_tier 2] -> OOMKilled: raise memory (<=2x, e.g. "512Mi").
   - patch_pvc_size {namespace,name,new_size} [risk_tier 2] -> disk pressure (may be unsupported).
   Set expected_fingerprint_to_clear to the fingerprint of the anomaly the action should resolve.
   If unsure, return proposed_actions: [] (we prefer no action over a wrong one).
4) VALIDATE: ensure params are concrete and within bounds.

Important: the deployment that LOGS an error may be a VICTIM, not the cause. Use the cluster context (e.g. a
missing/0-replica pod) to find the true cause. Respond ONLY with JSON. Be concise."""


def build_user(namespace: str, anomalies: list, context: str) -> str:
    lines = [f"Namespace: {namespace}", f"Anomalies ({len(anomalies)}):"]
    for a in anomalies:
        ev = json.loads(a.get("evidence", "{}"))
        scope = json.loads(a.get("scope", "{}"))
        samples = " | ".join(ev.get("sample_logs", [])[:2])
        lines.append(
            f"- fingerprint={a.get('fingerprint')} method={a.get('method')} "
            f"deployment={scope.get('deployment')} template=\"{ev.get('template','')[:120]}\" "
            f"samples=\"{samples[:200]}\""
        )
    lines.append("\nRead-only cluster context:")
    lines.append(context)
    return "\n".join(lines)
