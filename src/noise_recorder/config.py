"""User settings, stored as JSON in $XDG_CONFIG_HOME/nuisance-noise-recorder/config.json."""

from __future__ import annotations

import json
import os
from pathlib import Path

from . import APP_ID

CONFIG_DIR = Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config")) / APP_ID
CONFIG_FILE = CONFIG_DIR / "config.json"

DEFAULTS: dict = {
    "runs_dir": str(Path.home() / "Noise-Recordings"),
    "duration_s": 60,
    "sample_rate": 48000,
    "channels": 1,
    "device": "",  # device name as listed by PortAudio; "" = system default
    "input_channel": 1,  # 1-based channel to record: 1 = left (input 1 of an interface), 2 = right
    "rooms": ["Bedroom", "Living room", "Kitchen", "Patio", "Balcony", "Outside"],  # editable list for the Room picker
    "room": "",
    "output_device": "",  # where Listen plays to; "" = system default output
    "operator": "",
    "location": "",
    # Levels are dBFS unless an offset is set (dB to add to dBFS to get dB SPL).
    "calibration_offset_db": None,
    # Optional per-unit frequency-response file (UMIK/REW style "freq dB" lines).
    "calibration_file": "",
    "openrouter_model": "google/gemini-3.8-flash",
    # OPENROUTER_API_KEY in the environment wins over this field.
    "openrouter_api_key": "",
    # C2PA Content Credentials: signed copies audio.c2pa.wav / video.c2pa.mov in each run.
    "c2pa_enabled": True,
    "c2pa_tsa_url": "http://timestamp.digicert.com",  # RFC 3161 TSA embedded in the C2PA signature
    "camera": "",
    "evidence_view": True,  # after a video take: camera + caption + spectrogram + level, C2PA-signed  # V4L2 device, e.g. /dev/video2; "" = audio only
    "rfc3161_enabled": True,
    "rfc3161_tsa_url": "https://freetsa.org/tsr",
    "gpg_sign_key": "",
    "custom_prompts": {},
}


def load() -> dict:
    cfg = dict(DEFAULTS)
    if CONFIG_FILE.exists():
        try:
            cfg.update(json.loads(CONFIG_FILE.read_text()))
        except json.JSONDecodeError:
            pass
    return cfg


def save(cfg: dict) -> None:
    CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    CONFIG_FILE.write_text(json.dumps(cfg, indent=2))
    CONFIG_FILE.chmod(0o600)


def api_key(cfg: dict) -> str:
    return os.environ.get("OPENROUTER_API_KEY") or cfg.get("openrouter_api_key", "")
