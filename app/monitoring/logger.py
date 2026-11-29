"""Logging terstruktur (JSONL) + ringkasan metrik. Semua string diredaksi dari PII sebelum ditulis."""
from __future__ import annotations

import json
import threading
from collections import Counter, defaultdict
from datetime import datetime, timezone

from app import config
from app.guardrails.masking import redact

_lock = threading.Lock()


def _clean(value):
    if isinstance(value, str):
        return redact(value)
    if isinstance(value, dict):
        return {k: _clean(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_clean(v) for v in value]
    return value


def log_event(event: str, **fields) -> None:
    record = {"ts": datetime.now(timezone.utc).isoformat(timespec="milliseconds"), "event": event, **_clean(fields)}
    path = config.LOG_PATH
    path.parent.mkdir(parents=True, exist_ok=True)
    with _lock, path.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(record, ensure_ascii=False, default=str) + "\n")


def read_events(limit: int | None = None) -> list[dict]:
    path = config.LOG_PATH
    if not path.exists():
        return []
    events = []
    with path.open(encoding="utf-8") as fh:
        for line in fh:
            try:
                events.append(json.loads(line))
            except json.JSONDecodeError:
                continue
    return events[-limit:] if limit else events


def _pct(values: list[float], q: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    return round(ordered[min(len(ordered) - 1, int(q * len(ordered)))], 1)


def summarize(events: list[dict]) -> dict:
    llm = [e for e in events if e["event"] == "llm_call"]
    tools = [e for e in events if e["event"] == "tool_call"]
    guards = [e for e in events if e["event"] == "guardrail"]
    responses = [e for e in events if e["event"] == "response"]

    per_tool: dict[str, dict] = defaultdict(lambda: {"calls": 0, "errors": 0, "latencies": []})
    for e in tools:
        t = per_tool[e.get("tool", "?")]
        t["calls"] += 1
        t["errors"] += 0 if e.get("ok") else 1
        t["latencies"].append(e.get("latency_ms", 0))

    return {
        "requests": len([e for e in events if e["event"] == "request"]),
        "responses_by_status": dict(Counter(e.get("status") for e in responses)),
        "llm": {
            "calls": len(llm),
            "errors": sum(1 for e in llm if not e.get("ok", True)),
            "tokens_in": sum(e.get("tokens_in", 0) or 0 for e in llm),
            "tokens_out": sum(e.get("tokens_out", 0) or 0 for e in llm),
            "latency_p50_ms": _pct([e.get("latency_ms", 0) for e in llm], 0.5),
            "latency_p95_ms": _pct([e.get("latency_ms", 0) for e in llm], 0.95),
            "by_provider": dict(Counter(e.get("provider") for e in llm)),
        },
        "tools": {
            name: {"calls": v["calls"], "errors": v["errors"], "latency_p50_ms": _pct(v["latencies"], 0.5),
                   "latency_p95_ms": _pct(v["latencies"], 0.95)}
            for name, v in per_tool.items()
        },
        "guardrails": dict(Counter(f"{e.get('stage')}:{e.get('verdict')}" for e in guards if e.get("verdict") != "allow")),
        "approvals": dict(Counter(e.get("decision") for e in events if e["event"] == "approval")),
    }
