from __future__ import annotations

import csv
import gzip
import hashlib
import json
import os
import platform
import re
import shutil
import subprocess
import sys
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import typer
import yaml


benchmark_app = typer.Typer(
    name="benchmark",
    help="Crucible Benchmark Protocol v1.0 — 15-field raw-evidence collector and analyzer.",
    no_args_is_help=True,
)

LOCKFILE_CANDIDATES = (
    "uv.lock",
    "poetry.lock",
    "requirements.txt",
    "package-lock.json",
    "yarn.lock",
    "pnpm-lock.yaml",
    "go.sum",
    "Cargo.lock",
    "pom.xml",
    "build.gradle",
    "packages.lock.json",
)

MUTATING_METHODS = {"POST", "PUT", "PATCH", "DELETE"}



def _link_or_copy(src: str | Path, dst: str | Path) -> str:
    """Zero-copy NTFS/POSIX hard link on same filesystem; falls back to shutil.copy2 across drives."""
    src_p = Path(src)
    dst_p = Path(dst)
    dst_p.parent.mkdir(parents=True, exist_ok=True)
    if dst_p.exists() or dst_p.is_symlink():
        try:
            if src_p.resolve() == dst_p.resolve() or os.path.samefile(src_p, dst_p):
                return str(dst_p)
        except OSError:
            pass
        dst_p.unlink()
    try:
        os.link(src_p, dst_p)
        return str(dst_p)
    except OSError:
        shutil.copy2(src_p, dst_p)
        return str(dst_p)


def _find_traces_file(run_dir: Path) -> Path | None:
    for name in ("traces.jsonl", "traces.jsonl.gz"):
        cand = run_dir / name
        if cand.is_file():
            return cand
    return None


def _open_trace_reader(traces_path: Path):
    if traces_path.suffix == ".gz":
        return gzip.open(traces_path, "rt", encoding="utf-8", errors="replace")
    return traces_path.open("r", encoding="utf-8", errors="replace")


def compress_traces_file(run_dir: Path) -> dict[str, Any]:
    """Losslessly gzip a run's traces.jsonl -> traces.jsonl.gz and remove the uncompressed copy."""
    src = run_dir / "traces.jsonl"
    dst = run_dir / "traces.jsonl.gz"
    if not src.is_file():
        return {"run_dir": str(run_dir), "status": "skipped", "reason": "no traces.jsonl"}
    orig_bytes = src.stat().st_size
    tmp = run_dir / "traces.jsonl.gz.tmp"
    with src.open("rb") as fin, gzip.open(tmp, "wb", compresslevel=6) as fout:
        shutil.copyfileobj(fin, fout, length=1024 * 1024)
    tmp.replace(dst)
    new_bytes = dst.stat().st_size
    src.unlink()
    return {
        "run_dir": str(run_dir),
        "status": "compressed",
        "orig_mb": round(orig_bytes / (1024 * 1024), 2),
        "new_mb": round(new_bytes / (1024 * 1024), 2),
        "saved_mb": round((orig_bytes - new_bytes) / (1024 * 1024), 2),
    }


def _sha256_file(path: Path) -> str | None:
    if not path.is_file():
        return None
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def _git_info(repo_path: Path) -> dict[str, Any]:
    def _run(args: list[str]) -> str | None:
        try:
            res = subprocess.run(
                ["git", *args],
                cwd=str(repo_path),
                capture_output=True,
                text=True,
                timeout=8,
            )
            return res.stdout.strip() if res.returncode == 0 else None
        except Exception:
            return None

    sha = _run(["rev-parse", "HEAD"])
    branch = _run(["rev-parse", "--abbrev-ref", "HEAD"])
    remote = _run(["config", "--get", "remote.origin.url"])
    last_commit_date = _run(["log", "-1", "--format=%cI"])
    dirty = bool(_run(["status", "--porcelain"]))
    return {
        "commit_sha_40": sha or "unknown",
        "branch": branch or "unknown",
        "repo_url": remote or "local",
        "last_commit_date": last_commit_date or "unknown",
        "dirty_working_tree": dirty,
    }


