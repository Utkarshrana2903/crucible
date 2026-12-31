from __future__ import annotations

from pathlib import Path

from crucible.core.error_registry import classify_runtime_error, get_error_catalog
from crucible.web.target_runner import (
    _build_auto_dockerfile,
    _classify_failure,
    detect_workspace_runtime,
)


def test_error_catalog_has_structured_solutions() -> None:
    catalog = get_error_catalog()
    codes = {item["code"] for item in catalog}
    assert "compose_profile_only" in codes
    assert "docker_offline" in codes
    assert "java_version_mismatch" in codes
    assert "port_conflict" in codes
    for item in catalog:
        assert item["title"]
        assert item["detail"]
        assert isinstance(item["solutions"], list) and len(item["solutions"]) >= 1


def test_profile_only_compose_auto_falls_back_to_dockerfile_with_spring_config(tmp_path: Path) -> None:
    (tmp_path / "docker-compose.yml").write_text(
        """services:
  mysql:
    image: mysql:8.4
    profiles:
      - mysql
  postgres:
    image: postgres:16.3
    profiles:
      - postgres
""",
        encoding="utf-8",
    )
    (tmp_path / "pom.xml").write_text(
        "<project><properties><java.version>21</java.version></properties></project>",
        encoding="utf-8",
    )
    props = tmp_path / "src" / "main" / "resources" / "application.properties"
    props.parent.mkdir(parents=True, exist_ok=True)
    props.write_text("server.port=9966\nserver.servlet.context-path=/petclinic/\n", encoding="utf-8")

    det = detect_workspace_runtime(tmp_path)
    assert det["compose_profile_only"] is True
    assert det["compose_active_services"] == []
    assert set(det["compose_profiled_services"]) == {"mysql", "postgres"}
    assert det["default_driver"] == "dockerfile"
    assert det["available_drivers"][0] == "dockerfile"
    assert det["dockerfile_port"] == 9966
    assert det["native_stack"] == "java-maven"
    assert det["native_port"] == 9966
    assert det["app_context_path"] == "/petclinic"

    auto_df = tmp_path / ".crucible" / "runtime" / "Dockerfile.auto.crucible"
    built = _build_auto_dockerfile(tmp_path, auto_df)
    assert built == ("java-maven", 9966)
    df_txt = auto_df.read_text(encoding="utf-8")
    assert "FROM maven:3.9-eclipse-temurin-21" in df_txt
    assert "EXPOSE 9966" in df_txt
    assert "ENV SERVER_PORT=9966" in df_txt


def test_active_compose_stays_default_driver(tmp_path: Path) -> None:
    (tmp_path / "docker-compose.yml").write_text(
        """services:
  api:
    build: .
    ports:
      - "8000:8000"
  db:
    image: postgres:16
""",
        encoding="utf-8",
    )
    det = detect_workspace_runtime(tmp_path)
    assert det["compose_profile_only"] is False
    assert set(det["compose_active_services"]) == {"api", "db"}
    assert det["default_driver"] == "compose"


def test_classifier_suggests_driver_switch_fixes() -> None:
    diag = _classify_failure(
        ["Compose file defines no active default services (services may be profile-gated DB sidecars)."],
        det={"auto_dockerfile": True, "native_command": "mvn spring-boot:run"},
    )
    assert diag is not None
    assert diag["code"] == "compose_profile_only"
    assert diag["fix_id"] == "fix_switch_driver_dockerfile"

    diag_offline = classify_runtime_error(
        ["Docker daemon unreachable: Cannot connect to the Docker daemon"],
        det={"native_command": "go run ."},
    )
    assert diag_offline is not None
    assert diag_offline["code"] == "docker_offline"
    assert diag_offline["fix_id"] == "fix_switch_driver_native"
