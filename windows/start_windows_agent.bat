@echo off
chcp 65001 >nul
cd /d "%~dp0"

if not exist ".venv" (
    echo [EcoSync] Создаю виртуальное окружение Python...
    python -m venv .venv
)

call .venv\Scripts\activate.bat

if not exist ".venv\.deps_installed" (
    echo [EcoSync] Устанавливаю зависимости...
    pip install -q --upgrade pip
    pip install -q -r requirements.txt
    echo ok > .venv\.deps_installed
)

echo [EcoSync] Запускаю Windows-агент...
python windows_agent.py %*
pause
