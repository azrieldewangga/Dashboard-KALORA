# KALORA Dashboard

Dashboard pemantauan untuk kalung pelacak ternak berbasis ESP32. Setiap kalung mengirim kekuatan sinyal Wi-Fi dan daftar kalung tetangga yang terdengar lewat BLE. Dari data tersebut, server menentukan apakah seekor ternak masih aman, terpisah dari kawanan, atau sudah keluar dari zona, lalu memerintahkan kalung menyalakan buzzer dan modul GNSS secara otomatis.

Proyek ini dapat dijalankan sepenuhnya di laptop tanpa library eksternal di sisi tampilan, dan juga tersedia secara online.

## Demo

Dashboard dapat dicoba langsung di **https://kalora.azrl.cc**.

## Cara Kerja

Titik pusat peta adalah access point Wi-Fi. Koordinatnya diisi di Pengaturan dengan menempel hasil salinan dari Google Maps (misalnya `-7.27585, 112.79378`); bawaannya kampus PENS. Koordinat ini hanya untuk tampilan: status keluar zona tetap dihitung dari RSSI. Kalung yang mengirim GPS fix digambar di posisi GPS-nya, sedangkan kalung lain ditaruh pada jarak perkiraan RSSI dari AP dengan arah tetap. Radius pagar digital (digital fencing) dihitung dari ambang RSSI Wi-Fi, sedangkan setiap kalung digambar dengan lingkaran radius BLE. Kalung yang RSSI Wi-Fi-nya berada di bawah ambang pada dua kiriman berturut-turut dinyatakan keluar zona. Jarak diperkirakan dengan model log-distance:

    d = 10^((RSSI@1m - RSSI) / (10 n))

Parameter bawaan untuk Wi-Fi adalah RSSI@1m = -40 dBm dan n = 2,5, sedangkan untuk BLE adalah -59 dBm dan n = 2,0. Keduanya dapat diubah pada konstanta `WIFI_MODEL` dan `BLE_MODEL` di `static/app.js`.

## Teknologi

Backend memakai Turso. Tampilan memakai HTML dan JavaScript biasa. Peta memakai Leaflet (disimpan di `static/vendor/leaflet`) dengan tile OpenStreetMap dan citra satelit Esri, jadi peta dasarnya memerlukan koneksi internet. Perangkat keras berupa kalung ESP32 yang mengirim data lewat HTTP berformat JSON. Firmware ESP32 berada di luar repo ini.

## Status Node

| Status | Buzzer | Kondisi |
| --- | --- | --- |
| aman | 0 | Tidak ada kondisi di bawah yang terpenuhi |
| terpisah_kawanan | 1 | Tidak ada tetangga BLE, atau RSSI tetangga terkuat di bawah ambang BLE (bawaan -85 dBm) |
| keluar_zona | 2 | RSSI Wi-Fi di bawah ambang Wi-Fi (bawaan -70 dBm) |
| offline | - | Node diam lebih dari 30 detik (dihitung saat dibaca, tidak disimpan) |

Bila keluar zona dan terpisah terjadi bersamaan, status yang dipakai adalah keluar_zona. Setiap perubahan status dicatat pada tabel `events`, termasuk status pertama sebuah node.

## Skenario Otomatis

Balasan server atas `POST /api/data` berisi `buzzer`, `gnss`, `status`, dan `reason`. Firmware menyalakan GNSS bila `gnss = 1` dan mematikannya bila `gnss = 0`.

| Skenario | Pemicu | GNSS | Buzzer | Selesai bila |
| --- | --- | --- | --- | --- |
| G1 Keluar zona | RSSI Wi-Fi di bawah ambang pada 2 kiriman berturut-turut | Nyala | 2 | RSSI kembali di atas ambang pada 2 kiriman berturut-turut |
| G2 Terpisah kawanan | Tidak ada tetangga atau tetangga terkuat di bawah ambang BLE selama 30 detik atau lebih | Nyala | 1 bila posisi diam, selain itu 0 | Tetangga terdengar lagi |
| G4 Mode cari | Tombol "Cari ternak" di dashboard | Nyala | 2 | 60 detik, atau tombol "Hentikan mode cari" |
| Manual | Tombol uji buzzer | Tidak berubah | Sesuai pilihan | 10 detik |

Uji buzzer manual selalu mengalahkan buzzer otomatis. Konstanta `ZONA_KIRIMAN`, `PISAH_DETIK`, dan `CARI_DETIK` terdapat di `app.py`.

## Menjalankan

Prasyarat: Python 3.9 atau lebih baru. SQLite sudah termasuk dalam Python.

```bash
cd kalora_dashboard
pip install -r requirements.txt
python app.py
```

Server berjalan di `0.0.0.0:5000`. Buka `http://localhost:5000`. Berkas `kalora.db` dibuat otomatis.

### Keamanan API

| Variabel env | Fungsi |
|---|---|
| `DEVICE_API_KEY` | Kunci yang harus dikirim ESP32 lewat header `X-API-Key` pada `POST /api/data`. Boleh beberapa kunci dipisah koma (untuk rotasi). **Wajib di Vercel**; bila kosong di sana, `/api/data` menjawab 503. Di lokal, bila kosong, kiriman tanpa kunci tetap diterima (mode demo). |
| `SECRET_KEY` | Disarankan diisi sendiri untuk menandatangani cookie sesi. |

Isi `API_KEY` di firmware dengan nilai yang sama seperti `DEVICE_API_KEY`. Simulator membaca kunci dari env `KALORA_API_KEY`.

