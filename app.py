import os, csv, io, sqlite3, secrets
from datetime import datetime
from functools import wraps
from flask import Flask, render_template, request, redirect, url_for, session, flash, jsonify, Response, abort
from werkzeug.security import generate_password_hash, check_password_hash

BASE = os.path.dirname(os.path.abspath(__file__))
DB_PATH = os.environ.get("DRIVEGUARD_DB", os.path.join(BASE, "driveguard.db"))
app = Flask(__name__)
app.secret_key = os.environ.get("DRIVEGUARD_SECRET_KEY") or secrets.token_hex(32)
app.config.update(SESSION_COOKIE_HTTPONLY=True, SESSION_COOKIE_SAMESITE="Lax")

DEFAULTS = {
    "ear_threshold": "0.23", "ear_frames": "18", "yawn_enabled": "1",
    "yawn_threshold": "0.60", "alarm_enabled": "1", "alarm_seconds": "3",
    "camera_index": "0"
}

def connect():
    con = sqlite3.connect(DB_PATH, timeout=10)
    con.row_factory = sqlite3.Row
    return con

def now():
    return datetime.now().astimezone().isoformat(timespec="seconds")

def init_db():
    with connect() as con:
        con.execute("""CREATE TABLE IF NOT EXISTS users(
            id INTEGER PRIMARY KEY AUTOINCREMENT, username TEXT UNIQUE NOT NULL,
            password_hash TEXT NOT NULL, role TEXT NOT NULL DEFAULT 'Viewer',
            active INTEGER NOT NULL DEFAULT 1, created_at TEXT NOT NULL)""")
        con.execute("""CREATE TABLE IF NOT EXISTS settings(key TEXT PRIMARY KEY, value TEXT NOT NULL)""")
        con.execute("""CREATE TABLE IF NOT EXISTS events(
            id INTEGER PRIMARY KEY AUTOINCREMENT, timestamp TEXT NOT NULL,
            event_type TEXT NOT NULL, severity TEXT NOT NULL, message TEXT NOT NULL,
            source TEXT NOT NULL DEFAULT 'desktop-app')""")
        con.execute("""CREATE TABLE IF NOT EXISTS system_status(
            id INTEGER PRIMARY KEY CHECK(id=1), running INTEGER NOT NULL DEFAULT 0,
            camera_status TEXT NOT NULL DEFAULT 'Unknown', last_heartbeat TEXT,
            updated_at TEXT NOT NULL)""")
        con.execute("INSERT OR IGNORE INTO system_status(id,running,camera_status,updated_at) VALUES(1,0,'Unknown',?)", (now(),))
        for k,v in DEFAULTS.items():
            con.execute("INSERT OR IGNORE INTO settings(key,value) VALUES(?,?)", (k,v))
        # On first run only, create initial administrator credentials.
        if con.execute("SELECT COUNT(*) n FROM users").fetchone()["n"] == 0:
            username = os.environ.get("DRIVEGUARD_ADMIN_USER", "admin")
            password = os.environ.get("DRIVEGUARD_ADMIN_PASSWORD", "ChangeMe123!")
            con.execute("INSERT INTO users(username,password_hash,role,active,created_at) VALUES(?,?,?,?,?)",
                        (username, generate_password_hash(password), "Admin", 1, now()))

def get_settings():
    with connect() as con:
        rows = con.execute("SELECT key,value FROM settings").fetchall()
    result = {}
    for r in rows:
        v = r["value"]
        try: result[r["key"]] = float(v) if "." in v else int(v)
        except ValueError: result[r["key"]] = v
    return result

def add_event(event_type, message, severity="info", source="admin-web", timestamp=None):
    with connect() as con:
        con.execute("INSERT INTO events(timestamp,event_type,severity,message,source) VALUES(?,?,?,?,?)",
                    (timestamp or now(), str(event_type)[:80], str(severity)[:20], str(message)[:500], str(source)[:80]))

def login_required(fn):
    @wraps(fn)
    def wrapped(*args, **kwargs):
        if not session.get("user_id"):
            return redirect(url_for("login", next=request.path))
        with connect() as con:
            u = con.execute("SELECT active,role,username FROM users WHERE id=?", (session["user_id"],)).fetchone()
        if not u or not u["active"]:
            session.clear()
            return redirect(url_for("login"))
        session["role"], session["username"] = u["role"], u["username"]
        return fn(*args, **kwargs)
    return wrapped

def admin_required(fn):
    @wraps(fn)
    @login_required
    def wrapped(*args, **kwargs):
        if session.get("role") != "Admin": abort(403)
        return fn(*args, **kwargs)
    return wrapped

@app.after_request
def security_headers(response):
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["Referrer-Policy"] = "same-origin"
    return response

