from __future__ import annotations

import asyncio
import json
import os
import re
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

from crucible.reporting.model import build_canonical_report_model, validate_report_model
from crucible.reporting.pdf_renderer import (
    generate_audit_pdf,
    load_manifest_from_pdf,
    query_audit_pdf,
    validate_audit_pdf,
)
from crucible.web.workspaces import _find_disk_run_dir, is_localhost_url


def find_run_dir_or_none(run_id: str) -> tuple[str, Path] | None:
    found = _find_disk_run_dir(run_id)
    if not found:
        return None
    ws, run_dir = found
    return ws.target_url, run_dir


def _safe_child_file(base_dir: Path, filename: str) -> Path:
    if not filename or "/" in filename or "\\" in filename or ".." in filename:
        raise ValueError("Invalid filename.")
    resolved_base = base_dir.resolve()
    target = (resolved_base / filename).resolve()
    if target.parent != resolved_base or not target.is_file():
        raise FileNotFoundError(f"File not found: {filename}")
    return target


def parse_verification_report(run_id: str) -> dict[str, Any] | None:
    found = _find_disk_run_dir(run_id)
    if not found:
        return None
    ws, run_dir = found
    report_path = run_dir / "report.md"
    repro_dir = run_dir / "reproducers"

    reproducers: list[dict[str, Any]] = []
    if repro_dir.is_dir():
        for p in sorted(repro_dir.iterdir()):
            if not p.is_file():
                continue
            kind = "pytest" if p.suffix.lower() == ".py" else ("curl" if p.suffix.lower() == ".sh" else "other")
            content = p.read_text(encoding="utf-8", errors="replace")
            reproducers.append({
                "name": p.name,
                "kind": kind,
                "size_bytes": p.stat().st_size,
                "content": content,
            })

    if not report_path.is_file():
        return {
            "run_id": run_id,
            "workspace_name": ws.name,
            "target_url": ws.target_url,
            "has_report": False,
            "stage4_status": None,
            "invariants_summary": {},
            "findings": [],
            "reproducers": reproducers,
            "raw_markdown": "",
        }

    text = report_path.read_text(encoding="utf-8", errors="replace")

    stage4_status: str | None = None
    m_status = re.search(r"(?:Verification|Status)[:*\s]+`?(PASSED|FAILED)`?", text, re.IGNORECASE)
    if m_status:
        stage4_status = m_status.group(1).upper()

    # Parse Domain Invariants Summary table
    invariants_summary: dict[str, int] = {}
    inv_match = re.search(r"##\s+Domain Invariants Summary\s*(.*?)(?:\n##\s+|\Z)", text, re.DOTALL | re.IGNORECASE)
    if inv_match:
        for row_m in re.finditer(r"^\|\s*([^|]+?)\s*\|\s*(\d+)\s*\|$", inv_match.group(1), re.MULTILINE):
            invariants_summary[row_m.group(1).strip()] = int(row_m.group(2))

    # Parse summary rows from Findings table
    findings_map: dict[str, dict[str, Any]] = {}
    row_pat = re.compile(
        r"^\|\s*`([^`]+)`\s*\|\s*\**([A-Za-z]+)\**\s*\|\s*`([^`]+)`\s*\|\s*`([^`]+)`\s*\|\s*`([^`]+)`\s*\|\s*(.+?)\s*\|$",
        re.MULTILINE,
    )
    for m in row_pat.finditer(text):
        sev = m.group(2).strip().lower()
        if sev not in {"critical", "high", "medium", "low", "info"}:
            continue
        fid = m.group(1).strip()
        findings_map[fid] = {
            "id": fid,
            "severity": sev,
            "category": m.group(3).strip(),
            "endpoint": m.group(4).strip(),
            "agent": m.group(5).strip(),
            "title": m.group(6).strip(),
            "trace_steps": None,
            "description": "",
            "evidence": None,
            "reproducers": [],
        }

    # Parse detailed ### `<finding_id>` sections for description, trace steps & JSON evidence
    sec_pat = re.compile(r"^###\s+`([^`]+)`[^\n]*\n(.*?)(?=^###\s+|^##\s+|\Z)", re.MULTILINE | re.DOTALL)
    for sm in sec_pat.finditer(text):
        fid = sm.group(1).strip()
        body = sm.group(2).strip()
        entry = findings_map.get(fid)
        if entry is None:
            continue

        m_steps = re.search(r"trace steps:\s*`([^`]+)`", body, re.IGNORECASE)
        if m_steps:
            entry["trace_steps"] = m_steps.group(1).strip()

        m_json = re.search(r"```json\s*(\{.*?\})\s*```", body, re.DOTALL)
        if m_json:
            try:
                entry["evidence"] = json.loads(m_json.group(1))
            except Exception:
                entry["evidence"] = m_json.group(1)

        # Extract narrative lines (exclude metadata bullets and fenced code blocks)
        body_no_code = re.sub(r"```.*?```", "", body, flags=re.DOTALL)
        desc_lines = [
            ln.strip()
            for ln in body_no_code.splitlines()
            if ln.strip() and not ln.strip().startswith("- **")
        ]
        entry["description"] = " ".join(desc_lines).strip()

    # Link reproducers matching each finding ID
    for f in findings_map.values():
        fid_low = f["id"].lower()
        f["reproducers"] = [r["name"] for r in reproducers if fid_low in r["name"].lower()]

    findings = list(findings_map.values())
    sev_rank = {"critical": 0, "high": 1, "medium": 2, "low": 3, "info": 4}
    findings.sort(key=lambda x: (sev_rank.get(x["severity"], 9), x["id"]))

    if stage4_status is None:
        has_bad = any(f["severity"] in {"critical", "high"} for f in findings)
        stage4_status = "FAILED" if has_bad else "PASSED"

    return {
        "run_id": run_id,
        "workspace_name": ws.name,
        "target_url": ws.target_url,
        "has_report": True,
        "stage4_status": stage4_status,
        "invariants_summary": invariants_summary,
        "findings": findings,
        "reproducers": reproducers,
        "raw_markdown": text,
    }


