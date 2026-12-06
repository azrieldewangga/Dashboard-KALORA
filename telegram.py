"""Notifikasi Telegram untuk KALORA.

Aktif bila env TELEGRAM_BOT_TOKEN dan TELEGRAM_CHAT_ID diisi. Bila kosong, semua fungsi
diam saja (dashboard tetap berjalan normal). Hanya memakai library bawaan Python.
"""
import html
import json
import os
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone

TOKEN = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
CHAT_ID = os.environ.get("TELEGRAM_CHAT_ID", "").strip()
READY = bool(TOKEN and CHAT_ID)
TIMEOUT_S = 3   # di Vercel pesan dikirim sebelum balasan ke ESP32, jadi jangan lama-lama

WIB = timezone(timedelta(hours=7))
_BULAN = ["Jan", "Feb", "Mar", "Apr", "Mei", "Jun", "Jul", "Agu", "Sep", "Okt", "Nov", "Des"]


def waktu(dt=None):
    dt = (dt or datetime.now(timezone.utc)).astimezone(WIB)
    return f"{dt.day:02d} {_BULAN[dt.month - 1]} {dt:%H:%M:%S} WIB"


def send(text):
    """Kirim pesan (HTML). Mengembalikan (ok, pesan_error). Tidak pernah melempar exception."""
    if not READY:
        return False, "Telegram belum diatur. Isi TELEGRAM_BOT_TOKEN dan TELEGRAM_CHAT_ID."
    body = json.dumps({"chat_id": CHAT_ID, "text": text, "parse_mode": "HTML",
                       "disable_web_page_preview": True}).encode()
    req = urllib.request.Request(f"https://api.telegram.org/bot{TOKEN}/sendMessage", data=body,
                                 headers={"Content-Type": "application/json"}, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT_S) as r:
            r.read()
        return True, ""
    except urllib.error.HTTPError as e:
        try:
            desc = json.loads(e.read().decode()).get("description", "")
        except Exception:
            desc = ""
        err = f"Telegram menolak ({e.code}): {desc or e.reason}"
    except Exception as e:   # jaringan putus, timeout, DNS, dll.
        err = f"Gagal menghubungi Telegram: {e}"
    print("[telegram]", err)
    return False, err


def esc(s):
    return html.escape(str(s), quote=False)