@app.route("/")
@login_required
def dashboard():
    with connect() as con:
        stats = {
            "total": con.execute("SELECT COUNT(*) n FROM events").fetchone()["n"],
            "drowsy": con.execute("SELECT COUNT(*) n FROM events WHERE lower(event_type) LIKE '%drows%' OR lower(event_type) LIKE '%eye%'").fetchone()["n"],
            "yawns": con.execute("SELECT COUNT(*) n FROM events WHERE lower(event_type) LIKE '%yawn%'").fetchone()["n"],
            "today": con.execute("SELECT COUNT(*) n FROM events WHERE date(timestamp)=date('now','localtime')").fetchone()["n"]
        }
        status = con.execute("SELECT * FROM system_status WHERE id=1").fetchone()
        recent = con.execute("SELECT * FROM events ORDER BY id DESC LIMIT 8").fetchall()
        daily = con.execute("""SELECT date(timestamp) day, COUNT(*) count FROM events
                               WHERE datetime(timestamp)>=datetime('now','-6 days') GROUP BY date(timestamp) ORDER BY day""").fetchall()
    return render_template("dashboard.html", stats=stats, status=status, recent=recent, daily=daily)

@app.get("/api/dashboard-data")
@login_required
def dashboard_data_api():
    """Fresh dashboard data for background polling; no page reload needed."""
    with connect() as con:
        stats = {
            "total": con.execute("SELECT COUNT(*) n FROM events").fetchone()["n"],
            "drowsy": con.execute("SELECT COUNT(*) n FROM events WHERE lower(event_type) LIKE '%drows%' OR lower(event_type) LIKE '%eye%'").fetchone()["n"],
            "yawns": con.execute("SELECT COUNT(*) n FROM events WHERE lower(event_type) LIKE '%yawn%'").fetchone()["n"],
            "today": con.execute("SELECT COUNT(*) n FROM events WHERE date(timestamp)=date('now','localtime')").fetchone()["n"]
        }
        status = dict(con.execute("SELECT * FROM system_status WHERE id=1").fetchone())
        recent = [dict(r) for r in con.execute("SELECT * FROM events ORDER BY id DESC LIMIT 8").fetchall()]
        daily = [dict(r) for r in con.execute("SELECT date(timestamp) day, COUNT(*) count FROM events WHERE datetime(timestamp)>=datetime('now','-6 days') GROUP BY date(timestamp) ORDER BY day").fetchall()]
    response = jsonify({"stats": stats, "status": status, "recent": recent, "daily": daily, "server_time": now()})
    response.headers["Cache-Control"] = "no-store, no-cache, must-revalidate, max-age=0"
    return response

@app.get("/api/logs-data")
@login_required
def logs_data_api():
    """Fresh log rows for background polling while preserving active filters."""
    kind, query = request.args.get("type", "").strip(), request.args.get("q", "").strip()
    sql, args = "SELECT * FROM events WHERE 1=1", []
    if kind:
        sql += " AND event_type=?"; args.append(kind)
    if query:
        sql += " AND (message LIKE ? OR event_type LIKE ?)"; args += [f"%{query}%", f"%{query}%"]
    sql += " ORDER BY id DESC LIMIT 500"
    with connect() as con:
        events = [dict(r) for r in con.execute(sql, args).fetchall()]
    response = jsonify({"events": events, "server_time": now()})
    response.headers["Cache-Control"] = "no-store, no-cache, must-revalidate, max-age=0"
    return response

@app.route("/login", methods=["GET","POST"])
def login():
    if request.method == "POST":
        username, password = request.form.get("username","").strip(), request.form.get("password","")
        with connect() as con:
            u = con.execute("SELECT * FROM users WHERE username=? AND active=1", (username,)).fetchone()
        if u and check_password_hash(u["password_hash"], password):
            session.clear()
            session["user_id"], session["role"], session["username"] = u["id"], u["role"], u["username"]
            return redirect(url_for("dashboard"))
        flash("Invalid username or password.", "error")
    return render_template("login.html")

@app.post("/logout")
def logout():
    session.clear()
    return redirect(url_for("login"))

@app.route("/settings", methods=["GET","POST"])
@login_required
def settings():
    if request.method == "POST":
        if session.get("role") != "Admin": abort(403)
        try:
            vals = {
                "ear_threshold": str(max(.05, min(.50, float(request.form["ear_threshold"])))),
                "ear_frames": str(max(1, min(120, int(request.form["ear_frames"])))),
                "yawn_enabled": "1" if request.form.get("yawn_enabled") else "0",
                "yawn_threshold": str(max(.10, min(1.50, float(request.form["yawn_threshold"])))),
                "alarm_enabled": "1" if request.form.get("alarm_enabled") else "0",
                "alarm_seconds": str(max(1, min(30, int(request.form["alarm_seconds"])))),
                "camera_index": str(max(0, min(10, int(request.form["camera_index"]))))
            }
        except (ValueError, KeyError):
            flash("Check the numeric fields and try again.", "error")
            return redirect(url_for("settings"))
        with connect() as con:
            for k,v in vals.items():
                con.execute("INSERT INTO settings(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", (k,v))
        add_event("Configuration changed", f"Settings updated by {session.get('username')}", "info")
        flash("Settings saved to the database.", "success")
        return redirect(url_for("settings"))
    return render_template("settings.html", settings=get_settings())

