"""Pod Downloader V2 — FastAPI app untuk RunPod ComfyUI.
Dashboard + Download Single + Download Batch (txt/md) + Settings.
Auto-test aria2 per download, pemeriksaan kebutuhan dasar saat start.
Jalankan:  python main.py   (uvicorn 0.0.0.0:8899)
"""
import json
import os
import platform
import shutil
import socket
import subprocess
import sys
import threading
import time

import psutil
import requests
from fastapi import FastAPI, File, UploadFile, Request
from fastapi.responses import HTMLResponse, FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from downloader import (DownloadManager, detect_source, detect_type,
                        filename_for_item, filename_from_url, parse_batch, resolve_dest)
from prereq import PrereqChecker
from settings_store import load_settings, save_settings, public_settings

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DATA_DIR = os.path.join(BASE_DIR, "data")
HISTORY_PATH = os.path.join(DATA_DIR, "history.json")
ACTIVITY_PATH = os.path.join(DATA_DIR, "activity.json")
COMFY_LOG_PATH = os.path.join(DATA_DIR, "comfyui.log")
BOOT_TIME = time.time()

app = FastAPI(title="Pod Downloader V1")
app.mount("/static", StaticFiles(directory=os.path.join(BASE_DIR, "static")), name="static")


# ---------------------------------------------------------------- history / activity
def _load_json(path, default):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return default


def _save_json(path, data):
    os.makedirs(DATA_DIR, exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2, ensure_ascii=False)


def log_activity(text: str):
    items = _load_json(ACTIVITY_PATH, [])
    items.insert(0, {"time": time.strftime("%Y-%m-%d %H:%M:%S"), "text": text})
    _save_json(ACTIVITY_PATH, items[:50])


def on_job_finish(job):
    hist = _load_json(HISTORY_PATH, [])
    hist.insert(0, {**job.to_dict(), "finished_at": job.finished_at or time.strftime("%Y-%m-%d %H:%M:%S")})
    _save_json(HISTORY_PATH, hist[:200])
    log_activity(f"{job.name}: {job.status}" + (f" — {job.error}" if job.error and job.status == "failed" else ""))


manager = DownloadManager(load_settings, on_finish=on_job_finish, on_log=log_activity)
prereq = PrereqChecker(load_settings, log_fn=log_activity)
# Pemeriksaan kebutuhan dasar jalan di background saat server start.
threading.Thread(target=prereq.run_async, daemon=True).start()


# ---------------------------------------------------------------- models
class SingleDownload(BaseModel):
    url: str
    name: str = ""
    type: str = ""
    dest_path: str = ""
    filename: str = ""
    use_token: bool = True
    mode: str = "resume"  # skip / overwrite / resume


class BatchStart(BaseModel):
    items: list = []
    mode: str = "resume"


class SettingsIn(BaseModel):
    comfyui_base_path: str = ""
    comfyui_port: int = 8188
    huggingface_token: str = ""
    civitai_token: str = ""
    github_token: str = ""
    folder_mapping: dict = {}
    # Token kosong dari frontend berarti "jangan ubah" — ditangani di endpoint.
    # (V2: tidak ada lagi setting aria2 manual — koneksi ditentukan auto-test.)


class TokenTest(BaseModel):
    provider: str  # huggingface | civitai | github


# ---------------------------------------------------------------- helpers
def _gpu_info():
    info = {"available": False, "name": "Tidak ada GPU / nvidia-smi tidak ditemukan",
            "vram_used": "-", "vram_total": "-", "driver_version": "-",
            "cuda_version": "-", "temperature": "-", "utilization": "-"}
    if shutil.which("nvidia-smi"):
        try:
            out = subprocess.check_output(
                ["nvidia-smi", "--query-gpu=name,driver_version,memory.used,memory.total,temperature.gpu,utilization.gpu",
                 "--format=csv,noheader"], text=True, timeout=5)
            parts = [x.strip() for x in out.strip().split(",")]
            if len(parts) >= 6:
                info.update({"available": True, "name": parts[0], "driver_version": parts[1],
                             "vram_used": parts[2], "vram_total": parts[3],
                             "temperature": parts[4] + " °C", "utilization": parts[5]})
        except Exception:
            pass
        try:
            # Baris header nvidia-smi: "NVIDIA-SMI ... Driver Version: xxx  CUDA Version: x.y"
            head = subprocess.check_output(["nvidia-smi"], text=True, timeout=5)
            for line in head.splitlines():
                if "CUDA Version:" in line:
                    info["cuda_version"] = line.split("CUDA Version:")[-1].strip().split()[0]
                if "Driver Version:" in line:
                    info["driver_version"] = line.split("Driver Version:")[-1].strip().split()[0]
        except Exception:
            pass
    return info