def _host_machine_info() -> dict[str, Any]:
    ram_gb = None
    try:
        import psutil  # type: ignore

        ram_gb = round(psutil.virtual_memory().total / (1024**3), 2)
    except Exception:
        pass
    docker_ver = None
    if shutil.which("docker"):
        try:
            res = subprocess.run(
                ["docker", "--version"], capture_output=True, text=True, timeout=5
            )
            if res.returncode == 0:
                docker_ver = res.stdout.strip()
        except Exception:
            pass
    return {
        "os": f"{platform.system()} {platform.release()}",
        "machine": platform.machine(),
        "processor": platform.processor() or "unknown",
        "cpu_count": os.cpu_count(),
        "ram_gb": ram_gb,
        "python_version": sys.version.split()[0],
        "docker_version": docker_ver or "unavailable",
        "topology": "co-located",
    }


def _infer_lang_framework(repo_path: Path) -> tuple[str, str]:
    from crucible.web.target_runner import detect_workspace_runtime
    det = detect_workspace_runtime(repo_path)
    stack = det.get("native_stack") or ""
    if stack == "python-asgi":
        return "python", "fastapi"
    if stack == "python-django":
        return "python", "django"
    if stack == "node":
        pkg_path = repo_path / "package.json"
        if pkg_path.is_file():
            txt = pkg_path.read_text(encoding="utf-8", errors="ignore").lower()
            if '"express"' in txt:
                return "javascript", "express"
            if '"@nestjs/core"' in txt:
                return "typescript", "nestjs"
            if '"fastify"' in txt:
                return "javascript", "fastify"
        return "javascript", "node"
    if stack == "go":
        gm = repo_path / "go.mod"
        if gm.is_file() and "gin-gonic/gin" in gm.read_text(encoding="utf-8", errors="ignore"):
            return "go", "gin"
        return "go", "go"
    if stack == "rust":
        return "rust", "rust"
    if (repo_path / "pom.xml").is_file() or (repo_path / "build.gradle").is_file():
        return "java", "spring"
    if list(repo_path.glob("*.csproj")) or list(repo_path.glob("**/*.csproj")):
        return "csharp", "aspnetcore"
    return "unknown", "unknown"


def _grade_lang_framework(
    det_lang: str, det_fw: str, gt_lang: str, gt_fw: str
) -> str:
    dl, df = det_lang.strip().lower(), det_fw.strip().lower()
    gl, gf = gt_lang.strip().lower(), gt_fw.strip().lower()
    if not gl:
        return "N/A"
    if dl == gl and (not gf or df == gf):
        return "PASS"
    if dl == gl:
        return "PARTIAL"
    return "FAIL"


def _normalize_path(path: str) -> str:
    p = path.strip()
    if not p.startswith("/"):
        p = "/" + p
    p = re.sub(r"\{[^}]+\}", "{}", p)
    p = re.sub(r":[a-zA-Z_][a-zA-Z0-9_]*", "{}", p)
    return p.rstrip("/") or "/"


def _pct_sorted(vals: list[float], p: float) -> float:
    if not vals:
        return 0.0
    idx = min(len(vals) - 1, max(0, int(round((p / 100.0) * (len(vals) - 1)))))
    return round(vals[idx], 2)


def _parse_iso_ts(raw: Any) -> float | None:
    if not raw or not isinstance(raw, str):
        return None
    try:
        return datetime.fromisoformat(raw.replace("Z", "+00:00")).timestamp()
    except Exception:
        return None


def _extract_entity_key(ev: dict[str, Any]) -> str | None:
    url = str(ev.get("url") or ev.get("path") or "")
    # Match numeric or UUID path segments (e.g. /orders/1234 or /articles/my-slug)
    m = re.search(
        r"/([0-9a-fA-F]{8}-[0-9a-fA-F-]{27}|[0-9]{2,})(/|$|\?)", url
    )
    if m:
        return m.group(1)
    for key in ("request_body", "response_body"):
        body = ev.get(key)
        if isinstance(body, dict):
            for id_k in ("id", "order_id", "movie_id", "article_id", "slug", "booking_id", "item_id"):
                if body.get(id_k) is not None:
                    return f"{id_k}:{body[id_k]}"
    return None