def get_reproducer_file(run_id: str, filename: str) -> Path:
    found = _find_disk_run_dir(run_id)
    if not found:
        raise FileNotFoundError(f"Run not found: {run_id}")
    _, run_dir = found
    return _safe_child_file(run_dir / "reproducers", filename)


def execute_reproducer_sync(
    run_id: str,
    filename: str,
    *,
    target_url: str | None = None,
    allow_non_localhost: bool = False,
) -> dict[str, Any]:
    found = _find_disk_run_dir(run_id)
    if not found:
        raise FileNotFoundError(f"Run not found: {run_id}")
    ws, run_dir = found
    repro_path = _safe_child_file(run_dir / "reproducers", filename)
    if repro_path.suffix.lower() != ".py":
        raise ValueError("In-browser execution is supported for pytest (.py) reproducers. Copy or run .sh scripts in bash.")

    url = (target_url or ws.target_url or "http://127.0.0.1:8000").strip().rstrip("/")
    if not is_localhost_url(url) and not allow_non_localhost:
        raise ValueError("Non-localhost target execution blocked unless allow_non_localhost=true.")

    env = dict(os.environ)
    env["CRUCIBLE_TARGET_URL"] = url
    t0 = time.perf_counter()
    proc = subprocess.run(
        [sys.executable, "-m", "pytest", "-v", "--tb=short", str(repro_path)],
        cwd=str(run_dir),
        env=env,
        capture_output=True,
        text=True,
        timeout=45,
    )
    elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 1)
    return {
        "run_id": run_id,
        "filename": filename,
        "target_url": url,
        "exit_code": proc.returncode,
        "passed": proc.returncode == 0,
        "elapsed_ms": elapsed_ms,
        "stdout": proc.stdout[-12000:],
        "stderr": proc.stderr[-6000:],
    }


def _list_run_report_files(run_dir: Path) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    for p in sorted(run_dir.iterdir()):
        if not p.is_file():
            continue
        low = p.name.lower()
        if low.endswith(".pdf"):
            role = "grouped" if "grouped" in low else ("full" if "dossier" in low or "full" in low else "pdf")
            items.append({
                "name": p.name,
                "kind": "pdf",
                "layout": role,
                "size_bytes": p.stat().st_size,
            })
        elif low.endswith("_ledger.json") or low == "ledger.json" or low == "sim_manifest.json" or low == "report.md":
            items.append({
                "name": p.name,
                "kind": "json" if low.endswith(".json") else "markdown",
                "layout": None,
                "size_bytes": p.stat().st_size,
            })
    return items