def _torch_info():
    try:
        import torch
        cuda_available = False
        device_name = "-"
        try:
            cuda_available = bool(torch.cuda.is_available())
            if cuda_available and torch.cuda.device_count() > 0:
                device_name = torch.cuda.get_device_name(0)
        except Exception:
            pass
        return {"available": True, "version": getattr(torch, "__version__", "-"),
                "cuda_version": getattr(getattr(torch, "version", None), "cuda", None) or "-",
                "cudnn_version": getattr(getattr(torch.backends, "cudnn", None), "version", lambda: "-")() if hasattr(getattr(torch.backends, "cudnn", None), "version") else "-",
                "cuda_available": cuda_available, "device_count": int(torch.cuda.device_count()) if hasattr(torch.cuda, "device_count") else 0,
                "device_name": device_name}
    except Exception:
        return {"available": False, "version": "tidak terinstal", "cuda_version": "-",
                "cudnn_version": "-", "cuda_available": False, "device_count": 0, "device_name": "-"}


def _pod_info():
    mem = psutil.virtual_memory()
    disk = shutil.disk_usage("/workspace" if os.path.exists("/workspace") else BASE_DIR)
    try:
        cpu_model = ""
        with open("/proc/cpuinfo", encoding="utf-8", errors="ignore") as f:
            for line in f:
                if line.startswith("model name"):
                    cpu_model = line.split(":", 1)[1].strip()
                    break
    except Exception:
        cpu_model = platform.processor() or "-"
    return {
        "hostname": socket.gethostname(),
        "os": f"{platform.system()} {platform.release()} ({platform.machine()})",
        "python_version": sys.version.split()[0],
        "cpu_model": cpu_model or "-",
        "cpu_count": psutil.cpu_count(logical=True),
        "cpu_percent": psutil.cpu_percent(interval=0.1),
        "ram_used": _human(mem.used), "ram_total": _human(mem.total),
        "ram_percent": mem.percent,
        "disk_used": _human(disk.used), "disk_total": _human(disk.total),
        "disk_free": _human(disk.free),
        "disk_path": "/workspace" if os.path.exists("/workspace") else BASE_DIR,
        "uptime_seconds": int(time.time() - BOOT_TIME),
        "system_uptime_seconds": int(time.time() - psutil.boot_time()),
        "gpu": _gpu_info(),
        "torch": _torch_info(),
    }


def _comfyui_status(settings):
    port = int(settings.get("comfyui_port", 8188))
    running = False
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=1):
            running = True
    except Exception:
        running = False
    proc = False
    for p in psutil.process_iter(["cmdline"]):
        try:
            cmd = " ".join(p.info.get("cmdline") or [])
            if _is_comfy_cmd(cmd):
                proc = True
                break
        except Exception:
            pass
    return {"running": running, "process": proc, "port": port,
            "base_path": settings.get("comfyui_base_path"),
            "installed": os.path.exists(os.path.join(settings.get("comfyui_base_path", ""), "main.py"))}


def _human(n):
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if n < 1024:
            return f"{n:.1f} {unit}"
        n /= 1024
    return f"{n:.1f} PB"


# ---------------------------------------------------------------- routes
@app.get("/", response_class=HTMLResponse)
def index():
    with open(os.path.join(BASE_DIR, "static", "index.html"), encoding="utf-8") as f:
        return f.read()


@app.get("/api/dashboard")
def dashboard():
    settings = load_settings()
    return {
        "pod": _pod_info(),
        "comfyui": _comfyui_status(settings),
        "prereq": prereq.get_status(),
        "settings": {"comfyui_base_path": settings.get("comfyui_base_path")},
    }


