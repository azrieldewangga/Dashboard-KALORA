# KALORA Dashboard

Dashboard lokal untuk demo kalung pelacak ternak berbasis ESP32. Server Flask + SQLite, tampilan HTML + JavaScript biasa tanpa library eksternal. Peta berupa digital fencing (SVG, bisa jalan offline): pusatnya titik 0 = access point Wi-Fi (tidak digambar), radius pagar dihitung dari ambang RSSI Wi-Fi, dan tiap kalung punya lingkaran radius BLE. Kalung yang RSSI Wi-Fi-nya di bawah ambang pada 2 kiriman berturut-turut mendapat status `keluar_zona` dan buzzer level 2. Jarak memakai model log-distance `d = 10^((RSSI@1m - RSSI)/(10n))` (Wi-Fi: -40 dBm, n=2.5; BLE: -59 dBm, n=2.0), bisa diubah di `WIFI_MODEL` / `BLE_MODEL` pada `static/app.js`.

## 1. Instal
```
cd kalora_dashboard
pip install -r requirements.txt
```
Butuh Python 3.9+. SQLite sudah bawaan Python.

## 2. Jalankan
```
python app.py
```
Server berjalan di `0.0.0.0:5000`, buka `http://localhost:5000`. Berkas `kalora.db` dibuat otomatis.

> Bila muncul "Gagal membuka port 5000" (di sebagian PC Windows port 5000 dicadangkan sistem), pakai port lain:
> `python app.py --port 5050`, lalu sesuaikan URL di firmware ESP32 dan perintah simulator (`--url`).

## 3. Cek IP laptop (agar ESP32 bisa mengirim)
Laptop dan ESP32 harus di jaringan Wi-Fi/hotspot yang sama. Di Windows:
```
ipconfig
```
Cari **IPv4 Address** pada adapter Wi-Fi, misalnya `192.168.43.10`. Firmware mengirim ke `http://192.168.43.10:5000/api/data`.

## 4. Buka port 5000 di firewall Windows
PowerShell **sebagai Administrator**:
```
New-NetFirewallRule -DisplayName "KALORA Dashboard" -Direction Inbound -Protocol TCP -LocalPort 5000 -Action Allow
```
(ganti 5000 bila memakai port lain). Pastikan profil jaringan hotspot bertipe *Private*. Uji dari HP di jaringan yang sama: buka `http://IP-LAPTOP:5000`.

## 5. Simulator (tanpa ESP32)
Di terminal lain, saat server berjalan:
```
python simulator.py normal
python simulator.py terpisah       # neighbors kosong -> terpisah_kawanan
python simulator.py keluar_zona    # wifi_rssi turun bertahap ke -80 dBm (sekitar 60 detik)
python simulator.py bergerak       # label dan koordinat berubah
```
Opsi: `--url http://IP:PORT`, `--interval 2`, `--count N`. Simulator mengirim KALORA-01 dan KALORA-03 setiap 2 detik dan mencetak balasan server. KALORA-02 hanya muncul sebagai tetangga BLE, bukan node pengirim.

## 6. Kalibrasi ambang Wi-Fi
1. Letakkan kalung (ESP32) pada jarak aman dari hotspot, misalnya di tepi area yang masih dianggap "dalam zona". Catat `wifi_rssi` di kartu node selama 1-2 menit (ambil rata-rata).
2. Pindahkan ke jarak yang sudah dianggap "luar zona" dan catat lagi.
3. Pilih ambang di antara keduanya. Contoh: aman rata-rata -62 dBm, luar zona -78 dBm, maka ambang sekitar -70 dBm.
4. Isi di panel **Pengaturan** lalu **Simpan ambang**. Berlaku di kiriman berikutnya tanpa restart dan tersimpan di `config.json`.

Ambang BLE (bawaan -85 dBm) dikalibrasi dengan cara sama, memakai RSSI tetangga terkuat pada jarak "masih satu kawanan" dan "sudah terpisah".

## Logika status (dihitung di `POST /api/data`)
1. `keluar_zona`, buzzer 2: `wifi_rssi` < ambang Wi-Fi (bawaan -70).
2. `terpisah_kawanan`, buzzer 1: tidak ada tetangga, atau RSSI tetangga terkuat < ambang BLE (bawaan -85).
3. `aman`, buzzer 0.

`offline` dihitung saat dibaca bila node diam lebih dari 30 detik (tidak disimpan). Setiap perubahan status dicatat di tabel `events`, termasuk status pertama node (dari "awal"). Override buzzer dari dashboard disimpan di memori dan baru dipakai pada kiriman ESP32 berikutnya (maksimal sekitar 10 detik); restart server menghapusnya.

## Endpoint
`POST /api/data` · `GET /api/latest` · `GET /api/history?node_id=&minutes=` · `GET /api/events?limit=&offset=&kondisi=&q=` (`kondisi`: `terpisah_kawanan` | `keluar_zona` | `gabungan` = keduanya sekaligus; `node_id`: node tertentu; `q`: cari sebagian node_id) · `GET|POST /api/config` · `POST /api/search` (`{"node_id","seconds"}`, default 60; `seconds: 0` menghentikan mode cari) · `POST /api/command` (`{"node_id","buzzer","seconds"}`; `seconds: 0` membatalkan override) · `GET /`

## Skenario pemicu (GNSS dan buzzer otomatis)

Balasan `POST /api/data` berisi `{"buzzer", "gnss", "status", "reason"}`. Firmware menyalakan modul GNSS bila `gnss` = 1 dan mematikannya bila 0.

| Skenario | Pemicu | GNSS | Buzzer | Selesai bila |
|---|---|---|---|---|
| G1 Keluar zona | RSSI Wi-Fi < ambang luar pada 2 kiriman berturut-turut | nyala | 2 | RSSI ≥ ambang pada 2 kiriman berturut-turut |
| G2 Terpisah kawanan | Tidak ada tetangga BLE atau tetangga terkuat < ambang BLE, selama ≥ 30 detik | nyala | 1 bila label `diam`, selain itu 0 | Tetangga terdengar lagi (langsung) |
| G4 Mode cari | Tombol "Cari ternak" di dashboard | nyala | 2 | 60 detik, atau tombol "Hentikan mode cari" |
| Manual | Tombol uji buzzer | tidak berubah | sesuai pilihan (10 detik) | 10 detik |

Bila G1 dan G2 terjadi bersamaan, status `keluar_zona` (buzzer 2). Uji buzzer manual mengalahkan buzzer otomatis. Konstanta `ZONA_KIRIMAN`, `PISAH_DETIK`, `CARI_DETIK` ada di `app.py`.
