"""Entry point. No arguments opens the GUI; subcommands print JSON for scripts and agents."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from . import APP_ID, APP_NAME, __version__, config

DESKTOP_ENTRY = """[Desktop Entry]
Type=Application
Name={name}
GenericName=Noise recorder and analyser
Comment=Record, analyse and seal nuisance-noise samples
Exec={exec_}
Icon=audio-input-microphone
Terminal=false
Categories=AudioVideo;Audio;Utility;
Keywords=noise;nuisance;spectrum;decibel;microphone;
"""


def _print(obj):
    print(json.dumps(obj, indent=2, default=str))


def cmd_devices(a):
    from . import devices
    _print(devices.list_inputs())


def cmd_record(a):
    from . import devices, runs
    from .recorder import Recorder
    cfg = config.load()
    idx = a.device if a.device is not None else devices.find(cfg.get("device", ""))
    run_dir = runs.new_run_dir(Path(a.runs_dir or cfg["runs_dir"]), a.title)
    from datetime import datetime, timezone
    ch = a.input_channel if a.input_channel is not None else int(cfg.get("input_channel", 1) or 1)
    rec = Recorder(idx, a.samplerate or cfg["sample_rate"], cfg.get("channels", 1), run_dir / "audio.wav",
                   a.seconds, runs.wav_tags(a.title, datetime.now(timezone.utc)),
                   input_channel=(ch - 1) if ch else None)
    rec.start()
    vcap = None
    if a.camera:
        from . import video
        vcap = video.VideoCapture(a.camera, run_dir / "video.mov", rec._source_name(), rec.input_channel, a.seconds)
        vcap.start()
    rec.wait(timeout=a.seconds + 30)
    video_info = None
    if vcap:
        video_info = {"camera": a.camera, "file": "video.mov", "ffmpeg_command": vcap.cmd, "error": vcap.stop()}
    form = {"title": a.title, "location": a.location or cfg.get("location", ""), "notes": a.notes,
            "operator": cfg.get("operator", ""), "windows": a.windows,
            "room": a.room, "nuisance_types": [s.strip() for s in a.nuisance.split(",") if s.strip()]}
    _print(runs.finalise(run_dir, rec, idx, cfg, form, video_info))


def cmd_analyse(a):
    from . import analysis
    cfg = config.load()
    src = Path(a.path)
    wav = next(src.glob("*.wav")) if src.is_dir() else src
    out = Path(a.out) if a.out else (src / "addenda" / "analysis-cli" if src.is_dir() else src.with_suffix("") )
    res = analysis.analyse(wav, out, background=a.background,
                           calibration_offset=cfg.get("calibration_offset_db"),
                           calibration_file=cfg.get("calibration_file") or None)
    _print({"out": str(out), "summary": analysis.summary_text(res.result).splitlines()})


def cmd_evidence_view(a):
    """Evidence view for any video (e.g. a phone clip): render, then optionally C2PA-sign."""
    import hashlib
    from datetime import datetime
    from . import evidence_view
    cfg = config.load()
    src = Path(a.video).resolve()
    out_dir = Path(a.out or src.parent)
    out_dir.mkdir(parents=True, exist_ok=True)
    start = datetime.fromisoformat(a.start_local) if a.start_local else datetime.fromtimestamp(src.stat().st_mtime).astimezone()
    meta = {"start_local": start.isoformat(), "start_utc": start.astimezone().isoformat(), "room": a.room,
            "windows": a.windows, "nuisance_types": [s.strip() for s in a.nuisance.split(",") if s.strip()],
            "location": a.location, "window_events": []}
    if a.timezone:
        meta["timezone_iana"] = a.timezone
    h = hashlib.sha256(src.read_bytes()).hexdigest()
    parent_id = evidence_view._manifest_id(src)
    child = evidence_view.new_child_id() if a.sign else None
    label = f"source {src.name} (SHA-256 {h[:16]}...)"
    view = out_dir / (src.stem + ".evidence-view.mp4")
    evidence_view.build(out_dir, meta, cfg, child, parent_id, video_src=src, source_label=label, out=view)
    res = {"view": str(view), "source": str(src), "source_sha256": h}
    if a.sign:
        res |= evidence_view.sign(out_dir, meta, cfg, child, src=view, parent=src)
        res["view"] = str(view.with_name(view.stem + ".c2pa.mp4"))
    _print(res)


def cmd_verify(a):
    from . import manifest
    rep = manifest.verify(Path(a.run_dir))
    _print(rep)
    sys.exit(0 if rep["ok"] else 1)


def cmd_ai(a):
    from . import openrouter
    cfg = config.load()
    prompt = a.prompt or openrouter.PRESETS[a.preset]
    res = openrouter.evaluate(Path(a.run_dir), prompt, a.model or cfg["openrouter_model"], config.api_key(cfg),
                              cfg, include_metrics=not a.no_metrics, structured=not a.markdown)
    _print({k: v for k, v in res.items() if k != "markdown"})


def cmd_export(a):
    from . import runs
    run = Path(a.run_dir)
    dest = Path(a.dest) if a.dest else run.with_suffix(".zip")
    _print({"zip": str(runs.export_zip(run, dest))})


def cmd_install_desktop(a):
    import shutil
    exe = shutil.which("nnrec") or f"{sys.executable} -m noise_recorder"
    exec_ = f"{a.exec_prefix} {exe}".strip()
    d = Path.home() / ".local/share/applications"
    d.mkdir(parents=True, exist_ok=True)
    f = d / f"{APP_ID}.desktop"
    f.write_text(DESKTOP_ENTRY.format(name=APP_NAME, exec_=exec_))
    _print({"desktop_file": str(f), "exec": exec_})


def main(argv=None):
    ap = argparse.ArgumentParser(prog="nnrec", description=f"{APP_NAME} {__version__}. No subcommand opens the GUI.")
    ap.add_argument("--version", action="version", version=__version__)
    sub = ap.add_subparsers(dest="cmd")

    sub.add_parser("gui", help="open the desktop app (default)")
    sub.add_parser("devices", help="list input devices").set_defaults(fn=cmd_devices)

    r = sub.add_parser("record", help="record, analyse and seal a run without the GUI")
    r.add_argument("--seconds", type=float, default=60)
    r.add_argument("--device", type=int, help="PortAudio device index (see `nnrec devices`)")
    r.add_argument("--samplerate", type=int)
    r.add_argument("--title", default="")
    r.add_argument("--location", default="")
    r.add_argument("--notes", default="")
    r.add_argument("--windows", default="", help="window/door state, e.g. closed")
    r.add_argument("--room", default="", help="room, e.g. Bedroom")
    r.add_argument("--camera", default="", help="also record video from this V4L2 device, e.g. /dev/video2")
    r.add_argument("--nuisance", default="", help="comma-separated noise types, e.g. 'Bar / amplified music'")
    r.add_argument("--input-channel", type=int, help="1-based channel to record: 1 = left (default), 2 = right")
    r.add_argument("--runs-dir")
    r.set_defaults(fn=cmd_record)

    an = sub.add_parser("analyse", help="analyse a WAV or run folder (writes to addenda/ for runs)")
    an.add_argument("path")
    an.add_argument("--background", help="background take of the same spot without the nuisance")
    an.add_argument("--out")
    an.set_defaults(fn=cmd_analyse)

    ev = sub.add_parser("evidence-view", help="render (and optionally C2PA-sign) an evidence view for any video")
    ev.add_argument("video")
    ev.add_argument("--start-local", help="recording start, ISO 8601 with offset (default: file mtime)")
    ev.add_argument("--timezone", help="IANA zone for the caption, e.g. Asia/Jerusalem")
    ev.add_argument("--room", default="")
    ev.add_argument("--windows", default="", help="open / closed")
    ev.add_argument("--nuisance", default="", help="comma-separated noise types")
    ev.add_argument("--location", default="")
    ev.add_argument("--out", help="output folder (default: next to the video)")
    ev.add_argument("--sign", action="store_true", help="C2PA-sign the view with the source as its parent ingredient")
    ev.set_defaults(fn=cmd_evidence_view)
    v = sub.add_parser("verify", help="re-hash a run and check its timestamp and signature")
    v.add_argument("run_dir")
    v.set_defaults(fn=cmd_verify)

    ai = sub.add_parser("ai", help="ask an OpenRouter audio model to evaluate a run")
    ai.add_argument("run_dir")
    from .openrouter import PRESETS
    ai.add_argument("--preset", choices=list(PRESETS), default=next(iter(PRESETS)))
    ai.add_argument("--prompt", help="custom prompt (overrides --preset)")
    ai.add_argument("--model")
    ai.add_argument("--no-metrics", action="store_true", help="don't send the measured metrics")
    ai.add_argument("--markdown", action="store_true", help="free Markdown instead of structured JSON")
    ai.set_defaults(fn=cmd_ai)

    e = sub.add_parser("export", help="zip a run folder")
    e.add_argument("run_dir")
    e.add_argument("--dest")
    e.set_defaults(fn=cmd_export)

    i = sub.add_parser("install-desktop", help="add a launcher to the application menu")
    i.add_argument("--exec-prefix", default="", help="command to wrap the launch in, e.g. a secrets injector")
    i.set_defaults(fn=cmd_install_desktop)

    a = ap.parse_args(argv)
    if getattr(a, "fn", None):
        a.fn(a)
    else:
        from .gui import run
        sys.exit(run())


if __name__ == "__main__":
    main()
