import json
import time
import uuid

from .config import settings


class Publisher:
    def __init__(self, r) -> None:
        self.r = r

    def publish(self, a: dict) -> bool:
        """Dedup by fingerprint (60s TTL), then XADD to aura.anomalies. Returns True if published."""
        fp = a["fingerprint"]
        if not self.r.set(f"aura.dedup:{fp}", "1", nx=True, ex=settings.dedup_ttl_sec):
            return False
        self.r.xadd(
            settings.anomaly_stream,
            {
                "anomaly_id": str(uuid.uuid4()),
                "ts": str(time.time()),
                "method": a["method"],
                "score": str(a["score"]),
                "scope": json.dumps(a["scope"]),
                "evidence": json.dumps(a["evidence"]),
                "fingerprint": fp,
            },
            maxlen=10000,
            approximate=True,
        )
        return True
