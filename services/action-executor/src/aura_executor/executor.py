import json
import threading
import time

import redis
from loguru import logger

from .config import TOOL_PARAMS, TOOL_TIERS, settings
from .mcp_client import mcp_call


def audit(r, **kw) -> None:
    kw["ts"] = str(time.time())
    r.xadd(settings.audit_stream, {k: str(v) for k, v in kw.items()}, maxlen=5000, approximate=True)


def outcome(r, correlation_id, tool, status, checked=0) -> None:
    r.xadd(settings.outcome_stream, {
        "correlation_id": correlation_id or "", "tool": tool or "", "status": status,
        "checked_after_sec": str(checked), "ts": str(time.time()),
    }, maxlen=5000, approximate=True)


def _blast_radius(ns: str) -> int:
    try:
        return len(json.loads(mcp_call("get_pods", namespace=ns)))
    except Exception:
        return 0


def _is_err(s: str) -> bool:
    s = (s or "").strip()
    return s.startswith("ERROR") or '"error"' in s


def _verify_after(r, correlation_id, tool, fingerprint, exec_ts) -> None:
    """Closed loop: after a delay (> dedup TTL), did the same anomaly fingerprint re-appear?"""
    wait = max(settings.verify_after_sec, 75)

    def _run():
        time.sleep(wait)
        recur = any(
            float(f.get("ts", 0)) > exec_ts and f.get("fingerprint") == fingerprint
            for _eid, f in r.xrevrange(settings.anomaly_stream, count=300)
        ) if fingerprint else False
        status = "failed" if recur else "success"
        outcome(r, correlation_id, tool, status, wait)
        logger.warning(f"OUTCOME[{correlation_id}] {tool} -> {status} (verified after {wait}s)")

    threading.Thread(target=_run, daemon=True).start()


def _execute(r, correlation_id, base, tool, params, fingerprint) -> None:
    clean = {k: v for k, v in params.items() if k in TOOL_PARAMS.get(tool, [])}
    dry = mcp_call(tool, dry_run=True, **clean)
    if _is_err(dry):
        audit(r, **base, decision="dry_run_failed", dry_run=True, result=dry[:200])
        outcome(r, correlation_id, tool, "failed")
        logger.warning(f"DRY-RUN FAILED {tool} {clean}: {dry[:120]}")
        return
    res = mcp_call(tool, dry_run=False, **clean)
    if _is_err(res):
        audit(r, **base, decision="exec_failed", dry_run=False, result=res[:200])
        outcome(r, correlation_id, tool, "failed")
        return
    audit(r, **base, decision="executed", dry_run=False, result=res[:200])
    logger.warning(f"EXECUTED {tool} {clean} (cid {correlation_id})")
    _verify_after(r, correlation_id, tool, fingerprint, time.time())


def handle_action(r, correlation_id, ns, a) -> None:
    tool = a.get("tool", "")
    params = dict(a.get("params", {}))
    params.setdefault("namespace", ns)
    pns = params.get("namespace", ns)
    fingerprint = a.get("expected_fingerprint_to_clear", "")

    tier = TOOL_TIERS.get(tool, 3)
    br = _blast_radius(pns)
    if br > settings.blast_radius_limit:
        tier += 1  # blast-radius escalation
    base = {"correlation_id": correlation_id, "tool": tool, "params": json.dumps(params),
            "tier": tier, "blast_radius": br}

    if pns not in settings.allowed_namespaces.split(","):
        audit(r, **base, decision="reject_namespace", dry_run=False, result="namespace not allowed")
        outcome(r, correlation_id, tool, "rejected")
        return
    if tier >= 4:
        audit(r, **base, decision="reject_T4", dry_run=False, result="forbidden")
        outcome(r, correlation_id, tool, "rejected")
        logger.warning(f"REJECTED T4 {tool} (cid {correlation_id})")
        return
    if tier == 3:
        aid = f"{correlation_id}-{tool}"
        r.hset(f"aura.approval:{aid}", mapping={
            "correlation_id": correlation_id or "", "tool": tool, "params": json.dumps(params),
            "tier": str(tier), "ns": pns, "fingerprint": fingerprint,
        })
        r.sadd("aura.approvals.pending", aid)
        audit(r, **base, decision="queued_approval", dry_run=False, result="awaiting human")
        outcome(r, correlation_id, tool, "queued")
        logger.warning(f"QUEUED for approval (T3) {tool} (cid {correlation_id})")
        return
    if tier == 2:
        ck = f"aura.cooldown:{pns}:{tool}"
        if not r.set(ck, "1", nx=True, ex=settings.cooldown_sec):
            audit(r, **base, decision="cooldown_block", dry_run=False, result="in cooldown")
            outcome(r, correlation_id, tool, "queued")
            logger.warning(f"COOLDOWN block {tool} ns={pns} (cid {correlation_id})")
            return

    _execute(r, correlation_id, base, tool, params, fingerprint)


def run_loop() -> None:
    r = redis.from_url(settings.redis_url, decode_responses=True)
    try:
        r.xgroup_create(settings.action_stream, "executor", id="$", mkstream=True)
    except redis.ResponseError as e:
        if "BUSYGROUP" not in str(e):
            raise
    logger.info("executor up; consuming aura.actions")
    while True:
        try:
            resp = r.xreadgroup("executor", "e1", {settings.action_stream: ">"}, count=10, block=2000)
        except redis.ResponseError as e:
            if "NOGROUP" in str(e):  # stream/group was deleted (e.g. manual cleanup) — recreate and retry
                try:
                    r.xgroup_create(settings.action_stream, "executor", id="$", mkstream=True)
                except redis.ResponseError:
                    pass
                continue
            raise
        if not resp:
            continue
        for _stream, entries in resp:
            for eid, f in entries:
                try:
                    for a in json.loads(f.get("proposed_actions", "[]")):
                        handle_action(r, f.get("correlation_id"), f.get("namespace"), a)
                except Exception as e:  # noqa: BLE001
                    logger.error(f"action handling failed: {e}")
                r.xack(settings.action_stream, "executor", eid)
