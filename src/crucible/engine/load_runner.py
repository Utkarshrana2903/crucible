from __future__ import annotations

import asyncio
import json
import os
import random
import re
import shutil
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal
from uuid import uuid4

import httpx

from crucible.compiler.schemas import JourneyStep, UserJourney
from crucible.core.graph_schema import AuthSchemeType
from crucible.engine.http_tools import (
    COMMON_TOKEN_KEYS,
    build_request_url,
    extract_jsonpath,
    interpolate_value,
)

DURATION_TOKEN_RE = re.compile(r"(\d+(?:\.\d+)?)\s*(ms|s|m|h)", re.IGNORECASE)
UNIT_MULTIPLIERS: dict[str, float] = {
    "ms": 0.001,
    "s": 1.0,
    "m": 60.0,
    "h": 3600.0,
}


@dataclass(slots=True)
class LoadRunResult:
    """Normalized summary produced by either native k6 or the Python fallback load runner."""

    engine: Literal["k6", "python_fallback"]
    summary_path: Path
    duration_seconds: float
    total_requests: int = 0
    requests_per_second: float = 0.0
    error_rate: float = 0.0
    rate_5xx: float = 0.0
    avg_ms: float = 0.0
    p50_ms: float = 0.0
    p90_ms: float = 0.0
    p95_ms: float = 0.0
    p99_ms: float = 0.0
    max_ms: float = 0.0
    exit_code: int = 0
    thresholds_breached: bool = False
    notes: list[str] = field(default_factory=list)


def parse_duration_seconds(duration: str) -> float:
    """Parse k6-style duration strings (`30s`, `1m30s`, `500ms`) into positive float seconds."""
    cleaned = duration.strip()
    if not cleaned:
        raise ValueError("Duration string cannot be empty.")

    try:
        numeric = float(cleaned)
        if numeric <= 0:
            raise ValueError("Duration must be positive.")
        return numeric
    except ValueError:
        pass

    pos = 0
    total = 0.0
    for match in DURATION_TOKEN_RE.finditer(cleaned):
        if match.start() != pos:
            raise ValueError(f"Invalid duration syntax: '{duration}'")
        amount = float(match.group(1))
        unit = match.group(2).lower()
        total += amount * UNIT_MULTIPLIERS[unit]
        pos = match.end()

    if pos != len(cleaned) or total <= 0:
        raise ValueError(f"Invalid duration syntax: '{duration}'")
    return total


def _percentile(sorted_values: list[float], pct: float) -> float:
    if not sorted_values:
        return 0.0
    if len(sorted_values) == 1:
        return round(sorted_values[0], 2)
    rank = (pct / 100.0) * (len(sorted_values) - 1)
    lo = int(rank)
    hi = min(lo + 1, len(sorted_values) - 1)
    frac = rank - lo
    val = sorted_values[lo] + (sorted_values[hi] - sorted_values[lo]) * frac
    return round(val, 2)


def _pick_weighted_journey(
    journeys: list[UserJourney],
    rng: random.Random,
) -> UserJourney:
    total_weight = sum(max(1, j.weight) for j in journeys)
    roll = rng.uniform(0, total_weight)
    for journey in journeys:
        roll -= max(1, journey.weight)
        if roll <= 0:
            return journey
    return journeys[0]


def _extract_k6_metrics(
    raw_summary: dict[str, Any],
    *,
    engine: Literal["k6", "python_fallback"],
    summary_path: Path,
    duration_seconds: float,
    exit_code: int,
    thresholds_breached: bool,
    notes: list[str] | None = None,
) -> LoadRunResult:
    metrics = raw_summary.get("metrics") if isinstance(raw_summary, dict) else {}
    if not isinstance(metrics, dict):
        metrics = {}

    def _vals(metric_name: str) -> dict[str, Any]:
        entry = metrics.get(metric_name)
        if isinstance(entry, dict):
            inner = entry.get("values")
            if isinstance(inner, dict):
                return inner
            return entry
        return {}

    reqs = _vals("http_reqs")
    dur = _vals("http_req_duration")
    failed = _vals("http_req_failed")
    rate_5xx = _vals("crucible_5xx_rate")

    total_reqs = int(reqs.get("count", 0) or 0)
    rps = float(reqs.get("rate", 0.0) or 0.0)
    if rps == 0.0 and total_reqs > 0 and duration_seconds > 0:
        rps = round(total_reqs / duration_seconds, 2)

    return LoadRunResult(
        engine=engine,
        summary_path=summary_path,
        duration_seconds=round(duration_seconds, 2),
        total_requests=total_reqs,
        requests_per_second=round(rps, 2),
        error_rate=round(float(failed.get("rate", failed.get("value", 0.0)) or 0.0), 4),
        rate_5xx=round(float(rate_5xx.get("rate", rate_5xx.get("value", 0.0)) or 0.0), 4),
        avg_ms=round(float(dur.get("avg", 0.0) or 0.0), 2),
        p50_ms=round(float(dur.get("med", dur.get("p(50)", 0.0)) or 0.0), 2),
        p90_ms=round(float(dur.get("p(90)", 0.0) or 0.0), 2),
        p95_ms=round(float(dur.get("p(95)", 0.0) or 0.0), 2),
        p99_ms=round(float(dur.get("p(99)", 0.0) or 0.0), 2),
        max_ms=round(float(dur.get("max", 0.0) or 0.0), 2),
        exit_code=exit_code,
        thresholds_breached=thresholds_breached,
        notes=list(notes or []),
    )


