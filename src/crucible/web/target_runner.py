from __future__ import annotations

import json
import os
import re
import shutil
import socket
import subprocess
import sys
import threading
import time
from collections import deque
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import httpx
import yaml

from crucible.core.error_registry import classify_runtime_error

INFRA_PORTS = {5432, 3306, 27017, 6379, 5672, 15672, 9200, 9092, 2181, 11211, 6380}
INFRA_IMAGE_HINTS = ("postgres", "mysql", "mariadb", "mongo", "redis", "rabbitmq", "kafka", "zookeeper", "memcached", "minio", "mailhog")
PROBE_PATHS = ("/openapi.json", "/health", "/healthz", "/api/health", "/api/v1/health", "/docs", "/")
COMPOSE_CANDIDATES = ("compose.yml", "compose.yaml", "docker-compose.yml", "docker-compose.yaml")
ENV_EXAMPLE_CANDIDATES = (".env.example", ".env.sample", ".env.template", ".env.dist")


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _project_name(workspace_id: str) -> str:
    slug = re.sub(r"[^a-z0-9_-]+", "-", workspace_id.lower()).strip("-_") or "target"
    return f"crucible-{slug}"[:48].rstrip("-_") or "crucible-target"


def _is_port_free(port: int, host: str = "127.0.0.1") -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            s.bind((host, port))
            return True
        except OSError:
            return False


def _find_free_port(preferred: int | None = None) -> int:
    if preferred and 1024 <= preferred <= 65535 and _is_port_free(preferred):
        return preferred
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _docker_available() -> tuple[bool, str | None]:
    if not shutil.which("docker"):
        return False, "Docker CLI not found in PATH."
    try:
        res = subprocess.run(
            ["docker", "info", "--format", "{{.ServerVersion}}"],
            capture_output=True,
            text=True,
            timeout=6,
        )
        if res.returncode == 0:
            return True, None
        msg = (res.stderr or res.stdout or "Docker daemon unreachable").strip().splitlines()[0]
        return False, msg
    except Exception as exc:
        return False, str(exc)


_SPA_CONFIG_FILES: tuple[str, ...] = (
    "angular.json",
    "vite.config.ts",
    "vite.config.js",
    "vite.config.mjs",
    "nuxt.config.ts",
    "svelte.config.js",
)
_SPA_SCRIPT_TOKENS: tuple[str, ...] = (
    "ng serve",
    "vite",
    "react-scripts start",
    "vue-cli-service serve",
    "webpack serve",
    "parcel ",
)
_NODE_BACKEND_DEPS: tuple[str, ...] = (
    "express",
    "fastify",
    "koa",
    "@nestjs/core",
    "hono",
    "@hapi/hapi",
    "restify",
    "polka",
)


def _is_spa_frontend_package(repo_path: Path, pkg_path: Path) -> bool:
    """Return True if package.json represents a frontend SPA dev server rather than a backend API."""
    try:
        pkg = json.loads(pkg_path.read_text(encoding="utf-8"))
    except Exception:
        return False
    deps = pkg.get("dependencies") if isinstance(pkg.get("dependencies"), dict) else {}
    if any(dep in deps for dep in _NODE_BACKEND_DEPS):
        return False
    scripts = pkg.get("scripts") if isinstance(pkg.get("scripts"), dict) else {}
    start_blob = f"{scripts.get('start', '')} {scripts.get('dev', '')}".lower()
    if any(tok in start_blob for tok in _SPA_SCRIPT_TOKENS):
        return True
    if pkg_path.parent == repo_path and any((repo_path / cfg).is_file() for cfg in _SPA_CONFIG_FILES):
        return True
    return False


def _detect_node_major_version(pkg_path: Path) -> int:
    """Pick Node 22 when engines.node or Angular 19+ demands >= 22, otherwise Node 20."""
    try:
        pkg = json.loads(pkg_path.read_text(encoding="utf-8"))
    except Exception:
        return 20
    engines = pkg.get("engines") if isinstance(pkg.get("engines"), dict) else {}
    node_spec = str(engines.get("node") or "")
    nums = [int(m) for m in re.findall(r"(\d+)", node_spec) if 14 <= int(m) <= 30]
    if nums and max(nums) >= 22:
        return 22
    all_deps = {}
    for k in ("dependencies", "devDependencies"):
        if isinstance(pkg.get(k), dict):
            all_deps.update(pkg[k])
    ang = str(all_deps.get("@angular/cli") or all_deps.get("@angular/core") or "")
    ang_nums = [int(m) for m in re.findall(r"(\d+)", ang)]
    if ang_nums and ang_nums[0] >= 19:
        return 22
    return 20


