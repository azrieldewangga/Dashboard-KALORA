"""KALORA Dashboard - server lokal untuk demo kalung pelacak ternak berbasis ESP32.

Jalankan:  python app.py   (host 0.0.0.0, port 5000)
"""
import json
import os
import sqlite3
import threading
import time
from datetime import datetime, timedelta, timezone

from flask import Flask, g, jsonify, render_template, request

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DB_PATH = os.path.join(BASE_DIR, "kalora.db")
CONFIG_PATH = os.path.join(BASE_DIR, "config.json")

OFFLINE_AFTER_S = 30
LABELS = {"diam", "merumput", "berjalan", "belum_ada"}
GPS_MODES = {"fix", "terakhir", "simulasi"}
DEFAULT_CONFIG = {"ambang_wifi_luar": -70, "ambang_ble_jauh": -85}

app = Flask(__name__)
app.json.ensure_ascii = False
app.json.sort_keys = False

_lock = threading.Lock()
_config_cache = {"mtime": None, "data": dict(DEFAULT_CONFIG)}
_last_status = {}   # node_id -> status terakhir (cache; diisi dari DB bila kosong)
_overrides = {}     # node_id -> {"buzzer", "until", "seconds", "set_at", "applied"}


# ---------------------------------------------------------------- util waktu
def now_utc():
    return datetime.now(timezone.utc)


def iso(dt):
    return dt.isoformat(timespec="milliseconds").replace("+00:00", "Z")


def parse_iso(s):
    return datetime.fromisoformat(s.replace("Z", "+00:00"))


# ------------------------------------------------------------------- config
def load_config():
    """Baca config.json; dibaca ulang otomatis bila file berubah (tanpa restart)."""
    try:
        mtime = os.path.getmtime(CONFIG_PATH)
    except OSError:
        return dict(DEFAULT_CONFIG)
    if _config_cache["mtime"] != mtime:
        try:
            with open(CONFIG_PATH, "r", encoding="utf-8") as f:
                raw = json.load(f)
            data = dict(DEFAULT_CONFIG)
            for k in DEFAULT_CONFIG:
                if isinstance(raw.get(k), (int, float)) and not isinstance(raw.get(k), bool):
                    data[k] = raw[k]
            _config_cache.update(mtime=mtime, data=data)
        except (OSError, ValueError):
            return dict(_config_cache["data"])
    return dict(_config_cache["data"])


def save_config(data):
    tmp = CONFIG_PATH + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2)
    os.replace(tmp, CONFIG_PATH)
    _config_cache.update(mtime=os.path.getmtime(CONFIG_PATH), data=dict(data))


# ----------------------------------------------------------------------- DB
def get_db():
    if "db" not in g:
        g.db = sqlite3.connect(DB_PATH, timeout=10)
        g.db.row_factory = sqlite3.Row
    return g.db


@app.teardown_appcontext
def close_db(_exc):
    db = g.pop("db", None)
    if db is not None:
        db.close()


def init_db():
    db = sqlite3.connect(DB_PATH)
    db.execute("PRAGMA journal_mode=WAL")
    db.executescript(
        """
        CREATE TABLE IF NOT EXISTS readings (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            node_id TEXT NOT NULL,
            seq INTEGER,
            uptime_s INTEGER,
            received_at TEXT NOT NULL,
            label TEXT,
            hist_json TEXT,
            activity REAL,
            gps_mode TEXT,
            lat REAL,
            lon REAL,
            sats INTEGER,
            hdop REAL,
            wifi_rssi REAL,
            neighbors_json TEXT,
            status TEXT,
            buzzer INTEGER,
            reason TEXT
        );
        CREATE INDEX IF NOT EXISTS idx_readings_node_time ON readings (node_id, received_at);
        CREATE TABLE IF NOT EXISTS events (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            node_id TEXT NOT NULL,
            time TEXT NOT NULL,
            old_status TEXT,
            new_status TEXT NOT NULL,
            reason TEXT
        );
        """
    )
    db.commit()
    db.close()


# --------------------------------------------------------------- validasi
class BadRequest(Exception):
    pass


