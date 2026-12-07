"""KALORA Dashboard - server lokal untuk demo kalung pelacak ternak berbasis ESP32.

Jalankan:  python app.py   (host 0.0.0.0, port 5000)
"""
import hashlib
import hmac
import json
import math
import os
import re
import secrets
import sqlite3
import threading
import time
from datetime import datetime, timedelta, timezone

from flask import Flask, g, jsonify, redirect, render_template, request, session, url_for

import telegram
import turso

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DB_PATH = os.path.join(BASE_DIR, "kalora.db")
CONFIG_PATH = os.path.join(BASE_DIR, "config.json")

# Turso (libSQL): aktif bila TURSO_DATABASE_URL & TURSO_AUTH_TOKEN diisi (mis. di Vercel).
# Tanpa itu, dipakai SQLite lokal seperti biasa.
TURSO_URL = os.environ.get("TURSO_DATABASE_URL", "").strip()
TURSO_TOKEN = os.environ.get("TURSO_AUTH_TOKEN", "").strip()
USE_TURSO = bool(TURSO_URL and TURSO_TOKEN)

# Vercel tanpa Turso: filesystem proyek read-only, hanya /tmp yang bisa ditulis (data sementara).
if os.environ.get("VERCEL") and not USE_TURSO:
    import shutil
    for _name in ("kalora.db", "config.json"):
        _dst = os.path.join("/tmp", _name)
        _src = os.path.join(BASE_DIR, _name)
        if not os.path.exists(_dst) and os.path.exists(_src):
            shutil.copy(_src, _dst)
    DB_PATH = "/tmp/kalora.db"
    CONFIG_PATH = "/tmp/config.json"

OFFLINE_AFTER_S = 30
LABELS = {"diam", "merumput", "berjalan", "belum_ada"}
GPS_MODES = {"fix", "terakhir", "simulasi"}
DEFAULT_CONFIG = {"ambang_wifi_luar": -70, "ambang_ble_jauh": -85}
# Lokasi access point Wi-Fi (pusat pagar di peta). Hanya tampilan: status tetap dari RSSI.
# Bawaan: kampus PENS Sukolilo.
DEFAULT_AP = {"ap_lat": -7.27585, "ap_lon": 112.79378}
# Kondisi yang bisa dicari lewat filter. "gabungan" = kedua kondisi sekaligus.
KONDISI = ("terpisah_kawanan", "keluar_zona")
KONDISI_LABEL = {"terpisah_kawanan": "terpisah kawanan", "keluar_zona": "keluar zona"}
FILTERS = set(KONDISI) | {"gabungan"}

# Node yang disembunyikan dari dashboard (kartu, peta, filter, riwayat). Datanya tetap
# tersimpan di database; hapus dari daftar ini untuk menampilkannya lagi.
# KALORA-SIM = node kedua milik simulator.py, supaya data palsunya tidak bercampur dengan kalung asli.
HIDDEN_NODES = ("KALORA-SIM",)
# Kalung yang selalu punya kartu di dashboard, walau belum pernah mengirim data.
EXPECTED_NODES = ("KALORA-01", "KALORA-02", "KALORA-03")
_HIDE_SQL = "node_id NOT IN (" + ",".join("?" * len(HIDDEN_NODES)) + ")" if HIDDEN_NODES else "1=1"

# Skenario pemicu (G1, G2, G4)
ZONA_KIRIMAN = 2      # G1: keluar zona setelah 2 kiriman berturut-turut di bawah ambang, aman lagi setelah 2 kiriman di atas
PISAH_DETIK = 30      # G2: terpisah kawanan bila kondisinya bertahan >= 30 detik
CARI_DETIK = 60       # G4: mode cari dari dashboard aktif 60 detik (bisa dihentikan manual)

app = Flask(__name__)
app.json.ensure_ascii = False
app.json.sort_keys = False
# Batas ukuran body request (payload ESP32 normal < 2 KB).
app.config["MAX_CONTENT_LENGTH"] = 16 * 1024

# ------------------------------------------------------------ keamanan API
# Kunci perangkat ESP32 (header X-API-Key). Boleh beberapa, dipisah koma, untuk rotasi kunci.
# Di Vercel wajib diisi; di lokal, bila kosong, kiriman tanpa kunci tetap diterima (mode demo).
DEVICE_KEYS = [k.strip() for k in os.environ.get("DEVICE_API_KEY", "").split(",") if k.strip()]
ON_VERCEL = bool(os.environ.get("VERCEL"))
# Daftar node_id yang boleh mengirim (dipisah koma). Kosong = semua node_id yang bentuknya sah.
ALLOWED_NODES = {n.strip() for n in os.environ.get("ALLOWED_NODES", "").split(",") if n.strip()}
NODE_RE = re.compile(r"^[A-Za-z0-9_-]{1,32}$")
# Pendaftaran otomatis: ESP32 baru mengirim MAC-nya ke /api/register, server memberi ID berikutnya.
AUTO_PREFIX = "KALORA-"
AUTO_RE = re.compile(r"^KALORA-(\d{1,6})$")
MAC_RE = re.compile(r"^[0-9A-F]{12}$")
NAME_MAX = 40
REGISTER_NEW_PER_HOUR = 20   # batas MAC baru per IP per jam (cegah tabel dibanjiri)
MAX_NEIGHBORS = 16

# ------------------------------------------------------------------- login
# Akun dashboard hanya dibaca dari env DASHBOARD_USER / DASHBOARD_PASS (diisi di Vercel).
# Bila salah satu kosong, tidak ada yang bisa masuk.
DASHBOARD_USER = os.environ.get("DASHBOARD_USER", "").strip()
DASHBOARD_PASS = os.environ.get("DASHBOARD_PASS", "")
LOGIN_READY = bool(DASHBOARD_USER and DASHBOARD_PASS)
NOT_READY_MSG = "Akun dashboard belum diatur di server. Isi DASHBOARD_USER dan DASHBOARD_PASS."
# Kunci penanda tangan cookie sesi. Harus tetap sama di semua instance serverless:
# pakai env SECRET_KEY; bila kosong, turunkan dari token Turso; bila itu juga kosong (lokal), acak.
_secret = os.environ.get("SECRET_KEY", "").strip()
if not _secret and os.environ.get("TURSO_AUTH_TOKEN"):
    _secret = hashlib.sha256(("kalora-session|" + os.environ["TURSO_AUTH_TOKEN"]).encode()).hexdigest()
