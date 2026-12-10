@echo off
setlocal
if not exist config.bat (
  echo Missing config.bat. Copy config.bat.example to config.bat and edit the secrets first.
  pause
  exit /b 1
)
call config.bat
if not exist .venv\Scripts\python.exe (echo Run setup.bat first. & pause & exit /b 1)
.venv\Scripts\python.exe main.py
pause