def _detect_native_command(repo_path: Path) -> tuple[str | None, str | None, int]:
    """Return (stack_label, command_template_with_{port}, default_port), prioritizing API backends over SPAs."""
    # 1. Python (FastAPI / Uvicorn / Django / Flask)
    py_exe = None
    for cand in (
        repo_path / ".venv" / "Scripts" / "python.exe",
        repo_path / ".venv" / "bin" / "python",
        repo_path / "backend" / ".venv" / "Scripts" / "python.exe",
        repo_path / "backend" / ".venv" / "bin" / "python",
    ):
        if cand.is_file():
            py_exe = f'"{cand}"'
            break
    if py_exe is None and ((repo_path / "pyproject.toml").is_file() or (repo_path / "backend" / "pyproject.toml").is_file()):
        py_exe = "uv run python" if shutil.which("uv") else f'"{sys.executable}"'

    asgi_candidates = [
        ("backend/app/main.py", "app.main:app", "backend"),
        ("backend/main.py", "main:app", "backend"),
        ("app/main.py", "app.main:app", "."),
        ("src/main.py", "src.main:app", "."),
        ("main.py", "main:app", "."),
        ("server.py", "server:app", "."),
    ]
    for rel, target, subdir in asgi_candidates:
        fp = repo_path / rel
        if fp.is_file():
            txt = fp.read_text(encoding="utf-8", errors="ignore")
            if "FastAPI" in txt or "Starlette" in txt or "uvicorn" in txt:
                runner = py_exe or f'"{sys.executable}"'
                prefix = f"cd {subdir} && " if subdir != "." else ""
                return "python-asgi", f"{prefix}{runner} -m uvicorn {target} --host 127.0.0.1 --port {{port}}", 8000

    if (repo_path / "manage.py").is_file():
        runner = py_exe or f'"{sys.executable}"'
        return "python-django", f"{runner} manage.py runserver 127.0.0.1:{{port}}", 8000

    # 2. Go
    if (repo_path / "go.mod").is_file():
        return "go", "go run .", 8080

    # 3. Rust
    if (repo_path / "Cargo.toml").is_file():
        return "rust", "cargo run", 8080

    # 4. Java (Maven / Gradle) ? checked ahead of root SPA package.json (e.g. JHipster monorepos)
    # Port is injected via SERVER_PORT env var by _start_native to avoid shell-quoting issues.
    if (repo_path / "pom.xml").is_file():
        spring_port, _ctx, _jver = _detect_spring_config(repo_path)
        pom_txt = (repo_path / "pom.xml").read_text(encoding="utf-8", errors="ignore")
        extra_flags = " -P-webapp" if re.search(r"<id>\s*webapp\s*</id>", pom_txt) else ""
        if os.name == "nt" and (repo_path / "mvnw.cmd").is_file():
            cmd = f".\\mvnw.cmd spring-boot:run{extra_flags}"
        elif os.name != "nt" and (repo_path / "mvnw").is_file():
            cmd = f"./mvnw spring-boot:run{extra_flags}"
        else:
            cmd = f"mvn spring-boot:run{extra_flags}"
        return "java-maven", cmd, spring_port

    if (repo_path / "build.gradle").is_file() or (repo_path / "build.gradle.kts").is_file():
        spring_port, _ctx, _jver = _detect_spring_config(repo_path)
        if os.name == "nt" and (repo_path / "gradlew.bat").is_file():
            cmd = ".\\gradlew.bat bootRun"
        elif os.name != "nt" and (repo_path / "gradlew").is_file():
            cmd = "./gradlew bootRun"
        else:
            cmd = "gradle bootRun"
        return "java-gradle", cmd, spring_port

    # 5. .NET (ASP.NET Core)
    csproj_files = list(repo_path.glob("*.csproj")) or list(repo_path.glob("*/*.csproj")) or list(repo_path.glob("src/*/*.csproj"))
    if csproj_files:
        proj_rel = str(csproj_files[0].relative_to(repo_path)).replace("\\", "/")
        return "dotnet", f"dotnet run --project {proj_rel} --urls http://127.0.0.1:{{port}}", 5000

    # 6. Node.js (prefer backend/server subdirs, then non-SPA root, then SPA root last)
    spa_fallback: tuple[str, str, int] | None = None
    for sub in ("backend", "server", "."):
        pkg_path = (repo_path / sub / "package.json") if sub != "." else (repo_path / "package.json")
        if pkg_path.is_file():
            try:
                pkg = json.loads(pkg_path.read_text(encoding="utf-8"))
                scripts = pkg.get("scripts") if isinstance(pkg.get("scripts"), dict) else {}
                script = "dev" if "dev" in scripts else ("start" if "start" in scripts else None)
                if script:
                    prefix = f"cd {sub} && " if sub != "." else ""
                    cand = ("node", f"{prefix}npm run {script}", 3000)
                    if not _is_spa_frontend_package(repo_path, pkg_path):
                        return cand
                    if spa_fallback is None:
                        spa_fallback = cand
            except Exception:
                pass
    if spa_fallback is not None:
        return spa_fallback

    return None, None, 8000


def _detect_spring_config(repo_path: Path) -> tuple[int, str, int]:
    """Detect (server_port, servlet_context_path, java_major_version) for Spring Boot repos."""
    port = 8080
    context_path = ""
    java_version = 21

    for prop_rel in (
        "src/main/resources/application.properties",
        "src/main/resources/application-h2.properties",
        "src/main/resources/config/application.properties",
        "src/main/resources/config/application-dev.properties",
    ):
        pf = repo_path / prop_rel
        if pf.is_file():
            txt = pf.read_text(encoding="utf-8", errors="ignore")
            m_port = re.search(r"^\s*server\.port\s*=\s*(\d+)", txt, re.MULTILINE)
            if m_port:
                port = int(m_port.group(1))
            m_ctx = re.search(r"^\s*server\.servlet\.context-path\s*=\s*([^\s#]+)", txt, re.MULTILINE)
            if m_ctx:
                raw_ctx = m_ctx.group(1).strip()
                context_path = "/" + raw_ctx.strip("/") if raw_ctx.strip("/") else ""
            break

    if not context_path and port == 8080:
        for yml_rel in (
            "src/main/resources/application.yml",
            "src/main/resources/application.yaml",
            "src/main/resources/config/application.yml",
            "src/main/resources/config/application-dev.yml",
        ):
            yf = repo_path / yml_rel
            if yf.is_file():
                try:
                    data = yaml.safe_load(yf.read_text(encoding="utf-8", errors="ignore")) or {}
                    srv = data.get("server") if isinstance(data, dict) else None
                    if isinstance(srv, dict):
                        if str(srv.get("port", "")).isdigit():
                            port = int(srv["port"])
                        servlet = srv.get("servlet")
                        if isinstance(servlet, dict) and servlet.get("context-path"):
                            raw_ctx = str(servlet["context-path"]).strip()
                            context_path = "/" + raw_ctx.strip("/") if raw_ctx.strip("/") else ""
                except Exception:
                    pass
                break

    pom = repo_path / "pom.xml"
    if pom.is_file():
        pom_txt = pom.read_text(encoding="utf-8", errors="ignore")
        for pat in (
            r"<java\.version>\s*(\d+)\s*</java\.version>",
            r"<maven\.compiler\.release>\s*(\d+)\s*</maven\.compiler\.release>",
            r"<maven\.compiler\.source>\s*(\d+)\s*</maven\.compiler\.source>",
        ):
            m_j = re.search(pat, pom_txt)
            if m_j:
                java_version = max(17, int(m_j.group(1)))
                break

    return port, context_path, java_version


def _detect_app_context_path(repo_path: Path) -> str:
    if (repo_path / "pom.xml").is_file() or (repo_path / "build.gradle").is_file() or (repo_path / "build.gradle.kts").is_file():
        _, ctx, _ = _detect_spring_config(repo_path)
        return ctx
    return ""


def _inspect_compose_file(compose_path: Path) -> tuple[list[str], list[str]]:
    """Return (active_default_services, profile_gated_services) parsed from a Compose YAML file."""
    active: list[str] = []
    profiled: list[str] = []
    try:
        raw = yaml.safe_load(compose_path.read_text(encoding="utf-8", errors="ignore"))
        services = raw.get("services") if isinstance(raw, dict) else None
        if not isinstance(services, dict):
            return active, profiled
        for svc_name, cfg in services.items():
            if not isinstance(cfg, dict):
                active.append(str(svc_name))
                continue
            profs = cfg.get("profiles")
            if isinstance(profs, list) and len(profs) > 0:
                profiled.append(str(svc_name))
            elif isinstance(profs, str) and profs.strip():
                profiled.append(str(svc_name))
            else:
                active.append(str(svc_name))
    except Exception:
        return active, profiled
    return active, profiled


def _detect_dockerfile_port(dockerfile: Path) -> int:
    try:
        for ln in dockerfile.read_text(encoding="utf-8", errors="ignore").splitlines():
            m = re.match(r"^\s*EXPOSE\s+(\d+)", ln, re.IGNORECASE)
            if m:
                return int(m.group(1))
    except Exception:
        pass
    return 8000