app.secret_key = _secret or secrets.token_hex(32)
app.config.update(
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SAMESITE="Lax",
    SESSION_COOKIE_SECURE=bool(os.environ.get("VERCEL")),
    PERMANENT_SESSION_LIFETIME=timedelta(days=7),
)
# Endpoint tanpa login: halaman login, file statis, dan kiriman data dari ESP32.
LOGIN_MAX_FAIL = 5     # gagal login per IP ...
LOGIN_WINDOW = 600     # ... dalam 10 menit, lalu dikunci sementara
PUBLIC_ENDPOINTS = {"login", "static", "api_data", "api_register"}

_lock = threading.Lock()
_config_cache = {"mtime": None, "data": {**DEFAULT_CONFIG, **DEFAULT_AP}}
_last_status = {}   # node_id -> (status, kondisi) terakhir (cache; diisi dari DB bila kosong)
_track = {}         # node_id -> state debounce G1/G2 (lihat evaluate())


def _kv():
    """Seluruh tabel kv (kecil), dibaca sekali per request lalu di-cache di g."""
    if "kv" not in g:
        g.kv = {r["k"]: r["v"] for r in get_db().execute("SELECT k, v FROM kv")}
    return g.kv


class StateMap:
    """Peta node_id -> dict. Di memori bila SQLite lokal; di tabel kv bila Turso
    (supaya perintah dashboard sampai ke instance serverless yang melayani ESP32)."""

    def __init__(self, name):
        self.name = name
        self._mem = {}

    def get(self, node_id):
        if not USE_TURSO:
            return self._mem.get(node_id)
        v = _kv().get(f"{self.name}:{node_id}")
        return json.loads(v) if v else None

    def pop(self, node_id, default=None):
        if not USE_TURSO:
            return self._mem.pop(node_id, default)
        key = f"{self.name}:{node_id}"
        if key in _kv():   # hapus hanya bila ada (hemat panggilan jaringan)
            db = get_db()
            db.execute("DELETE FROM kv WHERE k=?", (key,))
            db.commit()
            _kv().pop(key, None)
        return default

    def __setitem__(self, node_id, value):
        if not USE_TURSO:
            self._mem[node_id] = value
            return
        self.save(node_id, value)

    def save(self, node_id, value):
        """Simpan perubahan pada dict yang diambil lewat get() (no-op untuk mode memori)."""
        if USE_TURSO:
            db = get_db()
            db.execute("INSERT OR REPLACE INTO kv (k, v) VALUES (?, ?)",
                       (f"{self.name}:{node_id}", json.dumps(value)))
            db.commit()
            _kv()[f"{self.name}:{node_id}"] = json.dumps(value)


_overrides = StateMap("override")   # node_id -> {"buzzer", "until", "seconds", "set_at", "applied"}
_search = StateMap("search")        # node_id -> {"until", "seconds", "applied"} mode cari (G4)


# ---------------------------------------------------------------- util waktu
def now_utc():
    return datetime.now(timezone.utc)


def iso(dt):
    return dt.isoformat(timespec="milliseconds").replace("+00:00", "Z")


def parse_iso(s):
    return datetime.fromisoformat(s.replace("Z", "+00:00"))


# ------------------------------------------------------------------- config
def default_config():
    return {**DEFAULT_CONFIG, **DEFAULT_AP}


def valid_ap(lat, lon):
    return is_num(lat) and is_num(lon) and -90 <= lat <= 90 and -180 <= lon <= 180


def _sanitize_config(raw):
    data = default_config()
    for k in DEFAULT_CONFIG:
        if is_num(raw.get(k)):
            data[k] = raw[k]
    if valid_ap(raw.get("ap_lat"), raw.get("ap_lon")):
        data["ap_lat"], data["ap_lon"] = raw["ap_lat"], raw["ap_lon"]
    return data


def load_config():
    """Baca config.json (atau tabel kv di Turso); dibaca ulang otomatis bila berubah."""
    if USE_TURSO:
        try:
            raw = _kv().get("config")
            return _sanitize_config(json.loads(raw)) if raw else default_config()
        except (turso.TursoError, ValueError):
            return default_config()
    try:
        mtime = os.path.getmtime(CONFIG_PATH)
    except OSError:
        return default_config()
    if _config_cache["mtime"] != mtime:
        try:
            with open(CONFIG_PATH, "r", encoding="utf-8") as f:
                raw = json.load(f)
            _config_cache.update(mtime=mtime, data=_sanitize_config(raw if isinstance(raw, dict) else {}))
        except (OSError, ValueError):
            return dict(_config_cache["data"])
    return dict(_config_cache["data"])


def save_config(data):
    if USE_TURSO:
        db = get_db()
        db.execute("INSERT OR REPLACE INTO kv (k, v) VALUES ('config', ?)", (json.dumps(data),))
        db.commit()
        _kv()["config"] = json.dumps(data)
        return
    tmp = CONFIG_PATH + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2)
    os.replace(tmp, CONFIG_PATH)
    _config_cache.update(mtime=os.path.getmtime(CONFIG_PATH), data=dict(data))


# ----------------------------------------------------------------------- DB
def get_db():
    if "db" not in g:
        if USE_TURSO:
            g.db = turso.Connection(TURSO_URL, TURSO_TOKEN)
        else:
            g.db = sqlite3.connect(DB_PATH, timeout=10)
            g.db.row_factory = sqlite3.Row
    return g.db


@app.teardown_appcontext
def close_db(_exc):
    db = g.pop("db", None)
    if db is not None:
        db.close()


