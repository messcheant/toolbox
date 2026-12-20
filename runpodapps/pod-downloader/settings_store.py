"""Penyimpanan settings lokal (settings.json).
Token TIDAK pernah dicetak ke log / UI — hanya versi mask-nya yang dikirim ke frontend.
"""
import json
import os

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
SETTINGS_PATH = os.path.join(BASE_DIR, "data", "settings.json")

DEFAULT_MAPPING = {
    "checkpoint": "models/diffusion_models",
    "lora": "models/loras",
    "vae": "models/vae",
    "clip": "models/text_encoders",
    "controlnet": "models/controlnet",
    "embedding": "models/embeddings",
    "custom_node": "custom_nodes",
    "other": "models/other",
}

DEFAULTS = {
    "comfyui_base_path": "/workspace/comfyui",
    "comfyui_port": 8188,
    "huggingface_token": "",
    "civitai_token": "",
    "github_token": "",
    "folder_mapping": dict(DEFAULT_MAPPING),
    # V2: tidak ada lagi setting aria2 manual. Koneksi (-x/-s) ditentukan
    # auto-test per download; yang tersisa di sini hanya jumlah download
    # bersamaan (internal, tidak tampil di Settings).
    "aria2": {
        "concurrent_downloads": 2,
    },
}


def load_settings() -> dict:
    if os.path.exists(SETTINGS_PATH):
        try:
            with open(SETTINGS_PATH, "r", encoding="utf-8") as f:
                data = json.load(f)
            # Gabung dengan default supaya key baru tetap ada
            merged = dict(DEFAULTS)
            merged.update(data)
            merged["folder_mapping"] = {**DEFAULT_MAPPING, **data.get("folder_mapping", {})}
            merged["aria2"] = {**DEFAULTS["aria2"], **data.get("aria2", {})}
            return merged
        except Exception:
            return json.loads(json.dumps(DEFAULTS))
    return json.loads(json.dumps(DEFAULTS))


def save_settings(data: dict) -> dict:
    merged = load_settings()
    for key in ("comfyui_base_path", "comfyui_port",
                "huggingface_token", "civitai_token", "github_token"):
        if key in data:
            merged[key] = data[key]
    if "folder_mapping" in data and isinstance(data["folder_mapping"], dict):
        merged["folder_mapping"].update(data["folder_mapping"])
    if "aria2" in data and isinstance(data["aria2"], dict):
        merged["aria2"].update(data["aria2"])
    os.makedirs(os.path.dirname(SETTINGS_PATH), exist_ok=True)
    with open(SETTINGS_PATH, "w", encoding="utf-8") as f:
        json.dump(merged, f, indent=2, ensure_ascii=False)
    return merged


def mask_token(token: str) -> str:
    """Tampilkan hanya 4 karakter terakhir, sisanya bintang. Token kosong -> ''."""
    if not token:
        return ""
    if len(token) <= 4:
        return "****"
    return "****" + token[-4:]


def public_settings(settings: dict) -> dict:
    """Versi settings yang aman dikirim ke frontend: token di-mask."""
    pub = json.loads(json.dumps(settings))
    for key in ("huggingface_token", "civitai_token", "github_token"):
        pub[key] = mask_token(pub.get(key, ""))
        pub[key + "_set"] = bool(settings.get(key))
    return pub
