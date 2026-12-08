@echo off
chcp 65001 >nul
cd /d "%~dp0"
echo Бот запущен. Панель: http://localhost:8000  (не закрывайте это окно)
start "" http://localhost:8000
python -m uvicorn app.main:app --host 127.0.0.1 --port 8000
pause
