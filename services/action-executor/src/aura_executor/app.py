import json
import threading
from contextlib import asynccontextmanager

import redis
from fastapi import FastAPI
from fastapi.responses import HTMLResponse, RedirectResponse

from .config import settings
from .executor import _execute, audit, outcome, run_loop

r = redis.from_url(settings.redis_url, decode_responses=True)


@asynccontextmanager
async def lifespan(app: FastAPI):
    threading.Thread(target=run_loop, daemon=True).start()  # consumer loop in a thread (mcp_call uses asyncio.run)
    yield


app = FastAPI(title="aura-executor", lifespan=lifespan)


@app.get("/healthz")
def healthz():
    return {"status": "ok"}


@app.get("/approvals", response_class=HTMLResponse)
def approvals():
    rows = ""
    for aid in sorted(r.smembers("aura.approvals.pending")):
        d = r.hgetall(f"aura.approval:{aid}")
        rows += (f"<tr><td>{aid}</td><td>{d.get('tool')}</td><td>{d.get('params')}</td>"
                 f"<td>T{d.get('tier')}</td>"
                 f"<td><a href='/approvals/{aid}/approve'>APPROVE</a> | "
                 f"<a href='/approvals/{aid}/reject'>REJECT</a></td></tr>")
    return ("<h2>AURA — pending approvals (Tier 3)</h2>"
            f"<table border=1 cellpadding=6>{rows or '<tr><td>(none)</td></tr>'}</table>")


@app.get("/approvals/{aid}/approve")
def approve(aid: str):
    d = r.hgetall(f"aura.approval:{aid}")
    if d:
        base = {"correlation_id": d["correlation_id"], "tool": d["tool"], "params": d["params"],
                "tier": d["tier"], "blast_radius": 0}
        _execute(r, d["correlation_id"], base, d["tool"], json.loads(d["params"]), d.get("fingerprint", ""))
        r.srem("aura.approvals.pending", aid)
        r.delete(f"aura.approval:{aid}")
    return RedirectResponse("/approvals", status_code=303)


@app.get("/approvals/{aid}/reject")
def reject(aid: str):
    d = r.hgetall(f"aura.approval:{aid}")
    if d:
        outcome(r, d["correlation_id"], d["tool"], "rejected")
        audit(r, correlation_id=d["correlation_id"], tool=d["tool"], decision="human_rejected", result="operator rejected")
        r.srem("aura.approvals.pending", aid)
        r.delete(f"aura.approval:{aid}")
    return RedirectResponse("/approvals", status_code=303)


@app.get("/audit/recent")
def audit_recent(limit: int = 20):
    return [f for _eid, f in r.xrevrange(settings.audit_stream, count=limit)]
