from __future__ import annotations

import contextvars
import inspect
import threading
import time
from collections import deque
from typing import Any

from crucible.sim.world_bus import WorldBus

_ACTIVE_OBSERVER: contextvars.ContextVar["LiveTelemetryCollector | None"] = contextvars.ContextVar(
    "crucible_active_telemetry",
    default=None,
)
_TAP_LOCK = threading.Lock()
_TAP_INSTALLED = False


class LiveTelemetryCollector:
    """Thread/async-safe live telemetry accumulator fed by traces.jsonl + WorldBus ContextVar tap."""

    def __init__(self, *, run_id: str, max_traces: int = 40, max_series: int = 90) -> None:
        self.run_id = run_id
        self.started_monotonic = time.monotonic()
        self.total_requests = 0
        self.status_2xx = 0
        self.status_3xx = 0
        self.status_4xx = 0
        self.status_5xx = 0
        self.network_errors = 0

        self._recent_ts: deque[float] = deque()
        self._recent_lats: deque[float] = deque(maxlen=500)
        self._ep_lats: dict[str, deque[float]] = {}
        self._ep_hits: dict[str, int] = {}
        self._ep_errs: dict[str, int] = {}
        self._agent_last_seen: dict[str, float] = {}

        self.recent_traces: deque[dict[str, Any]] = deque(maxlen=max_traces)
        self.series: deque[dict[str, Any]] = deque(maxlen=max_series)

        # WorldBus live stats
        self.wb_published = 0
        self.wb_processed = 0
        self.wb_dropped = 0
        self.wb_event_types: set[str] = set()
        self.wb_queues: dict[str, int] = {}
        self._bus_ref: WorldBus | None = None

    def record_trace(self, ev: dict[str, Any]) -> None:
        now = time.monotonic()
        self.total_requests += 1
        self._recent_ts.append(now)

        st = ev.get("status_code")
        ep = str(ev.get("endpoint_id") or ev.get("path") or "unknown")
        self._ep_hits[ep] = self._ep_hits.get(ep, 0) + 1

        if isinstance(st, int):
            if 200 <= st < 300:
                self.status_2xx += 1
            elif 300 <= st < 400:
                self.status_3xx += 1
            elif 400 <= st < 500:
                self.status_4xx += 1
                self._ep_errs[ep] = self._ep_errs.get(ep, 0) + 1
            elif st >= 500:
                self.status_5xx += 1
                self._ep_errs[ep] = self._ep_errs.get(ep, 0) + 1
        else:
            self.network_errors += 1
            self._ep_errs[ep] = self._ep_errs.get(ep, 0) + 1

        lat = ev.get("latency_ms")
        lat_val: float | None = None
        if isinstance(lat, (int, float)):
            lat_val = float(lat)
            self._recent_lats.append(lat_val)
            buf = self._ep_lats.get(ep)
            if buf is None:
                buf = deque(maxlen=200)
                self._ep_lats[ep] = buf
            buf.append(lat_val)

        aid = ev.get("agent_id")
        if aid:
            self._agent_last_seen[str(aid)] = now

        self.recent_traces.appendleft({
            "ts": ev.get("timestamp"),
            "agent_id": aid,
            "method": ev.get("method"),
            "endpoint_id": ep,
            "status_code": st,
            "latency_ms": round(lat_val, 1) if lat_val is not None else None,
        })

    def record_wb_publish(self, bus: WorldBus, event_type: str) -> None:
        self._bus_ref = bus
        self.wb_event_types.add(event_type)
        self.wb_published += 1
        self._refresh_bus_depths(bus)

    def record_wb_ack(self, bus: WorldBus) -> None:
        self._bus_ref = bus
        self.wb_processed += 1
        self._refresh_bus_depths(bus)

    def record_wb_expire(self, bus: WorldBus) -> None:
        self._bus_ref = bus
        self.wb_dropped += 1
        self._refresh_bus_depths(bus)

    def _refresh_bus_depths(self, bus: WorldBus) -> None:
        try:
            depths: dict[str, int] = {}
            for ev_type in self.wb_event_types:
                depths[ev_type] = int(bus.queue_depth(ev_type))
            self.wb_queues = depths
        except Exception:
            pass

    def _percentile(self, vals: list[float], p: float) -> float:
        if not vals:
            return 0.0
        s = sorted(vals)
        idx = min(len(s) - 1, max(0, int(round((p / 100.0) * (len(s) - 1)))))
        return round(s[idx], 1)

    def snapshot(self, *, append_point: bool = True) -> dict[str, Any]:
        now = time.monotonic()
        elapsed = max(0.001, now - self.started_monotonic)

        # Sliding 3s RPS window
        cutoff = now - 3.0
        while self._recent_ts and self._recent_ts[0] < cutoff:
            self._recent_ts.popleft()
        live_rps = round(len(self._recent_ts) / min(3.0, elapsed), 2)

        # Active agents seen in last 4s
        active_cutoff = now - 4.0
        active_agents = sum(1 for ts in self._agent_last_seen.values() if ts >= active_cutoff)

        lat_list = list(self._recent_lats)
        p50 = self._percentile(lat_list, 50)
        p95 = self._percentile(lat_list, 95)

        if self._bus_ref is not None:
            self._refresh_bus_depths(self._bus_ref)

        point = {
            "t": round(elapsed, 1),
            "rps": live_rps,
            "p50_ms": p50,
            "p95_ms": p95,
            "reqs": self.total_requests,
            "wb_depth": sum(self.wb_queues.values()),
        }
        if append_point:
            self.series.append(point)

        endpoints = [
            {
                "endpoint": ep,
                "hits": hits,
                "errors": self._ep_errs.get(ep, 0),
                "p50_ms": self._percentile(list(self._ep_lats.get(ep, [])), 50),
                "p95_ms": self._percentile(list(self._ep_lats.get(ep, [])), 95),
                "max_ms": round(max(self._ep_lats[ep]), 1) if self._ep_lats.get(ep) else 0.0,
            }
            for ep, hits in self._ep_hits.items()
        ]
        endpoints.sort(key=lambda x: x["p95_ms"], reverse=True)

        return {
            "elapsed_seconds": round(elapsed, 1),
            "total_requests": self.total_requests,
            "achieved_rps": live_rps,
            "p50_ms": p50,
            "p95_ms": p95,
            "active_agents": active_agents,
            "unique_agents": len(self._agent_last_seen),
            "status_2xx": self.status_2xx,
            "status_3xx": self.status_3xx,
            "status_4xx": self.status_4xx,
            "status_5xx": self.status_5xx,
            "network_errors": self.network_errors,
            "world_bus_published": self.wb_published,
            "world_bus_processed": self.wb_processed,
            "world_bus_dropped": self.wb_dropped,
            "world_bus_queues": dict(self.wb_queues),
            "endpoints": endpoints[:16],
            "series": list(self.series),
            "recent_traces": list(self.recent_traces),
        }