async def run_k6_subprocess(
    *,
    load_script_path: Path,
    target_base_url: str,
    summary_path: Path,
    vus: int = 10,
    duration: str = "30s",
    k6_binary: str = "k6",
) -> LoadRunResult:
    """Execute a compiled `load_test.js` via the native `k6` CLI and parse `k6_summary.json`."""
    summary_path.parent.mkdir(parents=True, exist_ok=True)
    env = dict(os.environ)
    env["TARGET_URL"] = target_base_url.rstrip("/")
    env["CRUCIBLE_SUMMARY_PATH"] = str(summary_path.resolve())

    cmd = [
        k6_binary,
        "run",
        "--vus",
        str(vus),
        "--duration",
        duration,
        str(load_script_path.resolve()),
    ]

    started = time.perf_counter()
    proc = await asyncio.create_subprocess_exec(
        *cmd,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        env=env,
    )
    stdout_bytes, stderr_bytes = await proc.communicate()
    elapsed = max(0.001, time.perf_counter() - started)
    exit_code = int(proc.returncode or 0)

    notes: list[str] = []
    # k6 exits with 99 when thresholds fail — this is a completed run, not a subprocess crash
    thresholds_breached = exit_code == 99
    if thresholds_breached:
        notes.append("k6 reported one or more threshold breaches (exit code 99).")
    elif exit_code != 0:
        stderr_tail = stderr_bytes.decode("utf-8", errors="ignore").strip()[-300:]
        notes.append(f"k6 exited with code {exit_code}: {stderr_tail or 'unknown error'}")

    raw_summary: dict[str, Any] = {}
    if summary_path.is_file():
        try:
            raw_summary = json.loads(summary_path.read_text(encoding="utf-8"))
        except ValueError:
            notes.append(f"Failed to parse k6 summary JSON at {summary_path}.")
    else:
        # Fallback: try parsing compact JSON printed to stdout by handleSummary
        stdout_text = stdout_bytes.decode("utf-8", errors="ignore").strip()
        if stdout_text.startswith("{"):
            try:
                raw_summary = json.loads(stdout_text)
                summary_path.write_text(json.dumps(raw_summary, indent=2), encoding="utf-8")
            except ValueError:
                pass

    return _extract_k6_metrics(
        raw_summary,
        engine="k6",
        summary_path=summary_path,
        duration_seconds=elapsed,
        exit_code=exit_code,
        thresholds_breached=thresholds_breached,
        notes=notes,
    )


