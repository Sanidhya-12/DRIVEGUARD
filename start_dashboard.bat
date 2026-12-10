@echo off
setlocal
if not exist config.bat (
  echo Missing config.bat. Copy config.bat.example to config.bat and edit the secrets first.
  pause
  exit /b 1
)
call config.bat
if "%DRIVEGUARD_SECRET_KEY%"=="REPLACE_WITH_A_LONG_RANDOM_SECRET" (echo Edit config.bat and replace placeholder secrets. & pause & exit /b 1)
if "%DRIVEGUARD_API_TOKEN%"=="REPLACE_WITH_A_LONG_RANDOM_API_TOKEN" (echo Edit config.bat and replace placeholder secrets. & pause & exit /b 1)
if "%DRIVEGUARD_ADMIN_PASSWORD%"=="REPLACE_WITH_A_STRONG_ADMIN_PASSWORD" (echo Edit config.bat and set a strong admin password. & pause & exit /b 1)
if not exist .venv\Scripts\python.exe (echo Run setup.bat first. & pause & exit /b 1)
.venv\Scripts\python.exe app.py
pause
