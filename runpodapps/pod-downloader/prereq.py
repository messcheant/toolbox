"""Pemeriksaan kebutuhan dasar Pod Downloader (V2).

Dijalankan sekali saat server start (thread background, tidak memblokir)
dan saat tombol "Periksa Lagi" diklik di Dashboard.

Urutan pemeriksaan:
1. Python packages (fastapi, uvicorn, requests, psutil, python-multipart)
2. aria2c
3. git
4. ComfyUI (<base>/main.py)
5. Folder model (dari folder_mapping)
6. Ruang disk (peringatan kalau sisa < 5 GB)

Mode:
- Auto-install AKTIF hanya kalau env POD_DOWNLOADER_AUTO_INSTALL=1
  atau env RUNPOD_POD_ID ada (pod RunPod). Di mode ini yang belum ada
  di-download / di-install dulu (apt install aria2/git, git clone ComfyUI).
- Selain itu mode CHECK-ONLY: hanya melaporkan status, TIDAK install
  atau clone apa pun. Ini yang jalan di VM Muse saat testing, supaya
  ComfyUI tidak ter-clone di VM ini.

Yang TIDAK pernah di-download otomatis: file model, token, custom nodes.
"""
import json
import os
import shutil
import subprocess
import threading
import time

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DATA_DIR = os.path.join(BASE_DIR, "data")
STATE_PATH = os.path.join(DATA_DIR, "prereq.json")

REQUIRED_PACKAGES = [
    ("fastapi", "fastapi"),
    ("uvicorn", "uvicorn"),
    ("requests", "requests"),
    ("psutil", "psutil"),
    ("multipart", "python-multipart"),
]

DISK_WARN_GB = 5


def auto_install_enabled() -> bool:
    return (os.environ.get("POD_DOWNLOADER_AUTO_INSTALL") == "1"
            or bool(os.environ.get("RUNPOD_POD_ID")))