def _grade_discovery(api_graph_path: Path, gt_csv_path: Path) -> dict[str, Any]:
    if not api_graph_path.is_file():
        return {"discovered": 0, "actual": 0, "precision": None, "recall": None, "f1": None}
    graph = json.loads(api_graph_path.read_text(encoding="utf-8"))
    disc_set: set[tuple[str, str]] = set()
    for ep in graph.get("endpoints", []):
        m = str(ep.get("method", "")).upper().replace("HTTPMETHOD.", "")
        p = _normalize_path(str(ep.get("path", "")))
        if m and p:
            disc_set.add((m, p))

    if not gt_csv_path.is_file():
        return {"discovered": len(disc_set), "actual": None, "precision": None, "recall": None, "f1": None}

    gt_set: set[tuple[str, str]] = set()
    with gt_csv_path.open("r", encoding="utf-8", newline="") as fh:
        for row in csv.DictReader(fh):
            m = str(row.get("method", "")).strip().upper()
            p = _normalize_path(str(row.get("path", "")))
            if m and p:
                gt_set.add((m, p))

    tp = len(disc_set & gt_set)
    fp = len(disc_set - gt_set)
    fn = len(gt_set - disc_set)
    prec = round(tp / (tp + fp), 4) if (tp + fp) > 0 else 0.0
    rec = round(tp / (tp + fn), 4) if (tp + fn) > 0 else 0.0
    f1 = round(2 * prec * rec / (prec + rec), 4) if (prec + rec) > 0 else 0.0
    return {
        "discovered": len(disc_set),
        "actual": len(gt_set),
        "tp": tp,
        "fp": fp,
        "fn": fn,
        "precision": prec,
        "recall": rec,
        "f1": f1,
    }