def _detect_auto_docker_stack(repo_path: Path) -> tuple[str, int] | None:
    """Detect language stack for zero-SDK Auto-Docker fallback, prioritizing API backends over SPAs."""
    if (repo_path / "go.mod").is_file():
        return ("go", 8080)
    if (repo_path / "pom.xml").is_file():
        spring_port, _ctx, _jver = _detect_spring_config(repo_path)
        return ("java-maven", spring_port)
    if list(repo_path.glob("*.csproj")) or list(repo_path.glob("*/*.csproj")) or list(repo_path.glob("src/*/*.csproj")):
        return ("dotnet", 8080)
    if (repo_path / "pyproject.toml").is_file() or (repo_path / "requirements.txt").is_file() or (repo_path / "manage.py").is_file():
        return ("python", 8000)

    spa_fallback = False
    for sub in ("backend", "server", "."):
        pkg = (repo_path / sub / "package.json") if sub != "." else (repo_path / "package.json")
        if pkg.is_file():
            if not _is_spa_frontend_package(repo_path, pkg):
                return ("node", 3000)
            spa_fallback = True
    if spa_fallback:
        return ("node", 3000)
    return None


def _build_auto_dockerfile(repo_path: Path, dst_dockerfile: Path) -> tuple[str, int] | None:
    """Generate an ephemeral Dockerfile inside .crucible/runtime/ so no local SDK/CGO is needed."""
    detected = _detect_auto_docker_stack(repo_path)
    if not detected:
        return None
    stack, port = detected
    lines: list[str] = []

    if stack == "go":
        lines = [
            "FROM golang:1.22-bookworm",
            "RUN apt-get update && apt-get install -y --no-install-recommends gcc libc6-dev libsqlite3-dev && rm -rf /var/lib/apt/lists/*",
            "WORKDIR /app",
            "COPY go.mod go.sum* ./",
            "RUN go mod download",
            "COPY . .",
            "ENV CGO_ENABLED=1",
            "RUN mkdir -p /app/data && go build -o /app/crucible-server .",
            "ENV PORT=8080",
            "ENV DB_PATH=/app/data/gorm.db",
            "EXPOSE 8080",
            'CMD ["/app/crucible-server"]',
        ]
    elif stack == "node":
        sub = next(
            (
                s
                for s in ("backend", "server", ".")
                if ((repo_path / s / "package.json") if s != "." else (repo_path / "package.json")).is_file()
                and not _is_spa_frontend_package(
                    repo_path,
                    (repo_path / s / "package.json") if s != "." else (repo_path / "package.json"),
                )
            ),
            None,
        ) or next(
            (s for s in ("backend", "server", ".") if ((repo_path / s / "package.json") if s != "." else (repo_path / "package.json")).is_file()),
            ".",
        )
        pkg_path = (repo_path / sub / "package.json") if sub != "." else (repo_path / "package.json")
        node_major = _detect_node_major_version(pkg_path)
        scripts = {}
        try:
            scripts = json.loads(pkg_path.read_text(encoding="utf-8")).get("scripts", {}) or {}
        except Exception:
            pass
        run_script = "start" if "start" in scripts else ("dev" if "dev" in scripts else "start")
        workdir = "/app" if sub == "." else f"/app/{sub}"
        lines = [
            f"FROM node:{node_major}-slim",
            "WORKDIR /app",
            "COPY . .",
            f"WORKDIR {workdir}",
            "RUN npm install --legacy-peer-deps || npm install",
        ]
        if "build" in scripts:
            lines.append("RUN npm run build || true")
        lines.extend([
            "ENV PORT=3000",
            "EXPOSE 3000",
            f'CMD ["npm", "run", "{run_script}"]',
        ])
    elif stack == "python":
        _, native_cmd, py_port = _detect_native_command(repo_path)
        port = py_port or 8000
        lines = [
            "FROM python:3.11-slim",
            "WORKDIR /app",
            "COPY . .",
            "RUN pip install --no-cache-dir -r requirements.txt 2>/dev/null || pip install --no-cache-dir . 2>/dev/null || true",
            f"ENV PORT={port}",
            f"EXPOSE {port}",
        ]
        if (repo_path / "manage.py").is_file():
            lines.append(f'CMD ["python", "manage.py", "runserver", "0.0.0.0:{port}"]')
        else:
            target_mod = "main:app"
            for rel, mod in (("backend/app/main.py", "app.main:app"), ("app/main.py", "app.main:app"), ("src/main.py", "src.main:app"), ("main.py", "main:app")):
                if (repo_path / rel).is_file():
                    target_mod = mod
                    break
            lines.append(f'CMD ["python", "-m", "uvicorn", "{target_mod}", "--host", "0.0.0.0", "--port", "{port}"]')
    elif stack == "java-maven":
        spring_port, _ctx, jver = _detect_spring_config(repo_path)
        port = spring_port or port
        jdk_tag = "21" if jver >= 21 else "17"
        pom_txt = (repo_path / "pom.xml").read_text(encoding="utf-8", errors="ignore") if (repo_path / "pom.xml").is_file() else ""
        has_webapp = bool(re.search(r"<id>\s*webapp\s*</id>", pom_txt))
        has_dev = bool(re.search(r"<id>\s*dev\s*</id>", pom_txt))
        profiles = []
        if has_dev:
            profiles.append("dev")
        if has_webapp:
            profiles.append("-webapp")
        profile_arg = f" -P{','.join(profiles)}" if profiles else ""
        lines = [
            f"FROM maven:3.9-eclipse-temurin-{jdk_tag}",
            "WORKDIR /app",
            "COPY . .",
            f"RUN mvn -B -Dmaven.test.skip=true{profile_arg} package",
            f"ENV PORT={port}",
            f"ENV SERVER_PORT={port}",
        ]
        if has_dev:
            lines.append("ENV SPRING_PROFILES_ACTIVE=dev")
        lines.extend([
            f"EXPOSE {port}",
            'CMD ["sh", "-c", "java -jar $(ls target/*.jar | grep -v original | head -n 1)"]',
        ])
    elif stack == "dotnet":
        lines = [
            "FROM mcr.microsoft.com/dotnet/sdk:8.0",
            "WORKDIR /app",
            "COPY . .",
            "RUN dotnet restore",
            "ENV ASPNETCORE_URLS=http://+:8080",
            "EXPOSE 8080",
            'CMD ["dotnet", "run", "--urls", "http://0.0.0.0:8080"]',
        ]
    else:
        return None

    dst_dockerfile.parent.mkdir(parents=True, exist_ok=True)
    dst_dockerfile.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return (stack, port)


