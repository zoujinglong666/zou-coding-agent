from __future__ import annotations

import os

from backend.config import Settings, _load_dotenv

_KEYS = [
    "ZOU_AGENT_LLM_BASE_URL",
    "ZOU_AGENT_LLM_API_KEY",
    "ZOU_AGENT_LLM_MODEL",
    "ZOU_AGENT_LLM_TIMEOUT_SECONDS",
    "ZOU_AGENT_DB_PATH",
    "ZOU_AGENT_HOST",
    "ZOU_AGENT_PORT",
    "ZOU_AGENT_CODER_MAX_STEPS",
    "ZOU_AGENT_MAX_REVIEW_ROUNDS",
    "ZOU_AGENT_COMMAND_TIMEOUT_SECONDS",
]


def test_settings_from_env_and_defaults(monkeypatch, tmp_path):
    for key in _KEYS:
        monkeypatch.delenv(key, raising=False)
    defaults = Settings.from_env(tmp_path)
    assert defaults.host == "127.0.0.1"
    assert defaults.llm_base_url == "https://api.deepseek.com"
    assert defaults.llm_model == "deepseek-chat"
    assert defaults.port == 8000
    assert defaults.coder_max_steps == 12
    assert defaults.max_review_rounds == 2
    assert defaults.db_path == str(tmp_path / "agent_state" / "agent.sqlite")

    monkeypatch.setenv("ZOU_AGENT_LLM_BASE_URL", "https://example.test/v1")
    monkeypatch.setenv("ZOU_AGENT_LLM_MODEL", "demo-model")
    monkeypatch.setenv("ZOU_AGENT_PORT", "9001")
    custom = Settings.from_env(tmp_path)
    assert custom.llm_base_url == "https://example.test/v1"
    assert custom.llm_model == "demo-model"
    assert custom.port == 9001


def test_dotenv_loads_but_does_not_override_existing_env(monkeypatch, tmp_path):
    monkeypatch.setenv("ZOU_AGENT_TEST_KEEP", "from-env")
    monkeypatch.delenv("ZOU_AGENT_TEST_ONLY_FILE", raising=False)
    env_file = tmp_path / ".env"
    env_file.write_text("ZOU_AGENT_TEST_KEEP=from-file\nZOU_AGENT_TEST_ONLY_FILE=only-file\n", encoding="utf-8")
    try:
        _load_dotenv(env_file)
        assert os.environ["ZOU_AGENT_TEST_KEEP"] == "from-env"
        assert os.environ["ZOU_AGENT_TEST_ONLY_FILE"] == "only-file"
    finally:
        os.environ.pop("ZOU_AGENT_TEST_ONLY_FILE", None)
