"""Download manager V2.
- Pakai aria2c kalau tersedia, kalau tidak fallback ke requests (streaming + resume via Range).
- Sebelum download aria2 dimulai, auto-test koneksi (auto_tune_aria2):
  download file uji 5 MB dengan -x 1/4/8/16, pilih yang tercepat.
  Hasil test di-cache 60 menit (data/aria2_tune.json).
- Progress dihitung dari ukuran file di disk (aria2) atau byte yang sudah dibaca (requests).
- Token tidak pernah di-log.
"""
import json
import os
import re
import shutil
import subprocess
import tempfile
import threading
import time
import uuid

import requests

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DATA_DIR = os.path.join(BASE_DIR, "data")

# ---------------------------------------------------------------- auto-test aria2
TEST_URL = "https://speed.cloudflare.com/__down?bytes=5242880"  # file uji 5 MB
TEST_CONNECTIONS = (1, 4, 8, 16)
DEFAULT_CONNECTIONS = 16
TUNE_CACHE_PATH = os.path.join(DATA_DIR, "aria2_tune.json")
TUNE_CACHE_TTL = 3600  # 60 menit
_tune_lock = threading.Lock()


def _load_tune_cache():
    try:
        with open(TUNE_CACHE_PATH, encoding="utf-8") as f:
            data = json.load(f)
        if time.time() - data.get("tested_at", 0) < TUNE_CACHE_TTL:
            return data
    except Exception:
        pass
    return None


def _save_tune_cache(connections, mbps, results):
    try:
        os.makedirs(DATA_DIR, exist_ok=True)
        with open(TUNE_CACHE_PATH, "w", encoding="utf-8") as f:
            json.dump({"connections": connections, "mbps": mbps,
                       "tested_at": time.time(), "results": results}, f)
    except Exception:
        pass


def auto_tune_aria2(log_fn=None):
    """Cari jumlah koneksi aria2 tercepat. Return jumlah koneksi (int).

    - aria2c tidak ada -> return None (pemanggil pakai downloader Python).
    - Cache < 60 menit masih berlaku -> pakai cache, tanpa test ulang.
    - Test gagal semua -> return DEFAULT_CONNECTIONS (16), download tetap jalan.
    - Lock: kalau beberapa job mengetes bersamaan (misal batch), hanya satu
      yang mengetes; yang lain menunggu lalu memakai hasil cache.
    """
    if not shutil.which("aria2c"):
        if log_fn:
            log_fn("Auto-test dilewati: aria2c tidak ditemukan, memakai downloader Python")
        return None
    with _tune_lock:
        cached = _load_tune_cache()
        if cached:
            return int(cached["connections"])
        results = []
        for x in TEST_CONNECTIONS:
            tmpdir = tempfile.mkdtemp(prefix="aria2-test-")
            try:
                start = time.time()
                r = subprocess.run(
                    ["aria2c", "--continue=false", f"-x{x}", f"-s{x}", "-k1M",
                     "--dir", tmpdir, "--out", "test.bin",
                     "--console-log-level=warn", "--summary-interval=0",
                     TEST_URL],
                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=60)
                elapsed = time.time() - start
                size = 0
                fpath = os.path.join(tmpdir, "test.bin")
                if os.path.exists(fpath):
                    size = os.path.getsize(fpath)
                speed = size / elapsed / 1024 / 1024 if elapsed > 0 else 0
                results.append({"connections": x, "mbps": round(speed, 2),
                                "seconds": round(elapsed, 1),
                                "ok": r.returncode == 0 and size > 0})
            except Exception:
                results.append({"connections": x, "mbps": 0, "seconds": 0, "ok": False})
            finally:
                shutil.rmtree(tmpdir, ignore_errors=True)
        ok_results = [r for r in results if r.get("ok")]
        if ok_results:
            best = max(ok_results, key=lambda r: r["mbps"])
            _save_tune_cache(best["connections"], best["mbps"], results)
            if log_fn:
                log_fn(f"Auto-test: -x{best['connections']} tercepat "
                       f"({best['mbps']} MB/dtk)")
            return int(best["connections"])
        if log_fn:
            log_fn("Auto-test gagal semua, pakai default -x16")
        return DEFAULT_CONNECTIONS


# ---------------------------------------------------------------- deteksi
def detect_source(url: str) -> str:
    u = url.lower()
    if "huggingface.co" in u or "hf.co" in u:
        return "huggingface"
    if "civitai.com" in u or "civitai.red" in u:
        return "civitai"
    return "direct"


def filename_from_url(url: str) -> str:
    # /resolve/main/.../nama.safetensors  atau  ?fileId=... (Civitai: nama tidak ada di URL)
    clean = url.split("?")[0].rstrip("/")
    name = clean.rsplit("/", 1)[-1]
    name = re.sub(r"[^A-Za-z0-9._\-]", "_", name)
    return name or "file.bin"


