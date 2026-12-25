from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from jinja2 import Environment, FileSystemLoader, StrictUndefined
from pydantic import BaseModel, Field

from crucible.compiler.schemas import UserJourney

DEFAULT_TEMPLATES_DIR = Path(__file__).resolve().parents[3] / "templates"


class K6LoadConfig(BaseModel):
    """Tuning knobs for deterministic k6 background load scripts."""

    target_base_url: str = "http://localhost:8000"
    vus: int = Field(default=20, ge=1, le=5000)
    ramp_up: str = "10s"
    duration: str = "45s"
    ramp_down: str = "5s"
    p95_threshold_ms: int = Field(default=500, ge=10)
    max_error_rate: float = Field(default=0.05, ge=0.0, le=1.0)

    def build_stages(self) -> list[dict[str, Any]]:
        return [
            {"duration": self.ramp_up, "target": self.vus},
            {"duration": self.duration, "target": self.vus},
            {"duration": self.ramp_down, "target": 0},
        ]

    def build_thresholds(self) -> dict[str, list[str]]:
        return {
            "http_req_failed": [f"rate<{self.max_error_rate}"],
            "http_req_duration": [f"p(95)<{self.p95_threshold_ms}"],
            "crucible_5xx_rate": ["rate==0"],
        }


def _get_jinja_env(templates_dir: Path | None = None) -> Environment:
    t_dir = templates_dir or DEFAULT_TEMPLATES_DIR
    if not t_dir.is_dir():
        raise FileNotFoundError(f"Crucible templates directory not found: {t_dir}")
    return Environment(
        loader=FileSystemLoader(str(t_dir)),
        autoescape=False,
        undefined=StrictUndefined,
        keep_trailing_newline=True,
    )


def render_k6_script(
    journeys: list[UserJourney],
    config: K6LoadConfig | None = None,
    *,
    repo_name: str = "target",
    templates_dir: Path | None = None,
) -> str:
    """Compile UserJourneys into a runnable k6 JavaScript load test script."""
    if not journeys:
        raise ValueError("Cannot emit k6 script: at least one UserJourney is required.")

    cfg = config or K6LoadConfig()
    env = _get_jinja_env(templates_dir)
    template = env.get_template("k6_script.js.j2")

    serialized_journeys = [j.model_dump(mode="json") for j in journeys]

    return template.render(
        repo_name=repo_name,
        target_base_url_json=json.dumps(cfg.target_base_url),
        stages_json=json.dumps(cfg.build_stages(), indent=2),
        thresholds_json=json.dumps(cfg.build_thresholds(), indent=2),
        journeys_json=json.dumps(serialized_journeys, indent=2),
    )


def emit_k6_script(
    journeys: list[UserJourney],
    output_path: Path,
    config: K6LoadConfig | None = None,
    *,
    repo_name: str = "target",
    templates_dir: Path | None = None,
) -> Path:
    """Render and write `load_test.js` to disk."""
    script = render_k6_script(
        journeys,
        config,
        repo_name=repo_name,
        templates_dir=templates_dir,
    )
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(script, encoding="utf-8")
    return output_path