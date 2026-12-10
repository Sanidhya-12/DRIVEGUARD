# DriveGuard — integrated desktop detector + web admin dashboard

This package connects the MediaPipe/OpenCV webcam detector (`main.py`) to the Flask/SQLite admin website (`app.py`) on the **same Windows PC**. The web dashboard can change detection settings while the detector is running; detector events and camera status are sent back to the dashboard. The webcam remains local and no video frames are uploaded.

## Setup (Windows)

1. Install **Python 3.12** and ensure the `py` launcher can find it.
2. Run `setup.bat`. This creates `.venv`, installs all dependencies, and copies `config.bat.example` to `config.bat`.
3. Open `config.bat` in Notepad. Replace the three `REPLACE_WITH_...` values with your own long random secret/token and a strong admin password. Save it **before the first dashboard launch**. Keep `config.bat` private.
4. Double-click `start_dashboard.bat`. The web dashboard starts on port 5000.
5. In another terminal/window, double-click `start_detector.bat` to start the webcam app.
6. Open **http://127.0.0.1:5000** and sign in using the admin username/password from `config.bat`.

Use the **Settings** page to tune EAR threshold, closed-eye frame count, yawn detection, alarm, and camera index. Settings are polled by the detector every couple of seconds. Dashboard logs show monitoring start/stop, possible yawns, and drowsiness alerts. Status updates periodically while the detector is open.

## Existing Python environment

If you already have a Python 3.12 `.venv`, you can run `.venv\Scripts\python.exe -m pip install -r requirements.txt` instead of `setup.bat`.

## Important behavior

- If the dashboard is closed or temporarily unreachable, webcam detection continues locally; web settings/log syncing pauses until it returns.
- Settings page changes take effect in the detector shortly after saving. The detector's local Settings page is a fallback; dashboard settings will be applied again on the next poll.
- SQLite database `driveguard.db` is created beside `app.py`. Do not delete it unless you want to reset users, settings, and logs. Changing the admin password in `config.bat` after database creation does not change the existing account password.
- For same-machine use, keep the URL at `http://127.0.0.1:5000`. Do not expose Flask's development server to the public internet. LAN access requires deliberate firewall/network configuration and stronger deployment controls.
- This is an educational prototype, not a certified driver-safety device. Do not rely on it as the sole means of preventing drowsy driving; test thresholds in a stationary, safe environment.

## Troubleshooting

- **Web page not opening:** start `start_dashboard.bat` first and check that port 5000 is available.
- **Dashboard shows no live events/settings:** verify `config.bat` is the same config loaded by both launchers and that the API token is not a placeholder. Restart both processes after changing token values.
- **Camera not opening:** close other camera apps and check Windows camera permissions.
- **Install errors:** use Python 3.12, not a newer unsupported interpreter, then rerun the pip install command above.
