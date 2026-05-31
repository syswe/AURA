"""Read `stern --output json` lines from stdin, push to Redis stream aura.logs.raw (source=log)."""
import json
import os
import sys
import time

import redis
from dotenv import load_dotenv

load_dotenv()
r = redis.from_url(os.environ.get("REDIS_URL", "redis://localhost:6379/0"), decode_responses=True)

for line in sys.stdin:
    line = line.strip()
    if not line:
        continue
    try:
        o = json.loads(line)
    except Exception:
        continue
    msg = (o.get("message") or "").rstrip("\n")
    if not msg:
        continue
    r.xadd(
        "aura.logs.raw",
        {
            "ts": str(time.time()),
            "source": "log",
            "namespace": o.get("namespace", ""),
            "pod": o.get("podName", ""),
            "container": o.get("containerName", ""),
            "message": msg,
            "labels": json.dumps(o.get("labels", {}) or {}),
        },
        maxlen=100000,
        approximate=True,
    )
