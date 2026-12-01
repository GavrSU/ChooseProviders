@echo off
setlocal
set "ADB=%LOCALAPPDATA%\Android\Sdk\platform-tools\adb.exe"

"%ADB%" install -r "%~dp0app\build\outputs\apk\debug\app-debug.apk"
if errorlevel 1 exit /b 1

rem телефон видит сервер компьютера как 127.0.0.1:8787
"%ADB%" reverse tcp:8787 tcp:8787
rem компьютер может достучаться до сервера телефона на 8788
"%ADB%" forward tcp:8788 tcp:8788
"%ADB%" shell am start -n ru.chooseproviders/.MainActivity
