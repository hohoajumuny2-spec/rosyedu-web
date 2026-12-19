@echo off
setlocal
title 로지에듀 CCTV 중계
cd /d "%~dp0"
echo.
echo   로지에듀 CCTV 중계 프로그램
echo   관리자 화면 '교실 보기'를 열면 CCTV 영상을 보내요. 이 창은 켜 두세요.
echo.
set "PY=py -3"
%PY% --version >nul 2>nul
if not errorlevel 1 goto havepy
set "PY=python"
%PY% --version >nul 2>nul
if not errorlevel 1 goto havepy
echo   파이썬이 없어요. 열리는 페이지에서 Python 을 받아 설치해 주세요.
echo   설치할 때 맨 아래 'Add python.exe to PATH' 를 꼭 체크하세요.
echo   설치가 끝나면 이 파일을 다시 두 번 누르세요.
start "" https://www.python.org/downloads/
pause
exit /b 1
:havepy
%PY% -c "import cv2" >nul 2>nul
if not errorlevel 1 goto run
echo   처음 한 번 영상 부품을 설치해요. 1~3분 걸려요...
%PY% -m pip install --user --disable-pip-version-check opencv-python-headless
:run
%PY% cctv_relay.py
echo.
echo   프로그램이 멈췄어요. 10초 뒤 다시 켜요. 끄려면 이 창을 닫으세요.
timeout /t 10 >nul
goto run