def filename_for_item(name: str, url: str) -> str:
    """Nama file untuk satu item batch/single.
    Link Civitai (?fileId=...) tidak membawa nama file — pakai nama item
    yang ditulis user, disanitasi, + .safetensors sebagai default.
    """
    fn = filename_from_url(url)
    if "." in fn and not fn.rsplit(".", 1)[0].isdigit():
        return fn
    safe = re.sub(r"[^A-Za-z0-9._\-]", "_", (name or "file").strip()) or "file"
    return safe + ".safetensors"


def detect_type(url: str, filename: str = "") -> str:
    hay = (url + " " + filename).lower()
    if "vae" in hay:
        return "vae"
    if "qwen3vl" in hay or "text_encoder" in hay or "clip" in hay:
        return "clip"
    if "controlnet" in hay:
        return "controlnet"
    if "embedding" in hay or "embed" in hay:
        return "embedding"
    if "/loras/" in hay or "lora" in hay:
        return "lora"
    if "custom_nodes" in hay or "custom-node" in hay:
        return "custom_node"
    if filename.lower().endswith((".safetensors", ".ckpt", ".pt", ".bin")):
        return "checkpoint"
    return "other"


def resolve_dest(base_path: str, mapping: dict, type_: str,
                 dest_path: str = "", filename: str = "") -> str:
    """Gabung base + folder mapping / path custom -> path file lengkap."""
    if dest_path:
        p = dest_path.strip()
        # ./workspace/comfyui/models/loras  ->  /workspace/comfyui/models/loras
        p = re.sub(r"^\./", "/", p)
        if p.startswith("workspace/"):
            p = "/" + p
        if not os.path.isabs(p):
            # path relatif (misal models/loras) -> di bawah base path
            p = os.path.join(base_path, p)
        # Kalau path tujuan adalah folder (tidak ada ekstensi file), gabung nama file
        if not os.path.splitext(os.path.basename(p))[1]:
            p = os.path.join(p, filename)
        return p
    folder = mapping.get(type_, mapping.get("other", "models/other"))
    return os.path.join(base_path, folder, filename)


# ---------------------------------------------------------------- batch parser
def parse_batch(text: str) -> list:
    """Parser batch V1.
    1 item = 3 baris: nama, link (http/https), path tujuan.
    Baris kosong = pemisah. Baris diawali # = komentar / heading md (diabaikan).
    Baris ``` = pembatas code block md (diabaikan).
    Return: list dict {name, url, dest_path, valid, reason}
    """
    lines = []
    for raw in text.splitlines():
        line = raw.strip()
        if not line:
            lines.append("")  # pemisah
            continue
        if line.startswith("```"):
            continue
        if line.startswith("#"):
            continue  # komentar & heading md
        lines.append(line)

    items = []
    buf = []
    for line in lines:
        if line == "":
            if buf:
                items.append(_triplet_to_item(buf))
                buf = []
            continue
        buf.append(line)
    if buf:
        items.append(_triplet_to_item(buf))
    return items


def _triplet_to_item(buf: list) -> dict:
    item = {"name": "", "url": "", "dest_path": "", "valid": False, "reason": ""}
    if len(buf) < 3:
        item.update({"name": buf[0] if buf else "",
                     "url": buf[1] if len(buf) > 1 else "",
                     "dest_path": buf[2] if len(buf) > 2 else "",
                     "reason": f"Tidak lengkap: hanya {len(buf)} baris, butuh 3 baris (nama, link, path)"})
        return item
    if len(buf) > 3:
        item["reason"] = f"Terlalu banyak baris ({len(buf)}), pakai 3 baris per item dipisah baris kosong"
        item.update({"name": buf[0], "url": buf[1], "dest_path": buf[2]})
        return item
    name, url, dest = buf
    item.update({"name": name, "url": url, "dest_path": dest})
    if not (url.startswith("http://") or url.startswith("https://")):
        item["reason"] = "Link tidak valid: harus diawali http:// atau https://"
        return item
    if not dest:
        item["reason"] = "Path tujuan kosong"
        return item
    item["valid"] = True
    return item