def _analyze_run(target_dir: Path, run_dir: Path) -> dict[str, Any]:
    t_manifest = json.loads((target_dir / "target_manifest.json").read_text(encoding="utf-8"))
    r_manifest = json.loads((run_dir / "run_manifest.json").read_text(encoding="utf-8"))
    sim_manifest = json.loads((run_dir / "sim_manifest.json").read_text(encoding="utf-8"))
    metrics = sim_manifest.get("metrics") or {}
    actors = sim_manifest.get("actors") or []

    # Field #13: verify raw artifact SHA-256 hashes
    raw_hashes = r_manifest.get("raw_artifact_sha256s") or {}
    hashes_ok = all(
        _sha256_file(run_dir / fname) == digest
        for fname, digest in raw_hashes.items()
        if (run_dir / fname).is_file()
    )

    # Field #3: discovery
    disc = _grade_discovery(
        run_dir / "api_graph.json",
        target_dir / "ground_truth" / "endpoints.csv",
    )

    # Field #5 & #6: 3-tier auth + provisioning
    intended = int(metrics.get("population_total") or len(actors) or 0)
    registered = sum(
        1 for a in actors if a.get("status") != "failed" or a.get("session_state", {}).get("registered")
    )
    authenticated = int(metrics.get("actors_authenticated") or 0)
    reauth_count = sum(int(a.get("session_state", {}).get("reauth_count", 0)) for a in actors)
    reg_rate = round(registered / intended * 100.0, 2) if intended > 0 else 0.0
    auth_rate = round(authenticated / registered * 100.0, 2) if registered > 0 else 0.0
    e2e_auth = round(authenticated / intended * 100.0, 2) if intended > 0 else 0.0

    # Field #7: workflow completion & abandonment
    wf_started = int(metrics.get("workflows_started") or 0)
    wf_completed = int(metrics.get("workflows_completed") or 0)
    wf_abandoned = int(metrics.get("workflows_abandoned") or 0)
    wf_comp_pct = round(wf_completed / wf_started * 100.0, 2) if wf_started > 0 else 0.0
    wf_aband_pct = round(wf_abandoned / wf_started * 100.0, 2) if wf_started > 0 else 0.0

    # Phase timings for steady-state window
    phase_timings: dict[str, Any] = {}
    pt_path = run_dir / "phase_timings.json"
    if pt_path.is_file():
        phase_timings = json.loads(pt_path.read_text(encoding="utf-8"))
    wl_start_ts = _parse_iso_ts(phase_timings.get("workload_started_at"))
    wl_dur_s = float(phase_timings.get("workload_duration_s") or metrics.get("elapsed_seconds") or 0.0)

    # Field #8, #9, #15: authoritative scan of traces.jsonl
    all_lats: list[float] = []
    steady_lats: list[float] = []
    steady_count = 0
    s2 = s3 = s4 = s5 = s401 = s403 = net_err = 0
    executed_eps: set[str] = set()
    entity_actors: dict[str, set[str]] = defaultdict(set)
    entity_writes: dict[str, list[tuple[float, float, str]]] = defaultdict(list)

    traces_path = _find_traces_file(run_dir)
    if traces_path is not None:
        with _open_trace_reader(traces_path) as fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                try:
                    ev = json.loads(line)
                except Exception:
                    continue
                ep_id = str(ev.get("endpoint_id") or "")
                if ep_id:
                    executed_eps.add(ep_id)
                st = ev.get("status_code")
                if isinstance(st, int):
                    if 200 <= st < 300:
                        s2 += 1
                    elif 300 <= st < 400:
                        s3 += 1
                    elif 400 <= st < 500:
                        s4 += 1
                        if st == 401:
                            s401 += 1
                        elif st == 403:
                            s403 += 1
                    elif st >= 500:
                        s5 += 1
                else:
                    net_err += 1

                lat = ev.get("latency_ms")
                ts = _parse_iso_ts(ev.get("timestamp"))
                in_steady = (wl_start_ts is None) or (ts is not None and ts >= wl_start_ts)
                if isinstance(lat, (int, float)):
                    lv = float(lat)
                    all_lats.append(lv)
                    if in_steady:
                        steady_lats.append(lv)
                if in_steady:
                    steady_count += 1

                ent = _extract_entity_key(ev)
                agent = str(ev.get("agent_id") or "")
                if ent and agent:
                    entity_actors[ent].add(agent)
                    method = str(ev.get("method") or "").upper()
                    if method in MUTATING_METHODS and ts is not None and isinstance(lat, (int, float)):
                        entity_writes[ent].append((ts, ts + float(lat) / 1000.0, agent))

    total_reqs = s2 + s3 + s4 + s5 + net_err
    lats_sorted = sorted(steady_lats or all_lats)
    p50 = _pct_sorted(lats_sorted, 50)
    p95 = _pct_sorted(lats_sorted, 95)
    p99 = _pct_sorted(lats_sorted, 99)
    steady_rps = round(steady_count / wl_dur_s, 2) if wl_dur_s > 0 else 0.0

    # Field #8: shared-entity exposure + concurrent write pairs
    distinct_entities = len(entity_actors)
    shared_entities = sum(1 for aset in entity_actors.values() if len(aset) >= 2)
    shared_ratio = round(shared_entities / distinct_entities * 100.0, 2) if distinct_entities > 0 else 0.0
    concurrent_write_pairs = 0
    for writes in entity_writes.values():
        if len(writes) < 2:
            continue
        writes.sort(key=lambda x: x[0])
        for i in range(len(writes)):
            _, end_i, ag_i = writes[i]
            for j in range(i + 1, len(writes)):
                start_j, _, ag_j = writes[j]
                if start_j > end_i:
                    break
                if ag_i != ag_j:
                    concurrent_write_pairs += 1

    # Field #10: authoritative verification.json
    verif_path = run_dir / "verification.json"
    verif = json.loads(verif_path.read_text(encoding="utf-8")) if verif_path.is_file() else {}
    inv_eval = int(verif.get("invariants_evaluated") or 0)
    inv_fail = int(verif.get("invariants_failed") or 0)
    gen_findings = len(verif.get("findings") or [])
    repro_count = len(verif.get("reproducer_paths") or [])

    # Field #11 & #14: resource_metrics.csv
    peak_c_ram = peak_app_ram = peak_db_ram = peak_c_cpu = peak_app_cpu = peak_db_cpu = max_lag = 0.0
    res_csv = run_dir / "resource_metrics.csv"
    if res_csv.is_file():
        with res_csv.open("r", encoding="utf-8", newline="") as fh:
            for row in csv.DictReader(fh):
                peak_c_cpu = max(peak_c_cpu, float(row.get("crucible_cpu_pct") or 0))
                peak_c_ram = max(peak_c_ram, float(row.get("crucible_ram_mb") or 0))
                peak_app_cpu = max(peak_app_cpu, float(row.get("app_cpu_pct") or 0))
                peak_app_ram = max(peak_app_ram, float(row.get("app_ram_mb") or 0))
                peak_db_cpu = max(peak_db_cpu, float(row.get("db_cpu_pct") or 0))
                peak_db_ram = max(peak_db_ram, float(row.get("db_ram_mb") or 0))
                max_lag = max(max_lag, float(row.get("event_loop_lag_ms") or 0))

    # Field #12: cleanup
    retired = int(metrics.get("actors_retired") or 0)
    cleanup_pct = round(retired / intended * 100.0, 2) if intended > 0 else 0.0

    return {
        "repo_name": t_manifest.get("repo_name"),
        "group": t_manifest.get("group"),
        "target_commit_sha_40": t_manifest.get("target_git", {}).get("commit_sha_40"),
        "crucible_commit_sha_40": t_manifest.get("crucible_git", {}).get("commit_sha_40"),
        "lang_fw_detection": t_manifest.get("lang_fw_detection_grade"),
        "stage": r_manifest.get("stage"),
        "seed": r_manifest.get("seed"),
        "endpoints_discovered": disc["discovered"],
        "endpoints_actual": disc["actual"],
        "discovery_f1": disc["f1"],
        "registration_rate_pct": reg_rate,
        "authentication_rate_pct": auth_rate,
        "end_to_end_auth_rate_pct": e2e_auth,
        "http_401_count": s401,
        "http_403_count": s403,
        "midrun_reauth_count": reauth_count,
        "workflow_completion_pct": wf_comp_pct,
        "workflow_abandonment_pct": wf_aband_pct,
        "distinct_entities": distinct_entities,
        "shared_entity_exposure_pct": shared_ratio,
        "concurrent_write_pairs": concurrent_write_pairs,
        "total_requests": total_reqs,
        "steady_state_rps": steady_rps,
        "p50_ms": p50,
        "p95_ms": p95,
        "p99_ms": p99,
        "http_4xx": s4,
        "http_5xx": s5,
        "network_errors": net_err,
        "invariants_evaluated": inv_eval,
        "invariants_failed": inv_fail,
        "generated_findings": gen_findings,
        "reproducers_generated": repro_count,
        "peak_crucible_ram_mb": round(peak_c_ram, 1),
        "peak_app_ram_mb": round(peak_app_ram, 1),
        "peak_db_ram_mb": round(peak_db_ram, 1),
        "peak_crucible_cpu_pct": round(peak_c_cpu, 1),
        "peak_app_cpu_pct": round(peak_app_cpu, 1),
        "peak_db_cpu_pct": round(peak_db_cpu, 1),
        "max_event_loop_lag_ms": round(max_lag, 1),
        "cleanup_pct": cleanup_pct,
        "executed_endpoints": len(executed_eps),
        "raw_hashes_intact": hashes_ok,
    }


