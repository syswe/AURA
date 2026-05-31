"""AURA live dashboard — one screen showing logs -> anomalies -> LLM actions -> outcomes.
Run: uv run streamlit run services/dashboard/src/aura_dashboard/app.py
"""
import json
import os
import time

import redis
import streamlit as st

r = redis.from_url(os.environ.get("REDIS_URL", "redis://localhost:6379/0"), decode_responses=True)
st.set_page_config(page_title="AURA-Cloud", layout="wide")


def rows(stream, n=15):
    try:
        return [f for _id, f in r.xrevrange(stream, count=n)]
    except Exception:
        return []


def jloads(s, default):
    try:
        return json.loads(s)
    except Exception:
        return default


st.title("AURA-Cloud — autonomous remediation pipeline")

outs = rows("aura.action_outcomes", 200)
succ = sum(1 for o in outs if o.get("status") == "success")
done = sum(1 for o in outs if o.get("status") in ("success", "failed"))
c1, c2, c3, c4, c5 = st.columns(5)
c1.metric("logs", r.xlen("aura.logs.raw") if r.exists("aura.logs.raw") else 0)
c2.metric("anomalies", r.xlen("aura.anomalies") if r.exists("aura.anomalies") else 0)
c3.metric("LLM plans", r.xlen("aura.actions") if r.exists("aura.actions") else 0)
c4.metric("remediations", done)
c5.metric("success ratio", f"{(succ / done * 100) if done else 0:.0f}%")

left, right = st.columns(2)
with left:
    st.subheader("🔎 anomalies (NLP detector)")
    st.dataframe([{
        "method": a.get("method"),
        "ns": jloads(a.get("scope", "{}"), {}).get("namespace"),
        "deployment": jloads(a.get("scope", "{}"), {}).get("deployment"),
        "template": jloads(a.get("evidence", "{}"), {}).get("template", "")[:55],
    } for a in rows("aura.anomalies", 12)], use_container_width=True, hide_index=True)

    st.subheader("🧠 LLM correlations + plans")
    st.dataframe([{
        "cid": a.get("correlation_id"),
        "root_cause": a.get("root_cause", "")[:70],
        "actions": ", ".join(t.get("tool", "") for t in jloads(a.get("proposed_actions", "[]"), [])),
    } for a in rows("aura.actions", 8)], use_container_width=True, hide_index=True)

with right:
    st.subheader("🛡️ executor audit (risk gating)")
    st.dataframe([{
        "decision": a.get("decision"),
        "tool": a.get("tool"),
        "tier": a.get("tier"),
        "dry_run": a.get("dry_run"),
    } for a in rows("aura.audit", 12)], use_container_width=True, hide_index=True)

    st.subheader("✅ outcomes (closed-loop verify)")
    st.dataframe([{
        "tool": o.get("tool"),
        "status": o.get("status"),
        "checked_after": o.get("checked_after_sec"),
    } for o in rows("aura.action_outcomes", 8)], use_container_width=True, hide_index=True)

st.subheader("📜 recent logs + events (unified stream)")
st.dataframe([{
    "source": l.get("source"),
    "ns": l.get("namespace"),
    "pod": l.get("pod", "")[:32],
    "message": l.get("message", "")[:90],
} for l in rows("aura.logs.raw", 15)], use_container_width=True, hide_index=True)

time.sleep(2)
st.rerun()
