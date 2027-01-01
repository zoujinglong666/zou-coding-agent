from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path


def _load_dotenv(path: Path) -> None:
    if not path.is_file():
        return
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip().strip('"').strip("'")
        if key and key not in os.environ:
            os.environ[key] = value


@dataclass(slots=True)
class Settings:
    llm_base_url: str
    llm_api_key: str
    llm_model: str
    llm_timeout_seconds: float
    db_path: str
    host: str
    port: int
    coder_max_steps: int
    max_review_rounds: int
    command_timeout_seconds: float

    @classmethod
    def from_env(cls, root: Path | None = None) -> "Settings":
        root = root or Path(__file__).resolve().parent.parent
        _load_dotenv(root / ".env")
        return cls(
            llm_base_url=os.getenv("ZOU_AGENT_LLM_BASE_URL", "https://api.deepseek.com"),
            llm_api_key=os.getenv("ZOU_AGENT_LLM_API_KEY", ""),
            llm_model=os.getenv("ZOU_AGENT_LLM_MODEL", "deepseek-chat"),
            llm_timeout_seconds=float(os.getenv("ZOU_AGENT_LLM_TIMEOUT_SECONDS", "120")),
            db_path=os.getenv("ZOU_AGENT_DB_PATH", str(root / "agent_state" / "agent.sqlite")),
            host=os.getenv("ZOU_AGENT_HOST", "127.0.0.1"),
            port=int(os.getenv("ZOU_AGENT_PORT", "8000")),
            coder_max_steps=int(os.getenv("ZOU_AGENT_CODER_MAX_STEPS", "12")),
            max_review_rounds=int(os.getenv("ZOU_AGENT_MAX_REVIEW_ROUNDS", "2")),
            command_timeout_seconds=float(os.getenv("ZOU_AGENT_COMMAND_TIMEOUT_SECONDS", "60")),
        )
