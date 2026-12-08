@echo off
chcp 65001 >nul
cd /d "%~dp0"
echo === Установка библиотек ===
python -m pip install --upgrade pip
python -m pip install --only-binary=greenlet -r requirements.txt
if errorlevel 1 goto err
echo === Установка браузера для входа в Kaspi ===
python -m playwright install chromium
if errorlevel 1 goto err
if not exist .env copy .env.example .env
echo.
echo ГОТОВО. Сейчас откроется файл настроек .env - заполните и сохраните.
notepad .env
pause
exit /b
:err
echo ОШИБКА - сделайте скриншот этого окна и пришлите.
pause
