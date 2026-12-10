"""
Optional bridge helpers for your existing webcam/detection Python program.

Install requests in the detector's virtual environment:
    .\.venv\Scripts\python.exe -m pip install requests

Set DRIVEGUARD_URL and DRIVEGUARD_API_TOKEN in the same terminal before
launching the detector. Call get_settings() when loading/reloading settings,
log_event() when a detection event occurs, and send_status() periodically.

This module does not start or change your camera loop by itself.
"""
import os
import requests

BASE_URL = os.environ.get("DRIVEGUARD_URL", "http://127.0.0.1:5000").rstrip("/")
TOKEN = os.environ.get("DRIVEGUARD_API_TOKEN", "")
TIMEOUT = 3

def _headers():
    if not TOKEN:
        raise RuntimeError("Set DRIVEGUARD_API_TOKEN in the detector environment.")
    return {"X-DriveGuard-Token": TOKEN}

def get_settings():
    response = requests.get(f"{BASE_URL}/api/settings", headers=_headers(), timeout=TIMEOUT)
    response.raise_for_status()
    return response.json()

def log_event(event_type, message, severity="warning", source="desktop-app"):
    response = requests.post(f"{BASE_URL}/api/events", headers=_headers(),
        json={"event_type": event_type, "message": message, "severity": severity, "source": source},
        timeout=TIMEOUT)
    response.raise_for_status()
    return response.json()

def send_status(running=True, camera_status="Connected"):
    response = requests.post(f"{BASE_URL}/api/status", headers=_headers(),
        json={"running": bool(running), "camera_status": camera_status}, timeout=TIMEOUT)
    response.raise_for_status()
    return response.json()
