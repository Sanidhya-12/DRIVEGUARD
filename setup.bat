@echo off
setlocal
py -3.12 -m venv .venv
if errorlevel 1 (echo Could not create Python 3.12 environment. Install Python 3.12 first. & pause & exit /b 1)
.venv\Scripts\python.exe -m pip install --upgrade pip
.venv\Scripts\python.exe -m pip install -r requirements.txt
if errorlevel 1 (echo Dependency installation failed. Check the Python version and internet connection. & pause & exit /b 1)
if not exist config.bat copy config.bat.example config.bat
 echo Setup complete. Edit config.bat, then run start_dashboard.bat and start_detector.bat in separate windows.
pause
