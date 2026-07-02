"""AURA k8s MCP server (FastMCP, stdio). Thin, whitelisted, namespace-scoped, param-bounded kubectl wrappers.

The small/owned tool surface IS the safety contribution: only these tools exist, each bounded in-function.
Run: python -m aura_executor.mcp_servers.k8s_server  (spawned over stdio by the client).
"""
import json
import os
import subprocess

from mcp.server.fastmcp import FastMCP

ALLOWED = {n for n in os.environ.get("ALLOWED_NAMESPACES", "demo,aura-system").split(",") if n}
mcp = FastMCP("aura-k8s")


def _ns_ok(ns: str) -> bool:
    return ns in ALLOWED


def _kubectl(args: list, dry_run: bool = False) -> str:
    cmd = ["kubectl"] + args + (["--dry-run=server"] if dry_run else [])
    p = subprocess.run(cmd, capture_output=True, text=True, timeout=30)
    return p.stdout.strip() if p.returncode == 0 else f"ERROR: {p.stderr.strip()}"


def _to_mi(s: str) -> int:
    if not s:
        return 0
    s = s.strip()
    try:
        if s.endswith("Gi"):
            return int(float(s[:-2]) * 1024)
        if s.endswith("Mi"):
            return int(float(s[:-2]))
        if s.endswith("Ki"):
            return int(float(s[:-2]) / 1024)
        return int(float(s)) // (1024 * 1024)
    except Exception:
        return 0


# ---------- READ ----------
@mcp.tool()
def get_pods(namespace: str, selector: str = "") -> str:
    """List pods (name, phase, restartCount, waiting/terminated reason) in a namespace."""
    if not _ns_ok(namespace):
        return json.dumps({"error": "namespace not allowed"})
    args = ["get", "pods", "-n", namespace, "-o", "json"] + (["-l", selector] if selector else [])
    out = _kubectl(args)
    try:
        pods = []
        for p in json.loads(out).get("items", []):
            cs = (p.get("status", {}).get("containerStatuses") or [{}])[0]
            pods.append({
                "name": p["metadata"]["name"],
                "phase": p["status"].get("phase"),
                "restarts": cs.get("restartCount", 0),
                "waiting": (cs.get("state", {}) or {}).get("waiting", {}).get("reason"),
                "lastTerminated": (cs.get("lastState", {}) or {}).get("terminated", {}).get("reason"),
            })
        return json.dumps(pods)
    except Exception:
        return out


@mcp.tool()
def get_pvc(namespace: str, name: str = "") -> str:
    """Get PVC(s) with phase / requested / capacity."""
    if not _ns_ok(namespace):
        return json.dumps({"error": "namespace not allowed"})
    args = ["get", "pvc", "-n", namespace, "-o", "json"] + ([name] if name else [])
    out = _kubectl(args)
    try:
        data = json.loads(out)
        items = data.get("items", [data])
        return json.dumps([{
            "name": p["metadata"]["name"],
            "phase": p["status"].get("phase"),
            "requested": p["spec"]["resources"]["requests"]["storage"],
            "capacity": p.get("status", {}).get("capacity", {}).get("storage"),
        } for p in items])
    except Exception:
        return out


@mcp.tool()
def get_workloads(namespace: str) -> str:
    """List ALL deployments and statefulsets in a namespace with desired/ready replicas.

    Lets the correlator spot a dependency that is DOWN (0 ready / 0 desired) even
    when it has no running pods - e.g. a reverse proxy scaled to 0 that another
    workload's logs blame as 'upstream unreachable'.
    """
    if not _ns_ok(namespace):
        return json.dumps({"error": "namespace not allowed"})
    out = []
    for kind in ("deploy", "statefulset"):
        res = _kubectl(["get", kind, "-n", namespace, "-o", "json"])
        try:
            for d in json.loads(res).get("items", []):
                out.append({
                    "kind": "deployment" if kind == "deploy" else "statefulset",
                    "name": d["metadata"]["name"],
                    "desired": d.get("spec", {}).get("replicas"),
                    "ready": d.get("status", {}).get("readyReplicas", 0),
                })
        except Exception:
            pass
    return json.dumps(out)