Perlindungan lain: body maksimal 16 KB; `node_id` hanya huruf, angka, `-`, `_` (maks 32 karakter); `neighbors` maks 16 elemen; semua angka divalidasi rentangnya dan harus terhingga; login dikunci 10 menit setelah 5 kali gagal per IP; kunci API salah dibatasi 10 kali per menit per IP; `/api/search`, `/api/command`, `/api/config`, dan `/api/telegram/test` dibatasi per pengguna; POST dari dashboard wajib berheader `X-Requested-With: kalora` (anti-CSRF) dan berformat JSON; respons membawa header keamanan (CSP, nosniff, anti-frame). Hitungan rate limit disimpan di tabel `rate_limit` pada database, sehingga berlaku lintas instance serverless.

Jika muncul pesan "Gagal membuka port 5000" (port ini dicadangkan sistem pada sebagian PC Windows), gunakan port lain, misalnya `python app.py --port 5050`, lalu sesuaikan URL pada firmware ESP32 dan opsi `--url` pada simulator.

## Mencoba Tanpa ESP32

Jalankan simulator di terminal lain saat server aktif:

```bash
python simulator.py normal        # kondisi aman
python simulator.py terpisah      # tanpa tetangga, status terpisah_kawanan
python simulator.py keluar_zona   # RSSI Wi-Fi turun bertahap ke -80 dBm (sekitar 60 detik)
python simulator.py bergerak      # label dan koordinat berubah
```

Opsi yang tersedia: `--url http://IP:PORT`, `--interval 2`, dan `--count N`. Simulator mengirim data KALORA-01 dan KALORA-SIM setiap 2 detik. KALORA-SIM disembunyikan dari dashboard; KALORA-03 dicadangkan untuk ESP32 asli. KALORA-02 hanya muncul sebagai tetangga BLE dan tidak mengirim data.

## Menghubungkan ESP32

Firmware mengirim data ke endpoint `/api/data` pada server yang dipilih. Untuk server lokal, laptop dan ESP32 harus berada pada jaringan Wi-Fi atau hotspot yang sama. Untuk server yang sudah di-hosting, arahkan URL firmware ke alamat domainnya dan sesuaikan protokol (HTTP atau HTTPS) dengan yang dilayani server.

Langkah untuk server lokal:

1. Cek alamat IPv4 laptop pada adapter Wi-Fi dengan perintah `ipconfig`, misalnya `192.168.43.10`. Firmware mengirim data ke `http://192.168.43.10:5000/api/data`.
2. Buka port pada firewall Windows lewat PowerShell sebagai Administrator, lalu pastikan profil jaringan hotspot bertipe Private:

```powershell
New-NetFirewallRule -DisplayName "KALORA Dashboard" -Direction Inbound -Protocol TCP -LocalPort 5000 -Action Allow
```

3. Uji dari HP pada jaringan yang sama dengan membuka `http://IP-LAPTOP:5000`.

## Kalibrasi Ambang

Ambang Wi-Fi sebaiknya disesuaikan dengan lokasi pemasangan. Letakkan kalung di tepi area yang masih dianggap dalam zona dan catat rata-rata `wifi_rssi` pada kartu node selama 1 sampai 2 menit. Ulangi di titik yang sudah dianggap luar zona, lalu pilih ambang di antara kedua nilai tersebut. Sebagai contoh, rata-rata -62 dBm di dalam zona dan -78 dBm di luar zona menghasilkan ambang sekitar -70 dBm.

Masukkan nilai itu pada panel Pengaturan dan simpan. Ambang berlaku mulai kiriman berikutnya tanpa perlu memulai ulang server dan tersimpan di `config.json`. Ambang BLE dikalibrasi dengan cara yang sama, memakai RSSI tetangga terkuat pada jarak yang masih dianggap satu kawanan dan yang sudah dianggap terpisah.

## Endpoint API

| Endpoint | Fungsi |
| --- | --- |
| `POST /api/data` | Menerima data dari kalung dan mengembalikan perintah buzzer dan GNSS |
| `GET /api/latest` | Data terbaru seluruh node |
| `GET /api/history?node_id=&minutes=` | Riwayat satu node |
| `GET /api/events?limit=&offset=&kondisi=&q=` | Riwayat perubahan status. `kondisi` bernilai `terpisah_kawanan`, `keluar_zona`, atau `gabungan`; `q` mencari sebagian `node_id` |
| `GET` / `POST /api/config` | Membaca dan menyimpan ambang serta koordinat AP (`ap_lat`, `ap_lon`) |
| `POST /api/search` | Mode cari, body `{"node_id", "seconds"}`, bawaan 60 detik, `0` untuk menghentikan |
| `POST /api/command` | Override buzzer, body `{"node_id", "buzzer", "seconds"}`, `0` untuk membatalkan |
| `GET /` | Halaman dashboard |

Override buzzer dari dashboard disimpan di memori dan baru dikirim pada kiriman ESP32 berikutnya (paling lama sekitar 10 detik). Memulai ulang server menghapusnya.

## Notifikasi Telegram

Server mengirim pesan Telegram saat kalung **keluar zona**, **terpisah dari kawanan**, atau saat **mode cari diaktifkan** dari dashboard. Pesan hanya dikirim saat kondisi baru dimulai, tidak di setiap kiriman. Fitur ini aktif bila dua environment variable berikut diisi, dan diam saja bila kosong:

| Variabel | Isi |
| --- | --- |
| `TELEGRAM_BOT_TOKEN` | Token bot dari @BotFather |
| `TELEGRAM_CHAT_ID` | ID chat penerima (lihat `https://api.telegram.org/bot<TOKEN>/getUpdates` setelah mengirim pesan ke bot) |

Tombol "Kirim notifikasi uji" di panel Pengaturan dipakai untuk mengecek token dan chat ID.

...(*￣０￣)ノ
