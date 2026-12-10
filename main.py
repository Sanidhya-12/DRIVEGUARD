
import os
import math
import wave
import struct
import time
import threading
import requests
import tkinter as tk
from tkinter import ttk, messagebox
from datetime import datetime

import cv2
import numpy as np
import pygame
import mediapipe as mp
from PIL import Image, ImageTk


# ---------------- CONFIGURATION ----------------

EAR_THRESHOLD = 0.23
MAR_THRESHOLD = 0.60
CLOSED_EYE_FRAMES = 20
YAWN_FRAMES = 15

CAMERA_WIDTH = 640
CAMERA_HEIGHT = 480
ALARM_FILE = "alarm.wav"

# Local admin dashboard bridge. Dashboard and detector run on the same PC.
DRIVEGUARD_URL = os.environ.get("DRIVEGUARD_URL", "http://127.0.0.1:5000").rstrip("/")
DRIVEGUARD_API_TOKEN = os.environ.get("DRIVEGUARD_API_TOKEN", "")
BRIDGE_TIMEOUT = 0.7

BG = "#101827"
PANEL = "#182235"
PANEL_LIGHT = "#202e44"
TEXT = "#edf2f7"
MUTED = "#9aabc1"
GREEN = "#35d39a"
RED = "#ff5c70"
BLUE = "#65a9ff"
YELLOW = "#ffcb66"


# MediaPipe Face Mesh landmark indices
LEFT_EYE = [362, 385, 387, 263, 373, 380]
RIGHT_EYE = [33, 160, 158, 133, 153, 144]


# ---------------- HELPER FUNCTIONS ----------------

def distance(p1, p2):
    return math.dist(p1, p2)


def eye_aspect_ratio(points):
    # Six points: corner, upper, upper, corner, lower, lower
    vertical = (
        distance(points[1], points[5])
        + distance(points[2], points[4])
    )
    horizontal = distance(points[0], points[3])

    if horizontal == 0:
        return 0.0

    return vertical / (2.0 * horizontal)


def mouth_aspect_ratio(landmarks):
    # Approximate mouth opening using inner-lip landmarks
    vertical = distance(landmarks[13], landmarks[14])
    horizontal = distance(landmarks[78], landmarks[308])

    if horizontal == 0:
        return 0.0

    return vertical / horizontal


def create_alarm():
    """Generate a short alarm sound if one doesn't exist."""
    if os.path.exists(ALARM_FILE):
        return

    sample_rate = 44100
    duration = 0.45
    frequency = 880
    amplitude = 10000

    with wave.open(ALARM_FILE, "wb") as wav:
        wav.setnchannels(1)
        wav.setsampwidth(2)
        wav.setframerate(sample_rate)

        samples = []
        for i in range(int(sample_rate * duration)):
            value = int(
                amplitude
                * math.sin(2 * math.pi * frequency * i / sample_rate)
            )
            samples.append(struct.pack("<h", value))

        wav.writeframes(b"".join(samples))


# ---------------- MAIN APPLICATION ----------------

