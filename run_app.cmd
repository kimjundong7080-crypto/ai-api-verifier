@echo off
chcp 65001 >nul
setlocal
cd /d "%~dp0"
title AI API 검증 도구

if exist ".venv\Scripts\python.exe" goto check_ready

echo [설정] 파이썬 가상환경을 만듭니다...
where py >nul 2>&1
if errorlevel 1 goto no_python
py -3 -m venv .venv
if errorlevel 1 goto no_python

echo [설정] 필요한 패키지를 설치합니다...
".venv\Scripts\python.exe" -m pip install --disable-pip-version-check -q -r requirements.txt
if errorlevel 1 goto install_fail

:check_ready
powershell.exe -NoProfile -Command "try { $c = New-Object Net.Sockets.TcpClient; $c.Connect('127.0.0.1', 8010); $c.Dispose(); exit 0 } catch { exit 1 }" >nul 2>&1
if not errorlevel 1 (
    start "" "http://127.0.0.1:8010/"
    exit /b 0
)

start "" /b powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0scripts\open_when_ready.ps1"
echo AI API 검증 도구를 시작합니다. 준비되면 브라우저가 자동으로 열립니다.
echo 이 창을 닫으면 서버가 종료됩니다.
".venv\Scripts\python.exe" -m uvicorn main:app --host 127.0.0.1 --port 8010
echo.
echo 서버가 종료되었습니다.
pause
exit /b 0

:no_python
echo Python 3을 찾지 못했습니다. https://www.python.org/downloads/ 에서 설치한 뒤 다시 실행하세요.
pause
exit /b 1

:install_fail
echo 패키지 설치에 실패했습니다. 네트워크 연결을 확인하세요.
pause
exit /b 1
