#!/usr/bin/env bash
# Обновление бота до последней версии из GitHub
set -e
cd /opt/kaspi-demper
git pull
venv/bin/pip install -q -r requirements.txt
systemctl restart kaspi-demper
echo "Обновлено. Версия в заголовке панели."