def init_db():
    if USE_TURSO:
        db = turso.Connection(TURSO_URL, TURSO_TOKEN)
    else:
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
        CREATE TABLE IF NOT EXISTS rate_limit (
            k TEXT PRIMARY KEY,
            c INTEGER NOT NULL,
            exp INTEGER NOT NULL
        );
        CREATE TABLE IF NOT EXISTS kv (
            k TEXT PRIMARY KEY,
            v TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS nodes (
            node_id TEXT PRIMARY KEY,
            mac TEXT UNIQUE,
            name TEXT,
            created_at TEXT NOT NULL
        );
        """
    )
    # migrasi: kolom kondisi (format ",a,b," agar mudah dicari dengan LIKE)
    for table, col, typ in (("readings", "kondisi", "TEXT"), ("events", "kondisi", "TEXT"),
                            ("readings", "gnss", "INTEGER"), ("readings", "gnss_reason", "TEXT")):
        cols = {r[1] for r in db.execute(f"PRAGMA table_info({table})")}
        if col not in cols:
            db.execute(f"ALTER TABLE {table} ADD COLUMN {col} {typ}")
    db.execute("UPDATE events SET kondisi=',' || new_status || ',' WHERE kondisi IS NULL "
               "AND new_status IN ('keluar_zona','terpisah_kawanan')")
    db.execute("UPDATE events SET kondisi=',' WHERE kondisi IS NULL")
    db.commit()
    db.close()


# --------------------------------------------------------------- validasi
class BadRequest(Exception):
    pass


def is_num(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)


def in_range(v, lo, hi, name):
    if not lo <= v <= hi:
        raise BadRequest(f"Field '{name}' di luar jangkauan ({lo} sampai {hi}).")
    return v


def valid_node(v, name="node_id"):
    if not isinstance(v, str) or not NODE_RE.match(v.strip()):
        raise BadRequest(f"Field '{name}' harus 1-32 karakter: huruf, angka, '-' atau '_'.")
    return v.strip()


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
    out["node_id"] = valid_node(need(p, "node_id", "str"))
    if ALLOWED_NODES and out["node_id"] not in ALLOWED_NODES and not is_registered(out["node_id"]):
        raise BadRequest("node_id tidak terdaftar.")
    out["seq"] = in_range(int(need(p, "seq", "int")), 0, 2**31 - 1, "seq")
    out["uptime_s"] = in_range(int(need(p, "uptime_s", "int")), 0, 2**31 - 1, "uptime_s")
    label = need(p, "label", "str")
    if label not in LABELS:
        raise BadRequest(f"Field 'label' harus salah satu dari {sorted(LABELS)}.")
    out["label"] = label

    hist = need(p, "hist", "x")
    if not isinstance(hist, dict):
        raise BadRequest("Field 'hist' harus berupa objek.")
    out["hist"] = {}
    for k in ("diam", "merumput", "berjalan"):
        out["hist"][k] = in_range(int(need(hist, k, "int", "hist")), 0, 100000, f"hist.{k}")

    out["activity"] = in_range(float(need(p, "activity", "num")), 0, 1000, "activity")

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
        "sats": in_range(int(need(gps, "sats", "int", "gps")), 0, 255, "gps.sats"),
        "hdop": in_range(float(need(gps, "hdop", "num", "gps")), -1, 10000, "gps.hdop"),
    }

    out["wifi_rssi"] = in_range(float(need(p, "wifi_rssi", "num")), -150, 30, "wifi_rssi")

    nb = need(p, "neighbors", "x")
    if not isinstance(nb, list):
        raise BadRequest("Field 'neighbors' harus berupa array.")
    if len(nb) > MAX_NEIGHBORS:
        raise BadRequest(f"Field 'neighbors' maksimal {MAX_NEIGHBORS} elemen.")
    out["neighbors"] = []
    for i, n in enumerate(nb):
        if not isinstance(n, dict):
            raise BadRequest(f"neighbors[{i}] harus berupa objek.")
        nid = need(n, "id", "str", f"neighbors[{i}]").strip()
        if not NODE_RE.match(nid):
            # Nama BLE berasal dari perangkat sekitar (bisa dipalsukan): lewati entri yang aneh,
            # jangan tolak seluruh laporan, agar kalung tidak tampak offline karena ulah pihak lain.
            continue
        out["neighbors"].append({
            "id": nid,
            "rssi": in_range(float(need(n, "rssi", "num", f"neighbors[{i}]")), -150, 30, f"neighbors[{i}].rssi"),
            "age_s": in_range(float(need(n, "age_s", "num", f"neighbors[{i}]")), 0, 86400, f"neighbors[{i}].age_s"),
        })
    return out


# -------------------------------------------------------------- logika status
def fmt(v):
    return str(int(v)) if float(v).is_integer() else f"{v:.1f}"


def evaluate(db, node_id, d, cfg, t):
    """Terapkan skenario G1/G2 dengan debounce per kalung.

    Mengembalikan (status, buzzer, reason, kondisi, gnss_alasan). Buzzer:
      2 = keluar zona (G1); 1 = terpisah kawanan (G2) dan ternak diam; 0 = lainnya.
    GNSS menyala bila G1 atau G2 aktif (G4 ditambahkan di api_data).
    """
    st = _track.get(node_id)
    if st is None:   # server baru jalan: lanjutkan dari kiriman terakhir di DB
        row = db.execute("SELECT status, kondisi FROM readings WHERE node_id=? ORDER BY id DESC LIMIT 1",
                         (node_id,)).fetchone()
        last_k = unpack_kondisi(row["kondisi"]) if row else []
        zona = bool(row) and (row["status"] == "keluar_zona" or "keluar_zona" in last_k)
        pisah = bool(row) and (row["status"] == "terpisah_kawanan" or "terpisah_kawanan" in last_k)
        st = _track[node_id] = {"zona": zona, "wifi_bad": 0, "wifi_good": 0,
                                "pisah": pisah, "pisah_sejak": t if pisah else None}

    wifi, wifi_th, ble_th = d["wifi_rssi"], cfg["ambang_wifi_luar"], cfg["ambang_ble_jauh"]
    best = max(d["neighbors"], key=lambda n: n["rssi"]) if d["neighbors"] else None

    # G1: keluar zona, 2 kiriman berturut-turut (masuk dan keluar)
    if wifi < wifi_th:
        st["wifi_bad"] += 1
        st["wifi_good"] = 0
        if st["wifi_bad"] >= ZONA_KIRIMAN:
            st["zona"] = True
    else:
        st["wifi_good"] += 1
        st["wifi_bad"] = 0
        if st["wifi_good"] >= ZONA_KIRIMAN:
            st["zona"] = False

    # G2: terpisah kawanan >= 30 detik; selesai begitu tetangga terdengar lagi
    jauh = best is None or best["rssi"] < ble_th
    if jauh:
        if st["pisah_sejak"] is None:
            st["pisah_sejak"] = t
        if t - st["pisah_sejak"] >= PISAH_DETIK:
            st["pisah"] = True
    else:
        st["pisah_sejak"] = None
        st["pisah"] = False

    ble_txt = ("tidak ada tetangga BLE" if best is None else
               f"tetangga terkuat {best['id']} {fmt(best['rssi'])} dBm")
    if st["zona"]:
        status, buzzer = "keluar_zona", 2
        reason = f"Wi-Fi {fmt(wifi)} dBm, keluar zona (ambang {fmt(wifi_th)} dBm)"
        if wifi >= wifi_th:
            reason = f"Wi-Fi {fmt(wifi)} dBm, menunggu {ZONA_KIRIMAN} kiriman aman berturut-turut"
    elif st["pisah"]:
        status = "terpisah_kawanan"
        buzzer = 1 if d["label"] == "diam" else 0
        reason = (f"Terpisah kawanan: {ble_txt} (ambang {fmt(ble_th)} dBm) selama "
                  f"{int(t - st['pisah_sejak'])} detik")
        reason += "; ternak diam, buzzer bip pendek" if buzzer else "; ternak tidak diam, buzzer diam"
    else:
        status, buzzer = "aman", 0
        reason = f"Wi-Fi {fmt(wifi)} dBm, {ble_txt}"
        notes = []
        if st["wifi_bad"]:
            notes.append(f"Wi-Fi di bawah ambang {st['wifi_bad']}/{ZONA_KIRIMAN} kiriman")
        if jauh:
            notes.append(f"{ble_txt}, {int(t - st['pisah_sejak'])}/{PISAH_DETIK} detik")
        if notes:
            reason += " (menunggu konfirmasi: " + "; ".join(notes) + ")"

    kondisi = [k for k, on in (("terpisah_kawanan", st["pisah"]), ("keluar_zona", st["zona"])) if on]
    gnss = [x for x, on in (("G1 keluar zona", st["zona"]), ("G2 terpisah kawanan", st["pisah"])) if on]
    return status, buzzer, reason, kondisi, gnss


def pack_kondisi(lst):
    return "," + ",".join(lst) + ("," if lst else "")


def unpack_kondisi(s):
    return [k for k in (s or "").split(",") if k and k in KONDISI]


def kondisi_reason(old, new):
    parts = []
    for k in KONDISI:
        if k in new and k not in old:
            parts.append(KONDISI_LABEL[k] + " mulai")
        elif k in old and k not in new:
            parts.append(KONDISI_LABEL[k] + " berakhir")
    return "Kondisi: " + ", ".join(parts)


def active_search(node_id):
    sr = _search.get(node_id)
    if sr and sr["until"] > time.time():
        return sr
    _search.pop(node_id, None)
    return None


def active_override(node_id):
    ov = _overrides.get(node_id)
    if ov and ov["until"] > time.time():
        return ov
    _overrides.pop(node_id, None)
    return None


def last_status_of(db, node_id):
    """(status, kondisi) terakhir; kondisi None bila belum pernah tercatat (untuk mencatat kejadian)."""
    if node_id in _last_status:
        return _last_status[node_id]
    row = db.execute(
        "SELECT status, kondisi FROM readings WHERE node_id=? ORDER BY id DESC LIMIT 1", (node_id,)
    ).fetchone()
    _last_status[node_id] = ((row["status"], row["kondisi"]) if row else (None, None))
    return _last_status[node_id]


# ------------------------------------------------------------------ endpoint
@app.errorhandler(BadRequest)
def handle_bad(e):
    return jsonify({"error": str(e)}), 400


@app.errorhandler(413)
def too_large(_e):
    return jsonify({"error": "Body terlalu besar."}), 413


@app.errorhandler(500)
def server_error(_e):
    return jsonify({"error": "Kesalahan server."}), 500


def client_ip():
    """IP klien. Di Vercel, header x-real-ip / x-forwarded-for diisi oleh platform."""
    if ON_VERCEL:
        ip = request.headers.get("x-real-ip") or request.headers.get("x-forwarded-for", "").split(",")[0]
        if ip.strip():
            return ip.strip()
    return request.remote_addr or "?"


# --- rate limiting: jendela tetap, hitungan disimpan di database (tahan lintas instance serverless)
def rate_count(key):
    row = get_db().execute("SELECT c FROM rate_limit WHERE k=? AND exp>?", (key, int(time.time()))).fetchone()
    return row[0] if row else 0


def rate_hit(key, window):
    """Tambah hitungan `key`; jendela baru dimulai bila yang lama sudah lewat. Mengembalikan hitungan terbaru."""
    now = int(time.time())
    db = get_db()
    db.execute(
        "INSERT INTO rate_limit (k, c, exp) VALUES (?, 1, ?) ON CONFLICT(k) DO UPDATE SET "
        "c = CASE WHEN exp > ? THEN c + 1 ELSE 1 END, "
        "exp = CASE WHEN exp > ? THEN exp ELSE excluded.exp END",
        (key, now + window, now, now))
    if secrets.randbelow(50) == 0:   # bersihkan sesekali
        db.execute("DELETE FROM rate_limit WHERE exp < ?", (now,))
    db.commit()
    return rate_count(key)


def too_many(retry=60):
    resp = jsonify({"error": "Terlalu banyak permintaan. Coba lagi nanti."})
    resp.status_code = 429
    resp.headers["Retry-After"] = str(retry)
    return resp


def limit_user(name, limit, window):
    """Batas per pengguna dashboard untuk endpoint yang memicu efek samping. None bila lolos."""
    if rate_hit(f"{name}:{session.get('user') or client_ip()}", window) > limit:
        return too_many(window)
    return None


# Memori per instance: pagar murah untuk /api/data (terbaik-usaha; ESP32 sudah lolos kunci API)
_data_hits = {}


def data_burst_ok(node_id, limit=60, window=60):
    now = time.time()
    hits = [t for t in _data_hits.get(node_id, ()) if now - t < window]
    if len(hits) >= limit:
        _data_hits[node_id] = hits
        return False
    hits.append(now)
    _data_hits[node_id] = hits
    if len(_data_hits) > 500:
        for k in [k for k, v in _data_hits.items() if not v or now - v[-1] >= window]:
            _data_hits.pop(k, None)
    return True


def check_device_key():
    """Verifikasi X-API-Key dari ESP32. Mengembalikan respons error, atau None bila lolos."""
    if not DEVICE_KEYS:
        if ON_VERCEL:
            return jsonify({"error": "Kunci perangkat belum diatur di server (DEVICE_API_KEY)."}), 503
        return None   # lokal tanpa kunci: mode demo
    given = request.headers.get("X-API-Key", "").encode()
    ok = False
    for k in DEVICE_KEYS:   # bandingkan semua agar waktunya tidak membocorkan kunci mana yang cocok
        ok |= hmac.compare_digest(given, k.encode())
    if ok:
        return None   # jalur normal: tanpa akses database
    ip_key = f"badkey:{client_ip()}"
    if rate_count(ip_key) >= 10:
        return too_many(60)
    rate_hit(ip_key, 60)
    return jsonify({"error": "Kunci API tidak valid."}), 401


def json_body():
    """Body JSON objek untuk endpoint dashboard; wajib Content-Type JSON."""
    if not request.is_json:
        raise BadRequest("Content-Type harus application/json.")
    body = request.get_json(silent=True)
    if not isinstance(body, dict):
        raise BadRequest("Body harus berupa objek JSON.")
    return body


@app.after_request
def security_headers(resp):
    h = resp.headers
    h.setdefault("X-Content-Type-Options", "nosniff")
    h.setdefault("X-Frame-Options", "DENY")
    h.setdefault("Referrer-Policy", "same-origin")
    h.setdefault("Permissions-Policy", "geolocation=(), camera=(), microphone=()")
    h.setdefault("Content-Security-Policy",
                 "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; "
                 "img-src 'self' data: https://tile.openstreetmap.org https://server.arcgisonline.com; connect-src 'self'; frame-ancestors 'none'; "
                 "form-action 'self'; base-uri 'self'")
    if ON_VERCEL:
        h.setdefault("Strict-Transport-Security", "max-age=31536000")
    if request.path.startswith("/api/") or request.endpoint == "login":
        h["Cache-Control"] = "no-store"
    return resp


@app.before_request
def require_login():
    if request.endpoint in PUBLIC_ENDPOINTS:
        return None
    if session.get("user"):
        # Anti-CSRF: POST API dari dashboard wajib membawa header khusus. Header kustom memaksa
        # preflight CORS, sehingga situs lain tidak bisa mengirimnya dengan cookie pengguna.
        if request.method == "POST" and request.path.startswith("/api/") \
                and request.headers.get("X-Requested-With") != "kalora":
            return jsonify({"error": "Permintaan ditolak (header X-Requested-With)."}), 403
        return None
    if request.path.startswith("/api/"):
        return jsonify({"error": "Sesi berakhir. Silakan masuk lagi."}), 401
    return redirect(url_for("login", next=request.full_path.rstrip("?")))


def _safe_next(target):
    """Hanya izinkan alamat relatif di situs ini (cegah open redirect)."""
    if target and target.startswith("/") and not target.startswith("//") and "\\" not in target:
        return target
    return url_for("index")


@app.route("/login", methods=["GET", "POST"])
def login():
    nxt = request.values.get("next", "")
    if request.method != "POST":   # GET dan HEAD (HEAD jangan dihitung sebagai login gagal)
        if session.get("user"):
            return redirect(_safe_next(nxt))
        return render_template("login.html", error=None if LOGIN_READY else NOT_READY_MSG,
                               username="", next=nxt)
    if not LOGIN_READY:
        return render_template("login.html", error=NOT_READY_MSG, username="", next=nxt), 503
    username = request.form.get("username", "").strip()
    password = request.form.get("password", "")
    fail_key = f"login:{client_ip()}"
    if rate_count(fail_key) >= LOGIN_MAX_FAIL:
        resp = render_template("login.html", error="Terlalu banyak percobaan gagal. Coba lagi beberapa menit lagi.",
                               username=username, next=nxt)
        return resp, 429, {"Retry-After": str(LOGIN_WINDOW)}
    ok = hmac.compare_digest(username.encode(), DASHBOARD_USER.encode()) \
        & hmac.compare_digest(password.encode(), DASHBOARD_PASS.encode())
    if not ok:
        rate_hit(fail_key, LOGIN_WINDOW)
        return render_template("login.html", error="Username atau password salah.",
                               username=username, next=nxt), 401
    session.clear()
    session.permanent = True
    session["user"] = username
    return redirect(_safe_next(nxt))


@app.route("/logout", methods=["POST"])
def logout():
    session.clear()
    return redirect(url_for("login"))


@app.route("/")
def index():
    return render_template("index.html")


@app.route("/api/data", methods=["POST"])
def api_data():
    denied = check_device_key()
    if denied:
        return denied
    if not request.is_json:
        return jsonify({"error": "Content-Type harus application/json."}), 415
    payload = request.get_json(silent=True)
    if payload is None:
        raise BadRequest("Body bukan JSON yang valid. Kirim JSON dengan Content-Type: application/json.")
    d = validate_payload(payload)
    if not data_burst_ok(d["node_id"]):
        return too_many(60)
    cfg = load_config()
    received = now_utc()
    db = get_db()
    with _lock:
        status, buzzer, reason, kondisi, gnss_why = evaluate(db, d["node_id"], d, cfg, time.time())
        packed = pack_kondisi(kondisi)
        sr = active_search(d["node_id"])
        if sr:   # G4: mode cari -> buzzer bip cepat + GNSS nyala
            buzzer = 2
            gnss_why.append("G4 mode cari")
            sr["applied"] = True
            _search.save(d["node_id"], sr)
        ov = active_override(d["node_id"])
        if ov:   # uji buzzer manual mengalahkan buzzer otomatis
            buzzer = ov["buzzer"]
            ov["applied"] = True
            _overrides.save(d["node_id"], ov)
        gnss = 1 if gnss_why else 0
        old, old_k = last_status_of(db, d["node_id"])
        db.execute(
            """INSERT INTO readings (node_id, seq, uptime_s, received_at, label, hist_json, activity,
               gps_mode, lat, lon, sats, hdop, wifi_rssi, neighbors_json, status, buzzer, reason, kondisi,
               gnss, gnss_reason)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (d["node_id"], d["seq"], d["uptime_s"], iso(received), d["label"],
             json.dumps(d["hist"]), d["activity"], d["gps"]["mode"], d["gps"]["lat"], d["gps"]["lon"],
             d["gps"]["sats"], d["gps"]["hdop"], d["wifi_rssi"], json.dumps(d["neighbors"]),
             status, buzzer, reason, packed, gnss, ", ".join(gnss_why)),
        )
        kondisi_changed = old_k is not None and set(unpack_kondisi(old_k)) != set(kondisi)
        if old != status or kondisi_changed:
            ev_reason = reason if old != status else kondisi_reason(unpack_kondisi(old_k), kondisi)
            db.execute(
                "INSERT INTO events (node_id, time, old_status, new_status, reason, kondisi) VALUES (?,?,?,?,?,?)",
                (d["node_id"], iso(received), old, status, ev_reason, packed),
            )
        _last_status[d["node_id"]] = (status, packed)
        db.commit()
        old_set = set(unpack_kondisi(old_k)) if old_k is not None else set()
        mulai = [k for k in kondisi if k not in old_set]
    # Notifikasi Telegram saat kondisi baru dimulai (di luar lock; gagal kirim tidak memengaruhi balasan)
    if mulai:
        label = node_label(db, d["node_id"])
        for k in mulai:
            telegram.send(notif_kondisi(k, d, cfg, buzzer, received, label))
    return jsonify({"buzzer": buzzer, "gnss": gnss, "status": status, "reason": reason})


