@echo off
setlocal
title StorytellerAI
cd /d "%~dp0"

rem The same address and checksum as in backend\app\install-list.json. A test compares them.
set "PYURL=https://github.com/astral-sh/python-build-standalone/releases/download/20261215/cpython-3.13.18+20261215-x86_64-pc-windows-msvc-install_only.tar.gz"
set "PYHASH=92289fa6f7d1a60d0f2d16518af4e18061a6a2f9408876ff8b74a7c7e87c212b"

set "PY="
py -3 -c "import sys; sys.exit(sys.version_info < (3, 11))" >nul 2>nul && set "PY=py -3"
if not defined PY python -c "import sys; sys.exit(sys.version_info < (3, 11))" >nul 2>nul && set "PY=python"
if defined PY goto run

rem A private copy from an earlier start. It moves with the folder for the stories.
set "HERE=%~dp0data\tools"
set "OWN=%HERE%\python\python.exe"
if not exist storage.json goto look
for /f "usebackq delims=" %%P in (`powershell -NoProfile -Command "(Get-Content -Raw -Encoding UTF8 storage.json | ConvertFrom-Json).folder"`) do if exist "%%P\tools\python\python.exe" set "OWN=%%P\tools\python\python.exe"
:look
if exist "%OWN%" goto own

echo Python 3.11 or newer is needed.
echo The app can download a private copy (49 MB) into its own folder. Nothing else on this PC is changed.
set "YES=Y"
set /p "YES=Press Enter to download it now, or type N and press Enter to stop: "
if /i not "%YES:~0,1%"=="Y" goto without

set "FILE=%HERE%\python.tar.gz"
if not exist "%HERE%" mkdir "%HERE%"
if exist "%HERE%\python.new" rmdir /s /q "%HERE%\python.new"
mkdir "%HERE%\python.new"
curl.exe -L --fail --retry 3 -o "%FILE%" "%PYURL%"
if errorlevel 1 goto broken
powershell -NoProfile -Command "exit [int]((Get-FileHash -Algorithm SHA256 -LiteralPath $env:FILE).Hash -ne $env:PYHASH)"
if errorlevel 1 goto broken
tar.exe -xzf "%FILE%" -C "%HERE%\python.new"
if errorlevel 1 goto broken
move "%HERE%\python.new\python" "%HERE%\python" >nul
if errorlevel 1 goto broken
rmdir /s /q "%HERE%\python.new"
del "%FILE%"

:own
set PY="%OWN%"

:run
%PY% run.py %*
if errorlevel 1 pause
exit /b

:broken
if exist "%FILE%" del "%FILE%"
echo.
echo The download didn't work. Check the connection to the internet and run this again.
:without
echo You can also install Python yourself from https://www.python.org and run this again.
pause
exit /b 1