# ---------------------------------------------------------------- manager
class DownloadJob:
    def __init__(self, name, url, dest_file, type_, source, use_token, mode):
        self.id = uuid.uuid4().hex[:12]
        self.name = name
        self.url = url
        self.dest_file = dest_file
        self.type = type_
        self.source = source
        self.use_token = use_token
        self.mode = mode  # skip / overwrite / resume
        self.status = "queued"  # queued/downloading/paused/completed/failed/cancelled
        self.downloaded = 0
        self.total = 0
        self.speed = 0.0
        self.eta = 0
        self.error = ""
        self.created_at = time.strftime("%Y-%m-%d %H:%M:%S")
        self.finished_at = ""
        self._pause = threading.Event()
        self._cancel = threading.Event()
        self._proc = None  # subprocess aria2c

    def to_dict(self):
        return {
            "id": self.id, "name": self.name, "url": self.url,
            "dest_file": self.dest_file, "type": self.type, "source": self.source,
            "use_token": self.use_token, "mode": self.mode,
            "status": self.status, "downloaded": self.downloaded,
            "total": self.total, "speed": round(self.speed, 1), "eta": self.eta,
            "error": self.error, "created_at": self.created_at,
            "finished_at": self.finished_at,
            "progress": min(100.0, round(self.downloaded / self.total * 100, 1)) if self.total else 0,
        }