# ------------------------------------------------- pendaftaran & nama node
def norm_mac(v):
    """'aa:bb:cc:dd:ee:ff' / 'AA-BB-..' / 'aabbcc..' -> 'AA:BB:CC:DD:EE:FF'."""
    if not isinstance(v, str):
        raise BadRequest("Field 'mac' harus berupa teks.")
    h = re.sub(r"[:\-\s]", "", v).upper()
    if not MAC_RE.match(h) or h in ("000000000000", "FFFFFFFFFFFF"):
        raise BadRequest("Field 'mac' harus alamat MAC 6 byte, contoh AA:BB:CC:DD:EE:FF.")
    return ":".join(h[i:i + 2] for i in range(0, 12, 2))


def is_registered(node_id):
    return get_db().execute("SELECT 1 FROM nodes WHERE node_id=?", (node_id,)).fetchone() is not None


def node_names(db):
    """node_id -> nama tampilan (hanya yang diberi nama)."""
    return {r["node_id"]: r["name"] for r in db.execute("SELECT node_id, name FROM nodes WHERE name IS NOT NULL")}


def node_label(db, node_id):
    """Teks untuk notifikasi: 'Nama (KALORA-04)' atau 'KALORA-04'."""
    r = db.execute("SELECT name FROM nodes WHERE node_id=?", (node_id,)).fetchone()
    return f"{r['name']} ({node_id})" if r and r["name"] else node_id


