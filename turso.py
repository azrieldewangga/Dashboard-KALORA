"""Klien Turso (libSQL) lewat HTTP, tanpa dependensi tambahan (hanya stdlib).

Antarmukanya meniru bagian sqlite3 yang dipakai app.py: execute(), executescript(),
commit(), close(), fetchone(), fetchall(), dan baris yang bisa diakses lewat nama/indeks.

Pembacaan dijalankan langsung. Penulisan ditampung dan dikirim sekaligus (dalam satu
transaksi) saat commit().
"""
import base64
import http.client
import json
import threading
import urllib.parse


class TursoError(Exception):
    pass


class Row:
    """Baris hasil query: row["kolom"], row[0], row.keys(), dict(row)."""

    __slots__ = ("_cols", "_vals")

    def __init__(self, cols, vals):
        self._cols = cols
        self._vals = vals

    def __getitem__(self, k):
        if isinstance(k, str):
            try:
                return self._vals[self._cols.index(k)]
            except ValueError:
                raise KeyError(k)
        return self._vals[k]

    def keys(self):
        return list(self._cols)

    def __iter__(self):
        return iter(self._vals)

    def __len__(self):
        return len(self._vals)


class Cursor:
    def __init__(self, rows):
        self._rows = rows

    def fetchone(self):
        return self._rows[0] if self._rows else None

    def fetchall(self):
        return list(self._rows)

    def __iter__(self):
        return iter(self._rows)


def _enc(v):
    if v is None:
        return {"type": "null"}
    if isinstance(v, bool):
        return {"type": "integer", "value": str(int(v))}
    if isinstance(v, int):
        return {"type": "integer", "value": str(v)}
    if isinstance(v, float):
        return {"type": "float", "value": v}
    if isinstance(v, (bytes, bytearray)):
        return {"type": "blob", "base64": base64.b64encode(bytes(v)).decode()}
    return {"type": "text", "value": str(v)}


def _dec(c):
    t = c.get("type")
    if t == "null":
        return None
    if t == "integer":
        return int(c["value"])
    if t == "float":
        return float(c["value"])
    if t == "blob":
        return base64.b64decode(c.get("base64", ""))
    return c.get("value")


# Koneksi HTTP dipakai ulang antar panggilan (keep-alive) agar tidak handshake TLS tiap query.
_http = {"conn": None, "key": None}
_http_lock = threading.Lock()


def _post(https, host, path, payload, headers, timeout):
    key = (https, host)
    with _http_lock:
        for attempt in (1, 2):
            conn = _http["conn"]
            if conn is None or _http["key"] != key:
                cls = http.client.HTTPSConnection if https else http.client.HTTPConnection
                conn = _http["conn"] = cls(host, timeout=timeout)
                _http["key"] = key
            try:
                conn.request("POST", path, body=payload, headers=headers)
                resp = conn.getresponse()
                return resp.status, resp.read()
            except (OSError, http.client.HTTPException) as e:
                try:
                    conn.close()
                except OSError:
                    pass
                _http["conn"] = None
                if attempt == 2:
                    raise TursoError(f"Tidak bisa menghubungi Turso: {e}")


class Connection:
    def __init__(self, url, token, timeout=15):
        if url.startswith("libsql://"):
            url = "https://" + url[len("libsql://"):]
        u = urllib.parse.urlsplit(url.rstrip("/"))
        self._https = u.scheme == "https"
        self._host = u.netloc
        self._path = (u.path or "") + "/v2/pipeline"
        self._token = token
        self._timeout = timeout
        self._pending = []   # (sql, args) penulisan yang menunggu commit()

    # -- HTTP
    def _pipeline(self, stmts):
        body = {"requests": [{"type": "execute", "stmt": {"sql": s, "args": [_enc(a) for a in (args or ())]}}
                             for s, args in stmts] + [{"type": "close"}]}
        payload = json.dumps(body).encode("utf-8")
        headers = {"Authorization": f"Bearer {self._token}", "Content-Type": "application/json"}
        status, raw = _post(self._https, self._host, self._path, payload, headers, self._timeout)
        if status != 200:
            raise TursoError(f"Turso HTTP {status}: {raw.decode('utf-8', 'replace')[:300]}")
        data = json.loads(raw.decode("utf-8"))
        out = []
        for r in data.get("results", [])[:len(stmts)]:
            if r.get("type") == "error":
                raise TursoError(r.get("error", {}).get("message", "error tidak diketahui"))
            res = r["response"]["result"]
            cols = [c["name"] for c in res.get("cols", [])]
            out.append([Row(cols, [_dec(c) for c in row]) for row in res.get("rows", [])])
        return out

    # -- API ala sqlite3
    def execute(self, sql, args=()):
        head = sql.lstrip()[:6].upper()
        if head in ("SELECT", "PRAGMA"):
            self.commit()   # pastikan pembacaan melihat penulisan sebelumnya
            return Cursor(self._pipeline([(sql, args)])[0])
        self._pending.append((sql, args))
        return Cursor([])

    def executescript(self, script):
        for part in script.split(";"):
            if part.strip():
                self._pending.append((part, ()))
        self.commit()

    def commit(self):
        if not self._pending:
            return
        stmts = [("BEGIN", ())] + self._pending + [("COMMIT", ())]
        self._pending = []
        self._pipeline(stmts)

    def close(self):
        self._pending = []
