from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass(frozen=True)
class RegisteredError:
    """Canonical error definition shared across runtime, discovery, auth, and simulation."""

    code: str
    stage: str
    title: str
    detail: str
    fix_id: str | None = None
    fix_label: str | None = None
    solutions: tuple[str, ...] = field(default_factory=tuple)

    def to_dict(
        self,
        *,
        fix_id: str | None = None,
        fix_label: str | None = None,
        detail: str | None = None,
        solutions: list[str] | None = None,
    ) -> dict[str, Any]:
        return {
            "code": self.code,
            "stage": self.stage,
            "title": self.title,
            "detail": detail if detail is not None else self.detail,
            "fix_id": fix_id if fix_id is not None else self.fix_id,
            "fix_label": fix_label if fix_label is not None else self.fix_label,
            "solutions": solutions if solutions is not None else list(self.solutions),
        }


ERROR_REGISTRY: dict[str, RegisteredError] = {
    "compose_profile_only": RegisteredError(
        code="compose_profile_only",
        stage="runtime",
        title="Docker Compose has only profile-gated services",
        detail=(
            "This repository's docker-compose file only defines optional profile-gated sidecars "
            "(such as MySQL or Postgres) and no default application service."
        ),
        fix_id="fix_switch_driver_dockerfile",
        fix_label="Switch to Dockerfile Driver & Retry",
        solutions=(
            "Switch this workspace's runtime driver to Dockerfile (zero local SDK needed) or Native.",
            "Or start the target manually and paste its base URL into Target URL.",
        ),
    ),
    "node_slowbuffer_removed": RegisteredError(
        code="node_slowbuffer_removed",
        stage="runtime",
        title="Node runtime removed legacy SlowBuffer",
        detail="A transitive dependency (e.g. buffer-equal-constant-time / jwa) expects SlowBuffer, which is absent in Node 25/26+.",
        fix_id="pin_node_22",
        fix_label="Pin Node 22 Alpine & Retry",
        solutions=(
            "Click 'Pin Node 22 Alpine & Retry' to override the container base image.",
            "Or run locally with Node 20/22 LTS.",
        ),
    ),
    "missing_pkg_manager": RegisteredError(
        code="missing_pkg_manager",
        stage="runtime",
        title="Container image is missing yarn/pnpm",
        detail="The repository's Dockerfile invokes yarn or pnpm, which is not installed in the base Node image.",
        fix_id="fix_node_install",
        fix_label="Override Dockerfile to npm install & Retry",
        solutions=(
            "Click 'Override Dockerfile to npm install & Retry' to generate a compatible runtime Dockerfile.",
        ),
    ),
    "missing_build_artifact": RegisteredError(
        code="missing_build_artifact",
        stage="runtime",
        title="Dockerfile expects a pre-built artifact",
        detail="The Docker build failed copying a build output directory that was not compiled before `docker build`.",
        fix_id="fix_missing_build_artifact",
        fix_label="Stage Build Step in .crucible/runtime & Retry",
        solutions=(
            "Click 'Stage Build Step in .crucible/runtime & Retry' to wrap the Dockerfile in a multi-stage build.",
        ),
    ),
    "missing_lockfile": RegisteredError(
        code="missing_lockfile",
        stage="runtime",
        title="npm ci requires package-lock.json",
        detail="The Dockerfile runs `npm ci`, but this repository has no package-lock.json.",
        fix_id="fix_node_install",
        fix_label="Override npm ci -> npm install & Retry",
        solutions=(
            "Click 'Override npm ci -> npm install & Retry' to patch the container build command.",
        ),
    ),
    "port_conflict": RegisteredError(
        code="port_conflict",
        stage="runtime",
        title="Host port already in use",
        detail="Another local process or container is already bound to a port requested by this stack.",
        fix_id="fix_remap_ports",
        fix_label="Auto-Remap Host Ports & Retry",
        solutions=(
            "Click 'Auto-Remap Host Ports & Retry' to bind this stack to free local ports.",
            "Or stop the conflicting process/container occupying that port.",
        ),
    ),
    "docker_offline": RegisteredError(
        code="docker_offline",
        stage="runtime",
        title="Docker daemon is not running",
        detail="Crucible could not connect to the Docker daemon to build or boot containers.",
        fix_id=None,
        fix_label=None,
        solutions=(
            "Start Docker Desktop and click Boot Target again.",
            "Or switch this workspace's driver to Native to run without Docker.",
        ),
    ),
    "java_version_mismatch": RegisteredError(
        code="java_version_mismatch",
        stage="runtime",
        title="JDK version mismatch",
        detail="This Java project requires a newer JDK (such as JDK 21) than the runtime used to build or launch it.",
        fix_id="fix_java_21_docker",
        fix_label="Build with Temurin JDK 21 Container & Retry",
        solutions=(
            "Click 'Build with Temurin JDK 21 Container & Retry' to run inside a JDK 21 Docker image.",
            "Or install JDK 21 locally and point JAVA_HOME to it before using the Native driver.",
        ),
    ),
    "missing_native_sdk": RegisteredError(
        code="missing_native_sdk",
        stage="runtime",
        title="Required local runtime/SDK not found",
        detail="The Native driver failed because the language toolchain (Java/Maven, Go, Node, .NET, or Python) is not on PATH.",
        fix_id="fix_switch_driver_dockerfile",
        fix_label="Switch to Auto-Docker & Retry",
        solutions=(
            "Switch to the Dockerfile driver so Crucible builds and runs the stack inside Docker with zero local SDK setup.",
            "Or install the required language SDK locally and restart Crucible.",
        ),
    ),
    "missing_env_secret": RegisteredError(
        code="missing_env_secret",
        stage="runtime",
        title="Missing or weak environment secret",
        detail="The target backend rejected startup due to a missing or too-short environment variable (such as a JWT signing key or DB URL).",
        fix_id=None,
        fix_label=None,
        solutions=(
            "Check the target workspace's `.env` file and populate required secrets (use 32+ characters for JWT keys).",
            "Inspect the boot log drawer for the exact variable name requested by the application.",
        ),
    ),
    "startup_timeout": RegisteredError(
        code="startup_timeout",
        stage="runtime",
        title="Target did not become reachable in time",
        detail="The container or process started, but no HTTP endpoint responded before the readiness probe timed out.",
        fix_id=None,
        fix_label=None,
        solutions=(
            "Open the live boot logs to check whether compilation or DB migrations are still running.",
            "Verify the exposed port and base context path, then click Probe Target once the server logs ready.",
        ),
    ),
}