def next_node_id(db):
    """KALORA-xx berikutnya: satu di atas nomor terbesar yang pernah dipakai (terdaftar, ada data,
    diharapkan, atau disembunyikan), supaya ID lama tidak pernah dipakai ulang."""
    used = {r[0] for r in db.execute("SELECT node_id FROM nodes")}
    used |= {r[0] for r in db.execute("SELECT DISTINCT node_id FROM readings")}
    used |= set(EXPECTED_NODES) | set(HIDDEN_NODES)
    nums = [int(m.group(1)) for m in (AUTO_RE.match(n) for n in used) if m]
    return f"{AUTO_PREFIX}{max(nums, default=0) + 1:02d}"


@app.route("/api/register", methods=["POST"])
def api_register():
    """ESP32 mengirim {"mac": "...", "node_id": "KALORA-01" (opsional, usulan)} saat boot.
    MAC yang sudah dikenal mendapat ID yang sama; MAC baru mendapat usulan (bila belum dipakai
    MAC lain) atau nomor KALORA-xx berikutnya."""
    denied = check_device_key()
    if denied:
        return denied
    if not request.is_json:
        return jsonify({"error": "Content-Type harus application/json."}), 415
    body = request.get_json(silent=True)
    if not isinstance(body, dict):
        raise BadRequest("Body harus berupa objek JSON.")
    mac = norm_mac(need(body, "mac", "str"))
    want = body.get("node_id")
    want = valid_node(want) if isinstance(want, str) and want.strip() else None
    db = get_db()
    with _lock:
        r = db.execute("SELECT node_id, name FROM nodes WHERE mac=?", (mac,)).fetchone()
        if r:
            return jsonify({"node_id": r["node_id"], "name": r["name"], "new": False})
        ip_key = f"register:{client_ip()}"
        if rate_count(ip_key) >= REGISTER_NEW_PER_HOUR:
            return too_many(3600)
        rate_hit(ip_key, 3600)
        if want:
            owner = db.execute("SELECT mac FROM nodes WHERE node_id=?", (want,)).fetchone()
            if owner is None:
                # usulan belum terikat MAC: ikat (baris tanpa MAC dari nama dashboard ikut diklaim)
                db.execute("INSERT INTO nodes (node_id, mac, created_at) VALUES (?,?,?) "
                           "ON CONFLICT(node_id) DO UPDATE SET mac=excluded.mac", (want, mac, iso(now_utc())))
                db.commit()
                return jsonify({"node_id": want, "name": None, "new": True})
            if owner["mac"] is None:
                db.execute("UPDATE nodes SET mac=? WHERE node_id=?", (mac, want))
                db.commit()
                name = db.execute("SELECT name FROM nodes WHERE node_id=?", (want,)).fetchone()["name"]
                return jsonify({"node_id": want, "name": name, "new": True})
            # usulan sudah dipakai ESP32 lain -> beri nomor baru
        node_id = next_node_id(db)
        db.execute("INSERT INTO nodes (node_id, mac, created_at) VALUES (?,?,?)", (node_id, mac, iso(now_utc())))
        db.commit()
    telegram.send(f"🆕 <b>Kalung baru terdaftar: {telegram.esc(node_id)}</b>\n"
                  f"MAC {telegram.esc(mac)} · {telegram.waktu()}\n"
                  f"Beri nama di dashboard: {telegram.esc(request.url_root)}")
    return jsonify({"node_id": node_id, "name": None, "new": True})