def generate_reports_sync(
    run_id: str,
    *,
    mode: str = "grouped",
    min_agents: int = 1,
    max_entities: int = 180,
    spotlights: int = 15,
    sample_reviews: int = 30,
) -> dict[str, Any]:
    found = _find_disk_run_dir(run_id)
    if not found:
        raise FileNotFoundError(f"Run not found: {run_id}")
    _, run_dir = found
    norm_mode = mode.strip().lower()
    if norm_mode not in {"grouped", "full", "both"}:
        raise ValueError("mode must be 'grouped', 'full', or 'both'.")

    canonical = build_canonical_report_model(run_dir)
    modes = ["grouped", "full"] if norm_mode == "both" else [norm_mode]
    generated: list[dict[str, Any]] = []

    for m in modes:
        res = generate_audit_pdf(
            run_dir,
            mode=m,
            min_agents_in_table=min_agents,
            max_entities_in_pdf=max_entities,
            spotlight_entities=spotlights,
            sample_reviews_in_pdf=sample_reviews,
            canonical_model=canonical,
            export_ledger_json=True,
            strict_validate=True,
        )
        pdf_path = Path(str(res.get("pdf_path") or res.get("output_pdf") or ""))
        generated.append({
            "mode": m,
            "filename": pdf_path.name if pdf_path.name else None,
            "size_bytes": pdf_path.stat().st_size if pdf_path.is_file() else None,
            "page_count": res.get("page_count") or res.get("pages"),
            "validation": res.get("validation"),
        })

    return {
        "run_id": run_id,
        "mode": norm_mode,
        "generated": generated,
        "files": _list_run_report_files(run_dir),
    }


def _extract_sha256(val_result: dict[str, Any]) -> str | None:
    for chk in val_result.get("checks") or []:
        if isinstance(chk, dict) and chk.get("check") == "ledger_sha256_integrity":
            detail = str(chk.get("detail") or "")
            m = re.search(r"([a-fA-F0-9]{16,64})", detail)
            return m.group(1) if m else detail
    return None


def validate_run_reports_sync(run_id: str) -> dict[str, Any]:
    found = _find_disk_run_dir(run_id)
    if not found:
        raise FileNotFoundError(f"Run not found: {run_id}")
    ws, run_dir = found

    canonical_error: str | None = None
    canonical_result: dict[str, Any] = {"passed": False, "checks": []}
    try:
        model = build_canonical_report_model(run_dir)
        canonical_result = validate_report_model(model)
    except Exception as exc:
        canonical_error = f"{type(exc).__name__}: {exc}"

    pdf_results: list[dict[str, Any]] = []
    for p in sorted(run_dir.glob("*.pdf")):
        try:
            vres = validate_audit_pdf(p)
            manifest = {}
            try:
                manifest = load_manifest_from_pdf(p)
            except Exception:
                manifest = {}
            checks = vres.get("checks") or []
            passed_cnt = sum(1 for c in checks if isinstance(c, dict) and c.get("passed"))
            layout = "grouped" if "grouped" in p.name.lower() else ("full" if "dossier" in p.name.lower() or "full" in p.name.lower() else "pdf")
            pdf_results.append({
                "filename": p.name,
                "layout": layout,
                "size_bytes": p.stat().st_size,
                "page_count": vres.get("page_count") or vres.get("pages"),
                "passed": bool(vres.get("passed")),
                "passed_count": passed_cnt,
                "total_checks": len(checks),
                "sha256": _extract_sha256(vres) or manifest.get("ledger_sha256"),
                "bookmark_count": vres.get("bookmark_count"),
                "checks": checks,
                "manifest": manifest,
            })
        except Exception as exc:
            pdf_results.append({
                "filename": p.name,
                "layout": "pdf",
                "size_bytes": p.stat().st_size,
                "page_count": None,
                "passed": False,
                "passed_count": 0,
                "total_checks": 0,
                "sha256": None,
                "checks": [{"check": "pdf_read", "passed": False, "detail": f"{type(exc).__name__}: {exc}"}],
                "manifest": {},
            })

    c_checks = canonical_result.get("checks") or []
    c_passed = sum(1 for c in c_checks if isinstance(c, dict) and c.get("passed"))
    return {
        "run_id": run_id,
        "workspace_name": ws.name,
        "canonical": {
            "passed": bool(canonical_result.get("passed")),
            "passed_count": c_passed,
            "total_checks": len(c_checks),
            "checks": c_checks,
            "error": canonical_error,
        },
        "pdfs": pdf_results,
        "files": _list_run_report_files(run_dir),
    }


