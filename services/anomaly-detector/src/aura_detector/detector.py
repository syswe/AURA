import collections
import hashlib
import json
import re
import time

from .config import settings
from .parser import Parser

_DEP_RE = re.compile(r"-[a-f0-9]{6,10}-[a-z0-9]{4,5}$")  # deployment -> replicaset+pod suffix
_STS_RE = re.compile(r"-\d+$")                            # statefulset -> ordinal suffix


def derive_deployment(pod: str, labels: dict) -> str:
    if labels.get("app"):
        return labels["app"]
    if not pod:
        return ""
    stripped = _DEP_RE.sub("", pod)
    if stripped != pod:
        return stripped
    return _STS_RE.sub("", pod)


class Detector:
    """Two unsupervised signals over Drain3 templates: template-novelty + frequency-spike."""

    def __init__(self) -> None:
        self.parser = Parser()
        self.start = time.time()
        self.win: dict = collections.defaultdict(collections.deque)   # (tid,ns) -> deque[ts]
        self.baseline: dict = collections.defaultdict(float)          # (tid,ns) -> EWMA window count
        self.samples: dict = collections.defaultdict(lambda: collections.deque(maxlen=3))  # tid -> raw msgs
        self.sev = re.compile(settings.severity_regex)
        self.focus = {n for n in settings.focus_namespaces.split(",") if n}
        self.template_count = 0
        # Template ids seen during cold-start = the learned "normal" baseline. A severe log whose template
        # is NOT in this frozen set is novel — and this fires on EVERY run (unlike Drain3's one-shot cluster_created).
        self.baseline_templates: set = set()

    @property
    def shadow(self) -> bool:
        return (time.time() - self.start) < settings.cold_start_sec

    def process(self, entry: dict) -> list:
        ns = entry.get("namespace", "")
        if self.focus and ns not in self.focus:
            return []
        msg = entry.get("message", "")
        if not msg:
            return []
        pod = entry.get("pod", "")
        container = entry.get("container", "")
        try:
            labels = json.loads(entry.get("labels", "{}"))
        except Exception:
            labels = {}

        p = self.parser.process(msg)
        tid = p["template_id"]
        if p["change_type"] == "cluster_created":
            self.template_count += 1
        if self.shadow:
            self.baseline_templates.add(tid)  # freeze the "normal" template set during cold-start
        self.samples[tid].append(msg)
        dep = derive_deployment(pod, labels)

        key = (tid, ns)
        now = time.time()
        dq = self.win[key]
        dq.append(now)
        cutoff = now - settings.window_sec
        while dq and dq[0] < cutoff:
            dq.popleft()
        count = len(dq)
        base = self.baseline[key]

        anomalies = []
        if not self.shadow:
            if tid not in self.baseline_templates and self.sev.search(msg):
                anomalies.append(self._mk("novelty", 1.0, ns, pod, container, dep, p, count, base))
            elif base > 0 and count > max(settings.spike_factor * base, settings.spike_min) and self.sev.search(msg):
                score = min(1.0, count / ((base + 1) * 10))
                anomalies.append(self._mk("frequency_spike", max(0.5, score), ns, pod, container, dep, p, count, base))

        # Slow EWMA so a spike doesn't immediately raise its own baseline.
        self.baseline[key] = (0.05 * count + 0.95 * base) if base > 0 else count
        return anomalies

    def _mk(self, method, score, ns, pod, container, dep, p, count, base) -> dict:
        fp = hashlib.sha1(f"{p['template_id']}:{ns}:{dep}".encode()).hexdigest()[:16]
        return {
            "method": method,
            "score": round(score, 3),
            "scope": {"namespace": ns, "pod": pod, "container": container, "deployment": dep},
            "evidence": {
                "template": p["template"],
                "template_id": p["template_id"],
                "sample_logs": list(self.samples[p["template_id"]]),
                "window_count": count,
                "baseline_count": round(base, 2),
            },
            "fingerprint": fp,
        }
