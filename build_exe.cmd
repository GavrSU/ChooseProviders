@echo off
setlocal
cd /d "%~dp0"

if not exist "%~dp0dist" mkdir "%~dp0dist"

.venv\Scripts\pyinstaller.exe --noconfirm --clean --distpath "%~dp0dist" ChooseProviders.spec
if errorlevel 1 exit /b 1

echo.
echo EXE: %~dp0dist\ChooseProviders.exe