@app.route("/api/nodes")
def api_nodes():
    """Daftar kalung untuk pengaturan nama: terdaftar + pernah kirim data + diharapkan."""
    db = get_db()
    reg = {r["node_id"]: r for r in db.execute("SELECT node_id, mac, name, created_at FROM nodes")}
    ids = set(reg) | {r[0] for r in db.execute("SELECT DISTINCT node_id FROM readings")} | set(EXPECTED_NODES)
    ids -= set(HIDDEN_NODES)
    out = [{"node_id": n, "name": reg[n]["name"] if n in reg else None,
            "mac": reg[n]["mac"] if n in reg else None,
            "registered_at": reg[n]["created_at"] if n in reg and reg[n]["mac"] else None} for n in sorted(ids)]
    return jsonify({"nodes": out, "name_max": NAME_MAX})


@app.route("/api/nodes/name", methods=["POST"])
def api_node_name():
    """{"node_id", "name"}; name kosong = hapus nama."""
    limited = limit_user("nodename", 30, 60)
    if limited:
        return limited
    body = json_body()
    node_id = valid_node(need(body, "node_id", "str"))
    name = body.get("name")
    if name is not None and not isinstance(name, str):
        raise BadRequest("'name' harus berupa teks.")
    name = " ".join((name or "").split())   # rapikan spasi, buang karakter kontrol baris
    if len(name) > NAME_MAX:
        raise BadRequest(f"Nama maksimal {NAME_MAX} karakter.")
    if any(ord(c) < 32 for c in name):
        raise BadRequest("Nama mengandung karakter yang tidak diizinkan.")
    db = get_db()
    with _lock:
        known = is_registered(node_id) or node_id in EXPECTED_NODES or \
            db.execute("SELECT 1 FROM readings WHERE node_id=? LIMIT 1", (node_id,)).fetchone() is not None
        if not known or node_id in HIDDEN_NODES:
            raise BadRequest("node_id tidak dikenal.")
        if name:
            dup = db.execute("SELECT node_id FROM nodes WHERE name=? COLLATE NOCASE AND node_id<>?",
                             (name, node_id)).fetchone()
            if dup:
                raise BadRequest(f"Nama '{name}' sudah dipakai {dup['node_id']}.")
        db.execute("INSERT INTO nodes (node_id, name, created_at) VALUES (?,?,?) "
                   "ON CONFLICT(node_id) DO UPDATE SET name=excluded.name",
                   (node_id, name or None, iso(now_utc())))
        db.commit()
    return jsonify({"ok": True, "node_id": node_id, "name": name or None})