class PrereqChecker:
    def __init__(self, settings_getter, log_fn=None):
        self.settings_getter = settings_getter
        self.log_fn = log_fn
        self.lock = threading.Lock()
        self.running = False
        self.state = self._load_state()

    # -- state
    def _load_state(self):
        try:
            with open(STATE_PATH, encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            return {"items": [], "log": [], "checked_at": None,
                    "auto_install": auto_install_enabled()}

    def _save_state(self):
        try:
            os.makedirs(DATA_DIR, exist_ok=True)
            with open(STATE_PATH, "w", encoding="utf-8") as f:
                json.dump(self.state, f, indent=2, ensure_ascii=False)
        except Exception:
            pass

    def get_status(self):
        return dict(self.state, running=self.running,
                    auto_install=auto_install_enabled())

    def _log(self, text):
        self.state.setdefault("log", []).insert(0, {
            "time": time.strftime("%Y-%m-%d %H:%M:%S"), "text": text})
        self.state["log"] = self.state["log"][:20]
        if self.log_fn:
            self.log_fn(text)

    def _set_item(self, item_id, name, status, detail):
        items = self.state.setdefault("items", [])
        for it in items:
            if it["id"] == item_id:
                it.update({"name": name, "status": status, "detail": detail})
                break
        else:
            items.append({"id": item_id, "name": name, "status": status, "detail": detail})
        self._save_state()

    # -- jalankan pemeriksaan (di thread background)
    def run_async(self):
        with self.lock:
            if self.running:
                return False
            self.running = True
        t = threading.Thread(target=self._run, daemon=True)
        t.start()
        return True

    def _run(self):
        try:
            auto = auto_install_enabled()
            self.state["auto_install"] = auto
            self._log("Pemeriksaan kebutuhan dasar dimulai"
                      + (" (auto-install aktif)" if auto else " (check-only)"))
            self._check_python(auto)
            self._check_aria2(auto)
            self._check_git(auto)
            self._check_comfyui(auto)
            self._check_folders()
            self._check_disk()
            self.state["checked_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
            self._save_state()
            self._log("Pemeriksaan kebutuhan dasar selesai")
        finally:
            self.running = False

    # -- tiap item
    def _check_python(self, auto):
        missing = []
        for mod, pkg in REQUIRED_PACKAGES:
            try:
                __import__(mod)
            except Exception:
                missing.append(pkg)
        if not missing:
            self._set_item("python", "Python packages", "ok",
                           "fastapi, uvicorn, requests, psutil, python-multipart terinstal")
            return
        if not auto:
            self._set_item("python", "Python packages", "missing",
                           f"Belum terinstal: {', '.join(missing)} (check-only, tidak di-install)")
            return
        self._set_item("python", "Python packages", "downloading",
                       f"Meng-install: {', '.join(missing)}…")
        self._log(f"Install Python packages: {', '.join(missing)}")
        try:
            import sys
            r = subprocess.run(
                [sys.executable, "-m", "pip", "install", "-r",
                 os.path.join(BASE_DIR, "requirements.txt")],
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=600)
            still = [pkg for mod, pkg in REQUIRED_PACKAGES
                     if _import_fails(mod)]
            if r.returncode == 0 and not still:
                self._set_item("python", "Python packages", "ok", "Semua terinstal")
            else:
                self._set_item("python", "Python packages", "failed",
                               f"Install gagal / masih kurang: {', '.join(still) or 'lihat log'}")
        except Exception as e:
            self._set_item("python", "Python packages", "failed", f"Install gagal: {e}"[:150])

    def _check_aria2(self, auto):
        if shutil.which("aria2c"):
            try:
                v = subprocess.check_output(["aria2c", "--version"], text=True,
                                            timeout=5).splitlines()[0].strip()
            except Exception:
                v = "terinstal"
            self._set_item("aria2", "aria2c", "ok", v)
            return
        if not auto:
            self._set_item("aria2", "aria2c", "missing",
                           "Tidak ditemukan — akan di-install otomatis di RunPod; "
                           "sementara memakai downloader Python")
            return
        self._set_item("aria2", "aria2c", "downloading", "Install via apt…")
        self._log("Install aria2c via apt")
        if _apt_install(["aria2"]):
            self._set_item("aria2", "aria2c", "ok", "Terinstal via apt")
        else:
            self._set_item("aria2", "aria2c", "failed",
                           "apt install gagal — memakai downloader Python")

    def _check_git(self, auto):
        if shutil.which("git"):
            self._set_item("git", "git", "ok", "Terinstal")
            return
        if not auto:
            self._set_item("git", "git", "missing",
                           "Tidak ditemukan — akan di-install otomatis di RunPod")
            return
        self._set_item("git", "git", "downloading", "Install via apt…")
        if _apt_install(["git"]):
            self._set_item("git", "git", "ok", "Terinstal via apt")
        else:
            self._set_item("git", "git", "failed",
                           "apt install gagal — download ComfyUI tidak bisa jalan")

    def _check_comfyui(self, auto):
        settings = self.settings_getter()
        base = settings.get("comfyui_base_path", "/workspace/comfyui")
        main_py = os.path.join(base, "main.py")
        if os.path.exists(main_py):
            self._set_item("comfyui", "ComfyUI", "ok", f"Terinstal di {base}")
            return
        if not auto:
            self._set_item("comfyui", "ComfyUI", "missing",
                           f"Tidak ditemukan di {base} — auto-download hanya jalan "
                           "di RunPod (POD_DOWNLOADER_AUTO_INSTALL=1)")
            return
        if not shutil.which("git"):
            self._set_item("comfyui", "ComfyUI", "failed",
                           "git tidak tersedia, tidak bisa clone ComfyUI")
            return
        if os.path.exists(base) and os.listdir(base):
            self._set_item("comfyui", "ComfyUI", "failed",
                           f"Folder {base} sudah ada isinya tapi bukan ComfyUI — "
                           "periksa Base Path di Settings")
            return
        self._set_item("comfyui", "ComfyUI", "downloading",
                       "Download ComfyUI dari GitHub…")
        self._log("Download ComfyUI: git clone comfyanonymous/ComfyUI")
        try:
            r = subprocess.run(
                ["git", "clone", "--depth", "1",
                 "https://github.com/comfyanonymous/ComfyUI", base],
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=600)
            if r.returncode != 0 or not os.path.exists(main_py):
                self._set_item("comfyui", "ComfyUI", "failed",
                               "git clone gagal — cek koneksi pod")
                return
            # Install requirements ComfyUI, tapi JANGAN install ulang torch
            # kalau torch sudah bisa di-import (template PyTorch sudah bawa).
            req = os.path.join(base, "requirements.txt")
            try:
                import torch  # noqa: F401
                torch_ok = True
            except Exception:
                torch_ok = False
            if os.path.exists(req):
                import sys
                if torch_ok:
                    filtered = os.path.join(DATA_DIR, "comfyui-requirements-no-torch.txt")
                    os.makedirs(DATA_DIR, exist_ok=True)
                    with open(req, encoding="utf-8") as f:
                        lines = [l for l in f
                                 if not l.strip().lower().startswith("torch")]
                    with open(filtered, "w", encoding="utf-8") as f:
                        f.writelines(lines)
                    req = filtered
                    self._log("ComfyUI: torch sudah ada, install requirements tanpa torch")
                subprocess.run(
                    [sys.executable, "-m", "pip", "install", "-r", req],
                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=900)
            self._set_item("comfyui", "ComfyUI", "ok", f"Terinstal di {base}")
        except Exception as e:
            self._set_item("comfyui", "ComfyUI", "failed", f"Download gagal: {e}"[:150])

    def _check_folders(self):
        settings = self.settings_getter()
        base = settings.get("comfyui_base_path", "/workspace/comfyui")
        mapping = settings.get("folder_mapping", {})
        if not os.path.isdir(base):
            self._set_item("folders", "Folder model", "missing",
                           f"Base path {base} belum ada (ComfyUI belum terinstal)")
            return
        made = 0
        for folder in mapping.values():
            path = os.path.join(base, folder)
            if not os.path.isdir(path):
                try:
                    os.makedirs(path, exist_ok=True)
                    made += 1
                except Exception:
                    pass
        self._set_item("folders", "Folder model", "ok",
                       f"{len(mapping)} folder siap" + (f" ({made} baru dibuat)" if made else ""))

    def _check_disk(self):
        settings = self.settings_getter()
        base = settings.get("comfyui_base_path", "/workspace/comfyui")
        path = base if os.path.exists(base) else ("/workspace" if os.path.exists("/workspace") else BASE_DIR)
        try:
            usage = shutil.disk_usage(path)
            free_gb = usage.free / 1024 / 1024 / 1024
            if free_gb < DISK_WARN_GB:
                self._set_item("disk", "Ruang disk", "warning",
                               f"Sisa {free_gb:.1f} GB di {path} — di bawah {DISK_WARN_GB} GB")
            else:
                self._set_item("disk", "Ruang disk", "ok",
                               f"Sisa {free_gb:.1f} GB di {path}")
        except Exception as e:
            self._set_item("disk", "Ruang disk", "failed", f"Tidak bisa dicek: {e}"[:120])


def _import_fails(mod):
    try:
        __import__(mod)
        return False
    except Exception:
        return True


def _apt_install(packages):
    """apt-get install; coba langsung, kalau gagal coba dengan sudo. Return True kalau berhasil."""
    for prefix in ([], ["sudo"]):
        try:
            r = subprocess.run(prefix + ["apt-get", "install", "-y"] + packages,
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                               timeout=600)
            if r.returncode == 0:
                return True
        except Exception:
            continue
    return False
