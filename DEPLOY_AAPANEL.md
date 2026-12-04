# Panduan Deploy ke aaPanel (AI Server YOLOv8n + Nginx HTTPS/WSS)

## 1. Prasyarat Sistem di VPS / Server
Pastikan paket sistem berikut terpasang di server Linux aaPanel (Ubuntu/Debian):
```bash
sudo apt update
sudo apt install -y ffmpeg libgl1 libglib2.0-0
```
- `ffmpeg`: wajib untuk membaca RTSP stream dari NVR Dahua.
- `libgl1` & `libglib2.0-0`: dibutuhkan oleh `opencv-python` (dependensi `ultralytics`) di server Linux headless.
- **RAM**: disarankan minimal **2 GB** (untuk PyTorch + YOLOv8n).

---

## 2. Upload Proyek & Siapkan `.env`
Letakkan folder proyek (misal di `/www/wwwroot/cctv-monitor`), lalu buat file `.env`:
```bash
cd /www/wwwroot/cctv-monitor
cp .env.example .env
```

Isi `.env` sesuai environment produksi:
```env
NVR_IP=192.168.9.26
NVR_RTSP_PORT=554
NVR_CHANNEL=7
NVR_SUBTYPE=1
NVR_USER=admin
NVR_PASS=password_nvr_anda

DEMO_MODE=false

# Bind ke 127.0.0.1 karena diakses lewat Nginx Reverse Proxy aaPanel
HOST=127.0.0.1
PORT=8080

# Mode AI Server 24/7 (YOLOv8n)
AI_MODE=server

TELEGRAM_BOT_TOKEN=token_bot_anda
TELEGRAM_CHAT_ID=chat_id_anda
```

> **Penting soal jaringan NVR:** `192.168.9.26` adalah IP LAN lokal. Jika aaPanel Anda berjalan di VPS cloud terpisah dari jaringan kantor/rumah, pastikan VPS bisa menjangkau NVR melalui VPN (WireGuard/ZeroTier/Tailscale) atau port-forwarding RTSP yang dibatasi IP VPS.

---

## 3. Setup di aaPanel (**Website → Python Project** atau **Python Manager**)

### Opsi A — Melalui **Website → Python Project** (disarankan)
1. Buka aaPanel → **Website** → tab **Python project** → **Add Python Project**.
2. Isi konfigurasi:
   - **Project path**: `/www/wwwroot/cctv-monitor`
   - **Python version**: `3.11` (install dulu dari Python Manager jika belum ada)
   - **Framework**: `other` / custom
   - **Run mode**: `python` (atau custom startup command `python -u server.py` / `bash start.sh`)
   - **Startup file / Command**: `server.py`
   - **Port**: `8080` (samakan dengan `PORT` di `.env`)
   - **Workers**: **1** *(wajib 1 proses agar tidak membuka koneksi RTSP ganda dan mengirim alert Telegram ganda)*
   - **Install dependencies**: centang `requirements.txt` (sudah berisi `aiohttp`, `pillow`, `ultralytics`).
   - **Domain**: masukkan domain/subdomain Anda (mis. `cctv.domainanda.com`).

### Opsi B — Melalui **App Store → Python Manager**
1. Install **Python 3.11** di **Python Manager**.
2. Klik **Add Project**:
   - **Path**: `/www/wwwroot/cctv-monitor`
   - **Version**: `3.11`
   - **Framework**: `other`
   - **Startup file**: `server.py`
   - **Port**: `8080`
   - Centang **Install module** (`requirements.txt`).
3. Setelah selesai, jalankan proyek dan cek log apakah muncul:
   - `Server AI detector initialized: .../yolov8n.pt`
   - `Dashboard aktif di http://127.0.0.1:8080`

> **Catatan model YOLOv8n:** Jika file `yolov8n.pt` ikut di-upload ke folder proyek, server langsung memakainya tanpa download ulang. Jika belum ada, `ultralytics` akan mengunduhnya otomatis saat startup pertama.

---

## 4. Konfigurasi Nginx Reverse Proxy & SSL (HTTPS/WSS)
Aplikasi ini memakai **WebSocket (`/ws`)** dan **MJPEG live stream (`/api/stream`)** sehingga konfigurasi reverse proxy default perlu mendukung WebSocket dan *unbuffered streaming*.

1. Di aaPanel → **Website** → klik domain Anda → **SSL** → aktifkan Let's Encrypt + Force HTTPS.
2. Masuk ke menu **Config file** (atau **Reverse Proxy → Config**) pada website tersebut.
3. Ganti/sesuaikan blok proxy dengan isi dari [deploy/nginx-aapanel.conf](deploy/nginx-aapanel.conf):
   - `/ws` meneruskan header `Upgrade` dan `Connection "upgrade"` untuk `wss://`.
   - `/api/stream` menonaktifkan buffering (`proxy_buffering off; proxy_cache off;`) agar video live langsung tampil tanpa macet.
   - `client_max_body_size 5M;` untuk upload snapshot.
4. Simpan konfigurasi dan reload Nginx.

---

## 5. Verifikasi Setelah Deploy
1. Cek API lokal di server:
   ```bash
   curl -s http://127.0.0.1:8080/api/status
   ```
   Pastikan `stream_state` bernilai `"connected"`, `ai_mode` bernilai `"server"`, dan `server_ai_available` bernilai `true`.
2. Buka `https://domain-anda.com` di browser:
   - Badge **Stream** berwarna hijau (`Stream: Terhubung`).
   - Badge **AI** berwarna hijau (`AI: Server (YOLO ready (yolov8n.pt))`).
   - Live video muncul dan tidak membeku (karena `proxy_buffering off`).
   - Tidak ada error WebSocket di Developer Console browser.
