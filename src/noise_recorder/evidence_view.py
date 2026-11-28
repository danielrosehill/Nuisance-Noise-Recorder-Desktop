"""Evidence view: one video that shows the camera, when, where and what the sound was doing.

Layout (1280 wide): the camera (1280x720) with a caption bar (date and running clock, room,
window state, noise types, location), a scrolling spectrogram of the low band (default
20-500 Hz) and a level bar with its value. Built with ffmpeg from video.mov after the take,
so it never competes with the capture for CPU. The result is C2PA-signed as an edit whose
parent ingredient is the signed capture (video.c2pa.mov), so a verifier sees where it came from.

Levels are dBFS (uncalibrated) unless a calibration offset is set; the caption says which.
"""

from __future__ import annotations

import subprocess
import uuid
from datetime import datetime
from pathlib import Path

W = 1280
SPEC_H = 220


def _y(f: float, low: int, high: int) -> int:
    """Pixel row of frequency f on the (linear) spectrogram, 0 = top."""
    return int(round(SPEC_H * (1 - (f - low) / (high - low))))


def new_child_id() -> str:
    return f"urn:c2pa:{uuid.uuid4()}"


def _caption(meta: dict) -> str:
    parts = [meta.get("room") or "",
             f"Window {meta['windows'].upper()}" if meta.get("windows") else "",
             " / ".join(meta.get("nuisance_types") or []),
             meta.get("location") or ""]
    return "  |  ".join(p for p in parts if p)


def _events_line(meta: dict) -> str:
    ev = meta.get("window_events") or []
    return ("Window changes: " + ", ".join(f"{e['windows']} at {e['t_s']:.0f} s" for e in ev)) if ev else ""


