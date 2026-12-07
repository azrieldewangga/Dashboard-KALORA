"""Simulator KALORA: mengirim data palsu ke /api/data setiap 2 detik untuk KALORA-01 dan KALORA-SIM
(KALORA-SIM disembunyikan dari dashboard; KALORA-03 dicadangkan untuk ESP32 asli).

Contoh:
  python simulator.py normal
  python simulator.py terpisah --url http://192.168.1.10:5000
  python simulator.py keluar_zona
  python simulator.py bergerak
"""
import argparse
import os
import json
import math
import random
import time
import urllib.error
import urllib.request

BASE = (-7.2756, 112.7930)   # titik awal (simulasi)
LABELS = ["diam", "merumput", "berjalan"]


def make_hist(label):
    """Dua label per 10 detik (satu label per 5 detik)."""
    if label == "belum_ada":
        return {"diam": 0, "merumput": 0, "berjalan": 0}
    h = {"diam": 0, "merumput": 0, "berjalan": 0}
    for _ in range(2):
        h[label if random.random() < 0.8 else random.choice(LABELS)] += 1
    return h


def build(node, i, t0, scenario):
    k = 1 if node == "KALORA-01" else 3
    elapsed = time.time() - t0
    label = "diam"
    lat = BASE[0] + 0.0004 * (k - 1)
    lon = BASE[1] + 0.0004 * (k - 1)
    wifi = -55 - 4 * k + random.randint(-3, 3)
    neighbors = [{"id": "KALORA-02", "rssi": -60 - 3 * k + random.randint(-3, 3), "age_s": random.randint(0, 4)}]
    if node == "KALORA-01":
        neighbors.append({"id": "KALORA-SIM", "rssi": -66 + random.randint(-4, 4), "age_s": random.randint(0, 5)})

    if scenario == "normal":
        label = random.choices(LABELS, [5, 4, 1])[0]
    elif scenario == "terpisah":
        label = random.choices(LABELS, [6, 3, 1])[0]
        neighbors = []
    elif scenario == "keluar_zona":
        label = "berjalan" if elapsed < 60 else "diam"
        wifi = max(-80, -58 - elapsed / 60 * 22) + random.uniform(-1, 1)   # turun bertahap ke -80 dalam 60 dtk
    elif scenario == "bergerak":
        label = random.choices(LABELS, [1, 2, 6])[0]
        a = elapsed / 25 + k
        lat += 0.0006 * math.sin(a)
        lon += 0.0008 * math.cos(a)
        wifi = -58 - 8 * abs(math.sin(a / 2)) + random.randint(-2, 2)
    wifi = round(wifi)
    if label == "diam" and node == "KALORA-SIM" and random.random() < 0.05:
        label = "belum_ada"
    return {
        "node_id": node,
        "seq": i,
        "uptime_s": int(elapsed) + 100,
        "label": label,
        "hist": make_hist(label),
        "activity": round({"diam": 0.05, "merumput": 0.18, "berjalan": 0.45, "belum_ada": 0.0}[label]
                          + random.uniform(0, 0.06), 3),
        "gps": {"mode": "simulasi", "lat": round(lat, 6), "lon": round(lon, 6), "sats": 0, "hdop": -1},
        "wifi_rssi": wifi,
        "neighbors": neighbors,
    }


API_KEY = os.environ.get("KALORA_API_KEY", "")


def post(url, payload):
    req = urllib.request.Request(url, data=json.dumps(payload).encode(),
                                 headers={"Content-Type": "application/json", "X-API-Key": API_KEY}, method="POST")
    t = time.time()
    with urllib.request.urlopen(req, timeout=20) as r:
        body = r.read().decode()
    return body, (time.time() - t) * 1000


def main():
    ap = argparse.ArgumentParser(description="Simulator ESP32 KALORA")
    ap.add_argument("scenario", nargs="?", default="normal",
                    choices=["normal", "terpisah", "keluar_zona", "bergerak"])
    ap.add_argument("--url", default="http://127.0.0.1:5000", help="alamat server (default http://127.0.0.1:5000)")
    ap.add_argument("--interval", type=float, default=2.0, help="detik antar kiriman (default 2)")
    ap.add_argument("--count", type=int, default=0, help="jumlah putaran, 0 = tanpa batas")
    a = ap.parse_args()

    nodes = ["KALORA-01", "KALORA-SIM"]
    t0 = time.time()
    print(f"Simulator '{a.scenario}' -> {a.url}/api/data  (Ctrl+C untuk berhenti)")
    i = 0
    try:
        while a.count == 0 or i < a.count:
            i += 1
            for n in nodes:
                try:
                    body, ms = post(a.url + "/api/data", build(n, i, t0, a.scenario))
                    print(f"[{time.strftime('%H:%M:%S')}] {n} seq={i} -> {body.strip()}  ({ms:.0f} ms)")
                except urllib.error.HTTPError as e:
                    print(f"[{n}] HTTP {e.code}: {e.read().decode()}")
                except Exception as e:
                    print(f"[{n}] gagal terhubung: {e}")
            time.sleep(a.interval)
    except KeyboardInterrupt:
        print("\nBerhenti.")


if __name__ == "__main__":
    main()