def is_num(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def need(d, key, kind, where="body"):
    if key not in d:
        raise BadRequest(f"Field wajib '{key}' tidak ada di {where}.")
    v = d[key]
    if kind == "str" and not (isinstance(v, str) and v.strip()):
        raise BadRequest(f"Field '{key}' harus berupa teks tidak kosong.")
    if kind == "int" and not (isinstance(v, int) and not isinstance(v, bool)) \
            and not (isinstance(v, float) and v.is_integer()):
        raise BadRequest(f"Field '{key}' harus berupa bilangan bulat.")
    if kind == "num" and not is_num(v):
        raise BadRequest(f"Field '{key}' harus berupa angka.")
    return v


def validate_payload(p):
    if not isinstance(p, dict):
        raise BadRequest("Body harus berupa objek JSON.")
    out = {}
    out["node_id"] = need(p, "node_id", "str").strip()
    out["seq"] = int(need(p, "seq", "int"))
    out["uptime_s"] = int(need(p, "uptime_s", "int"))
    label = need(p, "label", "str")
    if label not in LABELS:
        raise BadRequest(f"Field 'label' harus salah satu dari {sorted(LABELS)}.")
    out["label"] = label

    hist = need(p, "hist", "x")
    if not isinstance(hist, dict):
        raise BadRequest("Field 'hist' harus berupa objek.")
    out["hist"] = {}
    for k in ("diam", "merumput", "berjalan"):
        out["hist"][k] = int(need(hist, k, "int", "hist"))

    out["activity"] = float(need(p, "activity", "num"))

    gps = need(p, "gps", "x")
    if not isinstance(gps, dict):
        raise BadRequest("Field 'gps' harus berupa objek.")
    mode = need(gps, "mode", "str", "gps")
    if mode not in GPS_MODES:
        raise BadRequest(f"Field 'gps.mode' harus salah satu dari {sorted(GPS_MODES)}.")
    lat = float(need(gps, "lat", "num", "gps"))
    lon = float(need(gps, "lon", "num", "gps"))
    if not (-90 <= lat <= 90 and -180 <= lon <= 180):
        raise BadRequest("Koordinat 'gps.lat'/'gps.lon' di luar jangkauan.")
    out["gps"] = {
        "mode": mode, "lat": lat, "lon": lon,
        "sats": int(need(gps, "sats", "int", "gps")),
        "hdop": float(need(gps, "hdop", "num", "gps")),
    }

    out["wifi_rssi"] = float(need(p, "wifi_rssi", "num"))

    nb = need(p, "neighbors", "x")
    if not isinstance(nb, list):
        raise BadRequest("Field 'neighbors' harus berupa array.")
    out["neighbors"] = []
    for i, n in enumerate(nb):
        if not isinstance(n, dict):
            raise BadRequest(f"neighbors[{i}] harus berupa objek.")
        out["neighbors"].append({
            "id": need(n, "id", "str", f"neighbors[{i}]"),
            "rssi": float(need(n, "rssi", "num", f"neighbors[{i}]")),
            "age_s": float(need(n, "age_s", "num", f"neighbors[{i}]")),
        })
    return out


# -------------------------------------------------------------- logika status
def fmt(v):
    return str(int(v)) if float(v).is_integer() else f"{v:.1f}"


def compute_status(wifi_rssi, neighbors, cfg):
    wifi_th = cfg["ambang_wifi_luar"]
    ble_th = cfg["ambang_ble_jauh"]
    best = max(neighbors, key=lambda n: n["rssi"]) if neighbors else None
    if wifi_rssi < wifi_th:
        return "keluar_zona", 2, f"Wi-Fi {fmt(wifi_rssi)} dBm di bawah ambang {fmt(wifi_th)} dBm"
    if best is None:
        return "terpisah_kawanan", 1, "Tidak ada tetangga BLE yang terdengar"
    if best["rssi"] < ble_th:
        return ("terpisah_kawanan", 1,
                f"Tetangga terkuat {best['id']} {fmt(best['rssi'])} dBm di bawah ambang {fmt(ble_th)} dBm")
    return "aman", 0, f"Wi-Fi {fmt(wifi_rssi)} dBm, tetangga {best['id']} {fmt(best['rssi'])} dBm"


def active_override(node_id):
    ov = _overrides.get(node_id)
    if ov and ov["until"] > time.time():
        return ov
    _overrides.pop(node_id, None)
    return None


def last_status_of(db, node_id):
    if node_id in _last_status:
        return _last_status[node_id]
    row = db.execute(
        "SELECT status FROM readings WHERE node_id=? ORDER BY id DESC LIMIT 1", (node_id,)
    ).fetchone()
    _last_status[node_id] = row["status"] if row else None
    return _last_status[node_id]


# ------------------------------------------------------------------ endpoint
@app.errorhandler(BadRequest)
def handle_bad(e):
    return jsonify({"error": str(e)}), 400


@app.route("/")
def index():
    return render_template("index.html")


@app.route("/api/data", methods=["POST"])
def api_data():
    payload = request.get_json(silent=True, force=True)
    if payload is None:
        raise BadRequest("Body bukan JSON yang valid. Kirim JSON dengan Content-Type: application/json.")
    d = validate_payload(payload)
    cfg = load_config()
    status, buzzer, reason = compute_status(d["wifi_rssi"], d["neighbors"], cfg)

    received = now_utc()
    db = get_db()
    with _lock:
        ov = active_override(d["node_id"])
        if ov:
            buzzer = ov["buzzer"]
            ov["applied"] = True
        old = last_status_of(db, d["node_id"])
        db.execute(
            """INSERT INTO readings (node_id, seq, uptime_s, received_at, label, hist_json, activity,
               gps_mode, lat, lon, sats, hdop, wifi_rssi, neighbors_json, status, buzzer, reason)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (d["node_id"], d["seq"], d["uptime_s"], iso(received), d["label"],
             json.dumps(d["hist"]), d["activity"], d["gps"]["mode"], d["gps"]["lat"], d["gps"]["lon"],
             d["gps"]["sats"], d["gps"]["hdop"], d["wifi_rssi"], json.dumps(d["neighbors"]),
             status, buzzer, reason),
        )
        if old != status:
            db.execute(
                "INSERT INTO events (node_id, time, old_status, new_status, reason) VALUES (?,?,?,?,?)",
                (d["node_id"], iso(received), old, status, reason),
            )
            _last_status[d["node_id"]] = status
        db.commit()
    return jsonify({"buzzer": buzzer, "status": status, "reason": reason})


def row_to_node(r, now):
    seen = parse_iso(r["received_at"])
    ago = max(0.0, (now - seen).total_seconds())
    nb = json.loads(r["neighbors_json"] or "[]")
    ov = active_override(r["node_id"])
    return {
        "node_id": r["node_id"],
        "status": "offline" if ago > OFFLINE_AFTER_S else r["status"],
        "last_status": r["status"],
        "seconds_ago": round(ago, 1),
        "received_at": r["received_at"],
        "seq": r["seq"],
        "uptime_s": r["uptime_s"],
        "label": r["label"],
        "hist": json.loads(r["hist_json"] or "{}"),
        "activity": r["activity"],
        "gps": {"mode": r["gps_mode"], "lat": r["lat"], "lon": r["lon"], "sats": r["sats"], "hdop": r["hdop"]},
        "wifi_rssi": r["wifi_rssi"],
        "neighbors": nb,
        "buzzer": r["buzzer"],
        "reason": r["reason"],
        "override": ({"buzzer": ov["buzzer"], "remaining_s": round(ov["until"] - time.time(), 1),
                      "applied": ov["applied"]} if ov else None),
    }


@app.route("/api/latest")
def api_latest():
    db = get_db()
    rows = db.execute(
        """SELECT r.* FROM readings r
           JOIN (SELECT node_id, MAX(id) AS mid FROM readings GROUP BY node_id) m ON r.id = m.mid
           ORDER BY r.node_id"""
    ).fetchall()
    now = now_utc()
    return jsonify({"server_time": iso(now), "offline_after_s": OFFLINE_AFTER_S,
                    "nodes": [row_to_node(r, now) for r in rows]})


@app.route("/api/history")
def api_history():
    node_id = request.args.get("node_id", "").strip()
    if not node_id:
        raise BadRequest("Parameter 'node_id' wajib diisi.")
    try:
        minutes = float(request.args.get("minutes", 30))
    except ValueError:
        raise BadRequest("Parameter 'minutes' harus berupa angka.")
    minutes = min(max(minutes, 1), 1440)
    since = iso(now_utc() - timedelta(minutes=minutes))
    rows = get_db().execute(
        "SELECT * FROM readings WHERE node_id=? AND received_at>=? ORDER BY received_at",
        (node_id, since),
    ).fetchall()
    stride = max(1, len(rows) // 300)  # batasi titik grafik
    out = []
    for r in rows[::stride]:
        nb = json.loads(r["neighbors_json"] or "[]")
        out.append({
            "t": r["received_at"], "label": r["label"], "hist": json.loads(r["hist_json"] or "{}"),
            "activity": r["activity"], "wifi_rssi": r["wifi_rssi"],
            "ble_best": max((n["rssi"] for n in nb), default=None),
            "status": r["status"], "buzzer": r["buzzer"],
            "gps_mode": r["gps_mode"], "lat": r["lat"], "lon": r["lon"],
        })
    return jsonify({"node_id": node_id, "minutes": minutes, "points": out})


@app.route("/api/events")
def api_events():
    try:
        limit = min(max(int(request.args.get("limit", 50)), 1), 500)
        offset = max(int(request.args.get("offset", 0)), 0)
    except ValueError:
        raise BadRequest("Parameter 'limit' dan 'offset' harus berupa bilangan bulat.")
    db = get_db()
    total = db.execute("SELECT COUNT(*) FROM events").fetchone()[0]
    rows = db.execute(
        "SELECT node_id, time, old_status, new_status, reason FROM events ORDER BY id DESC LIMIT ? OFFSET ?",
        (limit, offset),
    ).fetchall()
    return jsonify({"events": [dict(r) for r in rows], "total": total, "limit": limit, "offset": offset})


@app.route("/api/config", methods=["GET", "POST"])
def api_config():
    if request.method == "GET":
        return jsonify(load_config())
    body = request.get_json(silent=True, force=True)
    if not isinstance(body, dict):
        raise BadRequest("Body harus berupa objek JSON.")
    with _lock:
        cfg = load_config()
        for k in DEFAULT_CONFIG:
            if k in body:
                if not is_num(body[k]):
                    raise BadRequest(f"'{k}' harus berupa angka (dBm).")
                if not -127 <= body[k] <= 0:
                    raise BadRequest(f"'{k}' harus di antara -127 dan 0 dBm.")
                cfg[k] = body[k]
        if not any(k in body for k in DEFAULT_CONFIG):
            raise BadRequest("Tidak ada ambang yang dikirim (ambang_wifi_luar / ambang_ble_jauh).")
        save_config(cfg)
    return jsonify(cfg)


@app.route("/api/command", methods=["POST"])
def api_command():
    body = request.get_json(silent=True, force=True)
    if not isinstance(body, dict):
        raise BadRequest("Body harus berupa objek JSON.")
    node_id = need(body, "node_id", "str").strip()
    buzzer = need(body, "buzzer", "int")
    seconds = need(body, "seconds", "num")
    if int(buzzer) not in (0, 1, 2):
        raise BadRequest("'buzzer' harus 0, 1, atau 2.")
    if not 0 <= seconds <= 600:
        raise BadRequest("'seconds' harus di antara 0 dan 600.")
    with _lock:
        if seconds == 0:
            _overrides.pop(node_id, None)
            return jsonify({"ok": True, "node_id": node_id, "override": None})
        _overrides[node_id] = {"buzzer": int(buzzer), "seconds": seconds, "set_at": time.time(),
                               "until": time.time() + seconds, "applied": False}
    return jsonify({"ok": True, "node_id": node_id, "buzzer": int(buzzer), "seconds": seconds,
                    "note": "Diterapkan pada kiriman ESP32 berikutnya (maksimal sekitar 10 detik)."})


init_db()

if __name__ == "__main__":
    import argparse

    ap = argparse.ArgumentParser(description="KALORA Dashboard")
    ap.add_argument("--port", type=int, default=int(os.environ.get("PORT", 5000)),
                    help="port server (default 5000)")
    args = ap.parse_args()
    print(f"KALORA Dashboard berjalan di http://0.0.0.0:{args.port}  (buka http://localhost:{args.port})")
    try:
        app.run(host="0.0.0.0", port=args.port, debug=False, threaded=True)
    except OSError as e:
        print(f"\nGagal membuka port {args.port}: {e}\n"
              f"Port mungkin dipakai program lain atau dicadangkan Windows. "
              f"Coba port lain: python app.py --port 5050 (lalu ubah URL di firmware ESP32).")
        raise SystemExit(1)
