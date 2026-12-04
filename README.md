# CCTV Monitor Web — Dahua NVR (Channel 7)

Aplikasi pantau CCTV berbasis web dengan deteksi objek **manusia** (*person detection*), gambar **Zona Masuk (ROI)** interaktif, penyimpanan snapshot otomatis, alarm suara di browser, dan notifikasi Telegram.

## Prasyarat Sistem
Sudah memakai paket Python standar sistem + `ffmpeg`:
- Python 3 (`aiohttp`, `pillow`)
- `ffmpeg`

## 1. Konfigurasi NVR Dahua
Salin `.env.example` menjadi `.env`:

```bash
cp .env.example .env
```

Isi kredensial NVR Anda di `.env`:
```env
NVR_IP=192.168.9.26
NVR_RTSP_PORT=554
NVR_CHANNEL=7
NVR_SUBTYPE=1
NVR_USER=admin
NVR_PASS=password_nvr_anda
DEMO_MODE=false
```

> **Catatan:** Port `37777` adalah port SDK Dahua. Aplikasi ini memakai protokol RTSP (default port `554`) melalui NVR `192.168.9.26` pada `channel=7`.

## 2. Menjalankan Aplikasi

```bash
python3 server.py
```

Lalu buka di browser: `http://localhost:8080` (atau `http://IP-KOMPUTER:8080` dari perangkat lain di LAN).

### Uji Coba Tanpa NVR (Mode Simulasi)
Jika ingin mencoba tampilan & fitur deteksi sebelum menghubungkan NVR, ubah sementara di `.env`:
```env
DEMO_MODE=true
```
Lalu jalankan `python3 server.py`.

## 3. Mode AI Server 24/7 (Opsional)
Secara default (`AI_MODE=browser`), deteksi manusia berjalan di browser menggunakan TensorFlow.js (`coco-ssd`) sehingga ringan di server.

Jika ingin deteksi tetap berjalan **24 jam penuh di server meski browser ditutup** (misal untuk kirim alert Telegram terus-menerus):
1. Buat virtualenv Python 3.11 dan install `requirements-ai.txt`:
   ```bash
   python3.11 -m venv .venv
   source .venv/bin/activate
   pip install aiohttp pillow ultralytics
   ```
2. Ubah `.env`:
   ```env
   AI_MODE=server
   ```
3. Jalankan dengan Python virtualenv:
   ```bash
   .venv/bin/python server.py
   ```

## 4. Deploy ke aaPanel (Produksi)
Lihat panduan lengkap di [DEPLOY_AAPANEL.md](DEPLOY_AAPANEL.md) (menggunakan `requirements.txt`, `start.sh`, dan template reverse proxy Nginx di `deploy/nginx-aapanel.conf`).
