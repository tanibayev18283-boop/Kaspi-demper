#!/usr/bin/env bash
# Установка Kaspi Demper на сервер Ubuntu 22.04/24.04. Запускать от root.
set -e
APP=/opt/kaspi-demper
cd "$APP"

echo "=== 0/4 Запасная память (swap 2 ГБ) для серверов с 1 ГБ RAM ==="
if ! swapon --show | grep -q .; then
  fallocate -l 2G /swapfile || dd if=/dev/zero of=/swapfile bs=1M count=2048
  chmod 600 /swapfile && mkswap /swapfile && swapon /swapfile
  grep -q '/swapfile' /etc/fstab || echo '/swapfile none swap sw 0 0' >> /etc/fstab
fi

echo "=== 1/4 Системные пакеты ==="
apt-get update -y
DEBIAN_FRONTEND=noninteractive apt-get install -y python3 python3-venv python3-pip git

echo "=== 2/4 Библиотеки и браузер (3-7 минут) ==="
python3 -m venv venv
venv/bin/pip install --upgrade pip
venv/bin/pip install -r requirements.txt
venv/bin/python -m playwright install --with-deps chromium

echo "=== 3/4 Настройки ==="
if [ ! -f .env ]; then
  read -rp  "Почта пользователя Kaspi (Gmail): " KEMAIL
  read -rsp "Пароль этого пользователя в Kaspi (ввод не виден): " KPASS; echo
  read -rp  "ID магазина Kaspi: " KMID
  read -rsp "Пароль приложения Gmail, 16 букв (ввод не виден): " IPASS; echo
  read -rsp "Придумайте пароль для панели бота (ввод не виден): " PPASS; echo
  cat > .env <<ENV
KASPI_EMAIL=$KEMAIL
KASPI_PASSWORD=$KPASS
KASPI_MERCHANT_ID=$KMID
IMAP_HOST=imap.gmail.com
IMAP_USER=$KEMAIL
IMAP_PASSWORD=${IPASS// /}
CITY_ID=750000000
CHECK_INTERVAL_SEC=120
CONCURRENCY=3
DRY_RUN=0
PANEL_PASSWORD=$PPASS
HEADLESS=1
ENV
  chmod 600 .env
else
  echo ".env уже есть — оставляю как есть"
fi

echo "=== 4/4 Автозапуск ==="
cat > /etc/systemd/system/kaspi-demper.service <<SVC
[Unit]
Description=Kaspi Demper
After=network-online.target

[Service]
WorkingDirectory=$APP
ExecStart=$APP/venv/bin/uvicorn app.main:app --host 0.0.0.0 --port 8000
Restart=always
RestartSec=5

[Install]
WantedBy=multi-user.target
SVC
systemctl daemon-reload
systemctl enable --now kaspi-demper
systemctl restart kaspi-demper
if command -v ufw >/dev/null && ufw status | grep -q active; then ufw allow 8000/tcp; fi

IP=$(curl -s -4 ifconfig.me || hostname -I | awk '{print $1}')
echo
echo "ГОТОВО! Панель бота: http://$IP:8000"
echo "Логин любой, пароль — тот, что вы придумали для панели."