async def _execute_vu_step(
    *,
    client: httpx.AsyncClient,
    base_url: str,
    step: JourneyStep,
    session_vars: dict[str, Any],
    session_cookies: dict[str, str],
    vu_id: int,
    iteration: int,
    timeout_seconds: float,
) -> tuple[float, bool, bool]:
    """Run one background VU step; returns (latency_ms, is_failed, is_5xx_or_network)."""
    idem_key = f"crucible-bg-{vu_id}-{iteration}-{step.step_name}-{uuid4().hex[:6]}"
    url = build_request_url(
        base_url,
        step.path,
        step.path_params,
        session_vars,
        idempotency_key=idem_key,
    )
    headers: dict[str, str] = {
        str(k): str(v)
        for k, v in interpolate_value(
            step.headers,
            session_vars,
            idempotency_key=idem_key,
            preserve_types=False,
        ).items()
    }
    lower_headers = {k.lower() for k in headers}

    if session_cookies and "cookie" not in lower_headers:
        headers["Cookie"] = "; ".join(f"{k}={v}" for k, v in session_cookies.items())
        lower_headers.add("cookie")

    if step.auth_scheme != AuthSchemeType.NONE and session_vars.get("auth_token"):
        tok = str(session_vars["auth_token"])
        if step.auth_scheme == AuthSchemeType.BEARER_JWT and "authorization" not in lower_headers:
            headers["Authorization"] = f"Bearer {tok}"
        elif step.auth_scheme == AuthSchemeType.API_KEY_HEADER and "x-api-key" not in lower_headers:
            headers["X-API-Key"] = tok

    raw_query = interpolate_value(
        step.query_params,
        session_vars,
        idempotency_key=idem_key,
        preserve_types=True,
    )
    query = {k: v for k, v in raw_query.items() if v is not None and v != ""}

    body = (
        interpolate_value(
            step.body,
            session_vars,
            idempotency_key=idem_key,
            preserve_types=True,
        )
        if step.body is not None
        else None
    )

    kwargs: dict[str, Any] = {
        "method": step.method.value,
        "url": url,
        "headers": headers,
        "params": query or None,
        "timeout": timeout_seconds,
    }
    if isinstance(body, (dict, list)):
        kwargs["json"] = body
    elif isinstance(body, (str, bytes)):
        kwargs["content"] = body

    start = time.perf_counter()
    try:
        resp = await client.request(**kwargs)
        latency_ms = (time.perf_counter() - start) * 1000.0
        for ck_name, ck_val in resp.cookies.items():
            session_cookies[str(ck_name)] = str(ck_val)

        if step.extractors and resp.content:
            try:
                parsed = resp.json()
            except ValueError:
                parsed = None
            for ext in step.extractors:
                val = extract_jsonpath(parsed, ext.jsonpath) if parsed is not None else None
                if val is None and step.is_auth_step and isinstance(parsed, dict):
                    for key in COMMON_TOKEN_KEYS:
                        if parsed.get(key) is not None:
                            val = parsed[key]
                            break
                if val is not None:
                    session_vars[ext.var_name] = val
                elif 200 <= resp.status_code < 300 and ext.fallback is not None:
                    session_vars.setdefault(ext.var_name, ext.fallback)

        is_5xx = resp.status_code >= 500
        is_failed = resp.status_code >= 400
        return latency_ms, is_failed, is_5xx
    except httpx.HTTPError:
        latency_ms = (time.perf_counter() - start) * 1000.0
        return latency_ms, True, True