class DownloadManager:
    def __init__(self, settings_getter, on_finish=None, on_log=None):
        self.jobs = {}
        self.lock = threading.Lock()
        self.settings_getter = settings_getter  # callable -> settings dict
        self.on_finish = on_finish  # callable(job)
        self.on_log = on_log  # callable(text) -> activity log
        self._sem = None

    # -- antrian
    def _semaphore(self):
        n = int(self.settings_getter().get("aria2", {}).get("concurrent_downloads", 2) or 2)
        if self._sem is None or getattr(self._sem, "_n", None) != n:
            self._sem = threading.Semaphore(n)
            self._sem._n = n
        return self._sem

    def add(self, name, url, dest_file, type_, source, use_token, mode) -> DownloadJob:
        # Skip kalau file sudah ada & mode skip
        if mode == "skip" and os.path.exists(dest_file) and os.path.getsize(dest_file) > 0:
            job = DownloadJob(name, url, dest_file, type_, source, use_token, mode)
            job.status = "completed"
            job.total = os.path.getsize(dest_file)
            job.downloaded = job.total
            job.finished_at = time.strftime("%Y-%m-%d %H:%M:%S")
            job.error = "Sudah ada — dilewati (skip)"
            with self.lock:
                self.jobs[job.id] = job
            if self.on_finish:
                self.on_finish(job)
            return job
        job = DownloadJob(name, url, dest_file, type_, source, use_token, mode)
        with self.lock:
            self.jobs[job.id] = job
        t = threading.Thread(target=self._run, args=(job,), daemon=True)
        t.start()
        return job

    def get(self, job_id):
        return self.jobs.get(job_id)

    def list_jobs(self):
        with self.lock:
            return [j.to_dict() for j in self.jobs.values()]

    def pause(self, job_id):
        job = self.jobs.get(job_id)
        if job and job.status == "testing":
            # Masih auto-test: tandai cancel supaya _run berhenti setelah test.
            job._cancel.set()
            job.status = "cancelled"
            job.finished_at = time.strftime("%Y-%m-%d %H:%M:%S")
            if self.on_finish:
                self.on_finish(job)
            return True
        if job and job.status == "downloading":
            job._pause.set()
            if job._proc:
                try:
                    job._proc.terminate()
                except Exception:
                    pass
            job.status = "paused"
            return True
        return False

    def resume(self, job_id):
        job = self.jobs.get(job_id)
        if job and job.status in ("paused", "failed", "cancelled"):
            job._pause.clear()
            job._cancel.clear()
            job.error = ""
            job.status = "queued"
            t = threading.Thread(target=self._run, args=(job,), daemon=True)
            t.start()
            return True
        return False

    def cancel(self, job_id):
        job = self.jobs.get(job_id)
        if job and job.status in ("queued", "downloading", "paused", "testing"):
            job._cancel.set()
            job._pause.set()
            if job._proc:
                try:
                    job._proc.terminate()
                except Exception:
                    pass
            job.status = "cancelled"
            job.finished_at = time.strftime("%Y-%m-%d %H:%M:%S")
            if self.on_finish:
                self.on_finish(job)
            return True
        return False

    # -- eksekusi
    def _auth_url_headers(self, job, settings):
        """Return (url, headers) dengan token bila use_token=True. Token tidak di-log."""
        url, headers = job.url, {}
        if not job.use_token:
            return url, headers
        if job.source == "huggingface" and settings.get("huggingface_token"):
            headers["Authorization"] = f"Bearer {settings['huggingface_token']}"
        elif job.source == "civitai" and settings.get("civitai_token"):
            sep = "&" if "?" in url else "?"
            url = f"{url}{sep}token={settings['civitai_token']}"
        return url, headers

    def _run(self, job: DownloadJob):
        with self._semaphore():
            if job._cancel.is_set():
                return
            settings = self.settings_getter()
            os.makedirs(os.path.dirname(job.dest_file), exist_ok=True)
            if shutil.which("aria2c"):
                # Auto-test dulu: cari koneksi tercepat (cache 60 menit).
                job.status = "testing"
                connections = auto_tune_aria2(self.on_log)
                if job._cancel.is_set():
                    job.status = "cancelled"
                    job.finished_at = time.strftime("%Y-%m-%d %H:%M:%S")
                    if self.on_finish:
                        self.on_finish(job)
                    return
                self._run_aria2(job, settings, connections=connections or DEFAULT_CONNECTIONS)
            else:
                if self.on_log:
                    self.on_log("aria2c tidak ditemukan, memakai downloader Python")
                self._run_requests(job, settings)
            if job.status == "downloading":
                job.status = "completed"
                if job.total and job.downloaded > job.total:
                    job.total = job.downloaded
                job.finished_at = time.strftime("%Y-%m-%d %H:%M:%S")
            if job.status in ("completed", "failed", "cancelled") and self.on_finish:
                self.on_finish(job)

    def _run_aria2(self, job, settings, connections=DEFAULT_CONNECTIONS):
        dest_dir = os.path.dirname(job.dest_file)
        fname = os.path.basename(job.dest_file)
        url, headers = self._auth_url_headers(job, settings)
        cmd = ["aria2c", "--continue=true", "--allow-overwrite=true",
               f"-x{connections}", f"-s{connections}", "-k1M",
               "--dir", dest_dir, "--out", fname,
               "--console-log-level=warn", "--summary-interval=0"]
        for k, v in headers.items():
            cmd += ["--header", f"{k}: {v}"]
        cmd.append(url)
        job.status = "downloading"
        job._pause.clear()
        try:
            job._proc = subprocess.Popen(cmd, stdout=subprocess.DEVNULL,
                                         stderr=subprocess.DEVNULL)
            while job._proc.poll() is None:
                if job._cancel.is_set():
                    job._proc.terminate()
                    job.status = "cancelled"
                    break
                if job._pause.is_set():
                    job._proc.terminate()
                    job.status = "paused"
                    break
                if os.path.exists(job.dest_file):
                    job.downloaded = os.path.getsize(job.dest_file)
                time.sleep(0.5)
            job._proc = None
            if job.status == "downloading":
                if os.path.exists(job.dest_file):
                    job.downloaded = os.path.getsize(job.dest_file)
                    job.total = job.downloaded
                else:
                    job.status = "failed"
                    job.error = "aria2 selesai tapi file tidak ditemukan"
        except Exception as e:
            job.status = "failed"
            job.error = str(e)[:200]

    def _run_requests(self, job, settings):
        url, headers = self._auth_url_headers(job, settings)
        job.status = "downloading"
        job._pause.clear()
        existing = 0
        if job.mode in ("resume", "skip") and os.path.exists(job.dest_file):
            existing = os.path.getsize(job.dest_file)
            headers = dict(headers)
            headers["Range"] = f"bytes={existing}-"
        try:
            # Accept-Encoding: identity supaya Content-Length = ukuran file asli
            # (kalau gzip, requests men-decompress dan ukuran jadi tidak cocok).
            headers = {**headers, "Accept-Encoding": "identity"}
            with requests.get(url, headers=headers, stream=True, timeout=30) as r:
                if r.status_code == 416:  # sudah lengkap
                    job.downloaded = existing
                    job.total = existing
                    return
                if r.status_code not in (200, 206):
                    job.status = "failed"
                    job.error = f"HTTP {r.status_code}"
                    return
                total = r.headers.get("Content-Length")
                job.total = (int(total) + existing) if total else 0
                job.downloaded = existing
                mode = "ab" if existing and r.status_code == 206 else "wb"
                if mode == "wb":
                    job.downloaded = 0
                start = time.time()
                bytes_since = 0
                with open(job.dest_file, mode) as f:
                    for chunk in r.iter_content(chunk_size=1024 * 256):
                        if job._cancel.is_set():
                            job.status = "cancelled"
                            return
                        if job._pause.is_set():
                            job.status = "paused"
                            return
                        if not chunk:
                            continue
                        f.write(chunk)
                        job.downloaded += len(chunk)
                        bytes_since += len(chunk)
                        elapsed = time.time() - start
                        if elapsed > 0:
                            job.speed = bytes_since / elapsed
                            if job.speed > 0 and job.total:
                                job.eta = int((job.total - job.downloaded) / job.speed)
                # verifikasi ukuran
                if job.total and job.downloaded < job.total:
                    job.status = "failed"
                    job.error = f"Tidak lengkap: {job.downloaded}/{job.total} byte"
        except Exception as e:
            job.status = "failed"
            job.error = str(e)[:200]
