@echo off
chcp 65001 >nul
cd /d "%~dp0"
where py >nul 2>nul
if %errorlevel% equ 0 (
  py -3 -B launch.py
) else (
  where python >nul 2>nul
  if errorlevel 1 (
    echo 请先安装 Python 3.9 或更高版本：https://www.python.org/downloads/
  ) else (
    python -B launch.py
  )
)
pause
