#!/usr/bin/env bash
# Soccer-bot Azure VM bootstrap (Ubuntu 22.04).
# Provisions Python, venv, data directories, and systemd units on an existing VM.
# Does NOT create Azure resources. Run with sudo after cloning the repo to INSTALL_DIR.
set -euo pipefail

INSTALL_DIR="${INSTALL_DIR:-/opt/soccer-bot}"
APP_USER="${APP_USER:-soccerbot}"
DB_PATH="${SOCCER_BOT_DB_PATH:-/mnt/data/bot.db}"
VENV_DIR="${INSTALL_DIR}/.venv"

if [[ "$(id -u)" -ne 0 ]]; then
  echo "Run as root: sudo $0" >&2
  exit 1
fi

if [[ ! -d "${INSTALL_DIR}" ]]; then
  echo "INSTALL_DIR ${INSTALL_DIR} does not exist. Clone the repo there first." >&2
  exit 1
fi

echo "==> Installing system packages (Python 3.12)"
export DEBIAN_FRONTEND=noninteractive
apt-get update -qq
apt-get install -y -qq software-properties-common git curl
add-apt-repository -y ppa:deadsnakes/ppa
apt-get update -qq
apt-get install -y -qq python3.12 python3.12-venv python3.12-dev

echo "==> Creating service user ${APP_USER}"
if ! id "${APP_USER}" &>/dev/null; then
  useradd --system --home-dir "${INSTALL_DIR}" --shell /usr/sbin/nologin "${APP_USER}"
fi

echo "==> Creating data directories"
mkdir -p "$(dirname "${DB_PATH}")" "${INSTALL_DIR}/data"
chown -R "${APP_USER}:${APP_USER}" "$(dirname "${DB_PATH}")" "${INSTALL_DIR}/data"

echo "==> Creating virtualenv and installing package"
cd "${INSTALL_DIR}"
python3.12 -m venv "${VENV_DIR}"
# shellcheck disable=SC1091
source "${VENV_DIR}/bin/activate"
pip install --upgrade pip
pip install -e ".[dev,dashboard]"

echo "==> Configuring SQLite path (${DB_PATH}) in config/default.yaml"
SOCCER_BOT_DB_PATH="${DB_PATH}" "${VENV_DIR}/bin/python" - <<'PY'
import os
from pathlib import Path

import yaml

config_path = Path("config/default.yaml")
config = yaml.safe_load(config_path.read_text(encoding="utf-8")) or {}
persistence = config.setdefault("persistence", {})
persistence["db_path"] = os.environ["SOCCER_BOT_DB_PATH"]
config_path.write_text(yaml.dump(config, default_flow_style=False, sort_keys=False), encoding="utf-8")
PY

if [[ ! -f "${INSTALL_DIR}/dashboard/app.py" ]]; then
  echo "NOTE: dashboard/app.py is not present yet (delivered in Task 24)."
  echo "      Skip 'systemctl start soccer-dashboard' until dashboard/app.py exists."
fi

echo "==> Preparing secrets (.env on VM, not in git)"
if [[ ! -f "${INSTALL_DIR}/.env" ]]; then
  cp "${INSTALL_DIR}/.env.example" "${INSTALL_DIR}/.env"
  chmod 600 "${INSTALL_DIR}/.env"
  echo "Created ${INSTALL_DIR}/.env from .env.example - edit with Kalshi/API keys before starting services."
else
  chmod 600 "${INSTALL_DIR}/.env"
fi

echo "==> Installing systemd units"
install -m 0644 "${INSTALL_DIR}/deploy/azure/soccer-bot.service" /etc/systemd/system/soccer-bot.service
install -m 0644 "${INSTALL_DIR}/deploy/azure/soccer-dashboard.service" /etc/systemd/system/soccer-dashboard.service
chown -R "${APP_USER}:${APP_USER}" "${INSTALL_DIR}"
systemctl daemon-reload
systemctl enable soccer-bot.service soccer-dashboard.service

echo ""
echo "Setup complete."
echo "  1. Edit ${INSTALL_DIR}/.env with secrets (never commit .env)."
echo "  2. Mount Azure data disk at /mnt/data if using the default DB path."
echo "  3. systemctl start soccer-bot"
echo "  4. systemctl start soccer-dashboard  # after dashboard/app.py exists"
echo "  5. Dashboard: ssh -L 8501:127.0.0.1:8501 user@vm then open http://127.0.0.1:8501"