def set_active_observer(observer: LiveTelemetryCollector | None) -> contextvars.Token[LiveTelemetryCollector | None]:
    return _ACTIVE_OBSERVER.set(observer)


def reset_active_observer(token: contextvars.Token[LiveTelemetryCollector | None]) -> None:
    _ACTIVE_OBSERVER.reset(token)


def install_world_bus_tap() -> None:
    """Install a ContextVar-scoped WorldBus tap once; inert when no observer is active."""
    global _TAP_INSTALLED
    with _TAP_LOCK:
        if _TAP_INSTALLED:
            return

        orig_publish = WorldBus.publish
        if inspect.iscoroutinefunction(orig_publish):
            async def _wrapped_publish(self: WorldBus, *args: Any, **kwargs: Any) -> Any:
                res = await orig_publish(self, *args, **kwargs)
                obs = _ACTIVE_OBSERVER.get()
                if obs is not None:
                    try:
                        ev_type = str(kwargs.get("event_type") or getattr(res, "event_type", "event"))
                        obs.record_wb_publish(self, ev_type)
                    except Exception:
                        pass
                return res
            WorldBus.publish = _wrapped_publish  # type: ignore[method-assign]

        orig_ack = WorldBus.ack
        if inspect.iscoroutinefunction(orig_ack):
            async def _wrapped_ack(self: WorldBus, *args: Any, **kwargs: Any) -> Any:
                res = await orig_ack(self, *args, **kwargs)
                obs = _ACTIVE_OBSERVER.get()
                if obs is not None:
                    try:
                        obs.record_wb_ack(self)
                    except Exception:
                        pass
                return res
            WorldBus.ack = _wrapped_ack  # type: ignore[method-assign]
        else:
            def _wrapped_ack_sync(self: WorldBus, *args: Any, **kwargs: Any) -> Any:
                res = orig_ack(self, *args, **kwargs)
                obs = _ACTIVE_OBSERVER.get()
                if obs is not None:
                    try:
                        obs.record_wb_ack(self)
                    except Exception:
                        pass
                return res
            WorldBus.ack = _wrapped_ack_sync  # type: ignore[method-assign]

        orig_expire = WorldBus.expire
        if inspect.iscoroutinefunction(orig_expire):
            async def _wrapped_expire(self: WorldBus, *args: Any, **kwargs: Any) -> Any:
                res = await orig_expire(self, *args, **kwargs)
                obs = _ACTIVE_OBSERVER.get()
                if obs is not None:
                    try:
                        obs.record_wb_expire(self)
                    except Exception:
                        pass
                return res
            WorldBus.expire = _wrapped_expire  # type: ignore[method-assign]
        else:
            def _wrapped_expire_sync(self: WorldBus, *args: Any, **kwargs: Any) -> Any:
                res = orig_expire(self, *args, **kwargs)
                obs = _ACTIVE_OBSERVER.get()
                if obs is not None:
                    try:
                        obs.record_wb_expire(self)
                    except Exception:
                        pass
                return res
            WorldBus.expire = _wrapped_expire_sync  # type: ignore[method-assign]

        _TAP_INSTALLED = True