@benchmark_app.command("init-target")
def init_target(
    repo_path: Path = typer.Argument(..., exists=True, file_okay=False, resolve_path=True),
    name: str | None = typer.Option(None, help="Target slug name (defaults to repo folder name)."),
    group: str = typer.Option("group_a_common_api", help="group_a_common_api | group_b_complexity | group_c_protocol"),
    language: str = typer.Option("", help="Ground-truth language (e.g. python, javascript, go, java)."),
    framework: str = typer.Option("", help="Ground-truth framework (e.g. fastapi, express, gin, spring)."),
    suite_dir: Path = typer.Option(Path("crucible-benchmark-suite"), help="Benchmark suite root directory."),
) -> None:
    """Register a target repository and capture Field #1 (identity) + Field #2 (detection accuracy)."""
    slug = (name or repo_path.name).strip().lower().replace(" ", "-")
    target_dir = suite_dir / "targets" / slug
    (target_dir / "ground_truth").mkdir(parents=True, exist_ok=True)
    (target_dir / "runs").mkdir(parents=True, exist_ok=True)

    lock_hashes = {
        lf: _sha256_file(repo_path / lf)
        for lf in LOCKFILE_CANDIDATES
        if (repo_path / lf).is_file()
    }
    det_lang, det_fw = _infer_lang_framework(repo_path)
    grade = _grade_lang_framework(det_lang, det_fw, language, framework)

    manifest = {
        "protocol_version": "1.0",
        "repo_name": slug,
        "repo_path": str(repo_path),
        "group": group,
        "recorded_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "target_git": _git_info(repo_path),
        "crucible_git": _git_info(Path.cwd()),
        "lockfile_sha256s": lock_hashes,
        "ground_truth_language": language or None,
        "ground_truth_framework": framework or None,
        "detected_language": det_lang,
        "detected_framework": det_fw,
        "lang_fw_detection_grade": grade,
        "host_machine": _host_machine_info(),
    }
    (target_dir / "target_manifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")

    gt_csv = target_dir / "ground_truth" / "endpoints.csv"
    if not gt_csv.exists():
        gt_csv.write_text("method,path,auth_required\n", encoding="utf-8")

    typer.echo(f"Initialized target '{slug}' -> {target_dir}")
    typer.echo(f"  Target SHA: {manifest['target_git']['commit_sha_40']}")
    typer.echo(f"  Detected:   {det_lang} / {det_fw} (Grade: {grade})")