@app.get("/api/prereq")
def get_prereq():
    return prereq.get_status()


@app.post("/api/prereq/check")
def check_prereq():
    started = prereq.run_async()
    return {"ok": True, "started": started,
            "message": "Pemeriksaan dimulai." if started
                       else "Pemeriksaan sedang berjalan."}


@app.get("/api/settings")
def get_settings():
    return public_settings(load_settings())


@app.post("/api/settings")
def post_settings(body: dict):
    # Token kosong = jangan ubah token yang sudah tersimpan (frontend kirim mask ****).
    current = load_settings()
    data = dict(body)
    for key in ("huggingface_token", "civitai_token", "github_token"):
        if not data.get(key) or data[key].startswith("****"):
            data[key] = current.get(key, "")
    saved = save_settings(data)
    log_activity("Settings disimpan")
    return public_settings(saved)


@app.post("/api/settings/test-token")
def test_token(body: TokenTest):
    settings = load_settings()
    provider = body.provider
    token = {"huggingface": settings.get("huggingface_token"),
             "civitai": settings.get("civitai_token"),
             "github": settings.get("github_token")}.get(provider, "")
    if not token:
        return {"ok": False, "message": f"Token {provider} belum diisi."}
    try:
        if provider == "huggingface":
            r = requests.get("https://huggingface.co/api/whoami",
                             headers={"Authorization": f"Bearer {token}"}, timeout=10)
            return {"ok": r.status_code == 200,
                    "message": "Token HuggingFace valid." if r.status_code == 200
                               else f"Token ditolak (HTTP {r.status_code})."}
        if provider == "civitai":
            r = requests.get("https://civitai.com/api/v1/models?limit=1",
                             headers={"Authorization": f"Bearer {token}"}, timeout=10)
            return {"ok": r.status_code == 200,
                    "message": "Token Civitai diterima (HTTP 200)." if r.status_code == 200
                               else f"Civitai menolak (HTTP {r.status_code})."}
        if provider == "github":
            r = requests.get("https://api.github.com/user",
                             headers={"Authorization": f"token {token}"}, timeout=10)
            return {"ok": r.status_code == 200,
                    "message": "Token GitHub valid." if r.status_code == 200
                               else f"Token ditolak (HTTP {r.status_code})."}
    except Exception as e:
        return {"ok": False, "message": f"Tidak bisa menghubungi {provider}: {str(e)[:120]}"}
    return {"ok": False, "message": "Provider tidak dikenal."}


@app.get("/api/activity")
def activity():
    return _load_json(ACTIVITY_PATH, [])[:20]


# -- download single
@app.post("/api/downloads/single")
def download_single(body: SingleDownload):
    settings = load_settings()
    url = body.url.strip()
    if not (url.startswith("http://") or url.startswith("https://")):
        return {"ok": False, "message": "Link tidak valid."}
    filename = body.filename.strip() or filename_for_item(body.name, url)
    # Civitai ?fileId=... tidak ada nama file di URL -> pakai nama yang diisi user
    if filename in ("", "file.bin"):
        return {"ok": False, "message": "Nama file tidak bisa ditebak dari link ini — isi Nama File."}
    type_ = body.type.strip() or detect_type(url + " " + body.name, filename)
    dest = resolve_dest(settings["comfyui_base_path"], settings["folder_mapping"],
                        type_, body.dest_path, filename)
    name = body.name.strip() or filename
    job = manager.add(name, url, dest, type_, detect_source(url), body.use_token, body.mode)
    log_activity(f"Download dimulai: {name}")
    return {"ok": True, "job": job.to_dict()}


@app.get("/api/downloads")
def list_downloads():
    return manager.list_jobs()


@app.post("/api/downloads/{job_id}/pause")
def pause_dl(job_id: str):
    return {"ok": manager.pause(job_id)}


@app.post("/api/downloads/{job_id}/resume")
def resume_dl(job_id: str):
    return {"ok": manager.resume(job_id)}


@app.post("/api/downloads/{job_id}/cancel")
def cancel_dl(job_id: str):
    return {"ok": manager.cancel(job_id)}