def detect_workspace_runtime(repo_path: Path) -> dict[str, Any]:
    compose_files: list[str] = []
    for base in (".", "backend"):
        folder = repo_path if base == "." else (repo_path / base)
        if not folder.is_dir():
            continue
        for name in COMPOSE_CANDIDATES:
            p = folder / name
            if p.is_file():
                rel = str(p.relative_to(repo_path)).replace("\\", "/")
                compose_files.append(rel)
                break
        if compose_files:
            break

    dockerfile: str | None = None
    dockerfile_port = 8000
    for cand in ("Dockerfile", "backend/Dockerfile"):
        p = repo_path / cand
        if p.is_file():
            dockerfile = cand
            dockerfile_port = _detect_dockerfile_port(p)
            break

    native_stack, native_cmd, native_port = _detect_native_command(repo_path)
    auto_docker = None if dockerfile else _detect_auto_docker_stack(repo_path)
    auto_dockerfile = auto_docker is not None
    auto_docker_stack = auto_docker[0] if auto_docker else None
    if auto_docker is not None:
        dockerfile_port = auto_docker[1]

    compose_active_services: list[str] = []
    compose_profiled_services: list[str] = []
    for rel_cf in compose_files:
        act, prof = _inspect_compose_file(repo_path / rel_cf)
        compose_active_services.extend(act)
        compose_profiled_services.extend(prof)
    compose_profile_only = bool(compose_files) and not compose_active_services and bool(compose_profiled_services)

    available_drivers: list[str] = []
    if compose_files and not compose_profile_only:
        available_drivers.append("compose")
    if dockerfile or auto_dockerfile:
        available_drivers.append("dockerfile")
    available_drivers.append("native")
    if compose_files and compose_profile_only:
        available_drivers.append("compose")

    if compose_files and not compose_profile_only:
        default_driver = "compose"
    elif dockerfile or auto_dockerfile:
        default_driver = "dockerfile"
    else:
        default_driver = "native"

    # Optional declarative escape hatch: .crucible/target.yaml (driver, command, port)
    override_file = repo_path / ".crucible" / "target.yaml"
    if override_file.is_file():
        try:
            ov = yaml.safe_load(override_file.read_text(encoding="utf-8")) or {}
            if isinstance(ov, dict):
                if ov.get("command"):
                    native_cmd = str(ov["command"])
                if str(ov.get("port", "")).isdigit():
                    native_port = int(ov["port"])
                    dockerfile_port = int(ov["port"])
                if ov.get("driver") in {"compose", "dockerfile", "native"}:
                    default_driver = str(ov["driver"])
        except Exception:
            pass

    app_context_path = _detect_app_context_path(repo_path)
    return {
        "default_driver": default_driver,
        "available_drivers": available_drivers,
        "compose_files": compose_files,
        "compose_active_services": compose_active_services,
        "compose_profiled_services": compose_profiled_services,
        "compose_profile_only": compose_profile_only,
        "dockerfile": dockerfile,
        "auto_dockerfile": auto_dockerfile,
        "auto_docker_stack": auto_docker_stack,
        "dockerfile_port": dockerfile_port,
        "native_stack": native_stack,
        "native_command": native_cmd,
        "native_port": native_port,
        "app_context_path": app_context_path,
        "has_env": (repo_path / ".env").is_file(),
        "env_example": next((c for c in ENV_EXAMPLE_CANDIDATES if (repo_path / c).is_file()), None),
    }


def _bootstrap_env(repo_path: Path, log_fn: Any) -> bool:
    import secrets as _secrets

    env_path = repo_path / ".env"
    changed = False

    if not env_path.is_file():
        src_name = next((c for c in ENV_EXAMPLE_CANDIDATES if (repo_path / c).is_file()), None)
        if src_name:
            lines = (repo_path / src_name).read_text(encoding="utf-8", errors="ignore").splitlines()
            out: list[str] = []
            filled = 0
            for ln in lines:
                stripped = ln.strip()
                if not stripped or stripped.startswith("#") or "=" not in ln:
                    out.append(ln)
                    continue
                k, v = ln.split("=", 1)
                if v.strip() == "":
                    uk = k.strip().upper()
                    if any(tok in uk for tok in ("SECRET", "JWT", "TOKEN", "PASS", "KEY")):
                        out.append(f"{k.strip()}=crucible-local-dev-secret-key-change-me")
                        filled += 1
                    elif uk == "NODE_ENV":
                        out.append(f"{k.strip()}=development")
                        filled += 1
                    else:
                        out.append(ln)
                else:
                    out.append(ln)
            env_path.write_text("\n".join(out) + "\n", encoding="utf-8")
            log_fn(f"[crucible] Bootstrapped .env from {src_name} ({filled} empty dev defaults filled)")
            changed = True

    # Also auto-fill required Docker Compose interpolation variables like ${Jwt__SigningKey:?...}
    req_vars: list[str] = []
    for cname in ("docker-compose.yml", "docker-compose.yaml", "compose.yml", "compose.yaml"):
        cpath = repo_path / cname
        if not cpath.is_file():
            continue
        ctext = cpath.read_text(encoding="utf-8", errors="ignore")
        for var in re.findall(r"\$\{([A-Za-z_][A-Za-z0-9_]*):?\?[^}]*\}", ctext):
            if var not in req_vars:
                req_vars.append(var)

    if req_vars:
        existing_lines = (
            env_path.read_text(encoding="utf-8", errors="ignore").splitlines()
            if env_path.is_file()
            else []
        )
        existing_nonempty: set[str] = set()
        for ln in existing_lines:
            st = ln.strip()
            if st and not st.startswith("#") and "=" in st:
                k, v = st.split("=", 1)
                if v.strip():
                    existing_nonempty.add(k.strip())
        added: list[str] = []
        for var in req_vars:
            if var not in existing_nonempty:
                existing_lines.append(f"{var}={_secrets.token_hex(32)}")
                added.append(var)
        if added:
            env_path.write_text("\n".join(existing_lines) + "\n", encoding="utf-8")
            log_fn(f"[crucible] Auto-filled {len(added)} required Compose variable(s) in .env: {', '.join(added)}")
            changed = True

    return changed


def _classify_failure(logs: list[str], *, det: dict[str, Any] | None = None) -> dict[str, Any] | None:
    return classify_runtime_error(logs, det=det)