def _tz(meta: dict) -> tuple[str, str]:
    """(IANA zone, 'UTC+2') for the recording."""
    import os
    zone = meta.get("timezone_iana") or ""
    if not zone:
        try:
            zone = Path("/etc/timezone").read_text().strip()
        except OSError:
            zone = os.path.realpath("/etc/localtime").split("zoneinfo/")[-1] if Path("/etc/localtime").exists() else ""
    off = datetime.fromisoformat(meta["start_local"]).utcoffset()
    mins = int(off.total_seconds() // 60) if off is not None else 0
    sign = "+" if mins >= 0 else "-"
    h, m = divmod(abs(mins), 60)
    return zone or "local time", f"UTC{sign}{h}" + (f":{m:02d}" if m else "")


def parent_id(run_dir: Path) -> str | None:
    """Active manifest ID of the signed capture, e.g. urn:c2pa:..."""
    import json
    import c2pa
    p = Path(run_dir) / "video.c2pa.mov"
    if not p.exists():
        return None
    return json.loads(c2pa.Reader(str(p)).json()).get("active_manifest")


def build(run_dir: Path, meta: dict, cfg: dict, child_id: str | None = None, parent: str | None = None,
          low_hz: int = 20, high_hz: int = 500) -> Path:
    import os
    run_dir = Path(run_dir)
    src, out = run_dir / "video.mov", run_dir / "evidence-view.mp4"
    epoch = int(datetime.fromisoformat(meta["start_utc"]).timestamp())
    zone, offset = _tz(meta)
    unit = "dB SPL (calibrated)" if cfg.get("calibration_offset_db") is not None else "dBFS, uncalibrated"
    # Text goes through files: no escaping problems with user text.
    tdir = run_dir / ".evidence-view"
    tdir.mkdir(exist_ok=True)
    (tdir / "tz.txt").write_text(f"{zone}, {offset}")
    (tdir / "where.txt").write_text("  |  ".join(p for p in (meta.get("room"),
                                    f"Window {meta['windows'].upper()}" if meta.get("windows") else "") if p) or " ")
    (tdir / "what.txt").write_text(" / ".join(meta.get("nuisance_types") or []) or " ")
    (tdir / "events.txt").write_text(_events_line(meta) or " ")
    (tdir / "spec.txt").write_text(f"Spectrogram {low_hz}-{high_hz} Hz")
    (tdir / "level.txt").write_text(f"Level ({unit})")
    ids = (f"capture {parent}  ->  this video {child_id}" if parent and child_id
           else f"this video {child_id}" if child_id else "")
    (tdir / "c2pa.txt").write_text(("\u2713 C2PA Content Credentials" + (f"    {ids}" if ids else "")))
    font = "font='DejaVu Sans'"
    bold = "font='DejaVu Sans\\:style=Bold'"
    sr = max(4 * high_hz, 1000)  # resample so the band fills the spectrogram height
    clock = lambda fmt: f"text='%{{pts\\:localtime\\:{epoch}\\:{fmt}}}'"  # noqa: E731
    fc = (
        f"[0:v]scale={W}:720,setsar=1,drawbox=x=0:y=0:w={W}:h=118:color=black@0.55:t=fill,"
        f"drawtext={bold}:fontsize=44:fontcolor=white:x=16:y=8:{clock('%H\\\\\\:%M\\\\\\:%S')},"
        f"drawtext={font}:fontsize=20:fontcolor=white:x=18:y=60:{clock('%d %b %Y')},"
        f"drawtext={font}:fontsize=18:fontcolor=#c8d0d8:x=18:y=88:textfile='{tdir / 'tz.txt'}',"
        f"drawtext={bold}:fontsize=24:fontcolor=white:x=w-tw-16:y=12:textfile='{tdir / 'where.txt'}',"
        f"drawtext={font}:fontsize=20:fontcolor=white:x=w-tw-16:y=50:textfile='{tdir / 'what.txt'}',"
        f"drawtext={font}:fontsize=18:fontcolor=#ffcc80:x=w-tw-16:y=84:textfile='{tdir / 'events.txt'}'[cam];"
        f"[0:a]asplit=2[a1][a2];"
        # Rendered 320 px wide and stretched x4: 25 columns/s gives about 13 s across the screen.
        f"[a1]aresample={sr},showspectrum=s=320x{SPEC_H}:slide=scroll:mode=combined:color=magma:scale=log:"
        f"start={low_hz}:stop={high_hz}:drange=90:gain=2:legend=0:fps=25:overlap=0.75,"
        f"scale={W}:{SPEC_H}:flags=neighbor,format=yuv420p,"
        f"drawtext={font}:fontsize=16:fontcolor=white:x=8:y=4:textfile='{tdir / 'spec.txt'}'"
        + "".join(f",drawtext={font}:fontsize=14:fontcolor=white:x={W - 70}:"
                  f"y={_y(f, low_hz, high_hz) - 8}:text='{f} Hz'" for f in (50, 100, 200, 300, 400))
        + "[spec];"
        f"[a2]showvolume=w=600:h=22:f=0.3:b=1:t=0:v=1:dm=1:p=0.5,scale={W - 240}:44,pad={W}:52:240:4:black,"
        f"drawtext={font}:fontsize=18:fontcolor=white:x=8:y=16:textfile='{tdir / 'level.txt'}',format=yuv420p[vol];"
        f"color=c=#0b3d1e:s={W}x34:r=25,format=yuv420p,"
        f"drawtext={font}:fontsize=15:fontcolor=white:x=12:y=9:textfile='{tdir / 'c2pa.txt'}'[badge];"
        f"[cam][spec][vol][badge]vstack=inputs=4:shortest=1[v]"
    )
    cmd = ["ffmpeg", "-v", "error", "-y", "-i", str(src), "-filter_complex", fc, "-map", "[v]", "-map", "0:a",
           "-c:v", "libx264", "-preset", "veryfast", "-crf", "22", "-pix_fmt", "yuv420p",
           "-c:a", "aac", "-b:a", "192k", "-movflags", "+faststart", str(out)]
    env = dict(os.environ, TZ=zone) if "/" in zone else None  # clock in the recording's zone
    subprocess.run(cmd, check=True, capture_output=True, timeout=3600, env=env)
    for f in tdir.iterdir():
        f.unlink()
    tdir.rmdir()
    return out


def sign(run_dir: Path, meta: dict, cfg: dict, child_id: str | None = None) -> dict:
    """C2PA-sign evidence-view.mp4 as an edit of the signed capture."""
    import json

    import c2pa

    from . import __version__, c2pa_sign

    run_dir = Path(run_dir)
    src, dst, parent = run_dir / "evidence-view.mp4", run_dir / "evidence-view.c2pa.mp4", run_dir / "video.c2pa.mov"
    keys = c2pa_sign.ensure_keys(cfg.get("operator", ""))
    manifest = {
        **({"label": child_id} if child_id else {}),  # the ID printed in the video's C2PA strip
        "claim_generator_info": [{"name": "Nuisance Noise Recorder", "version": __version__}],
        "title": dst.name,
        "assertions": [
            {"label": "c2pa.actions.v2", "data": {"actions": [
                {"action": "c2pa.opened", "parameters": {"ingredientIds": ["capture"]}},
                {"action": "c2pa.edited", "description":
                    "Composited: camera with caption (time, room, window, noise type), low-band spectrogram "
                    "and level meter rendered from the recording's own audio. No content added or removed."}]}},
            {"label": "org.nuisance-noise-recorder.evidence-view",
             "data": {"room": meta.get("room"), "windows": meta.get("windows"),
                      "window_events": meta.get("window_events"), "nuisance_types": meta.get("nuisance_types"),
                      "start_utc": meta.get("start_utc")}},
        ],
    }
    tsa = (cfg.get("c2pa_tsa_url") or "").encode() or None
    signer = c2pa.Signer.from_info(c2pa.C2paSignerInfo(c2pa.C2paSigningAlg.ES256, keys["chain"].read_bytes(),
                                                       keys["key"].read_bytes(), tsa))
    builder = c2pa.Builder(json.dumps(manifest))
    if parent.exists():
        with open(parent, "rb") as p:
            builder.add_ingredient(json.dumps({"title": parent.name, "relationship": "parentOf",
                                               "instance_id": "capture", "label": "capture"}),
                                   "video/quicktime", p)
    with open(src, "rb") as s, open(dst, "w+b") as d:
        builder.sign(signer, "video/mp4", s, d)
    src.unlink()  # keep only the signed evidence view
    res = c2pa_sign.check(dst)
    active = json.loads(c2pa.Reader(str(dst)).json()).get("active_manifest")
    res["manifest_id"] = active
    res["manifest_id_matches_overlay"] = (active == child_id) if child_id else None
    res["parent_manifest_id"] = parent_id(run_dir)
    return res
