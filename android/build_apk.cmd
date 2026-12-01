@echo off
setlocal
for /d %%d in ("%LOCALAPPDATA%\Android\jdk17\jdk-17*") do set "JAVA_HOME=%%d"
set "ANDROID_HOME=%LOCALAPPDATA%\Android\Sdk"
set "PATH=%JAVA_HOME%\bin;%ANDROID_HOME%\platform-tools;%LOCALAPPDATA%\Android\gradle-8.9\bin;%PATH%"

cd /d "%~dp0"
call gradle assembleDebug
if errorlevel 1 exit /b 1

set "APK=%~dp0app\build\outputs\apk\debug\app-debug.apk"
set "DIST=%~dp0..\dist"
if not exist "%DIST%" mkdir "%DIST%"
copy /y "%APK%" "%DIST%\ChooseProviders.apk" >nul
if errorlevel 1 exit /b 1

echo.
echo APK: %DIST%\ChooseProviders.apk
