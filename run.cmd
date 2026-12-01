@echo off
setlocal
cd /d "%~dp0"

if not exist ".venv\Scripts\pythonw.exe" (
    echo Виртуальное окружение не найдено.
    echo Выполните:
    echo     uv venv
    echo     uv pip install -e .
    pause
    exit /b 1
)

start "" ".venv\Scripts\pythonw.exe" -m chooseproviders