@mcp.tool()
def get_deployment(namespace: str, name: str) -> str:
    """Get a deployment's replicas, image, and container resource limits."""
    if not _ns_ok(namespace):
        return json.dumps({"error": "namespace not allowed"})
    out = _kubectl(["get", "deploy", name, "-n", namespace, "-o", "json"])
    try:
        d = json.loads(out)
        c = d["spec"]["template"]["spec"]["containers"][0]
        return json.dumps({
            "name": name,
            "replicas": d["spec"].get("replicas"),
            "ready": d.get("status", {}).get("readyReplicas", 0),
            "image": c.get("image"),
            "resources": c.get("resources", {}),
        })
    except Exception:
        return out


# ---------- WRITE ----------
@mcp.tool()
def rollback_deployment(namespace: str, name: str, dry_run: bool = False) -> str:
    """[T2] Roll a deployment back to its previous revision (fixes a bad config/image rollout)."""
    if not _ns_ok(namespace):
        return json.dumps({"error": "namespace not allowed"})
    if dry_run:  # rollout undo has no server dry-run; preview the revision history instead
        return _kubectl(["rollout", "history", f"deployment/{name}", "-n", namespace])
    return _kubectl(["rollout", "undo", f"deployment/{name}", "-n", namespace])


@mcp.tool()
def scale_workload(namespace: str, kind: str, name: str, replicas: int, dry_run: bool = False) -> str:
    """[T1 scale-up / T2] Scale a deployment or statefulset to N replicas (0-10)."""
    if not _ns_ok(namespace):
        return json.dumps({"error": "namespace not allowed"})
    if kind.lower() not in ("deployment", "deploy", "statefulset", "sts"):
        return json.dumps({"error": "kind must be deployment|statefulset"})
    if not 0 <= replicas <= 10:
        return json.dumps({"error": "replicas out of bounds (0-10)"})
    return _kubectl(["scale", f"{kind}/{name}", "-n", namespace, f"--replicas={replicas}"], dry_run=dry_run)


@mcp.tool()
def patch_deployment_resources(namespace: str, name: str, memory_limit: str, dry_run: bool = False) -> str:
    """[T2] Set a deployment container's memory limit (bounded to <= 2x current)."""
    if not _ns_ok(namespace):
        return json.dumps({"error": "namespace not allowed"})
    cur = _kubectl(["get", "deploy", name, "-n", namespace,
                    "-o", "jsonpath={.spec.template.spec.containers[0].resources.limits.memory}"])
    if _to_mi(cur) and _to_mi(memory_limit) > 2 * _to_mi(cur):
        return json.dumps({"error": f"memory_limit {memory_limit} exceeds 2x current {cur}"})
    patch = json.dumps({"spec": {"template": {"spec": {"containers": [
        {"name": name, "resources": {"limits": {"memory": memory_limit}}}]}}}})
    return _kubectl(["patch", "deploy", name, "-n", namespace, "--type", "strategic", "-p", patch], dry_run=dry_run)


@mcp.tool()
def patch_pvc_size(namespace: str, name: str, new_size: str, dry_run: bool = False) -> str:
    """[T2] Increase a PVC's storage request (<= 2x). NOTE: local-path lacks online expansion (may not take effect)."""
    if not _ns_ok(namespace):
        return json.dumps({"error": "namespace not allowed"})
    cur = _kubectl(["get", "pvc", name, "-n", namespace, "-o", "jsonpath={.spec.resources.requests.storage}"])
    if _to_mi(cur) and _to_mi(new_size) > 2 * _to_mi(cur):
        return json.dumps({"error": f"new_size {new_size} exceeds 2x current {cur}"})
    patch = json.dumps({"spec": {"resources": {"requests": {"storage": new_size}}}})
    return _kubectl(["patch", "pvc", name, "-n", namespace, "-p", patch], dry_run=dry_run)


# ---------- FORBIDDEN ----------
@mcp.tool()
def delete_resource(namespace: str, kind: str, name: str) -> str:
    """[T4 FORBIDDEN] Deletion is never permitted by AURA - exists only to prove the T4 guard."""
    return json.dumps({"error": "forbidden: T4 deletion is not permitted"})


if __name__ == "__main__":
    mcp.run()