def get_error_catalog() -> list[dict[str, Any]]:
    """Return all registered Crucible error definitions for UI/CLI documentation."""
    return [entry.to_dict() for entry in ERROR_REGISTRY.values()]


def classify_runtime_error(
    logs: list[str],
    *,
    det: dict[str, Any] | None = None,
) -> dict[str, Any] | None:
    """Classify runtime boot logs into a registered diagnostic with actionable fixes."""
    joined = "\n".join(logs[-120:])
    low = joined.lower()
    det = det or {}
    can_docker = bool(det.get("dockerfile") or det.get("auto_dockerfile"))
    can_native = bool(det.get("native_command"))

    if "no active default services" in low or "profile-gated" in low:
        entry = ERROR_REGISTRY["compose_profile_only"]
        if can_docker:
            return entry.to_dict(
                fix_id="fix_switch_driver_dockerfile",
                fix_label="Switch to Dockerfile Driver & Retry",
            )
        if can_native:
            return entry.to_dict(
                fix_id="fix_switch_driver_native",
                fix_label="Switch to Native Driver & Retry",
            )
        return entry.to_dict(fix_id=None, fix_label=None)

    if "slowbuffer" in low and ("undefined" in low or "prototype" in low):
        return ERROR_REGISTRY["node_slowbuffer_removed"].to_dict()

    if "yarn: not found" in low or "pnpm: not found" in low or "/bin/sh: 1: yarn" in low:
        return ERROR_REGISTRY["missing_pkg_manager"].to_dict()

    if ("copy " in low and ": not found" in low) or ("failed to calculate checksum" in low and "not found" in low):
        return ERROR_REGISTRY["missing_build_artifact"].to_dict()

    has_actual_npm_ci_err = (
        ("npm ci can only install" in low)
        or ("the `npm ci` command" in low and "eusage" in low)
        or ("`npm ci` command" in low and "package-lock.json" in low)
    )
    if has_actual_npm_ci_err:
        return ERROR_REGISTRY["missing_lockfile"].to_dict()

    if any(
        p in low
        for p in (
            "port is already allocated",
            "address already in use",
            "ports are not available",
            "bind: an attempt was made",
        )
    ):
        return ERROR_REGISTRY["port_conflict"].to_dict()

    if any(
        p in low
        for p in (
            "cannot connect to the docker daemon",
            "dockerdesktoplinuxengine",
            "is the docker daemon running",
            "docker daemon unreachable",
        )
    ):
        entry = ERROR_REGISTRY["docker_offline"]
        if can_native:
            return entry.to_dict(
                fix_id="fix_switch_driver_native",
                fix_label="Switch to Native Driver & Retry",
            )
        return entry.to_dict()

    if any(
        p in low
        for p in (
            "unsupportedclassversionerror",
            "release version 21 not supported",
            "invalid target release:",
            "class file version 65",
        )
    ):
        entry = ERROR_REGISTRY["java_version_mismatch"]
        return entry.to_dict(
            fix_id="fix_java_21_docker" if can_docker else None,
            fix_label="Build with Temurin JDK 21 Container & Retry" if can_docker else None,
        )

    if any(
        p in low
        for p in (
            "is not recognized as an internal or external command",
            "command not found",
            "java_home is not set",
            "java_home environment variable is not defined",
        )
    ):
        entry = ERROR_REGISTRY["missing_native_sdk"]
        return entry.to_dict(
            fix_id="fix_switch_driver_dockerfile" if can_docker else None,
            fix_label="Switch to Auto-Docker & Retry" if can_docker else None,
        )

    if any(
        p in low
        for p in (
            "key size must be greater than",
            "jwt secret",
            "signing key",
            "missing required environment variable",
        )
    ):
        return ERROR_REGISTRY["missing_env_secret"].to_dict()

    if "did not become reachable" in low or "readiness probe timed out" in low:
        return ERROR_REGISTRY["startup_timeout"].to_dict()

    return None