async def run_python_load_fallback(
    *,
    journeys: list[UserJourney],
    target_base_url: str,
    summary_path: Path,
    vus: int = 10,
    duration: str = "30s",
    http_client: httpx.AsyncClient | None = None,
    timeout_seconds: float = 15.0,
    think_time_scale: float = 1.0,
    max_iterations_per_vu: int | None = None,
    stop_event: asyncio.Event | None = None,
    notes: list[str] | None = None,
) -> LoadRunResult:
    """Zero-dependency async Python background load generator emitting k6-compatible summary JSON."""
    if not journeys:
        raise ValueError("Cannot run background load: at least one UserJourney is required.")

    duration_s = parse_duration_seconds(duration)
    base_url = target_base_url.rstrip("/")
    summary_path.parent.mkdir(parents=True, exist_ok=True)

    latencies: list[float] = []
    total_reqs = 0
    failed_reqs = 0
    error_5xx_reqs = 0

    owns_client = http_client is None
    client = http_client or httpx.AsyncClient(
        limits=httpx.Limits(max_connections=max(vus * 2, 20), max_keepalive_connections=vus),
        timeout=timeout_seconds,
    )

    started = time.perf_counter()
    deadline = time.monotonic() + duration_s

    async def _vu_worker(vu_id: int) -> None:
        nonlocal total_reqs, failed_reqs, error_5xx_reqs
        rng = random.Random(vu_id + 1337)
        iteration = 0

        while time.monotonic() < deadline:
            if stop_event is not None and stop_event.is_set():
                break
            if max_iterations_per_vu is not None and iteration >= max_iterations_per_vu:
                break

            journey = _pick_weighted_journey(journeys, rng)
            session_vars: dict[str, Any] = {}
            session_cookies: dict[str, str] = {}

            for step in journey.steps:
                if time.monotonic() >= deadline or (stop_event is not None and stop_event.is_set()):
                    break
                lat_ms, is_failed, is_5xx = await _execute_vu_step(
                    client=client,
                    base_url=base_url,
                    step=step,
                    session_vars=session_vars,
                    session_cookies=session_cookies,
                    vu_id=vu_id,
                    iteration=iteration,
                    timeout_seconds=timeout_seconds,
                )
                latencies.append(lat_ms)
                total_reqs += 1
                if is_failed:
                    failed_reqs += 1
                if is_5xx:
                    error_5xx_reqs += 1

                if think_time_scale > 0.0 and step.think_time_ms > 0:
                    sleep_s = (step.think_time_ms / 1000.0) * think_time_scale
                    remaining = deadline - time.monotonic()
                    if remaining > 0:
                        await asyncio.sleep(min(sleep_s, remaining))

            iteration += 1

    try:
        await asyncio.gather(*[_vu_worker(i + 1) for i in range(max(1, vus))])
    finally:
        if owns_client:
            await client.aclose()

    elapsed = max(0.001, time.perf_counter() - started)
    sorted_lat = sorted(latencies)
    avg_ms = round(sum(sorted_lat) / len(sorted_lat), 2) if sorted_lat else 0.0
    min_ms = round(sorted_lat[0], 2) if sorted_lat else 0.0
    max_ms = round(sorted_lat[-1], 2) if sorted_lat else 0.0
    p50_ms = _percentile(sorted_lat, 50.0)
    p90_ms = _percentile(sorted_lat, 90.0)
    p95_ms = _percentile(sorted_lat, 95.0)
    p99_ms = _percentile(sorted_lat, 99.0)

    error_rate = (failed_reqs / total_reqs) if total_reqs else 0.0
    rate_5xx = (error_5xx_reqs / total_reqs) if total_reqs else 0.0
    rps = total_reqs / elapsed

    k6_compatible_summary: dict[str, Any] = {
        "engine": "python_fallback",
        "vus": vus,
        "duration_seconds": round(elapsed, 2),
        "metrics": {
            "http_reqs": {
                "type": "counter",
                "values": {"count": total_reqs, "rate": round(rps, 2)},
            },
            "http_req_duration": {
                "type": "trend",
                "values": {
                    "avg": avg_ms,
                    "min": min_ms,
                    "med": p50_ms,
                    "max": max_ms,
                    "p(90)": p90_ms,
                    "p(95)": p95_ms,
                    "p(99)": p99_ms,
                },
            },
            "http_req_failed": {
                "type": "rate",
                "values": {
                    "rate": round(error_rate, 4),
                    "passes": failed_reqs,
                    "fails": total_reqs - failed_reqs,
                },
            },
            "crucible_5xx_rate": {
                "type": "rate",
                "values": {
                    "rate": round(rate_5xx, 4),
                    "passes": error_5xx_reqs,
                    "fails": total_reqs - error_5xx_reqs,
                },
            },
        },
    }
    summary_path.write_text(json.dumps(k6_compatible_summary, indent=2), encoding="utf-8")

    thresholds_breached = rate_5xx > 0.0 or error_rate >= 0.05 or p95_ms >= 500.0
    return _extract_k6_metrics(
        k6_compatible_summary,
        engine="python_fallback",
        summary_path=summary_path,
        duration_seconds=elapsed,
        exit_code=99 if thresholds_breached else 0,
        thresholds_breached=thresholds_breached,
        notes=notes,
    )


async def run_background_load(
    *,
    load_script_path: Path | None,
    journeys: list[UserJourney],
    target_base_url: str,
    summary_path: Path,
    vus: int = 10,
    duration: str = "30s",
    prefer_python_fallback: bool = False,
    k6_binary: str | None = None,
    http_client: httpx.AsyncClient | None = None,
    timeout_seconds: float = 15.0,
    think_time_scale: float = 1.0,
    max_iterations_per_vu: int | None = None,
    stop_event: asyncio.Event | None = None,
) -> LoadRunResult:
    """Run native k6 if available, or fall back cleanly to the async Python VU load generator."""
    resolved_k6 = k6_binary or shutil.which("k6")
    use_k6 = (
        not prefer_python_fallback
        and http_client is None
        and resolved_k6 is not None
        and load_script_path is not None
        and load_script_path.is_file()
    )

    if use_k6 and resolved_k6 is not None and load_script_path is not None:
        return await run_k6_subprocess(
            load_script_path=load_script_path,
            target_base_url=target_base_url,
            summary_path=summary_path,
            vus=vus,
            duration=duration,
            k6_binary=resolved_k6,
        )

    notes: list[str] = []
    if prefer_python_fallback:
        notes.append("Background load ran with built-in async Python engine (requested).")
    elif http_client is None and resolved_k6 is None:
        notes.append("k6 binary not found on PATH — ran built-in async Python background load fallback.")

    return await run_python_load_fallback(
        journeys=journeys,
        target_base_url=target_base_url,
        summary_path=summary_path,
        vus=vus,
        duration=duration,
        http_client=http_client,
        timeout_seconds=timeout_seconds,
        think_time_scale=think_time_scale,
        max_iterations_per_vu=max_iterations_per_vu,
        stop_event=stop_event,
        notes=notes,
    )