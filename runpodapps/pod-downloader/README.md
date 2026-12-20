# Pod Downloader V2 — ComfyUI (RunPod)

Aplikasi web ringan untuk download model / LoRA / VAE / CLIP ke pod RunPod
yang menjalankan ComfyUI, dengan GUI, download single & batch, dan settings token.

**Stack:** Python + FastAPI + HTML/JS polos (tanpa build step, tanpa database).
State disimpan di file JSON lokal di `data/` — `settings.json`, `history.json`,
`activity.json`, `prereq.json`, `aria2_tune.json`. Token tidak pernah di-log
dan di UI hanya tampil 4 karakter terakhir.

## Fitur V2

- **Dashboard:** kartu **Kebutuhan Dasar** (cek + auto-install prasyarat,
  tombol Periksa Lagi), status pod (GPU via `nvidia-smi`, CUDA, torch, RAM,
  disk `/workspace`, uptime), status ComfyUI (port 8188, tombol
  Start/Stop/Restart), Logs ComfyUI (termasuk log ComfyUI yang sudah jalan
  dari luar aplikasi).
- **Download Single:** paste 1 link (HuggingFace / Civitai / direct), auto-detect
  sumber & jenis dari nama file, folder tujuan otomatis dari mapping jenis,
  override nama file & path custom, pakai token atau tidak, mode skip /
  overwrite / resume, progress %, kecepatan, ETA, Pause / Resume / Cancel, Retry.
  Di bawahnya ada Logs (aktivitas terbaru).
- **Download Batch (txt/md):** upload file `.txt`/`.md` atau paste text.
  Format 1 item = 3 baris (nama, link, path tujuan), dipisah baris kosong,
  baris `#` = komentar, heading md diabaikan. **Parse dulu jadi tabel preview —
  tidak langsung download.** Pilih item, baru Download yang Dipilih.
  Item tidak valid ditandai merah dengan alasan. Per-item progress & retry.
  Di bawahnya ada Logs.
- **Settings:** HuggingFace Token, Civitai API Key, GitHub Token (opsional)
  + tombol Test Token, ComfyUI base path & port, folder mapping per jenis.
  Tidak ada lagi menu aria2 — koneksi download ditentukan otomatis (lihat bawah).

## Auto-test aria2 (V2)

- Sebelum download aria2 dimulai, job masuk status **"Menguji koneksi…"**:
  aplikasi download file uji 5 MB dari Cloudflare dengan `-x 1/4/8/16`,
  pilih yang tercepat, lalu pakai untuk download itu. Hasil ditulis ke Logs.
- Hasil test di-cache 60 menit (`data/aria2_tune.json`) — download berikutnya
  dalam 60 menit langsung pakai cache. Batch: test sekali per batch (job
  pertama mengetes, sisanya memakai hasil cache).
- Kalau test gagal semua: lanjut download dengan default `-x16`.
- Kalau `aria2c` tidak ada: pakai downloader Python, tanpa test.

## Kebutuhan dasar / prasyarat (V2)

Saat server start, aplikasi memeriksa (di background, tidak memblokir UI):
Python packages, `aria2c`, `git`, ComfyUI (`<base>/main.py`), folder model,
ruang disk (peringatan kalau sisa < 5 GB). Status tampil di kartu
**Kebutuhan Dasar** di Dashboard, endpoint `GET /api/prereq`,
tombol Periksa Lagi (`POST /api/prereq/check`).

- **Di RunPod** (`start.sh` men-set `POD_DOWNLOADER_AUTO_INSTALL=1`, atau
  env `RUNPOD_POD_ID` ada): yang belum ada di-install / di-download dulu —
  `apt install -y aria2 git`, `git clone` ComfyUI + install requirements-nya
  (torch tidak di-install ulang kalau sudah bisa di-import). Kalau apt gagal,
  tampil peringatan dan lanjut dengan downloader Python.
- **Di luar RunPod** (misal VM testing): mode **check-only** — hanya
  melaporkan status, tidak install / clone apa pun.
- Yang tidak pernah di-download otomatis: file model, token, custom nodes.

## Downloader

- Kalau `aria2c` terinstal di pod, dipakai (multi-koneksi, resume).
- Kalau tidak ada, fallback otomatis ke downloader Python (`requests`,
  streaming + resume via header `Range`).

## Cara menjalankan di RunPod

```bash
# 1. Buat pod (template PyTorch / ComfyUI), pasang Network Volume di /workspace
# 2. Masuk terminal pod (SSH / JupyterLab Terminal / Web Terminal)
cd /workspace
git clone https://github.com/<username>/pod-downloader.git
cd pod-downloader
bash start.sh
#  -> pip install -r requirements.txt, lalu python main.py (0.0.0.0:8899)
```

Atau tanpa `start.sh`:

```bash
pip install -r requirements.txt
python main.py
```

Buka di browser lewat proxy RunPod (tambah port 8899 di pod):

```
https://<id-pod>-8899.proxy.runpod.net
```

Jalankan di background supaya tidak mati saat terminal ditutup:

```bash
nohup python main.py > app.log 2>&1 &
```

## Update kode

```bash
cd /workspace/pod-downloader
git pull
pip install -r requirements.txt
python main.py
```

## Catatan penting

- **Simpan project & model di `/workspace` (Network Volume), bukan di disk
  container.** Pod di-stop = isi container disk hilang.
- **Token disimpan di `data/settings.json` (lokal di pod) dan di-`.gitignore`.**
  Jangan commit file itu, jangan taruh token di repo.
- ComfyUI base path default `/workspace/comfyui` — ubah di Settings kalau
  lokasi ComfyUI kamu berbeda. Kalau ComfyUI belum terinstal, dashboard
  menampilkan "Tidak terinstal" dan tombol Start akan melaporkan hal itu
  (bukan crash).
- Port aplikasi: **8899**. Port ComfyUI default: **8188**.