@app.post("/api/downloads/{job_id}/retry")
def retry_dl(job_id: str):
    job = manager.get(job_id)
    if not job:
        return {"ok": False, "message": "Job tidak ditemukan."}
    job.mode = "resume"
    return {"ok": manager.resume(job_id)}


# -- batch
@app.post("/api/batch/parse")
async def batch_parse(request: Request, file: UploadFile = File(None)):
    text = ""
    if file is not None:
        raw = await file.read()
        text = raw.decode("utf-8", errors="ignore")
    else:
        body = await request.json()
        text = body.get("text", "")
    items = parse_batch(text)
    # lengkapi info tiap item: tipe terdeteksi + path lengkap
    settings = load_settings()
    for it in items:
        if it["valid"]:
            fn = filename_for_item(it["name"], it["url"])
            it["filename"] = fn
            it["type"] = detect_type(it["url"] + " " + it["name"], fn)
            it["dest_file"] = resolve_dest(settings["comfyui_base_path"],
                                           settings["folder_mapping"], it["type"],
                                           it["dest_path"], fn)
            it["exists"] = os.path.exists(it["dest_file"])
    return {"items": items, "total": len(items),
            "valid": sum(1 for i in items if i["valid"])}


@app.post("/api/batch/start")
def batch_start(body: BatchStart):
    settings = load_settings()
    started = []
    for it in body.items:
        if not it.get("valid"):
            continue
        url = it["url"]
        fn = it.get("filename") or filename_for_item(it.get("name", ""), url)
        type_ = it.get("type") or detect_type(url + " " + it.get("name", ""), fn)
        dest = it.get("dest_file") or resolve_dest(
            settings["comfyui_base_path"], settings["folder_mapping"], type_,
            it.get("dest_path", ""), fn)
        job = manager.add(it.get("name") or fn, url, dest, type_,
                          detect_source(url), True, body.mode)
        started.append(job.to_dict())
    log_activity(f"Batch dimulai: {len(started)} item")
    return {"ok": True, "started": started}


# -- comfyui control
@app.get("/api/comfyui/status")
def comfyui_status():
    return _comfyui_status(load_settings())


def _is_comfy_cmd(cmd: str) -> bool:
    """True hanya kalau cmdline benar-benar menjalankan main.py ComfyUI,
    misal `python /workspace/comfyui/main.py --listen ...`.
    Shell / perintah lain yang kebetulan menyebut kata 'comfyui' tidak dihitung."""
    low = cmd.lower()
    return "comfyui/main.py" in low or "/comfyui/main.py" in low or "comfyui\\main.py" in low


def _comfyui_pids():
    pids = []
    for p in psutil.process_iter(["pid", "cmdline"]):
        try:
            cmd = " ".join(p.info.get("cmdline") or [])
            if _is_comfy_cmd(cmd):
                pids.append(p.info["pid"])
        except Exception:
            pass
    return pids


def _external_comfy_log_path(settings):
    """Cari file log ComfyUI yang sudah jalan dari luar aplikasi.

    Kalau ComfyUI di-start dari terminal / template RunPod, stdout-nya
    biasanya dialihkan ke sebuah file — file itulah yang bisa dibaca.
    Kalau stdout-nya /dev/null, terminal, atau pipe, log lama tidak bisa
    diambil lagi (Linux tidak menyimpan stdout proses lain).
    """
    base = settings.get("comfyui_base_path", "/workspace/comfyui")
    candidates = [
        os.path.join(base, "comfyui.log"),
        os.path.join(base, "user", "comfyui.log"),
        os.path.join("/workspace", "comfyui.log"),
        "/tmp/comfyui.log",
    ]
    # Cek stdout (fd 1) dan stderr (fd 2) proses ComfyUI yang sedang jalan.
    for pid in _comfyui_pids():
        for fd in ("1", "2"):
            try:
                target = os.readlink(f"/proc/{pid}/fd/{fd}")
                if target.startswith("/") and os.path.isfile(target) and target not in ("/dev/null",):
                    candidates.insert(0, target)
            except Exception:
                pass
    for path in candidates:
        if os.path.isfile(path) and os.path.getsize(path) > 0:
            return path
    return None


