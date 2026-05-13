#!/usr/bin/env bash
#
# TGambling — установка/обновление на сервере пользователя.
#
# Использование (от непривилегированного пользователя `tgambling`):
#
#   sudo apt-get install -y git python3.12 python3.12-venv  # один раз
#   sudo useradd -m -s /bin/bash tgambling                  # один раз
#   sudo su - tgambling
#   git clone https://github.com/wellskii/TGambling.git ~/app
#   cd ~/app
#   ./deploy/install.sh
#
# Скрипт идемпотентен — можно перезапускать после `git pull`.

set -euo pipefail

REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
VENV="${REPO_DIR}/.venv"

echo "→ repo: ${REPO_DIR}"
echo "→ venv: ${VENV}"

if [[ ! -d "${VENV}" ]]; then
  echo "→ creating venv (python3.12)"
  python3.12 -m venv "${VENV}"
fi

# shellcheck disable=SC1091
source "${VENV}/bin/activate"
pip install --upgrade pip wheel
pip install -e "${REPO_DIR}[web]"

# Каталоги.
mkdir -p "${REPO_DIR}/data/runtime" "${REPO_DIR}/data/exports" "${REPO_DIR}/accounts"

# Если .env нет — копируем из example.
if [[ ! -f "${REPO_DIR}/.env" ]]; then
  cp "${REPO_DIR}/.env.example" "${REPO_DIR}/.env"
  echo "→ создан .env из .env.example — отредактируйте и задайте WEB_USER/WEB_PASS"
fi

# Первичная инициализация БД и сразу прогон RKN-чека.
tgambling rkn-check || true

echo
echo "✓ установлено. Дальше:"
echo "  1. отредактируйте ${REPO_DIR}/.env (WEB_USER / WEB_PASS, прокси, аккаунты)"
echo "  2. sudo cp deploy/systemd/* /etc/systemd/system/"
echo "  3. sudo systemctl daemon-reload"
echo "  4. sudo systemctl enable --now tgambling-web tgambling-rkn.timer tgambling-dns.timer tgambling-ct.timer"