@benchmark_app.command("archive-run")
def archive_run(
    run_dir: Path = typer.Argument(..., exists=True, file_okay=False, resolve_path=True),
    target: str = typer.Option(..., help="Target slug name under targets/."),
    stage: str = typer.Option("baseline_7000x2", help="Stage ID (e.g. smoke, functional, baseline_7000x2, flagship_10000x3)."),
    seed: int = typer.Option(42, help="Deterministic seed used for this run."),
    db_reset_verified: bool = typer.Option(True, help="Whether DB was reset to clean baseline before this run."),
    suite_dir: Path = typer.Option(Path("crucible-benchmark-suite"), help="Benchmark suite root directory."),
) -> None:
    """Copy raw evidence from a Crucible run into the suite and hash all artifacts into run_manifest.json."""
    target_dir = suite_dir / "targets" / target
    if not (target_dir / "target_manifest.json").is_file():
        raise typer.BadParameter(f"Target '{target}' not initialized. Run `crucible benchmark init-target` first.")

    dst = target_dir / "runs" / stage / f"run_{seed}"
    dst.mkdir(parents=True, exist_ok=True)

    # Copy raw artifacts from run_dir + repo .crucible config
    copy_files = [
        "sim_manifest.json",
        "traces.jsonl",
        "traces.jsonl.gz",
        "verification.json",
        "report.md",
        "resource_metrics.csv",
        "phase_timings.json",
        "run_meta.json",
    ]
    raw_hashes: dict[str, str] = {}
    for fname in copy_files:
        src = run_dir / fname
        if src.is_file():
            _link_or_copy(src, dst / fname)
            h = _sha256_file(dst / fname)
            if h:
                raw_hashes[fname] = h

    # Copy PDFs and reproducers if present
    for pdf in run_dir.glob("*.pdf"):
        _link_or_copy(pdf, dst / pdf.name)
        h = _sha256_file(dst / pdf.name)
        if h:
            raw_hashes[pdf.name] = h
    if (run_dir / "reproducers").is_dir():
        shutil.copytree(run_dir / "reproducers", dst / "reproducers", copy_function=_link_or_copy, dirs_exist_ok=True)

    # Copy .crucible/api_graph.json, roles.yaml, workflows.yaml from parent .crucible dir
    crucible_dir = run_dir.parent.parent
    for cfg_name in ("api_graph.json", "roles.yaml", "workflows.yaml"):
        src_cfg = crucible_dir / cfg_name
        if src_cfg.is_file():
            _link_or_copy(src_cfg, dst / cfg_name)
            h = _sha256_file(dst / cfg_name)
            if h:
                raw_hashes[cfg_name] = h

    run_manifest = {
        "protocol_version": "1.0",
        "target": target,
        "stage": stage,
        "seed": seed,
        "source_run_dir": str(run_dir),
        "archived_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "db_reset_verified": db_reset_verified,
        "workflows_yaml_sha256": raw_hashes.get("workflows.yaml"),
        "raw_artifact_sha256s": raw_hashes,
    }
    (dst / "run_manifest.json").write_text(json.dumps(run_manifest, indent=2), encoding="utf-8")
    typer.echo(f"Archived run -> {dst} ({len(raw_hashes)} raw artifacts hashed)")


@benchmark_app.command("analyze")
def analyze(
    suite_dir: Path = typer.Option(Path("crucible-benchmark-suite"), help="Benchmark suite root directory."),
) -> None:
    """Recompute all 15 Protocol v1.0 fields strictly from hashed raw evidence into master_benchmark.csv."""
    targets_root = suite_dir / "targets"
    out_dir = suite_dir / "comparative-results"
    out_dir.mkdir(parents=True, exist_ok=True)

    rows: list[dict[str, Any]] = []
    if targets_root.is_dir():
        for target_dir in sorted(targets_root.iterdir()):
            if not (target_dir / "target_manifest.json").is_file():
                continue
            for rm_path in sorted(target_dir.glob("runs/*/*/run_manifest.json")):
                rows.append(_analyze_run(target_dir, rm_path.parent))

    if not rows:
        typer.echo("No archived runs found to analyze.")
        raise typer.Exit(code=0)

    csv_path = out_dir / "master_benchmark.csv"
    fieldnames = list(rows[0].keys())
    with csv_path.open("w", encoding="utf-8", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=fieldnames)
        w.writeheader()
        w.writerows(rows)

    json_path = out_dir / "master_benchmark.json"
    json_path.write_text(json.dumps(rows, indent=2), encoding="utf-8")
    typer.echo(f"Analyzed {len(rows)} archived run(s) -> {csv_path}")