class DriverDrowsinessApp:

    def __init__(self, root):
        self.root = root
        self.root.title("Driver Drowsiness Detection System")
        self.root.geometry("1180x760")
        self.root.minsize(950, 650)
        self.root.configure(bg=BG)

        self.camera = None
        self.running = False
        self.after_id = None
        self.photo = None

        self.closed_frames = 0
        self.yawn_frames = 0
        self.blinks = 0
        self.yawns = 0
        self.alerts = 0
        self.drowsy_active = False
        self.last_alarm_time = 0
        self.log_entries = []

        # Settings received from the web dashboard are applied on the Tk main thread.
        self.remote_settings = {}
        self.remote_settings_lock = threading.Lock()
        self.bridge_stop = threading.Event()
        self.last_settings_apply = 0.0
        self.closed_eye_limit = CLOSED_EYE_FRAMES
        self.yawn_limit = YAWN_FRAMES
        self.yawn_enabled = True
        self.alarm_enabled = True
        self.camera_index = 0
        self.dashboard_connected = False

        self.ear_threshold = EAR_THRESHOLD
        self.mar_threshold = MAR_THRESHOLD

        # Initialize audio
        try:
            pygame.mixer.init()
            create_alarm()
            self.alarm_sound = pygame.mixer.Sound(ALARM_FILE)
        except Exception as exc:
            self.alarm_sound = None
            print("Audio initialization warning:", exc)

        # Initialize MediaPipe Face Mesh
        self.face_mesh = mp.solutions.face_mesh.FaceMesh(
            static_image_mode=False,
            max_num_faces=1,
            refine_landmarks=True,
            min_detection_confidence=0.5,
            min_tracking_confidence=0.5,
        )

        self.build_ui()
        self.show_page("Home")
        self.root.protocol("WM_DELETE_WINDOW", self.close_app)
        self.bridge_thread = threading.Thread(target=self.dashboard_sync_loop, daemon=True)
        self.bridge_thread.start()

    # ---------------- WEB DASHBOARD BRIDGE ----------------

    def _api_headers(self):
        if not DRIVEGUARD_API_TOKEN:
            return None
        return {"X-DriveGuard-Token": DRIVEGUARD_API_TOKEN}

    def dashboard_sync_loop(self):
        """Poll dashboard settings/status in a background thread; camera stays local."""
        while not self.bridge_stop.is_set():
            headers = self._api_headers()
            if headers:
                try:
                    response = requests.get(
                        f"{DRIVEGUARD_URL}/api/settings", headers=headers, timeout=BRIDGE_TIMEOUT
                    )
                    response.raise_for_status()
                    with self.remote_settings_lock:
                        self.remote_settings = response.json()
                    self.dashboard_connected = True
                except (requests.RequestException, ValueError):
                    self.dashboard_connected = False
                try:
                    requests.post(
                        f"{DRIVEGUARD_URL}/api/status", headers=headers, timeout=BRIDGE_TIMEOUT,
                        json={
                            "running": bool(self.running),
                            "camera_status": "Connected" if self.running and self.camera is not None else "Stopped",
                        },
                    )
                except requests.RequestException:
                    self.dashboard_connected = False
            self.bridge_stop.wait(2.0)

    def send_dashboard_event(self, event, details, severity="info"):
        headers = self._api_headers()
        if not headers:
            return
        try:
            requests.post(
                f"{DRIVEGUARD_URL}/api/events", headers=headers, timeout=BRIDGE_TIMEOUT,
                json={"event_type": str(event), "message": str(details),
                      "severity": severity, "source": "driveguard-desktop"},
            ).raise_for_status()
        except requests.RequestException:
            # Local detection must continue even if the dashboard is closed.
            self.dashboard_connected = False

    def apply_remote_settings_if_available(self):
        now = time.monotonic()
        if now - self.last_settings_apply < 1.0:
            return
        self.last_settings_apply = now
        with self.remote_settings_lock:
            settings = dict(self.remote_settings)
        if not settings:
            return
        try:
            self.ear_threshold = max(0.05, min(0.50, float(settings.get("ear_threshold", self.ear_threshold))))
            self.mar_threshold = max(0.10, min(1.50, float(settings.get("yawn_threshold", self.mar_threshold))))
            self.closed_eye_limit = max(1, min(120, int(settings.get("ear_frames", self.closed_eye_limit))))
            self.yawn_limit = max(1, min(120, int(settings.get("yawn_frames", YAWN_FRAMES))))
            self.yawn_enabled = str(settings.get("yawn_enabled", 1)).lower() not in ("0", "false", "no")
            self.alarm_enabled = str(settings.get("alarm_enabled", 1)).lower() not in ("0", "false", "no")
            self.camera_index = max(0, min(10, int(settings.get("camera_index", self.camera_index))))
        except (TypeError, ValueError):
            pass

    # ---------------- UI ----------------

    def build_ui(self):
        header = tk.Frame(self.root, bg=BG)
        header.pack(fill="x", padx=22, pady=(18, 12))

        tk.Label(
            header,
            text="DRIVEGUARD",
            bg=BG,
            fg=GREEN,
            font=("Segoe UI", 12, "bold"),
        ).pack(side="left")

        tk.Label(
            header,
            text="REAL-TIME DRIVER DROWSINESS MONITOR",
            bg=BG,
            fg=TEXT,
            font=("Segoe UI", 15, "bold"),
        ).pack(side="left", padx=22)

        self.clock_label = tk.Label(
            header, text="", bg=BG, fg=MUTED,
            font=("Segoe UI", 10)
        )
        self.clock_label.pack(side="right")
        self.update_clock()

        body = tk.Frame(self.root, bg=BG)
        body.pack(fill="both", expand=True, padx=22, pady=(0, 20))

        self.sidebar = tk.Frame(body, bg=PANEL, width=185)
        self.sidebar.pack(side="left", fill="y", padx=(0, 16))
        self.sidebar.pack_propagate(False)

        tk.Label(
            self.sidebar,
            text="NAVIGATION",
            bg=PANEL,
            fg=MUTED,
            font=("Segoe UI", 9, "bold"),
        ).pack(anchor="w", padx=18, pady=(22, 12))

        self.nav_buttons = {}
        for page in ["Home", "Statistics", "Logs", "Settings", "About"]:
            btn = tk.Button(
                self.sidebar,
                text="   " + page,
                anchor="w",
                command=lambda p=page: self.show_page(p),
                bg=PANEL,
                fg=TEXT,
                activebackground=PANEL_LIGHT,
                activeforeground=TEXT,
                relief="flat",
                bd=0,
                padx=12,
                pady=12,
                font=("Segoe UI", 11),
                cursor="hand2",
            )
            btn.pack(fill="x", padx=9, pady=2)
            self.nav_buttons[page] = btn

        self.sidebar_status = tk.Label(
            self.sidebar,
            text="● SYSTEM READY",
            bg=PANEL,
            fg=GREEN,
            font=("Segoe UI", 9, "bold"),
        )
        self.sidebar_status.pack(side="bottom", anchor="w", padx=18, pady=20)

        self.content = tk.Frame(body, bg=BG)
        self.content.pack(side="left", fill="both", expand=True)

        self.pages = {}
        for page in ["Home", "Statistics", "Logs", "Settings", "About"]:
            frame = tk.Frame(self.content, bg=BG)
            frame.place(relx=0, rely=0, relwidth=1, relheight=1)
            self.pages[page] = frame

        self.build_home()
        self.build_statistics()
        self.build_logs()
        self.build_settings()
        self.build_about()

    def heading(self, parent, title, subtitle):
        tk.Label(
            parent, text=title, bg=BG, fg=TEXT,
            font=("Segoe UI", 21, "bold")
        ).pack(anchor="w")

        tk.Label(
            parent, text=subtitle, bg=BG, fg=MUTED,
            font=("Segoe UI", 10)
        ).pack(anchor="w", pady=(3, 15))

    def metric_card(self, parent, title, variable, color):
        card = tk.Frame(parent, bg=PANEL, padx=15, pady=12)
        card.pack(side="left", fill="both", expand=True, padx=(0, 10))

        tk.Label(
            card, text=title, bg=PANEL, fg=MUTED,
            font=("Segoe UI", 10)
        ).pack(anchor="w")

        tk.Label(
            card, textvariable=variable, bg=PANEL, fg=color,
            font=("Segoe UI", 22, "bold")
        ).pack(anchor="w", pady=(5, 0))

    def build_home(self):
        page = self.pages["Home"]
        self.heading(
            page,
            "Monitoring Dashboard",
            "Live facial analysis and driver alert monitoring",
        )

        metrics = tk.Frame(page, bg=BG)
        metrics.pack(fill="x", pady=(0, 14))

        self.ear_var = tk.StringVar(value="0.00")
        self.mar_var = tk.StringVar(value="0.00")
        self.blink_var = tk.StringVar(value="0")
        self.yawn_var = tk.StringVar(value="0")

        self.metric_card(metrics, "EYE ASPECT RATIO", self.ear_var, BLUE)
        self.metric_card(metrics, "MOUTH OPENING", self.mar_var, YELLOW)
        self.metric_card(metrics, "BLINKS", self.blink_var, GREEN)
        self.metric_card(metrics, "YAWNS", self.yawn_var, YELLOW)

        camera_panel = tk.Frame(page, bg=PANEL, padx=12, pady=12)
        camera_panel.pack(fill="both", expand=True)

        camera_top = tk.Frame(camera_panel, bg=PANEL)
        camera_top.pack(fill="x", pady=(0, 9))

        tk.Label(
            camera_top, text="LIVE CAMERA FEED",
            bg=PANEL, fg=TEXT, font=("Segoe UI", 11, "bold")
        ).pack(side="left")

        self.status_label = tk.Label(
            camera_top,
            text="● CAMERA OFF",
            bg=PANEL,
            fg=MUTED,
            font=("Segoe UI", 10, "bold"),
        )
        self.status_label.pack(side="right")

        self.video_label = tk.Label(
            camera_panel,
            text="Camera is stopped\n\nPress START MONITORING",
            bg="#080d16",
            fg=MUTED,
            font=("Segoe UI", 14),
        )
        self.video_label.pack(fill="both", expand=True)

        controls = tk.Frame(page, bg=BG)
        controls.pack(fill="x", pady=(12, 0))

        self.start_button = tk.Button(
            controls,
            text="▶  START MONITORING",
            command=self.start_camera,
            bg=GREEN,
            fg="#082017",
            activebackground=GREEN,
            relief="flat",
            padx=18,
            pady=11,
            font=("Segoe UI", 10, "bold"),
            cursor="hand2",
        )
        self.start_button.pack(side="left")

        self.stop_button = tk.Button(
            controls,
            text="■  STOP",
            command=self.stop_camera,
            bg=PANEL_LIGHT,
            fg=TEXT,
            activebackground=PANEL_LIGHT,
            relief="flat",
            padx=18,
            pady=11,
            font=("Segoe UI", 10, "bold"),
            cursor="hand2",
            state="disabled",
        )
        self.stop_button.pack(side="left", padx=10)

        self.status_var = tk.StringVar(value="Waiting to start monitoring.")
        tk.Label(
            controls,
            textvariable=self.status_var,
            bg=BG,
            fg=MUTED,
            font=("Segoe UI", 10),
        ).pack(side="left", padx=10)

    def build_statistics(self):
        page = self.pages["Statistics"]
        self.heading(
            page, "Session Statistics",
            "Detection counts for the current application session",
        )

        self.stat_vars = {}
        for label, key in [
            ("Total blinks detected", "blinks"),
            ("Yawns detected", "yawns"),
            ("Drowsiness alerts", "alerts"),
        ]:
            card = tk.Frame(page, bg=PANEL, padx=20, pady=20)
            card.pack(fill="x", pady=7)

            tk.Label(
                card, text=label, bg=PANEL, fg=MUTED,
                font=("Segoe UI", 11)
            ).pack(side="left")

            var = tk.StringVar(value="0")
            self.stat_vars[key] = var

            tk.Label(
                card, textvariable=var, bg=PANEL, fg=GREEN,
                font=("Segoe UI", 20, "bold")
            ).pack(side="right")

        tk.Label(
            page,
            text="Statistics reset when the application is restarted.",
            bg=BG, fg=MUTED, font=("Segoe UI", 10)
        ).pack(anchor="w", pady=15)

    def build_logs(self):
        page = self.pages["Logs"]
        self.heading(
            page, "Detection Event Logs",
            "Timestamped drowsiness alerts and detection events",
        )

        columns = ("time", "event", "details")
        self.log_tree = ttk.Treeview(
            page, columns=columns, show="headings", height=18
        )

        self.log_tree.heading("time", text="TIME")
        self.log_tree.heading("event", text="EVENT")
        self.log_tree.heading("details", text="DETAILS")

        self.log_tree.column("time", width=155, anchor="w")
        self.log_tree.column("event", width=180, anchor="w")
        self.log_tree.column("details", width=400, anchor="w")

        style = ttk.Style()
        style.theme_use("clam")
        style.configure(
            "Treeview",
            background=PANEL,
            foreground=TEXT,
            fieldbackground=PANEL,
            rowheight=30,
        )
        style.configure(
            "Treeview.Heading",
            background=PANEL_LIGHT,
            foreground=TEXT,
            font=("Segoe UI", 9, "bold"),
        )
        style.map("Treeview", background=[("selected", "#344b68")])

        self.log_tree.pack(fill="both", expand=True)

        tk.Button(
            page, text="Clear Logs", command=self.clear_logs,
            bg=PANEL_LIGHT, fg=TEXT, relief="flat",
            padx=15, pady=8, cursor="hand2"
        ).pack(anchor="e", pady=12)

    def build_settings(self):
        page = self.pages["Settings"]
        self.heading(
            page, "Detection Settings",
            "Local fallback controls. Web dashboard settings sync automatically when connected.",
        )

        tk.Label(
            page, text="Eye closure threshold (EAR)",
            bg=BG, fg=TEXT, font=("Segoe UI", 11, "bold")
        ).pack(anchor="w", pady=(10, 5))

        self.ear_setting = tk.DoubleVar(value=self.ear_threshold)
        tk.Scale(
            page, from_=0.15, to=0.35, resolution=0.01,
            orient="horizontal", variable=self.ear_setting,
            length=400, bg=BG, fg=TEXT, troughcolor=PANEL_LIGHT,
            highlightthickness=0,
        ).pack(anchor="w")

        tk.Label(
            page, text="Mouth opening threshold (MAR)",
            bg=BG, fg=TEXT, font=("Segoe UI", 11, "bold")
        ).pack(anchor="w", pady=(20, 5))

        self.mar_setting = tk.DoubleVar(value=self.mar_threshold)
        tk.Scale(
            page, from_=0.3, to=1.0, resolution=0.05,
            orient="horizontal", variable=self.mar_setting,
            length=400, bg=BG, fg=TEXT, troughcolor=PANEL_LIGHT,
            highlightthickness=0,
        ).pack(anchor="w")

        tk.Button(
            page, text="Apply Settings", command=self.apply_settings,
            bg=GREEN, fg="#082017", relief="flat",
            padx=18, pady=10, cursor="hand2",
        ).pack(anchor="w", pady=20)

        tk.Label(
            page,
            text=(
                "Thresholds vary with lighting, camera position, and the person.\n"
                "Test and tune them in a stationary, safe environment."
            ),
            bg=BG, fg=MUTED, justify="left",
            font=("Segoe UI", 10),
        ).pack(anchor="w", pady=10)

    def build_about(self):
        page = self.pages["About"]
        self.heading(page, "About the Project", "Project overview")

        details = (
            "REAL-TIME DRIVER DROWSINESS DETECTION SYSTEM\n\n"
            "Domain: Computer Vision and Deep Learning\n\n"
            "Libraries: Python, OpenCV, MediaPipe, NumPy, "
            "Pygame, Tkinter, Pillow, Flask admin dashboard and SQLite\n\n"
            "The application estimates eye closure and mouth opening "
            "from facial landmarks. It tracks prolonged eye closure "
            "and possible yawning, and plays an alert sound when "
            "configured thresholds are exceeded.\n\n"
            "This is an educational prototype, not a certified "
            "driver-safety device."
        )

        tk.Label(
            page, text=details, bg=PANEL, fg=TEXT,
            justify="left", anchor="nw", padx=24, pady=24,
            font=("Segoe UI", 12), wraplength=650,
        ).pack(fill="x", pady=10)

    def show_page(self, name):
        for page_name, frame in self.pages.items():
            if page_name == name:
                frame.lift()

        for page_name, button in self.nav_buttons.items():
            button.configure(
                bg=PANEL_LIGHT if page_name == name else PANEL
            )

    def update_clock(self):
        self.clock_label.configure(
            text=datetime.now().strftime("%d %b %Y  |  %H:%M:%S")
        )
        self.root.after(1000, self.update_clock)

    # ---------------- CAMERA ----------------

    def start_camera(self):
        if self.running:
            return

        self.apply_remote_settings_if_available()
        self.camera = cv2.VideoCapture(self.camera_index, cv2.CAP_DSHOW)

        if not self.camera.isOpened():
            self.camera.release()
            self.camera = cv2.VideoCapture(self.camera_index)

        if not self.camera.isOpened():
            self.camera = None
            messagebox.showerror(
                "Camera Error",
                "Could not open the webcam.\n"
                "Check camera permissions and close other apps using it.",
            )
            return

        self.camera.set(cv2.CAP_PROP_FRAME_WIDTH, CAMERA_WIDTH)
        self.camera.set(cv2.CAP_PROP_FRAME_HEIGHT, CAMERA_HEIGHT)

        self.running = True
        self.drowsy_active = False
        self.start_button.configure(state="disabled")
        self.stop_button.configure(state="normal")
        self.status_label.configure(text="● CAMERA ACTIVE", fg=GREEN)
        self.sidebar_status.configure(text="● MONITORING", fg=GREEN)
        self.status_var.set("Monitoring started.")
        self.add_log("Monitoring", "Webcam monitoring started")
        self.process_frame()

    def stop_camera(self):
        self.running = False

        if self.after_id is not None:
            try:
                self.root.after_cancel(self.after_id)
            except tk.TclError:
                pass
            self.after_id = None

        if self.camera is not None:
            self.camera.release()
            self.camera = None

        self.start_button.configure(state="normal")
        self.stop_button.configure(state="disabled")
        self.status_label.configure(text="● CAMERA OFF", fg=MUTED)
        self.sidebar_status.configure(text="● SYSTEM READY", fg=GREEN)
        self.status_var.set("Monitoring stopped.")
        self.video_label.configure(
            image="",
            text="Camera is stopped\n\nPress START MONITORING",
        )
        self.photo = None
        self.drowsy_active = False

    def process_frame(self):
        if not self.running or self.camera is None:
            return

        self.apply_remote_settings_if_available()
        success, frame = self.camera.read()

        if not success:
            self.status_var.set("Unable to read webcam frame.")
            self.after_id = self.root.after(100, self.process_frame)
            return

        frame = cv2.flip(frame, 1)
        frame = cv2.resize(frame, (CAMERA_WIDTH, CAMERA_HEIGHT))
        rgb = cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)

        result = self.face_mesh.process(rgb)

        ear = 0.0
        mar = 0.0
        has_face = bool(result.multi_face_landmarks)

        if has_face:
            face = result.multi_face_landmarks[0]
            height, width = frame.shape[:2]

            points = [
                (int(p.x * width), int(p.y * height))
                for p in face.landmark
            ]

            left_eye = [points[i] for i in LEFT_EYE]
            right_eye = [points[i] for i in RIGHT_EYE]

            ear = (
                eye_aspect_ratio(left_eye)
                + eye_aspect_ratio(right_eye)
            ) / 2.0

            mar = mouth_aspect_ratio(points)

            # Draw eye and mouth landmarks
            for idx in LEFT_EYE + RIGHT_EYE:
                x, y = points[idx]
                cv2.circle(frame, (x, y), 2, (50, 220, 150), -1)

            for idx in [13, 14, 78, 308]:
                x, y = points[idx]
                cv2.circle(frame, (x, y), 2, (255, 190, 60), -1)

            # Blink / prolonged closure detection
            if ear < self.ear_threshold:
                self.closed_frames += 1
            else:
                if 1 <= self.closed_frames < self.closed_eye_limit:
                    self.blinks += 1
                    self.blink_var.set(str(self.blinks))
                    self.stat_vars["blinks"].set(str(self.blinks))

                self.closed_frames = 0

            # Yawn detection
            if self.yawn_enabled and mar > self.mar_threshold:
                self.yawn_frames += 1
            else:
                if self.yawn_enabled and self.yawn_frames >= self.yawn_limit:
                    self.yawns += 1
                    self.yawn_var.set(str(self.yawns))
                    self.stat_vars["yawns"].set(str(self.yawns))
                    self.add_log("Possible yawn", f"MAR reached {mar:.2f}")

                self.yawn_frames = 0

            drowsy = (
                self.closed_frames >= self.closed_eye_limit
                or self.yawn_enabled and self.yawn_frames >= self.yawn_limit
            )

            if drowsy:
                cv2.putText(
                    frame, "DROWSINESS ALERT!",
                    (20, 40), cv2.FONT_HERSHEY_SIMPLEX,
                    0.85, (40, 40, 255), 2,
                )

                self.status_label.configure(
                    text="● DROWSINESS ALERT", fg=RED
                )
                self.status_var.set(
                    "Prolonged eye closure or possible yawn detected!"
                )

                # Log and sound once when an alert starts
                if not self.drowsy_active:
                    self.alerts += 1
                    self.stat_vars["alerts"].set(str(self.alerts))
                    self.add_log(
                        "Drowsiness alert",
                        f"EAR={ear:.2f}, MAR={mar:.2f}",
                    )
                    if self.alarm_enabled:
                        self.play_alarm()

                self.drowsy_active = True
            else:
                self.drowsy_active = False
                self.status_label.configure(
                    text="● MONITORING", fg=GREEN
                )
                self.status_var.set("Face detected. Monitoring active.")

        else:
            self.closed_frames = 0
            self.yawn_frames = 0
            self.drowsy_active = False
            self.status_label.configure(
                text="● NO FACE DETECTED", fg=YELLOW
            )
            self.status_var.set(
                "No face detected. Adjust your position and lighting."
            )
            cv2.putText(
                frame, "NO FACE DETECTED",
                (20, 40), cv2.FONT_HERSHEY_SIMPLEX,
                0.8, (0, 200, 255), 2,
            )

        self.ear_var.set(f"{ear:.3f}")
        self.mar_var.set(f"{mar:.3f}")

        cv2.putText(
            frame, f"EAR: {ear:.2f}   MAR: {mar:.2f}",
            (15, CAMERA_HEIGHT - 18),
            cv2.FONT_HERSHEY_SIMPLEX, 0.55, (255, 255, 255), 2,
        )

        # Convert webcam frame for Tkinter
        image = Image.fromarray(cv2.cvtColor(frame, cv2.COLOR_BGR2RGB))
        self.photo = ImageTk.PhotoImage(image=image)
        self.video_label.configure(image=self.photo, text="")

        self.after_id = self.root.after(15, self.process_frame)

    # ---------------- ALERTS / LOGS ----------------

    def play_alarm(self):
        if self.alarm_sound is None:
            return

        try:
            if not self.alarm_sound.get_num_channels():
                self.alarm_sound.play()
        except pygame.error as exc:
            print("Could not play alarm:", exc)

    def add_log(self, event, details):
        timestamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        self.log_entries.append((timestamp, event, details))
        severity = "warning" if "alert" in event.lower() or "yawn" in event.lower() else "info"
        self.send_dashboard_event(event, details, severity)

        if hasattr(self, "log_tree"):
            self.log_tree.insert(
                "", 0, values=(timestamp, event, details)
            )

    def clear_logs(self):
        self.log_entries.clear()
        for item in self.log_tree.get_children():
            self.log_tree.delete(item)

    def apply_settings(self):
        self.ear_threshold = float(self.ear_setting.get())
        self.mar_threshold = float(self.mar_setting.get())
        messagebox.showinfo(
            "Settings Applied",
            f"EAR threshold: {self.ear_threshold:.2f}\n"
            f"MAR threshold: {self.mar_threshold:.2f}",
        )

    def close_app(self):
        self.bridge_stop.set()
        self.stop_camera()

        try:
            self.face_mesh.close()
        except Exception:
            pass

        try:
            pygame.mixer.quit()
        except Exception:
            pass

        self.root.destroy()


# ---------------- RUN ----------------

if __name__ == "__main__":
    root = tk.Tk()
    app = DriverDrowsinessApp(root)
    root.mainloop()