def notif_kondisi(k, d, cfg, buzzer, when, label=None):
    node = telegram.esc(label or d["node_id"])
    link = telegram.esc(request.url_root)
    if k == "keluar_zona":
        return (f"🚨 <b>{node} keluar zona</b>\n"
                f"Wi-Fi {fmt(d['wifi_rssi'])} dBm (ambang {fmt(cfg['ambang_wifi_luar'])} dBm) · {telegram.waktu(when)}\n"
                f"Buzzer bip cepat dan GNSS dinyalakan otomatis.\n"
                f"Dashboard: {link}")
    best = max(d["neighbors"], key=lambda n: n["rssi"]) if d["neighbors"] else None
    ble = ("tidak ada tetangga BLE terdengar" if best is None else
           f"tetangga terkuat {telegram.esc(best['id'])} {fmt(best['rssi'])} dBm (ambang {fmt(cfg['ambang_ble_jauh'])} dBm)")
    buz = ("bip pendek (ternak diam)" if buzzer == 1 else
           "bip cepat" if buzzer == 2 else "tidak berbunyi (ternak tidak diam)")
    return (f"⚠️ <b>{node} terpisah dari kawanan</b>\n"
            f"{ble} selama ≥ {PISAH_DETIK} detik · {telegram.waktu(when)}\n"
            f"GNSS dinyalakan, buzzer {buz}.\n"
            f"Dashboard: {link}")


def row_to_node(r, now):
    seen = parse_iso(r["received_at"])
    ago = max(0.0, (now - seen).total_seconds())
    nb = json.loads(r["neighbors_json"] or "[]")
    ov = active_override(r["node_id"])
    sr = active_search(r["node_id"])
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
        "kondisi": unpack_kondisi(r["kondisi"]),
        "gnss": {"on": bool(r["gnss"]), "reason": r["gnss_reason"] or ""},
        "buzzer": r["buzzer"],
        "reason": r["reason"],
        "override": ({"buzzer": ov["buzzer"], "remaining_s": round(ov["until"] - time.time(), 1),
                      "applied": ov["applied"]} if ov else None),
        "search": ({"remaining_s": round(sr["until"] - time.time(), 1), "applied": sr["applied"]} if sr else None),
    }


@app.route("/api/latest")
def api_latest():
    db = get_db()
    rows = db.execute(
        """SELECT r.* FROM readings r
           JOIN (SELECT node_id, MAX(id) AS mid FROM readings WHERE """ + _HIDE_SQL + """
                 GROUP BY node_id) m ON r.id = m.mid
           ORDER BY r.node_id""",
        HIDDEN_NODES,
    ).fetchall()
    now = now_utc()
    nodes = [row_to_node(r, now) for r in rows]
    seen = {n["node_id"] for n in nodes}
    registered = [r[0] for r in db.execute("SELECT node_id FROM nodes WHERE mac IS NOT NULL")]
    for nid in dict.fromkeys([*EXPECTED_NODES, *registered]):   # urutan tetap, tanpa duplikat
        if nid not in seen and nid not in HIDDEN_NODES:
            nodes.append(placeholder_node(nid))
    names = node_names(db)
    for n in nodes:
        n["name"] = names.get(n["node_id"])
    nodes.sort(key=lambda n: n["node_id"])
    return jsonify({"server_time": iso(now), "offline_after_s": OFFLINE_AFTER_S, "nodes": nodes})