def get_suite_status(suite_dir: Path = Path("crucible-benchmark-suite")) -> dict[str, Any]:
    """Return Protocol v1.0 registry targets, initialized status, archived run counts, and master rows."""
    reg_path = suite_dir / "repository_registry.json"
    registry_targets: list[dict[str, Any]] = []
    if reg_path.is_file():
        try:
            raw = json.loads(reg_path.read_text(encoding="utf-8"))
            registry_targets = list(raw.get("targets") or [])
        except Exception:
            registry_targets = []

    targets_root = suite_dir / "targets"
    initialized: dict[str, dict[str, Any]] = {}
    total_archived = 0
    if targets_root.is_dir():
        for td in sorted(targets_root.iterdir()):
            mf = td / "target_manifest.json"
            if not mf.is_file():
                continue
            try:
                manifest = json.loads(mf.read_text(encoding="utf-8"))
            except Exception:
                manifest = {}
            archived_runs = [
                {
                    "stage": rm.parent.parent.name,
                    "run_folder": rm.parent.name,
                    "path": str(rm.parent),
                }
                for rm in sorted(td.glob("runs/*/*/run_manifest.json"))
            ]
            total_archived += len(archived_runs)
            initialized[td.name] = {
                "slug": td.name,
                "group": manifest.get("group"),
                "repo_path": manifest.get("repo_path"),
                "detected_language": manifest.get("detected_language"),
                "detected_framework": manifest.get("detected_framework"),
                "lang_fw_detection_grade": manifest.get("lang_fw_detection_grade"),
                "target_sha": (manifest.get("target_git") or {}).get("commit_sha_40"),
                "recorded_at": manifest.get("recorded_at"),
                "archived_run_count": len(archived_runs),
                "archived_runs": archived_runs,
            }

    master_rows: list[dict[str, Any]] = []
    master_json = suite_dir / "comparative-results" / "master_benchmark.json"
    if master_json.is_file():
        try:
            master_rows = json.loads(master_json.read_text(encoding="utf-8"))
        except Exception:
            master_rows = []

    return {
        "protocol_version": "1.0",
        "suite_dir": str(suite_dir.resolve()),
        "registry": registry_targets,
        "initialized_targets": initialized,
        "archived_runs_total": total_archived,
        "master_row_count": len(master_rows),
        "master_rows": master_rows,
    }


def init_target_core(
    repo_path: Path,
    *,
    name: str | None = None,
    group: str = "group_a_common_api",
    language: str = "",
    framework: str = "",
    suite_dir: Path = Path("crucible-benchmark-suite"),
) -> dict[str, Any]:
    repo_path = repo_path.resolve()
    if not repo_path.is_dir():
        raise ValueError(f"Repository path does not exist: {repo_path}")
    slug = (name or repo_path.name).strip().lower().replace(" ", "-")
    target_dir = suite_dir / "targets" / slug
    (target_dir / "ground_truth").mkdir(parents=True, exist_ok=True)
    (target_dir / "runs").mkdir(parents=True, exist_ok=True)

    lock_hashes = {
        lf: _sha256_file(repo_path / lf)
        for lf in LOCKFILE_CANDIDATES
        if (repo_path / lf).is_file()
    }
    det_lang, det_fw = _infer_lang_framework(repo_path)
    grade = _grade_lang_framework(det_lang, det_fw, language, framework)

    manifest = {
        "protocol_version": "1.0",
        "repo_name": slug,
        "repo_path": str(repo_path),
        "group": group,
        "recorded_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "target_git": _git_info(repo_path),
        "crucible_git": _git_info(Path.cwd()),
        "lockfile_sha256s": lock_hashes,
        "ground_truth_language": language or None,
        "ground_truth_framework": framework or None,
        "detected_language": det_lang,
        "detected_framework": det_fw,
        "lang_fw_detection_grade": grade,
        "host_machine": _host_machine_info(),
    }
    (target_dir / "target_manifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")

    gt_csv = target_dir / "ground_truth" / "endpoints.csv"
    if not gt_csv.exists():
        gt_csv.write_text("method,path,auth_required\n", encoding="utf-8")
    return {"slug": slug, "target_dir": str(target_dir), "manifest": manifest}


