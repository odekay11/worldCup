from __future__ import annotations

import os
from pathlib import Path

import pytest
from pydantic import ValidationError

from soccer_bot.config import Settings


def pytest_configure(config: pytest.Config) -> None:
    config.addinivalue_line("markers", "integration: marks tests as integration tests")
    _apply_dotenv_to_environ()


def _apply_dotenv_to_environ() -> None:
    env_path = Path(".env")
    if not env_path.exists():
        return
    for key, value in _load_env_values(env_path).items():
        os.environ.setdefault(key, value)


@pytest.fixture
def settings() -> Settings:
    env_path = Path(".env")
    if not env_path.exists():
        pytest.skip("Skipping integration tests: .env file is missing")

    env_values = _load_env_values(env_path)
    kalshi_api_key_id = env_values.get("KALSHI_API_KEY_ID", "").strip()
    if not kalshi_api_key_id:
        pytest.skip("Skipping integration tests: KALSHI_API_KEY_ID is missing or empty")

    kalshi_private_key_path = env_values.get("KALSHI_PRIVATE_KEY_PATH", "").strip()
    if not kalshi_private_key_path:
        pytest.skip("Skipping integration tests: KALSHI_PRIVATE_KEY_PATH is missing or empty")

    try:
        loaded_settings = Settings()
    except ValidationError as exc:
        pytest.skip(f"Skipping integration tests: invalid Kalshi settings ({exc.errors()[0]['msg']})")

    key_path = Path(loaded_settings.kalshi_private_key_path).expanduser()
    if not key_path.is_absolute():
        key_path = Path.cwd() / key_path
    if not key_path.exists():
        pytest.skip(
            f"Skipping integration tests: private key file not found at {key_path}"
        )

    return loaded_settings


def _load_env_values(env_path: Path) -> dict[str, str]:
    values = dict(os.environ)
    for line in env_path.read_text(encoding="utf-8").splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#") or "=" not in stripped:
            continue
        key, raw_value = stripped.split("=", 1)
        key = key.strip()
        value = raw_value.strip().strip("'").strip('"')
        values.setdefault(key, value)
    return values