def _build_staged_artifact_dockerfile(repo_path: Path, src_dockerfile: Path, dst_dockerfile: Path) -> bool:
    if not src_dockerfile.is_file():
        return False
    lines = src_dockerfile.read_text(encoding="utf-8", errors="ignore").splitlines()
    has_nx = (repo_path / "nx.json").is_file() or (repo_path / "project.json").is_file()
    has_pkg = (repo_path / "package.json").is_file()
    build_cmd = "npx nx build --skip-nx-cache" if has_nx else ("npm run build" if has_pkg else "")
    if not build_cmd:
        return False

    has_prisma = (
        (repo_path / "prisma" / "schema.prisma").is_file()
        or (repo_path / "src" / "prisma" / "schema.prisma").is_file()
        or (has_pkg and '"prisma"' in (repo_path / "package.json").read_text(encoding="utf-8", errors="ignore"))
    )

    out_rel = "dist/api"
    proj_file = repo_path / "project.json"
    if proj_file.is_file():
        try:
            import json as _json
            proj_data = _json.loads(proj_file.read_text(encoding="utf-8"))
            outs = proj_data.get("targets", {}).get("build", {}).get("outputs", [])
            for o in outs:
                m = re.search(r"dist/([A-Za-z0-9_-]+)", str(o))
                if m:
                    out_rel = f"dist/{m.group(1)}"
                    break
        except Exception:
            pass

    stage = [
        "FROM docker.io/node:22-alpine AS crucible_builder",
        "WORKDIR /src",
        "COPY package*.json ./",
        "RUN if [ -f package-lock.json ]; then npm ci --no-audit --no-fund; else npm install --no-audit --no-fund; fi",
        "COPY . .",
    ]
    if has_prisma:
        stage.append("RUN apk add --no-cache openssl && npx prisma generate")
    stage.extend([
        f"RUN {build_cmd}",
        "",
    ])

    patched: list[str] = []
    copied_artifact = False
    dst_dir = out_rel.split("/")[-1]
    prisma_copied = False

    for ln in lines:
        s = ln.strip()
        if re.match(r"^FROM\s+.*node[:\s]", s, re.IGNORECASE):
            patched.append("FROM docker.io/node:22-alpine")
            if has_prisma:
                patched.append("RUN apk add --no-cache openssl")
            continue
        m = re.match(r"^COPY\s+(dist(?:/[^\s]+)?)\s+([^\s]+)", s, re.IGNORECASE)
        if m:
            src_art, dst_art = m.group(1), m.group(2)
            dst_dir = dst_art.rstrip("/")
            patched.append(f"COPY --from=crucible_builder /src/{src_art} {dst_art}")
            copied_artifact = True
            continue
        patched.append(ln)
        if has_prisma and not prisma_copied and re.match(r"^RUN\s+npm\s+.*install", s, re.IGNORECASE):
            patched.append(f"COPY --from=crucible_builder /src/node_modules/.prisma ./{dst_dir}/node_modules/.prisma")
            prisma_copied = True

    if not copied_artifact:
        patched.append(f"COPY --from=crucible_builder /src/{out_rel} ./{dst_dir}")
    if has_prisma and not prisma_copied:
        patched.append(f"COPY --from=crucible_builder /src/node_modules/.prisma ./{dst_dir}/node_modules/.prisma")

    dst_dockerfile.parent.mkdir(parents=True, exist_ok=True)
    dst_dockerfile.write_text("\n".join(stage + patched) + "\n", encoding="utf-8")
    return True


def _build_node_override_dockerfile(src_dockerfile: Path, dst_dockerfile: Path) -> bool:
    if not src_dockerfile.is_file():
        return False
    lines = src_dockerfile.read_text(encoding="utf-8", errors="ignore").splitlines()
    patched: list[str] = []
    for ln in lines:
        s = ln.strip()
        if re.match(r"^COPY\s+package\.json\s+yarn\.lock", s, re.IGNORECASE):
            patched.append("COPY package*.json ./")
        elif re.match(r"^RUN\s+(yarn(\s+install)?|pnpm\s+install|npm\s+ci)\b", s, re.IGNORECASE):
            patched.append("RUN npm install --no-audit --no-fund")
        else:
            patched.append(ln)
    dst_dockerfile.parent.mkdir(parents=True, exist_ok=True)
    dst_dockerfile.write_text("\n".join(patched) + "\n", encoding="utf-8")
    return True