@app.get("/api/comfyui/logs")
def comfyui_logs(lines: int = 200):
    settings = load_settings()
    # 1. Log yang dicatat aplikasi ini (ComfyUI di-start dari tombol Start/Restart)
    if os.path.exists(COMFY_LOG_PATH) and os.path.getsize(COMFY_LOG_PATH) > 0:
        try:
            with open(COMFY_LOG_PATH, encoding="utf-8", errors="ignore") as f:
                all_lines = f.readlines()
            return {"exists": True, "source": "app (data/comfyui.log)",
                    "lines": [l.rstrip("\n") for l in all_lines[-max(1, lines):]], "message": ""}
        except Exception as e:
            return {"exists": False, "lines": [], "message": f"Tidak bisa membaca log: {e}"}
    # 2. ComfyUI sudah jalan dari luar — coba baca file log-nya
    ext = _external_comfy_log_path(settings)
    if ext:
        try:
            with open(ext, encoding="utf-8", errors="ignore") as f:
                all_lines = f.readlines()
            return {"exists": True, "source": f"file eksternal ({ext})",
                    "lines": [l.rstrip("\n") for l in all_lines[-max(1, lines):]], "message": ""}
        except Exception as e:
            return {"exists": False, "lines": [], "message": f"Tidak bisa membaca log eksternal {ext}: {e}"}
    # 3. Tidak ada log yang bisa dibaca
    running = _comfyui_status(settings)["running"]
    if running:
        return {"exists": False, "lines": [],
                "message": "ComfyUI sedang jalan, tapi log lamanya tidak bisa ditangkap — output-nya tidak dialihkan ke file (kemungkinan ke terminal / /dev/null). Log baru akan tercatat kalau ComfyUI di-restart dari tombol Restart di aplikasi ini."}
    return {"exists": False, "lines": [], "message": "Log belum tersedia — start ComfyUI dari aplikasi ini supaya log tercatat di data/comfyui.log."}


@app.post("/api/comfyui/logs/clear")
def comfyui_logs_clear():
    try:
        os.makedirs(DATA_DIR, exist_ok=True)
        open(COMFY_LOG_PATH, "w", encoding="utf-8").close()
        return {"ok": True, "message": "Log ComfyUI dibersihkan."}
    except Exception as e:
        return {"ok": False, "message": str(e)}


def _start_comfyui(settings):
    base = settings.get("comfyui_base_path", "/workspace/comfyui")
    main_py = os.path.join(base, "main.py")
    os.makedirs(DATA_DIR, exist_ok=True)
    logf = open(COMFY_LOG_PATH, "a", encoding="utf-8")
    subprocess.Popen(["python3", main_py, "--listen", "0.0.0.0",
                      "--port", str(settings.get("comfyui_port", 8188))],
                     stdout=logf, stderr=subprocess.STDOUT,
                     start_new_session=True)


@app.post("/api/comfyui/{action}")
def comfyui_action(action: str):
    settings = load_settings()
    base = settings.get("comfyui_base_path", "/workspace/comfyui")
    main_py = os.path.join(base, "main.py")
    if action == "start":
        if not os.path.exists(main_py):
            return {"ok": False, "message": f"ComfyUI tidak ditemukan di {base} — periksa Base Path di Settings."}
        _start_comfyui(settings)
        log_activity("ComfyUI di-start")
        return {"ok": True, "message": "ComfyUI di-start. Log tercatat di data/comfyui.log."}
    if action in ("stop", "restart"):
        stopped = 0
        for p in psutil.process_iter(["cmdline"]):
            try:
                cmd = " ".join(p.info.get("cmdline") or [])
                if _is_comfy_cmd(cmd):
                    p.terminate()
                    stopped += 1
            except Exception:
                pass
        log_activity(f"ComfyUI di-stop ({stopped} proses)")
        if action == "restart":
            if not os.path.exists(main_py):
                return {"ok": False, "message": f"ComfyUI tidak ditemukan di {base}."}
            time.sleep(1)
            _start_comfyui(settings)
            log_activity("ComfyUI di-restart")
            return {"ok": True, "message": "ComfyUI di-restart. Log tercatat di data/comfyui.log."}
        return {"ok": True, "message": f"ComfyUI di-stop ({stopped} proses)."}
    return {"ok": False, "message": "Aksi tidak dikenal."}


if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="0.0.0.0", port=8899)