@app.route("/logs")
@login_required
def logs():
    kind, query = request.args.get("type","").strip(), request.args.get("q","").strip()
    sql, args = "SELECT * FROM events WHERE 1=1", []
    if kind: sql += " AND event_type=?"; args.append(kind)
    if query: sql += " AND (message LIKE ? OR event_type LIKE ?)"; args += [f"%{query}%",f"%{query}%"]
    sql += " ORDER BY id DESC LIMIT 500"
    with connect() as con:
        events = con.execute(sql,args).fetchall()
        types = con.execute("SELECT DISTINCT event_type FROM events ORDER BY event_type").fetchall()
    return render_template("logs.html", events=events, types=types, selected_type=kind, q=query)

@app.route("/logs/export")
@login_required
def export_logs():
    with connect() as con:
        rows = con.execute("SELECT timestamp,event_type,severity,message,source FROM events ORDER BY id DESC").fetchall()
    stream = io.StringIO()
    writer = csv.writer(stream)
    writer.writerow(["timestamp","event_type","severity","message","source"])
    writer.writerows([tuple(r) for r in rows])
    return Response(stream.getvalue(), mimetype="text/csv",
                    headers={"Content-Disposition":"attachment; filename=driveguard_logs.csv"})

@app.route("/users", methods=["GET","POST"])
@admin_required
def users():
    if request.method == "POST":
        username, password, role = request.form.get("username","").strip(), request.form.get("password",""), request.form.get("role","Viewer")
        if len(username) < 3 or len(password) < 10 or role not in ("Admin","Viewer"):
            flash("Use a username of 3+ characters and a password of 10+ characters.", "error")
        else:
            try:
                with connect() as con:
                    con.execute("INSERT INTO users(username,password_hash,role,active,created_at) VALUES(?,?,?,?,?)",
                                (username,generate_password_hash(password),role,1,now()))
                add_event("User created", f"{username} was created by {session.get('username')}", "info")
                flash("User created.", "success")
            except sqlite3.IntegrityError:
                flash("That username already exists.", "error")
        return redirect(url_for("users"))
    with connect() as con:
        all_users = con.execute("SELECT id,username,role,active,created_at FROM users ORDER BY id").fetchall()
    return render_template("users.html", users=all_users)

@app.post("/users/<int:user_id>/toggle")
@admin_required
def toggle_user(user_id):
    if user_id == session.get("user_id"):
        flash("You cannot deactivate your own account.", "error")
    else:
        with connect() as con:
            row = con.execute("SELECT active,username FROM users WHERE id=?", (user_id,)).fetchone()
            if row:
                con.execute("UPDATE users SET active=? WHERE id=?", (0 if row["active"] else 1,user_id))
                add_event("User updated", f"Account {row['username']} active set to {0 if row['active'] else 1}", "info")
                flash("User status updated.", "success")
    return redirect(url_for("users"))

# Integration endpoints for the local Python detector.
# Protect these with a shared token; set DRIVEGUARD_API_TOKEN in both processes.
def api_authorized():
    expected = os.environ.get("DRIVEGUARD_API_TOKEN", "")
    supplied = request.headers.get("X-DriveGuard-Token", "")
    return bool(expected) and secrets.compare_digest(expected, supplied)

@app.get("/api/settings")
def api_settings():
    if not api_authorized(): return jsonify({"error":"unauthorized"}), 401
    return jsonify(get_settings())

@app.post("/api/events")
def api_events():
    if not api_authorized(): return jsonify({"error":"unauthorized"}), 401
    data = request.get_json(silent=True) or {}
    if not data.get("event_type") or not data.get("message"):
        return jsonify({"error":"event_type and message are required"}), 400
    add_event(data["event_type"], data["message"], data.get("severity","warning"), data.get("source","desktop-app"), data.get("timestamp"))
    return jsonify({"ok":True}), 201

@app.post("/api/status")
def api_status():
    if not api_authorized(): return jsonify({"error":"unauthorized"}), 401
    data = request.get_json(silent=True) or {}
    with connect() as con:
        con.execute("UPDATE system_status SET running=?,camera_status=?,last_heartbeat=?,updated_at=? WHERE id=1",
                    (1 if data.get("running") else 0, str(data.get("camera_status","Unknown"))[:80], now(), now()))
    return jsonify({"ok":True})

@app.get("/api/status")
@login_required
def status_api():
    with connect() as con:
        row = con.execute("SELECT * FROM system_status WHERE id=1").fetchone()
    return jsonify(dict(row))

@app.errorhandler(403)
def forbidden(_):
    return render_template("error.html", code=403, message="You don't have permission to access this page."), 403

init_db()

if __name__ == "__main__":
    # LAN access is enabled by default. Restrict access with your OS firewall.
    app.run(host=os.environ.get("DRIVEGUARD_HOST","0.0.0.0"),
            port=int(os.environ.get("DRIVEGUARD_PORT","5000")), debug=False)
