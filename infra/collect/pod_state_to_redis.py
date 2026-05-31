"""Poll pod status every 5s and emit termination/crashloop signals to aura.logs.raw (source=k8s_event).

OOMKilled / Error live in containerStatuses[].lastState.terminated.reason (NOT in `kubectl get events`),
and CrashLoopBackOff is in state.waiting.reason. This watcher surfaces them as text log lines so the
detector's novelty+frequency signals fire. Deduped on (pod, container, reason, restartCount).
"""
import json
import os
import subprocess
import time

import redis
from dotenv import load_dotenv

load_dotenv()
r = redis.from_url(os.environ.get("REDIS_URL", "redis://localhost:6379/0"), decode_responses=True)
NAMESPACES = set(os.environ.get("ALLOWED_NAMESPACES", "demo,aura-system").split(","))
seen: set = set()


def emit(ns, pod, container, level, reason, msg, rc):
    r.xadd(
        "aura.logs.raw",
        {
            "ts": str(time.time()),
            "source": "k8s_event",
            "namespace": ns,
            "pod": pod,
            "container": container,
            "message": f"{level} {reason}: {msg}",
            "labels": json.dumps({"reason": reason, "restartCount": rc}),
        },
        maxlen=100000,
        approximate=True,
    )


while True:
    try:
        out = subprocess.run(
            ["kubectl", "get", "pods", "-A", "-o", "json"],
            capture_output=True, text=True, timeout=10,
        ).stdout
        for pod in json.loads(out).get("items", []):
            ns = pod["metadata"]["namespace"]
            if ns not in NAMESPACES:
                continue
            name = pod["metadata"]["name"]
            for cs in pod.get("status", {}).get("containerStatuses", []) or []:
                c = cs.get("name", "")
                rc = cs.get("restartCount", 0)
                term = (cs.get("lastState") or {}).get("terminated")
                if term and term.get("reason"):
                    reason = term["reason"]
                    key = (name, c, reason, rc)
                    if key not in seen:
                        seen.add(key)
                        level = "ERROR" if reason in ("OOMKilled", "Error") else "WARN"
                        emit(ns, name, c, level, reason, f"container {c} terminated (restartCount={rc})", rc)
                wait = (cs.get("state") or {}).get("waiting")
                if wait and wait.get("reason") in ("CrashLoopBackOff", "ImagePullBackOff", "ErrImagePull"):
                    reason = wait["reason"]
                    key = (name, c, "waiting", reason, rc)
                    if key not in seen:
                        seen.add(key)
                        emit(ns, name, c, "ERROR", reason, f"container {c} (restartCount={rc})", rc)
    except Exception:
        pass
    time.sleep(5)