def archive_run_core(
    run_dir: Path,
    *,
    target: str,
    stage: str = "baseline_7000x2",
    seed: int = 42,
    db_reset_verified: bool = True,
    suite_dir: Path = Path("crucible-benchmark-suite"),
) -> dict[str, Any]:
    run_dir = run_dir.resolve()
    if not run_dir.is_dir():
        raise ValueError(f"Run directory does not exist: {run_dir}")
    slug = target.strip().lower().replace(" ", "-")
    target_dir = suite_dir / "targets" / slug
    if not (target_dir / "target_manifest.json").is_file():
        raise ValueError(f"Target '{slug}' is not initialized in the benchmark suite yet.")

    dst = target_dir / "runs" / stage / f"run_{seed}"
    dst.mkdir(parents=True, exist_ok=True)

    copy_files = [
        "sim_manifest.json",
        "traces.jsonl",
        "traces.jsonl.gz",
        "verification.json",
        "report.md",
        "resource_metrics.csv",
        "phase_timings.json",
        "run_meta.json",
    ]
    raw_hashes: dict[str, str] = {}
    for fname in copy_files:
        src = run_dir / fname
        if src.is_file():
            _link_or_copy(src, dst / fname)
            h = _sha256_file(dst / fname)
            if h:
                raw_hashes[fname] = h

    for pdf in run_dir.glob("*.pdf"):
        _link_or_copy(pdf, dst / pdf.name)
        h = _sha256_file(dst / pdf.name)
        if h:
            raw_hashes[pdf.name] = h
    if (run_dir / "reproducers").is_dir():
        shutil.copytree(run_dir / "reproducers", dst / "reproducers", copy_function=_link_or_copy, dirs_exist_ok=True)

    crucible_dir = run_dir.parent.parent
    for cfg_name in ("api_graph.json", "roles.yaml", "workflows.yaml"):
        src_cfg = crucible_dir / cfg_name
        if src_cfg.is_file():
            _link_or_copy(src_cfg, dst / cfg_name)
            h = _sha256_file(dst / cfg_name)
            if h:
                raw_hashes[cfg_name] = h

    run_manifest = {
        "protocol_version": "1.0",
        "target": slug,
        "stage": stage,
        "seed": seed,
        "source_run_dir": str(run_dir),
        "archived_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "db_reset_verified": db_reset_verified,
        "workflows_yaml_sha256": raw_hashes.get("workflows.yaml"),
        "raw_artifact_sha256s": raw_hashes,
    }
    (dst / "run_manifest.json").write_text(json.dumps(run_manifest, indent=2), encoding="utf-8")
    return {"target": slug, "stage": stage, "seed": seed, "dst": str(dst), "hashed_count": len(raw_hashes), "run_manifest": run_manifest}


def analyze_suite_core(suite_dir: Path = Path("crucible-benchmark-suite")) -> dict[str, Any]:
    targets_root = suite_dir / "targets"
    out_dir = suite_dir / "comparative-results"
    out_dir.mkdir(parents=True, exist_ok=True)

    rows: list[dict[str, Any]] = []
    if targets_root.is_dir():
        for target_dir in sorted(targets_root.iterdir()):
            if not (target_dir / "target_manifest.json").is_file():
                continue
            for rm_path in sorted(target_dir.glob("runs/*/*/run_manifest.json")):
                rows.append(_analyze_run(target_dir, rm_path.parent))

    csv_path = out_dir / "master_benchmark.csv"
    json_path = out_dir / "master_benchmark.json"
    if rows:
        fieldnames = list(rows[0].keys())
        with csv_path.open("w", encoding="utf-8", newline="") as fh:
            w = csv.DictWriter(fh, fieldnames=fieldnames)
            w.writeheader()
            w.writerows(rows)
        json_path.write_text(json.dumps(rows, indent=2), encoding="utf-8")
    return {"row_count": len(rows), "csv_path": str(csv_path), "json_path": str(json_path), "rows": rows}
