from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class CrucibleSettings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="CRUCIBLE_",
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    # LLM configuration (OpenAI-compatible for easy gateway swap)
    llm_api_key: str = Field(default="")
    llm_base_url: str = Field(default="https://api.openai.com/v1")
    llm_model: str = Field(default="gpt-4o-mini")
    llm_fast_model: str = Field(default="gpt-4o-mini")
    llm_timeout_seconds: float = Field(default=60.0, gt=0)
    llm_max_retries: int = Field(default=3, ge=0)

    # Execution & HTTP defaults
    swarm_concurrency: int = Field(default=10, ge=1, le=200)
    http_timeout_seconds: float = Field(default=15.0, gt=0)
    workspace_dir: str = Field(default=".crucible")

    def workspace_path(self, repo_path: Path) -> Path:
        """Return the per-target `.crucible/` runtime workspace path."""
        return repo_path.resolve() / self.workspace_dir

    def ensure_workspace(self, repo_path: Path) -> Path:
        """Create `.crucible/` subdirectories inside the target repo if absent."""
        root = self.workspace_path(repo_path)
        (root / "workloads").mkdir(parents=True, exist_ok=True)
        (root / "runs").mkdir(parents=True, exist_ok=True)
        return root


@lru_cache(maxsize=1)
def get_settings() -> CrucibleSettings:
    return CrucibleSettings()