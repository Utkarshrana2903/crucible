from __future__ import annotations

import asyncio
import csv
import json
import os
import re
import shutil
import subprocess
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

DB_CONTAINER_HINTS = ("postgres", "mysql", "mariadb", "mongo", "redis", "sqlite", "db", "database")


def _parse_mem_mb(raw: str) -> float:
    """Parse docker stats MemUsage left side like '128.4MiB / 7.7GiB' -> MB."""
    part = raw.split("/", 1)[0].strip()
    m = re.match(r"^([\d.]+)\s*([A-Za-z]+)", part)
    if not m:
        return 0.0
    val = float(m.group(1))
    unit = m.group(2).lower()
    if unit.startswith("g"):
        return round(val * 1024.0, 2)
    if unit.startswith("k"):
        return round(val / 1024.0, 2)
    if unit == "b":
        return round(val / (1024.0 * 1024.0), 4)
    return round(val, 2)


def _parse_pct(raw: str) -> float:
    try:
        return round(float(raw.replace("%", "").strip()), 2)
    except Exception:
        return 0.0


def _sample_crucible_proc() -> tuple[float, float]:
    """Return (cpu_pct, rss_mb) for the current Crucible Python process."""
    try:
        import psutil  # type: ignore

        proc = psutil.Process(os.getpid())
        cpu = round(proc.cpu_percent(interval=None), 2)
        ram_mb = round(proc.memory_info().rss / (1024.0 * 1024.0), 2)
        return cpu, ram_mb
    except Exception:
        return 0.0, 0.0


def _sample_docker_stats() -> tuple[float, float, float, float, int]:
    """Return (app_cpu_pct, app_ram_mb, db_cpu_pct, db_ram_mb, container_count)."""
    if not shutil.which("docker"):
        return 0.0, 0.0, 0.0, 0.0, 0
    try:
        res = subprocess.run(
            ["docker", "stats", "--no-stream", "--format", "{{json .}}"],
            capture_output=True,
            text=True,
            timeout=4,
        )
        if res.returncode != 0 or not res.stdout.strip():
            return 0.0, 0.0, 0.0, 0.0, 0
    except Exception:
        return 0.0, 0.0, 0.0, 0.0, 0

    app_cpu = app_ram = db_cpu = db_ram = 0.0
    count = 0
    for ln in res.stdout.strip().splitlines():
        try:
            row = json.loads(ln)
        except Exception:
            continue
        name = str(row.get("Name") or "").lower()
        cpu = _parse_pct(str(row.get("CPUPerc") or "0"))
        ram = _parse_mem_mb(str(row.get("MemUsage") or "0MiB"))
        count += 1
        if any(h in name for h in DB_CONTAINER_HINTS):
            db_cpu += cpu
            db_ram += ram
        else:
            app_cpu += cpu
            app_ram += ram
    return round(app_cpu, 2), round(app_ram, 2), round(db_cpu, 2), round(db_ram, 2), count


class ResourceSampler:
    """Async 2-second sampler writing `resource_metrics.csv` inside a simulation run directory."""

    FIELDNAMES = [
        "timestamp",
        "elapsed_s",
        "phase",
        "crucible_cpu_pct",
        "crucible_ram_mb",
        "event_loop_lag_ms",
        "app_cpu_pct",
        "app_ram_mb",
        "db_cpu_pct",
        "db_ram_mb",
        "docker_containers",
    ]

    def __init__(self, out_csv: Path, interval_seconds: float = 2.0) -> None:
        self.out_csv = out_csv
        self.interval = max(0.5, interval_seconds)
        self.phase = "init"
        self._t0 = time.monotonic()
        self._rows: list[dict[str, Any]] = []
        self._task: asyncio.Task[None] | None = None
        self._stop = asyncio.Event()

    def set_phase(self, phase: str) -> None:
        self.phase = phase

    async def start(self) -> None:
        # Prime psutil cpu_percent baseline
        _sample_crucible_proc()
        self._t0 = time.monotonic()
        self._stop.clear()
        self._task = asyncio.create_task(self._loop())

    async def _loop(self) -> None:
        loop = asyncio.get_running_loop()
        while not self._stop.is_set():
            expected = loop.time() + self.interval
            try:
                await asyncio.wait_for(self._stop.wait(), timeout=self.interval)
                break
            except asyncio.TimeoutError:
                pass
            lag_ms = round(max(0.0, (loop.time() - expected) * 1000.0), 2)
            c_cpu, c_ram = _sample_crucible_proc()
            app_cpu, app_ram, db_cpu, db_ram, c_cnt = await asyncio.to_thread(_sample_docker_stats)
            self._rows.append({
                "timestamp": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                "elapsed_s": round(time.monotonic() - self._t0, 2),
                "phase": self.phase,
                "crucible_cpu_pct": c_cpu,
                "crucible_ram_mb": c_ram,
                "event_loop_lag_ms": lag_ms,
                "app_cpu_pct": app_cpu,
                "app_ram_mb": app_ram,
                "db_cpu_pct": db_cpu,
                "db_ram_mb": db_ram,
                "docker_containers": c_cnt,
            })

    async def stop_and_flush(self) -> Path:
        self._stop.set()
        if self._task is not None:
            try:
                await self._task
            except Exception:
                pass
            self._task = None
        # Capture one final point if run was shorter than 1 interval
        if not self._rows:
            c_cpu, c_ram = _sample_crucible_proc()
            app_cpu, app_ram, db_cpu, db_ram, c_cnt = await asyncio.to_thread(_sample_docker_stats)
            self._rows.append({
                "timestamp": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                "elapsed_s": round(time.monotonic() - self._t0, 2),
                "phase": self.phase,
                "crucible_cpu_pct": c_cpu,
                "crucible_ram_mb": c_ram,
                "event_loop_lag_ms": 0.0,
                "app_cpu_pct": app_cpu,
                "app_ram_mb": app_ram,
                "db_cpu_pct": db_cpu,
                "db_ram_mb": db_ram,
                "docker_containers": c_cnt,
            })
        self.out_csv.parent.mkdir(parents=True, exist_ok=True)
        with self.out_csv.open("w", encoding="utf-8", newline="") as fh:
            writer = csv.DictWriter(fh, fieldnames=self.FIELDNAMES)
            writer.writeheader()
            writer.writerows(self._rows)
        return self.out_csv
