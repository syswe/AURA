import collections
import json
import time
import uuid

import redis
from loguru import logger

from aura_executor.mcp_client import mcp_call  # reuse the MCP client from the executor package

from .config import settings
from .llm_provider import get_provider
from .prompts import SYSTEM, build_user
from .schemas import CORRELATION_SCHEMA, CorrelationResult


def _latest_id(r) -> str:
    last = r.xrevrange(settings.anomaly_stream, count=1)
    return last[0][0] if last else "0-0"


def _gather_context(namespace: str, deployments: set) -> str:
    parts = [f"PODS:\n{mcp_call('get_pods', namespace=namespace)}"]
    for dep in sorted(d for d in deployments if d):
        parts.append(f"DEPLOYMENT {dep}:\n{mcp_call('get_deployment', namespace=namespace, name=dep)}")
    parts.append(f"PVC:\n{mcp_call('get_pvc', namespace=namespace)}")
    return "\n".join(parts)


def correlate(r, provider, namespace: str, group: list) -> None:
    deployments = {json.loads(a.get("scope", "{}")).get("deployment", "") for a in group}
    context = _gather_context(namespace, deployments)
    user = build_user(namespace, group, context)
    raw = provider.complete_json(SYSTEM, user, CORRELATION_SCHEMA)
    result = CorrelationResult(**raw)  # validate/coerce

    correlation_id = str(uuid.uuid4())[:8]
    r.xadd(settings.action_stream, {
        "correlation_id": correlation_id,
        "ts": str(time.time()),
        "namespace": namespace,
        "anomaly_ids": json.dumps([a.get("fingerprint") for a in group]),
        "related": str(result.related),
        "confidence": str(result.confidence),
        "root_cause": result.root_cause,
        "reasoning": result.reasoning,
        "proposed_actions": json.dumps([a.model_dump() for a in result.proposed_actions]),
    }, maxlen=5000, approximate=True)
    logger.warning(
        f"CORRELATION[{correlation_id}] ns={namespace} root='{result.root_cause[:70]}' "
        f"actions={[a.tool for a in result.proposed_actions]}"
    )


def run_loop() -> None:
    r = redis.from_url(settings.redis_url, decode_responses=True)
    provider = get_provider()
    last_id = _latest_id(r)
    buffer: collections.deque = collections.deque()   # (ts, anomaly)
    ns_cooldown: dict = {}
    logger.info(f"correlator up; window={settings.correlation_window_sec}s cooldown={settings.correlation_cooldown_sec}s")

    def _ns_of(a):
        try:
            return json.loads(a.get("scope", "{}")).get("namespace", "")
        except Exception:
            return ""

    while True:
        try:
            resp = r.xread({settings.anomaly_stream: last_id}, count=100, block=settings.poll_sec * 1000)
            now = time.time()
            new = []
            if resp:
                for _stream, entries in resp:
                    for eid, fields in entries:
                        last_id = eid
                        new.append(fields)
                        buffer.append((now, fields))
            while buffer and now - buffer[0][0] > settings.correlation_window_sec:
                buffer.popleft()
            if not new:
                continue

            for ns in {_ns_of(a) for a in new}:
                if now - ns_cooldown.get(ns, 0) < settings.correlation_cooldown_sec:
                    continue
                group = [a for _ts, a in buffer if _ns_of(a) == ns]
                if not group:
                    continue
                correlate(r, provider, ns, group)
                ns_cooldown[ns] = now
        except Exception as e:  # noqa: BLE001 — never let the loop die silently
            logger.error(f"correlator loop error: {type(e).__name__}: {e}")
            time.sleep(2)