def placeholder_node(node_id):
    """Kartu kosong untuk kalung yang belum pernah mengirim data (ditampilkan sebagai offline)."""
    ov = active_override(node_id)
    sr = active_search(node_id)
    return {
        "node_id": node_id, "never_seen": True,
        "status": "offline", "last_status": None, "seconds_ago": None, "received_at": None,
        "seq": None, "uptime_s": None, "label": "belum_ada", "hist": {}, "activity": None,
        "gps": {"mode": None, "lat": None, "lon": None, "sats": None, "hdop": None},
        "wifi_rssi": None, "neighbors": [], "kondisi": [], "gnss": {"on": False, "reason": ""},
        "buzzer": 0, "reason": "Belum pernah mengirim data.",
        "override": ({"buzzer": ov["buzzer"], "remaining_s": round(ov["until"] - time.time(), 1),
                      "applied": ov["applied"]} if ov else None),
        "search": ({"remaining_s": round(sr["until"] - time.time(), 1), "applied": sr["applied"]} if sr else None),
    }


@app.route("/api/history")
def api_history():
    node_id = request.args.get("node_id", "").strip()
    if not node_id:
        raise BadRequest("Parameter 'node_id' wajib diisi.")
    if node_id in HIDDEN_NODES:
        return jsonify({"node_id": node_id, "minutes": 0, "points": []})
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
    where, args = [_HIDE_SQL], list(HIDDEN_NODES)
    kondisi = request.args.get("kondisi", "").strip()
    if kondisi:
        if kondisi not in FILTERS:
            raise BadRequest("Parameter 'kondisi' harus salah satu dari: " + ", ".join(sorted(FILTERS)) + ".")
        if kondisi == "gabungan":
            where.append("kondisi LIKE '%,terpisah_kawanan,%' AND kondisi LIKE '%,keluar_zona,%'")
        else:
            where.append("kondisi LIKE ?")
            args.append(f"%,{kondisi},%")
    node_id = request.args.get("node_id", "").strip()
    if node_id:
        where.append("node_id = ?")
        args.append(node_id)
    q = request.args.get("q", "").strip()
    if q:
        where.append("node_id LIKE ?")
        args.append(f"%{q}%")
    sql_where = (" WHERE " + " AND ".join(where)) if where else ""
    db = get_db()
    total = db.execute("SELECT COUNT(*) FROM events" + sql_where, args).fetchone()[0]
    rows = db.execute(
        "SELECT node_id, time, old_status, new_status, reason, kondisi FROM events" + sql_where +
        " ORDER BY id DESC LIMIT ? OFFSET ?",
        args + [limit, offset],
    ).fetchall()
    events = [dict(r, kondisi=unpack_kondisi(r["kondisi"])) for r in rows]
    return jsonify({"events": events, "total": total, "limit": limit, "offset": offset})


@app.route("/api/config", methods=["GET", "POST"])
def api_config():
    if request.method == "GET":
        return jsonify(load_config())
    limited = limit_user("config", 20, 60)
    if limited:
        return limited
    body = json_body()
    with _lock:
        cfg = load_config()
        for k in DEFAULT_CONFIG:
            if k in body:
                if not is_num(body[k]):
                    raise BadRequest(f"'{k}' harus berupa angka.")
                if not -127 <= body[k] <= 0:
                    raise BadRequest(f"'{k}' harus di antara -127 dan 0 dBm.")
                cfg[k] = body[k]
        if "ap_lat" in body or "ap_lon" in body:
            lat, lon = body.get("ap_lat"), body.get("ap_lon")
            if not valid_ap(lat, lon):
                raise BadRequest("Koordinat access point harus berupa 'ap_lat' (-90..90) dan 'ap_lon' (-180..180).")
            cfg["ap_lat"], cfg["ap_lon"] = lat, lon
        if not any(k in body for k in (*DEFAULT_CONFIG, *DEFAULT_AP)):
            raise BadRequest("Tidak ada pengaturan yang dikirim (ambang_wifi_luar / ambang_ble_jauh / ap_lat+ap_lon).")
        save_config(cfg)
    return jsonify(cfg)


@app.route("/api/search", methods=["POST"])
def api_search():
    """G4: mode cari dari dashboard. {"node_id", "seconds"}; seconds 0 = hentikan."""
    limited = limit_user("search", 10, 60)
    if limited:
        return limited
    body = json_body()
    node_id = valid_node(need(body, "node_id", "str"))
    seconds = body.get("seconds", CARI_DETIK)
    if not is_num(seconds) or not 0 <= seconds <= 600:
        raise BadRequest("'seconds' harus angka di antara 0 dan 600.")
    with _lock:
        if seconds == 0:
            _search.pop(node_id, None)
            return jsonify({"ok": True, "node_id": node_id, "search": None})
        _search[node_id] = {"until": time.time() + seconds, "seconds": seconds, "applied": False}
    tg_ok, tg_err = telegram.send(f"🔎 <b>Mode cari diaktifkan untuk {telegram.esc(node_label(get_db(), node_id))}</b>\n"
                  f"Oleh {telegram.esc(session.get('user', '-'))} · {fmt(seconds)} detik · {telegram.waktu()}\n"
                  f"Buzzer bip cepat dan GNSS menyala pada kiriman ESP32 berikutnya.\n"
                  f"Dashboard: {telegram.esc(request.url_root)}")
    return jsonify({"ok": True, "node_id": node_id, "seconds": seconds,
                    "telegram": {"ready": telegram.READY, "ok": tg_ok, "error": tg_err},
                    "note": "Mode cari (buzzer bip cepat + GNSS nyala) diterapkan pada kiriman ESP32 berikutnya."})


@app.route("/api/telegram")
def api_telegram():
    return jsonify({"ready": telegram.READY})


@app.route("/api/telegram/test", methods=["POST"])
def api_telegram_test():
    limited = limit_user("tgtest", 3, 60)
    if limited:
        return limited
    ok, err = telegram.send(f"✅ <b>Notifikasi uji KALORA</b>\n"
                            f"Bot terhubung. Dikirim oleh {telegram.esc(session.get('user', '-'))} · {telegram.waktu()}")
    if not ok:
        return jsonify({"ok": False, "error": err}), 502 if telegram.READY else 503
    return jsonify({"ok": True})


@app.route("/api/command", methods=["POST"])
def api_command():
    limited = limit_user("command", 30, 60)
    if limited:
        return limited
    body = json_body()
    node_id = valid_node(need(body, "node_id", "str"))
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


_db_ready = False


@app.before_request
def ensure_db():
    """Turso: siapkan skema sekali per instance (lazy, agar gagal koneksi tidak menjatuhkan import)."""
    global _db_ready
    if USE_TURSO and not _db_ready:
        init_db()
        _db_ready = True


if not USE_TURSO:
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