def _kill_process_tree(proc: subprocess.Popen[str]) -> None:
    if proc.poll() is not None:
        return
    try:
        if os.name == "nt":
            subprocess.run(
                ["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                capture_output=True,
                timeout=8,
            )
        else:
            import signal
            os.killpg(os.getpgid(proc.pid), signal.SIGTERM)
            proc.wait(timeout=5)
    except Exception:
        try:
            proc.kill()
        except Exception:
            pass


@dataclass
class RuntimeSession:
    workspace_id: str
    repo_path: Path
    state: str = "idle"  # idle | preparing | building | starting | probing | ready | stopping | failed
    driver: str = "compose"
    active_command: str | None = None
    target_url: str | None = None
    ports: list[int] = field(default_factory=list)
    services: list[dict[str, Any]] = field(default_factory=list)
    error: str | None = None
    diagnostic: dict[str, Any] | None = None
    started_at: str | None = None
    updated_at: str = field(default_factory=_now_iso)
    logs: deque[str] = field(default_factory=lambda: deque(maxlen=800))
    _proc: subprocess.Popen[str] | None = field(default=None, repr=False)
    _stop_flag: bool = field(default=False, repr=False)
    _lock: threading.Lock = field(default_factory=threading.Lock, repr=False)

    def log(self, line: str) -> None:
        text = line.rstrip("\r\n")
        if not text:
            return
        with self._lock:
            self.logs.append(text)
            self.updated_at = _now_iso()

    def set_state(self, state: str, *, error: str | None = None, diagnostic: dict[str, Any] | None = None) -> None:
        with self._lock:
            self.state = state
            if error is not None:
                self.error = error
            elif state in {"preparing", "building", "starting", "probing", "ready", "idle"}:
                self.error = None
                self.diagnostic = None
            if diagnostic is not None:
                self.diagnostic = diagnostic
            self.updated_at = _now_iso()

    def snapshot(self, detection: dict[str, Any], *, include_logs: bool = False) -> dict[str, Any]:
        with self._lock:
            snap: dict[str, Any] = {
                "workspace_id": self.workspace_id,
                "state": self.state,
                "driver": self.driver,
                "active_command": self.active_command,
                "target_url": self.target_url,
                "ports": list(self.ports),
                "services": list(self.services),
                "error": self.error,
                "diagnostic": self.diagnostic,
                "started_at": self.started_at,
                "updated_at": self.updated_at,
                "log_count": len(self.logs),
                "detection": detection,
            }
            if include_logs:
                snap["logs"] = list(self.logs)[-250:]
            return snap


class TargetRuntimeManager:
    def __init__(self) -> None:
        self._sessions: dict[str, RuntimeSession] = {}
        self._lock = threading.Lock()

    def _get_or_create(self, workspace_id: str, repo_path: Path) -> RuntimeSession:
        with self._lock:
            sess = self._sessions.get(workspace_id)
            if sess is None:
                det = detect_workspace_runtime(repo_path)
                sess = RuntimeSession(
                    workspace_id=workspace_id,
                    repo_path=repo_path,
                    driver=det["default_driver"],
                )
                self._sessions[workspace_id] = sess
            return sess

    def get_status(self, workspace_id: str, repo_path: Path, *, include_logs: bool = True) -> dict[str, Any]:
        det = detect_workspace_runtime(repo_path)
        sess = self._get_or_create(workspace_id, repo_path)
        # Refresh native process liveness if needed
        if sess.driver == "native" and sess._proc is not None and sess._proc.poll() is not None:
            if sess.state in {"ready", "starting", "probing"}:
                rc = sess._proc.returncode
                sess.set_state(
                    "failed" if rc != 0 else "idle",
                    error=f"Process exited with code {rc}" if rc != 0 else None,
                    diagnostic=_classify_failure(list(sess.logs)) if rc != 0 else None,
                )
        return sess.snapshot(det, include_logs=include_logs)

    def get_logs(self, workspace_id: str, repo_path: Path, tail: int = 250) -> list[str]:
        sess = self._get_or_create(workspace_id, repo_path)
        with sess._lock:
            return list(sess.logs)[-tail:]

    def start(
        self,
        workspace_id: str,
        repo_path: Path,
        *,
        driver: str | None = None,
        custom_command: str | None = None,
        compose_files: list[str] | None = None,
        apply_fix: str | None = None,
        on_url_ready: Any | None = None,
    ) -> dict[str, Any]:
        det = detect_workspace_runtime(repo_path)
        sess = self._get_or_create(workspace_id, repo_path)
        chosen_driver = (driver or det["default_driver"]).strip().lower()
        if apply_fix in {"fix_switch_driver_dockerfile", "fix_java_21_docker"}:
            chosen_driver = "dockerfile"
        elif apply_fix == "fix_switch_driver_native":
            chosen_driver = "native"
        if chosen_driver not in {"compose", "dockerfile", "native"}:
            raise ValueError(f"Unsupported runtime driver: {chosen_driver}")

        if sess.state in {"preparing", "building", "starting", "probing"}:
            return sess.snapshot(det, include_logs=True)

        # Clean up any previous native process before restarting
        if sess._proc is not None:
            _kill_process_tree(sess._proc)
            sess._proc = None

        with sess._lock:
            sess.driver = chosen_driver
            sess.logs.clear()
            sess.ports = []
            sess.services = []
            sess.error = None
            sess.diagnostic = None
            sess.started_at = _now_iso()
            sess._stop_flag = False
            sess.state = "preparing"
            sess.updated_at = _now_iso()

        t = threading.Thread(
            target=self._run_start_worker,
            args=(sess, det, chosen_driver, custom_command, compose_files, apply_fix, on_url_ready),
            daemon=True,
        )
        t.start()
        return sess.snapshot(det, include_logs=True)

    def stop(self, workspace_id: str, repo_path: Path, *, reset_volumes: bool = False) -> dict[str, Any]:
        det = detect_workspace_runtime(repo_path)
        sess = self._get_or_create(workspace_id, repo_path)
        sess._stop_flag = True
        sess.set_state("stopping")
        sess.log(f"[crucible] Stopping target ({sess.driver}, reset={reset_volumes})...")

        try:
            if sess.driver == "native":
                if sess._proc is not None:
                    _kill_process_tree(sess._proc)
                    sess._proc = None
            elif sess.driver == "dockerfile":
                cname = _project_name(workspace_id)
                subprocess.run(["docker", "rm", "-f", cname], capture_output=True, text=True, timeout=15)
            elif sess.driver == "compose":
                proj = _project_name(workspace_id)
                cmd = ["docker", "compose", "-p", proj]
                cmd.extend(["down", "-v", "--remove-orphans"] if reset_volumes else ["stop"])
                res = subprocess.run(cmd, cwd=str(repo_path), capture_output=True, text=True, timeout=60)
                for ln in (res.stdout + "\n" + res.stderr).splitlines():
                    sess.log(ln)
            sess.services = []
            sess.ports = []
            sess.set_state("idle")
            sess.log("[crucible] Target stopped.")
        except Exception as exc:
            sess.set_state("failed", error=str(exc))
            sess.log(f"[crucible] Stop failed: {exc}")
        return sess.snapshot(det, include_logs=True)

    def shutdown_all(self) -> None:
        with self._lock:
            sessions = list(self._sessions.values())
        for sess in sessions:
            if sess.driver == "native" and sess._proc is not None:
                _kill_process_tree(sess._proc)
                sess._proc = None

    # ------------------------------------------------------------------
    # Worker Implementation
    # ------------------------------------------------------------------
    def _run_cmd_streaming(
        self,
        cmd: list[str],
        cwd: Path,
        sess: RuntimeSession,
        *,
        env: dict[str, str] | None = None,
    ) -> int:
        sess.log(f"$ {' '.join(cmd)}")
        proc = subprocess.Popen(
            cmd,
            cwd=str(cwd),
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            encoding="utf-8",
            errors="replace",
            bufsize=1,
        )
        assert proc.stdout is not None
        for line in proc.stdout:
            sess.log(line)
            if sess._stop_flag:
                _kill_process_tree(proc)
                return -1
        return proc.wait()

    def _run_start_worker(
        self,
        sess: RuntimeSession,
        det: dict[str, Any],
        driver: str,
        custom_command: str | None,
        compose_files: list[str] | None,
        apply_fix: str | None,
        on_url_ready: Any | None,
    ) -> None:
        try:
            _bootstrap_env(sess.repo_path, sess.log)
            if driver == "compose":
                self._start_compose(sess, det, compose_files, apply_fix, on_url_ready)
            elif driver == "dockerfile":
                self._start_dockerfile(sess, det, apply_fix, on_url_ready)
            else:
                self._start_native(sess, det, custom_command, on_url_ready)
        except Exception as exc:
            diag = _classify_failure(list(sess.logs) + [str(exc)], det=det)
            sess.log(f"[crucible] Error: {exc}")
            sess.set_state("failed", error=str(exc), diagnostic=diag)

    def _start_compose(
        self,
        sess: RuntimeSession,
        det: dict[str, Any],
        compose_files: list[str] | None,
        apply_fix: str | None,
        on_url_ready: Any | None,
    ) -> None:
        ok, err = _docker_available()
        if not ok:
            raise RuntimeError(f"Docker daemon unreachable: {err}")

        files = compose_files or det.get("compose_files") or []
        if not files:
            raise RuntimeError("No docker-compose.yml / compose.yml found in workspace.")

        proj = _project_name(sess.workspace_id)
        runtime_dir = sess.repo_path / ".crucible" / "runtime"
        runtime_dir.mkdir(parents=True, exist_ok=True)
        override_path = runtime_dir / "compose.override.yml"
        override_services: dict[str, Any] = {}

        # Inspect resolved compose config for port collisions & build contexts
        cfg_cmd = ["docker", "compose", "-p", proj]
        for f in files:
            cfg_cmd.extend(["-f", f])
        cfg_cmd.extend(["config", "--format", "json"])
        cfg_res = subprocess.run(cfg_cmd, cwd=str(sess.repo_path), capture_output=True, text=True, timeout=20)
        resolved = json.loads(cfg_res.stdout) if cfg_res.returncode == 0 and cfg_res.stdout.strip() else {}
        svc_map = resolved.get("services") if isinstance(resolved.get("services"), dict) else {}
        if cfg_res.returncode == 0 and not svc_map:
            raise RuntimeError(
                "Compose file defines no active default services (services may be profile-gated DB sidecars). "
                "Switch this workspace's driver to Native or Dockerfile, or start the target manually."
            )

        for svc_name, svc_cfg in svc_map.items():
            if not isinstance(svc_cfg, dict):
                continue
            # Check port collisions (or force remap when apply_fix == fix_remap_ports)
            ports = svc_cfg.get("ports") or []
            remapped: list[str] = []
            needs_remap = False
            for p in ports:
                if not isinstance(p, dict):
                    continue
                pub = p.get("published")
                tgt = p.get("target")
                if tgt is None:
                    continue
                pub_int = int(pub) if str(pub).isdigit() else None
                if apply_fix == "fix_remap_ports" or (pub_int and not _is_port_free(pub_int)):
                    free_p = _find_free_port()
                    remapped.append(f"{free_p}:{tgt}")
                    needs_remap = True
                    sess.log(f"[crucible] Remapping colliding port {pub_int} -> {free_p} for service '{svc_name}'")
                elif pub_int:
                    remapped.append(f"{pub_int}:{tgt}")
            if needs_remap:
                override_services.setdefault(svc_name, {})["ports"] = remapped

            # Generic Node Dockerfile override if requested
            if apply_fix == "fix_node_install" and svc_cfg.get("build"):
                build_cfg = svc_cfg["build"]
                ctx = Path(build_cfg.get("context", str(sess.repo_path))) if isinstance(build_cfg, dict) else sess.repo_path
                df_name = build_cfg.get("dockerfile", "Dockerfile") if isinstance(build_cfg, dict) else "Dockerfile"
                src_df = (ctx / df_name) if not Path(df_name).is_absolute() else Path(df_name)
                dst_df = runtime_dir / f"Dockerfile.{svc_name}.crucible"
                if _build_node_override_dockerfile(src_df, dst_df):
                    rel_df = os.path.relpath(dst_df, ctx).replace("\\", "/")
                    override_services.setdefault(svc_name, {})["build"] = {"dockerfile": rel_df}
                    sess.log(f"[crucible] Generated universal Node override Dockerfile for '{svc_name}'")

        use_override = False
        if override_services:
            override_path.write_text(yaml.safe_dump({"services": override_services}, sort_keys=False), encoding="utf-8")
            use_override = True

        sess.set_state("building")
        up_cmd = ["docker", "compose", "-p", proj]
        for f in files:
            up_cmd.extend(["-f", f])
        if use_override:
            up_cmd.extend(["-f", str(override_path.relative_to(sess.repo_path)).replace("\\", "/")])
        up_cmd.extend(["up", "-d", "--build"])
        sess.active_command = " ".join(up_cmd)

        rc = self._run_cmd_streaming(up_cmd, sess.repo_path, sess)
        if sess._stop_flag:
            return
        if rc != 0:
            raise RuntimeError(f"docker compose up failed with exit code {rc}")

        sess.set_state("probing")
        candidate_ports, services = self._inspect_compose_ports(proj, sess.repo_path)
        sess.services = services
        sess.ports = candidate_ports
        if not candidate_ports:
            sess.log("[crucible] Containers started, but no published HTTP host ports were detected.")
            sess.set_state("ready")
            return

        ready_url = self._probe_candidates(candidate_ports, sess, timeout_seconds=45.0)
        if sess._stop_flag:
            return
        if ready_url:
            sess.target_url = ready_url
            if on_url_ready:
                try:
                    on_url_ready(ready_url)
                except Exception:
                    pass
            sess.log(f"[crucible] Target READY at {ready_url}")
            sess.set_state("ready")
        else:
            # Pull container logs to surface crash-loop details
            logs_res = subprocess.run(
                ["docker", "compose", "-p", proj, "logs", "--tail", "40"],
                cwd=str(sess.repo_path),
                capture_output=True,
                text=True,
                timeout=15,
            )
            for ln in (logs_res.stdout + "\n" + logs_res.stderr).splitlines():
                sess.log(ln)
            raise RuntimeError(f"Containers started on ports {candidate_ports}, but HTTP probe timed out after 45s.")

    def _inspect_compose_ports(self, proj: str, repo_path: Path) -> tuple[list[int], list[dict[str, Any]]]:
        res = subprocess.run(
            ["docker", "compose", "-p", proj, "ps", "--format", "json"],
            cwd=str(repo_path),
            capture_output=True,
            text=True,
            timeout=15,
        )
        rows: list[dict[str, Any]] = []
        raw = res.stdout.strip()
        if raw:
            try:
                parsed = json.loads(raw)
                rows = parsed if isinstance(parsed, list) else [parsed]
            except Exception:
                for ln in raw.splitlines():
                    try:
                        rows.append(json.loads(ln))
                    except Exception:
                        pass

        http_ports: list[int] = []
        fallback_ports: list[int] = []
        services: list[dict[str, Any]] = []
        for r in rows:
            name = str(r.get("Service") or r.get("Name") or "service")
            image = str(r.get("Image") or "").lower()
            state = str(r.get("State") or r.get("Status") or "unknown")
            pubs = r.get("Publishers") or []
            svc_ports: list[int] = []
            is_infra = any(h in image or h in name.lower() for h in INFRA_IMAGE_HINTS)
            for pub in pubs:
                if not isinstance(pub, dict):
                    continue
                hp = pub.get("PublishedPort")
                tp = pub.get("TargetPort")
                if isinstance(hp, int) and hp > 0:
                    svc_ports.append(hp)
                    if not is_infra and tp not in INFRA_PORTS and hp not in INFRA_PORTS:
                        if hp not in http_ports:
                            http_ports.append(hp)
                    elif hp not in fallback_ports:
                        fallback_ports.append(hp)
            services.append({"name": name, "state": state, "ports": svc_ports})
        return (http_ports or fallback_ports), services

    def _start_dockerfile(
        self,
        sess: RuntimeSession,
        det: dict[str, Any],
        apply_fix: str | None,
        on_url_ready: Any | None,
    ) -> None:
        ok, err = _docker_available()
        if not ok:
            raise RuntimeError(f"Docker daemon unreachable: {err}")

        df_rel = det.get("dockerfile")
        if df_rel:
            src_df = sess.repo_path / df_rel
            build_df = src_df
        else:
            auto_df = sess.repo_path / ".crucible" / "runtime" / "Dockerfile.auto.crucible"
            built = _build_auto_dockerfile(sess.repo_path, auto_df)
            if not built:
                raise RuntimeError("No Dockerfile found and stack could not be auto-containerized.")
            stack_lbl, _auto_port = built
            src_df = auto_df
            build_df = auto_df
            sess.log(f"[crucible] Generated Auto-Docker Dockerfile for '{stack_lbl}' stack -> {auto_df}")
        if apply_fix == "fix_node_install":
            runtime_df = sess.repo_path / ".crucible" / "runtime" / "Dockerfile.crucible"
            if _build_node_override_dockerfile(src_df, runtime_df):
                build_df = runtime_df
                sess.log("[crucible] Generated universal Node override Dockerfile")
        elif apply_fix == "fix_missing_build_artifact":
            runtime_df = sess.repo_path / ".crucible" / "runtime" / "Dockerfile.staged.crucible"
            if _build_staged_artifact_dockerfile(sess.repo_path, src_df, runtime_df):
                build_df = runtime_df
                sess.log("[crucible] Generated staged build-artifact override Dockerfile")
        else:
            cached_staged = sess.repo_path / ".crucible" / "runtime" / "Dockerfile.staged.crucible"
            if cached_staged.is_file():
                build_df = cached_staged
                sess.log("[crucible] Reusing staged build-artifact override Dockerfile")

        cname = _project_name(sess.workspace_id)
        image_tag = f"{cname}:latest"
        expose_port = int(det.get("dockerfile_port") or 8000)
        try:
            df_txt = src_df.read_text(encoding="utf-8", errors="ignore")
            m_port = re.search(r"^\s*ENV\s+PORT\s*=\s*(\d+)", df_txt, re.MULTILINE)
            if m_port:
                expose_port = int(m_port.group(1))
        except Exception:
            pass
        host_port = _find_free_port(expose_port)

        sess.set_state("building")
        build_cmd = ["docker", "build", "-t", image_tag, "-f", str(build_df), "."]
        sess.active_command = " ".join(build_cmd)
        rc = self._run_cmd_streaming(build_cmd, sess.repo_path, sess)
        if sess._stop_flag:
            return
        if rc != 0:
            raise RuntimeError(f"docker build failed with exit code {rc}")

        sess.set_state("starting")
        subprocess.run(["docker", "rm", "-f", cname], capture_output=True, timeout=10)
        run_cmd = [
            "docker", "run", "-d", "--name", cname,
            "-e", f"PORT={expose_port}",
            "-e", f"SERVER_PORT={expose_port}",
            "-p", f"{host_port}:{expose_port}",
        ]
        if (sess.repo_path / ".env").is_file():
            run_cmd.extend(["--env-file", str(sess.repo_path / ".env")])
        run_cmd.append(image_tag)
        rc = self._run_cmd_streaming(run_cmd, sess.repo_path, sess)
        if rc != 0:
            raise RuntimeError(f"docker run failed with exit code {rc}")

        sess.ports = [host_port]
        sess.services = [{"name": cname, "state": "running", "ports": [host_port]}]
        sess.set_state("probing")
        ready_url = self._probe_candidates([host_port], sess, timeout_seconds=(120.0 if det.get("auto_docker_stack") in {"java-maven", "java-gradle", "go", "rust", "dotnet"} else 45.0))
        if sess._stop_flag:
            return
        if not ready_url:
            status_txt = "unknown"
            tail_lines: list[str] = []
            try:
                insp = subprocess.run(
                    ["docker", "inspect", "--format", "{{.State.Status}} (exit={{.State.ExitCode}})", cname],
                    capture_output=True, text=True, timeout=8,
                )
                if insp.returncode == 0 and insp.stdout.strip():
                    status_txt = insp.stdout.strip()
                logs = subprocess.run(
                    ["docker", "logs", "--tail", "50", cname],
                    capture_output=True, text=True, timeout=8,
                )
                combined = ((logs.stdout or "") + "\n" + (logs.stderr or "")).strip()
                if combined:
                    sess.log(f"[crucible] Container state: {status_txt}")
                    for ln in combined.splitlines():
                        sess.log(f"[container] {ln}")
                    tail_lines = combined.splitlines()[-5:]
            except Exception as exc:
                sess.log(f"[crucible] Could not collect container logs: {exc}")
            detail = f" | last log: {tail_lines[-1][:180]}" if tail_lines else ""
            raise RuntimeError(
                f"Container started on port {host_port} (state: {status_txt}), but HTTP probe timed out.{detail}"
            )
        sess.target_url = ready_url
        if on_url_ready:
            try:
                on_url_ready(ready_url)
            except Exception:
                pass
        sess.log(f"[crucible] Target READY at {ready_url}")
        sess.set_state("ready")

    def _start_native(
        self,
        sess: RuntimeSession,
        det: dict[str, Any],
        custom_command: str | None,
        on_url_ready: Any | None,
    ) -> None:
        cmd_tpl = (custom_command or det.get("native_command") or "").strip()
        if not cmd_tpl:
            raise RuntimeError("No native start command detected. Enter a start command (e.g. `uvicorn main:app --port {port}` or `npm run dev`).")

        pref_port = int(det.get("native_port") or 8000)
        port = _find_free_port(pref_port)
        cmd_str = cmd_tpl.replace("{port}", str(port))
        sess.active_command = cmd_str
        sess.set_state("starting")
        sess.log(f"$ {cmd_str}")

        env = os.environ.copy()
        env["PORT"] = str(port)
        env["SERVER_PORT"] = str(port)
        env["PYTHONUNBUFFERED"] = "1"

        popen_kwargs: dict[str, Any] = {
            "cwd": str(sess.repo_path),
            "env": env,
            "shell": True,
            "stdout": subprocess.PIPE,
            "stderr": subprocess.STDOUT,
            "text": True,
            "encoding": "utf-8",
            "errors": "replace",
            "bufsize": 1,
        }
        if os.name == "nt":
            popen_kwargs["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP
        else:
            popen_kwargs["start_new_session"] = True

        proc = subprocess.Popen(cmd_str, **popen_kwargs)
        sess._proc = proc
        sess.ports = [port]
        sess.services = [{"name": det.get("native_stack") or "native", "state": "running", "ports": [port]}]

        def _pump() -> None:
            assert proc.stdout is not None
            for line in proc.stdout:
                sess.log(line)

        threading.Thread(target=_pump, daemon=True).start()

        sess.set_state("probing")
        probe_ports = [port]
        if pref_port != port:
            probe_ports.append(pref_port)
        probe_timeout = 90.0 if det.get("native_stack") in {"java-maven", "java-gradle", "dotnet", "rust"} else 30.0
        ready_url = self._probe_candidates(probe_ports, sess, timeout_seconds=probe_timeout, watch_proc=proc)
        if sess._stop_flag:
            return
        if proc.poll() is not None:
            raise RuntimeError(f"Native process exited immediately with code {proc.returncode}")
        if not ready_url:
            # Process is alive even if it uses a non-standard port; let user know
            sess.target_url = f"http://127.0.0.1:{port}"
            sess.log(f"[crucible] Process is running (PID {proc.pid}), but HTTP probe did not match ports {probe_ports}. Check logs for the actual port.")
            sess.set_state("ready")
            return

        sess.target_url = ready_url
        if on_url_ready:
            try:
                on_url_ready(ready_url)
            except Exception:
                pass
        sess.log(f"[crucible] Target READY at {ready_url}")
        sess.set_state("ready")

    def _probe_candidates(
        self,
        ports: list[int],
        sess: RuntimeSession,
        *,
        timeout_seconds: float = 35.0,
        watch_proc: subprocess.Popen[str] | None = None,
    ) -> str | None:
        deadline = time.monotonic() + timeout_seconds
        with httpx.Client(timeout=2.0, follow_redirects=True) as client:
            while time.monotonic() < deadline:
                if sess._stop_flag:
                    return None
                if watch_proc is not None and watch_proc.poll() is not None:
                    return None
                ctx = _detect_app_context_path(sess.repo_path)
                for port in ports:
                    base = f"http://127.0.0.1:{port}"
                    if ctx:
                        for path in PROBE_PATHS:
                            try:
                                resp = client.get(f"{base}{ctx}{path}")
                                if resp.status_code < 500:
                                    return f"{base}{ctx}"
                            except Exception:
                                continue
                    for path in PROBE_PATHS:
                        try:
                            resp = client.get(f"{base}{path}")
                            if resp.status_code < 500:
                                return f"{base}{ctx}" if ctx else base
                        except Exception:
                            continue
                time.sleep(1.0)
        return None


runtime_manager = TargetRuntimeManager()
