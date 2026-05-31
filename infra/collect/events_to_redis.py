"""Read tab-separated `kubectl get events -w -o jsonpath` lines, push to aura.logs.raw (source=k8s_event).

Expected columns (| delimited): namespace | kind | name | type | reason | message
OOMKilled / FailedScheduling / BackOff etc. only appear here, never in pod stdout.
"""
import json
import os
import sys
import time

import redis
from dotenv import load_dotenv

load_dotenv()
r = redis.from_url(os.environ.get("REDIS_URL", "redis://localhost:6379/0"), decode_responses=True)

for line in sys.stdin:
    line = line.rstrip("\n")
    if not line.strip():
        continue
    parts = line.split("|", 5)
    while len(parts) < 6:
        parts.append("")
    ns, kind, name, etype, reason, msg = parts[0], parts[1], parts[2], parts[3], parts[4], parts[5].strip()
    r.xadd(
        "aura.logs.raw",
        {
            "ts": str(time.time()),
            "source": "k8s_event",
            "namespace": ns,
            "pod": name,
            "container": "",
            "message": f"{reason}: {msg}" if reason else msg,
            "labels": json.dumps({"type": etype, "kind": kind, "reason": reason}),
        },
        maxlen=100000,
        approximate=True,
    )