def get_report_download_file(run_id: str, filename: str) -> Path:
    found = _find_disk_run_dir(run_id)
    if not found:
        raise FileNotFoundError(f"Run not found: {run_id}")
    _, run_dir = found
    return _safe_child_file(run_dir, filename)


def verify_uploaded_pdf_sync(pdf_bytes: bytes, *, filename: str, expected_sha256: str | None = None) -> dict[str, Any]:
    tmp_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(prefix="crucible_verify_", suffix=".pdf", delete=False) as tf:
            tf.write(pdf_bytes)
            tmp_path = Path(tf.name)

        try:
            vres = validate_audit_pdf(tmp_path, expected_sha256=(expected_sha256.strip() if expected_sha256 else None))
        except Exception as exc:
            return {
                "filename": filename,
                "size_bytes": len(pdf_bytes),
                "passed": False,
                "passed_count": 0,
                "total_checks": 1,
                "page_count": None,
                "sha256": None,
                "manifest": {},
                "checks": [{"check": "pdf_parse", "passed": False, "detail": f"{type(exc).__name__}: {exc}"}],
            }

        manifest: dict[str, Any] = {}
        try:
            manifest = load_manifest_from_pdf(tmp_path)
        except Exception:
            manifest = {}

        checks = vres.get("checks") or []
        passed_cnt = sum(1 for c in checks if isinstance(c, dict) and c.get("passed"))
        return {
            "filename": filename,
            "size_bytes": len(pdf_bytes),
            "passed": bool(vres.get("passed")),
            "passed_count": passed_cnt,
            "total_checks": len(checks),
            "page_count": vres.get("page_count") or vres.get("pages"),
            "sha256": _extract_sha256(vres) or manifest.get("ledger_sha256"),
            "manifest": manifest,
            "checks": checks,
        }
    finally:
        if tmp_path is not None and tmp_path.exists():
            try:
                tmp_path.unlink()
            except Exception:
                pass


def query_run_ledger_sync(
    run_id: str,
    *,
    pdf_filename: str | None = None,
    entity: str | None = None,
    agent_id: str | None = None,
    action_kind: str | None = None,
    endpoint_contains: str | None = None,
    top_n: int = 20,
) -> dict[str, Any]:
    found = _find_disk_run_dir(run_id)
    if not found:
        raise FileNotFoundError(f"Run not found: {run_id}")
    _, run_dir = found

    if pdf_filename:
        pdf_path = _safe_child_file(run_dir, pdf_filename)
    else:
        grouped = run_dir / f"{run_id}_grouped_report.pdf"
        full = run_dir / f"{run_id}_audit_dossier.pdf"
        if grouped.is_file():
            pdf_path = grouped
        elif full.is_file():
            pdf_path = full
        else:
            any_pdfs = sorted(run_dir.glob("*.pdf"))
            if not any_pdfs:
                raise FileNotFoundError("No Audit PDF found for this run yet. Generate a Grouped or Full PDF first.")
            pdf_path = any_pdfs[0]

    res = query_audit_pdf(
        pdf_path,
        entity=(entity.strip() if entity and entity.strip() else None),
        agent_id=(agent_id.strip() if agent_id and agent_id.strip() else None),
        action_kind=(action_kind.strip() if action_kind and action_kind.strip() else None),
        endpoint_contains=(endpoint_contains.strip() if endpoint_contains and endpoint_contains.strip() else None),
        top_n=max(1, min(int(top_n), 100)),
    )
    return {
        "run_id": run_id,
        "pdf_filename": pdf_path.name,
        "result": res,
    }


async def run_in_thread(fn: Any, *args: Any, **kwargs: Any) -> Any:
    return await asyncio.to_thread(fn, *args, **kwargs)
