from __future__ import annotations

from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
DEPLOY_DIR = REPO_ROOT / "deploy" / "azure"


def test_deploy_artifacts_exist() -> None:
    assert (DEPLOY_DIR / "setup-vm.sh").is_file()
    assert (DEPLOY_DIR / "soccer-bot.service").is_file()
    assert (DEPLOY_DIR / "soccer-dashboard.service").is_file()


def test_setup_vm_installs_python_venv_and_package() -> None:
    text = (DEPLOY_DIR / "setup-vm.sh").read_text(encoding="utf-8")
    assert "python3.12" in text
    assert 'pip install -e ".[dev,dashboard]"' in text
    assert "/mnt/data" in text
    assert ".env" in text
    assert "dashboard/app.py" in text


def test_soccer_bot_service_runs_main_with_config() -> None:
    text = (DEPLOY_DIR / "soccer-bot.service").read_text(encoding="utf-8")
    assert "python -m soccer_bot.main --config config/default.yaml" in text
    assert "EnvironmentFile=-/opt/soccer-bot/.env" in text
    assert "SOCCER_BOT_DB_PATH=/mnt/data/bot.db" in text


def test_soccer_dashboard_service_runs_streamlit() -> None:
    text = (DEPLOY_DIR / "soccer-dashboard.service").read_text(encoding="utf-8")
    assert "streamlit run dashboard/app.py --server.port 8501" in text
    assert "EnvironmentFile=-/opt/soccer-bot/.env" in text
