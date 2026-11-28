"""Evidence view: one 1920x1080 (16:9) video that shows what the camera saw and what the sound was doing.

Four labelled panels under a header with the program name and version:

    VIDEO     (the camera, half size)        WAVEFORM  (last 10 s, with the 0.5 s level)
    SPECTRUM  (20 Hz - 2 kHz, log axis)      DETAILS   (clock, date, time zone, room, window,
                                                        nuisance type, dBZ / dBA / dBC, C - A,
                                                        40-160 Hz band level)

and a footer strip with both C2PA manifest IDs (signed capture -> this video) and the audio note.

The panels are drawn with matplotlib at 5 frames/s from the take's own audio and piped to ffmpeg,
which overlays the camera. Built after the take, never during capture. The result is C2PA-signed
as an edit whose parent ingredient is the signed capture (video.c2pa.mov).

Audio track of the view: low-pass 2 kHz plus a notch at 1 kHz, for listening. Quiet takes through a
USB-powered interface at full gain carry preamp hiss and a 1 kHz USB-frame comb (measured
2026-11-28: comb 10-14 dB above the floor in window-closed takes, with or without the webcam), which
is distracting on playback while the bass is untouched by the filter. The overlay and the C2PA edit
record say so; the signed capture keeps the unfiltered audio.

Levels are dBFS (uncalibrated) unless a calibration offset is set; the panel says which.
"""

from __future__ import annotations

import io
import json
import os
import subprocess
import uuid
from datetime import datetime, timedelta
from pathlib import Path

import numpy as np

W, H, FPS = 1920, 1080, 5
AUDIO_FILTER = "lowpass=f=2000:poles=2,lowpass=f=2000:poles=2,bandreject=f=1000:width_type=q:w=8"
AUDIO_NOTE = "Audio in this view: low-pass 2 kHz + 1 kHz notch (hiss removed); the source video keeps the unfiltered audio"

# Panel rectangles in pixels (x, y, w, h), origin top-left.
HEADER_H, FOOTER_H, PAD = 56, 44, 16
COL_W = (W - 3 * PAD) // 2
ROW_H = (H - HEADER_H - FOOTER_H - 3 * PAD) // 2
VIDEO = (PAD, HEADER_H + PAD, COL_W, ROW_H)
WAVE = (2 * PAD + COL_W, HEADER_H + PAD, COL_W, ROW_H)
SPEC = (PAD, HEADER_H + 2 * PAD + ROW_H, COL_W, ROW_H)
INFO = (2 * PAD + COL_W, HEADER_H + 2 * PAD + ROW_H, COL_W, ROW_H)
TITLE_H = 34  # panel title bar


def new_child_id() -> str:
    return f"urn:c2pa:{uuid.uuid4()}"


def _tz(meta: dict) -> tuple[str, str]:
    """(IANA zone, 'UTC+2') for the recording."""
    zone = meta.get("timezone_iana") or ""
    if not zone:
        try:
            zone = Path("/etc/timezone").read_text().strip()
        except OSError:
            p = os.path.realpath("/etc/localtime")
            zone = p.split("zoneinfo/")[-1] if "zoneinfo/" in p else ""
    off = datetime.fromisoformat(meta["start_local"]).utcoffset()
    mins = int(off.total_seconds() // 60) if off is not None else 0
    sign = "+" if mins >= 0 else "-"
    h, m = divmod(abs(mins), 60)
    return zone or "local time", f"UTC{sign}{h}" + (f":{m:02d}" if m else "")


def parent_id(run_dir: Path) -> str | None:
    """Active manifest ID of the signed capture, e.g. urn:c2pa:..."""
    import c2pa
    p = Path(run_dir) / "video.c2pa.mov"
    return _manifest_id(p) if p.exists() else None


def _weights(f: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """A and C weighting (power ratios), IEC 61672 analytic curves."""
    f2 = np.maximum(f, 1e-9) ** 2
    ra = (12194 ** 2 * f2 ** 2) / ((f2 + 20.6 ** 2) * np.sqrt((f2 + 107.7 ** 2) * (f2 + 737.9 ** 2)) * (f2 + 12194 ** 2))
    rc = (12194 ** 2 * f2) / ((f2 + 20.6 ** 2) * (f2 + 12194 ** 2))
    a_db = 20 * np.log10(np.maximum(ra, 1e-12)) + 2.0
    c_db = 20 * np.log10(np.maximum(rc, 1e-12)) + 0.06
    return 10 ** (a_db / 10), 10 ** (c_db / 10)


def _audio(src: Path) -> tuple[np.ndarray, int]:
    import soundfile as sf
    raw = subprocess.run(["ffmpeg", "-v", "error", "-i", str(src), "-vn", "-ac", "1", "-ar", "48000", "-f", "wav", "-"],
                         check=True, capture_output=True).stdout
    x, sr = sf.read(io.BytesIO(raw), dtype="float32")
    return x - x.mean(), sr


def _db(p: float) -> float:
    return 10 * np.log10(max(p, 1e-20))


def build(run_dir: Path, meta: dict, cfg: dict, child_id: str | None = None, parent: str | None = None,
          video_src: Path | None = None, source_label: str | None = None, out: Path | None = None) -> Path:
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    from . import __version__

    run_dir = Path(run_dir)
    src = Path(video_src) if video_src else run_dir / "video.mov"
    out = Path(out) if out else run_dir / "evidence-view.mp4"
    x, sr = _audio(src)
    dur = len(x) / sr
    off = cfg.get("calibration_offset_db")
    cal = off if off is not None else 0.0
    unit = "dB SPL" if off is not None else "dBFS (uncalibrated)"
    zone, offset = _tz(meta)
    start_local = datetime.fromisoformat(meta["start_local"])

    # --- figure: fixed artists, updated per frame
    plt.rcParams.update({"font.family": "DejaVu Sans", "text.color": "#e8edf2", "axes.labelcolor": "#c8d0d8",
                         "xtick.color": "#c8d0d8", "ytick.color": "#c8d0d8", "axes.edgecolor": "#5a6470"})
    fig = plt.figure(figsize=(W / 100, H / 100), dpi=100, facecolor="#0d1117")

    def rect(r, title_h=TITLE_H, left=78, bottom=58, right=18, top=14):
        """Plot area inside a panel, leaving room for tick labels and the axis title."""
        x0, y0, w, h = r
        return [(x0 + left) / W, 1 - (y0 + h - bottom) / H, (w - left - right) / W, (h - title_h - top - bottom) / H]

    def panel_title(r, text):
        x0, y0, w, h = r
        fig.patches.append(plt.Rectangle((x0 / W, 1 - (y0 + TITLE_H) / H), w / W, TITLE_H / H,
                                         transform=fig.transFigure, color="#1f2a36", zorder=0))
        fig.text((x0 + 12) / W, 1 - (y0 + TITLE_H / 2) / H, text, fontsize=17, weight="bold",
                 va="center", color="#9fc5ff")

    # header and footer
    fig.patches.append(plt.Rectangle((0, 1 - HEADER_H / H), 1, HEADER_H / H, transform=fig.transFigure,
                                     color="#161b22", zorder=0))
    fig.text(PAD / W, 1 - (HEADER_H / 2) / H, f"Nuisance Noise Recorder v{__version__}", fontsize=22,
             weight="bold", va="center")
    fig.text(1 - PAD / W, 1 - (HEADER_H / 2) / H, "Noise recording", fontsize=20, va="center", ha="right",
             color="#c8d0d8")
    fig.patches.append(plt.Rectangle((0, 0), 1, FOOTER_H / H, transform=fig.transFigure, color="#0b3d1e", zorder=0))
    origin = f"capture {parent}" if parent else (source_label or "")
    ids = (f"{origin}  →  this video {child_id}" if origin and child_id
           else f"this video {child_id}" if child_id else (origin or "not signed"))
    fig.text(PAD / W, (FOOTER_H * 0.68) / H, f"✓ C2PA Content Credentials   {ids}", fontsize=13, va="center")
    fig.text(PAD / W, (FOOTER_H * 0.26) / H, AUDIO_NOTE, fontsize=11, va="center", color="#b7d8c2")

    # VIDEO panel (the camera is overlaid by ffmpeg)
    panel_title(VIDEO, "VIDEO")
    vx, vy, vw, vh = VIDEO
    fig.patches.append(plt.Rectangle((vx / W, 1 - (vy + vh) / H), vw / W, (vh - TITLE_H) / H,
                                     transform=fig.transFigure, color="#000000", zorder=0))

    # WAVEFORM panel
    panel_title(WAVE, "BASS LEVEL  40-160 Hz  (last 10 s; kicks = regular peaks)")
    from scipy.signal import butter, sosfiltfilt
    xb = sosfiltfilt(butter(4, [40, 160], btype="band", fs=sr, output="sos"), x).astype(np.float32)
    axw = fig.add_axes(rect(WAVE))
    axw.set_facecolor("#0d1117")
    win_s = 10.0
    nwave = 1000
    nwave = int(win_s / 0.025)
    tx = np.linspace(-win_s, 0, nwave)
    (wline,) = axw.plot(tx, np.full(nwave, -200.0), color="#4fc3f7", lw=1.5)
    wfill = [axw.fill_between(tx, -200, -200, color="#4fc3f7", alpha=0.25)]
    axw.set_xlim(-win_s, 0)
    hop = int(sr * 0.025)  # 25 ms bass-band RMS, in dB
    nb = len(xb) // hop
    benv = 10 * np.log10(np.mean(xb[: nb * hop].reshape(nb, hop) ** 2, axis=1) + 1e-20) + cal
    blo, bhi = np.percentile(benv, 2) - 3, np.max(benv) + 3
    axw.set_ylim(blo, bhi)
    axw.set_xlabel("seconds before now", fontsize=12)
    axw.set_ylabel(f"bass level ({unit.split(' ')[0]})", fontsize=12)
    axw.tick_params(labelsize=12)
    axw.grid(alpha=0.2)

    # SPECTRUM panel
    panel_title(SPEC, "SPECTRUM  20 Hz - 2 kHz  (last 3 s, 1/12-octave smoothed)")
    axs = fig.add_axes(rect(SPEC))
    axs.set_facecolor("#0d1117")
    nfft = sr  # 1 s window, 1 Hz bins
    freqs = np.fft.rfftfreq(nfft, 1 / sr)
    band = (freqs >= 20) & (freqs <= 2000)
    hann = np.hanning(nfft).astype(np.float32)
    norm = (hann ** 2).sum() * sr
    grid = np.geomspace(20, 2000, 400)
    lo_i = np.searchsorted(freqs, grid * 2 ** (-1 / 24))
    hi_i = np.maximum(np.searchsorted(freqs, grid * 2 ** (1 / 24)), lo_i + 1)

    def smooth(P):  # 1/12-octave average on the log grid
        c = np.concatenate([[0.0], np.cumsum(P)])
        return (c[hi_i] - c[lo_i]) / (hi_i - lo_i)

    def spectrum(t_end):  # mean power per Hz over the last 3 s (1 s windows, 50 % overlap)
        acc, n = 0.0, 0
        for k in range(5):
            e = t_end - k * 0.5
            s = x[max(0, int((e - 1) * sr)):max(0, int(e * sr))][-nfft:]
            if len(s) == nfft:
                acc = acc + np.abs(np.fft.rfft(s * hann)) ** 2 * 2 / norm
                n += 1
        return acc / n if n else np.full(len(freqs), 1e-20)

    (sline,) = axs.semilogx(grid, np.full(len(grid), -120.0), color="#4fc3f7", lw=2)
    axs.axvspan(40, 160, color="#ffb74d", alpha=0.12)
    axs.set_xlim(20, 2000)
    axs.set_xticks([20, 50, 100, 200, 500, 1000, 2000])
    axs.set_xticklabels(["20", "50", "100", "200", "500", "1k", "2k"], fontsize=12)
    axs.set_xlabel("frequency (Hz)   shaded: 40-160 Hz (kick drum band)", fontsize=12)
    axs.set_ylabel(f"level ({unit.split(' ')[0]} per Hz)", fontsize=12)
    axs.grid(alpha=0.25, which="both")
    # y-range from the whole take so it does not jump around
    specs = [10 * np.log10(smooth(spectrum(t)) + 1e-20) + cal
             for t in np.linspace(min(3, dur), dur, min(30, max(2, int(dur))))]
    if specs:
        allv = np.concatenate(specs)
        axs.set_ylim(np.percentile(allv, 1) - 3, np.max(allv) + 3)

    # DETAILS panel (text)
    panel_title(INFO, "DETAILS")
    ix, iy, iw, ih = INFO
    fx = lambda px: (ix + px) / W  # noqa: E731
    fy = lambda py: 1 - (iy + TITLE_H + py) / H  # noqa: E731
    t_clock = fig.text(fx(20), fy(50), "", fontsize=50, weight="bold", va="center")
    t_date = fig.text(fx(420), fy(36), "", fontsize=22, va="center")
    fig.text(fx(420), fy(70), f"{zone}, {offset}", fontsize=18, va="center", color="#c8d0d8")
    rows = [("Room", meta.get("room") or "not recorded"),
            ("Window", (meta.get("windows") or "not recorded").capitalize()),
            ("Nuisance", " / ".join(meta.get("nuisance_types") or []) or "not recorded")]
    if meta.get("location"):
        rows.append(("Location", meta["location"]))
    y = 128
    for k, v in rows:
        fig.text(fx(20), fy(y), k, fontsize=18, color="#9fc5ff", va="center")
        fig.text(fx(170), fy(y), v, fontsize=18, va="center")
        y += 34
    t_events = fig.text(fx(20), fy(y), "", fontsize=15, color="#ffcc80", va="center")
    y += 44
    labels = ["dBZ (flat)", "dBA", "dBC", "C - A gap", "40-160 Hz"]
    colx = [20, 190, 360, 530, 700]
    for lx, lab in zip(colx, labels):
        fig.text(fx(lx), fy(y), lab, fontsize=15, color="#9fc5ff", va="center")
    t_vals = [fig.text(fx(lx), fy(y + 40), "", fontsize=28, weight="bold", va="center") for lx in colx]
    note = ("Levels over the last 1 s. Relative, not calibrated (dBFS: 0 = the loudest\nthe recorder can take, so "
            "values are negative). Compare them within this video.\ndBC keeps the bass, dBA discounts it: a C - A gap "
            "above about 10 dB points\nto low-frequency noise.") if off is None else (
            "Levels over the last 1 s, dB SPL (calibrated). dBC keeps the bass, dBA discounts it: a C - A gap above "
            "about 10 dB points to low-frequency noise.")
    fig.text(fx(20), fy(y + 110), note, fontsize=12, color="#c8d0d8", va="center", linespacing=1.35)

    # per-frame metrics
    wa, wc = _weights(freqs)
    bass = (freqs >= 40) & (freqs <= 160)
    events = meta.get("window_events") or []

    # --- ffmpeg: panels at FPS from stdin, camera overlaid into the VIDEO panel
    cam_w = vw - 8
    cam_h = int(round(cam_w * 9 / 16 / 2) * 2)
    if cam_h > vh - TITLE_H - 8:
        cam_h = (vh - TITLE_H - 8) // 2 * 2
        cam_w = int(round(cam_h * 16 / 9 / 2) * 2)
    cam_x = vx + (vw - cam_w) // 2
    cam_y = vy + TITLE_H + (vh - TITLE_H - cam_h) // 2
    fc = (f"[1:v]fps=25,format=yuv420p[bg];[0:v]scale={cam_w}:{cam_h}:force_original_aspect_ratio=decrease,"
          f"pad={cam_w}:{cam_h}:(ow-iw)/2:(oh-ih)/2:black,setsar=1[cam];"
          f"[bg][cam]overlay={cam_x}:{cam_y}:shortest=1[v];[0:a]{AUDIO_FILTER}[a]")
    cmd = ["ffmpeg", "-v", "error", "-y", "-i", str(src),
           "-f", "rawvideo", "-pix_fmt", "rgba", "-s", f"{W}x{H}", "-r", str(FPS), "-i", "-",
           "-filter_complex", fc, "-map", "[v]", "-map", "[a]",
           "-c:v", "libx264", "-preset", "veryfast", "-crf", "22", "-pix_fmt", "yuv420p",
           "-c:a", "aac", "-b:a", "192k", "-movflags", "+faststart", "-t", f"{dur:.3f}", str(out)]
    proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stderr=subprocess.PIPE)
    try:
        nframes = int(np.ceil(dur * FPS))
        for i in range(nframes):
            t = i / FPS
            now = start_local + timedelta(seconds=t)
            t_clock.set_text(now.strftime("%H:%M:%S"))
            t_date.set_text(now.strftime("%d %b %Y"))
            past = [e for e in events if e.get("t_s", 0) <= t]
            t_events.set_text(f"Window changed: {past[-1]['windows']} at {past[-1]['t_s']:.0f} s" if past else "")
            # bass level: last 10 s
            e1 = int(t / 0.025)
            seg = np.full(nwave, np.nan)
            chunk = benv[max(0, e1 - nwave):e1]
            if len(chunk):
                seg[-len(chunk):] = chunk
            wline.set_ydata(seg)
            wfill[0].remove()
            wfill[0] = axw.fill_between(tx, blo, np.nan_to_num(seg, nan=blo), color="#4fc3f7", alpha=0.25)
            # spectrum and levels over the last 1 s
            s1 = x[max(0, int((t - 1) * sr)):int(t * sr)] if t > 0 else x[:0]
            s1 = s1[-nfft:]
            if len(s1) < nfft:
                s1 = np.concatenate([np.zeros(nfft - len(s1), dtype=np.float32), s1])
            P = np.abs(np.fft.rfft(s1 * hann)) ** 2 * 2 / norm  # power per Hz
            sline.set_ydata(10 * np.log10(smooth(spectrum(t)) + 1e-20) + cal)
            z = _db(P.sum()) + cal
            a = _db((P * wa).sum()) + cal
            c = _db((P * wc).sum()) + cal
            b = _db(P[bass].sum()) + cal
            for tv, val in zip(t_vals, (z, a, c, c - a, b)):
                tv.set_text(f"{val:.1f}")
            fig.canvas.draw()
            proc.stdin.write(fig.canvas.buffer_rgba())
        proc.stdin.close()
        err = proc.stderr.read().decode(errors="replace")
        if proc.wait() != 0:
            raise RuntimeError(f"ffmpeg failed: {err[-800:]}")
    finally:
        plt.close(fig)
        if proc.poll() is None:
            proc.kill()
    return out


def sign(run_dir: Path, meta: dict, cfg: dict, child_id: str | None = None,
         src: Path | None = None, dst: Path | None = None, parent: Path | None = None) -> dict:
    """C2PA-sign the evidence view as an edit of its source (the signed capture, or any source video)."""
    import c2pa

    from . import __version__, c2pa_sign

    run_dir = Path(run_dir)
    src = Path(src) if src else run_dir / "evidence-view.mp4"
    dst = Path(dst) if dst else src.with_name(src.stem + ".c2pa.mp4")
    parent = Path(parent) if parent else run_dir / "video.c2pa.mov"
    keys = c2pa_sign.ensure_keys(cfg.get("operator", ""))
    manifest = {
        **({"label": child_id} if child_id else {}),  # the ID printed in the video's C2PA strip
        "claim_generator_info": [{"name": "Nuisance Noise Recorder", "version": __version__}],
        "title": dst.name,
        "assertions": [
            {"label": "c2pa.actions.v2", "data": {"actions": [
                {"action": "c2pa.opened", "parameters": {"ingredientIds": ["capture"]}},
                {"action": "c2pa.edited", "description":
                    "Evidence view (1920x1080): camera resized into a VIDEO panel; WAVEFORM, SPECTRUM and "
                    "DETAILS panels (time, room, window, nuisance type, dBZ/dBA/dBC levels) rendered from the "
                    "recording's own audio. Audio track filtered for listening: " + AUDIO_FILTER +
                    ". No content added or removed; the parent capture is unfiltered."}]}},
            {"label": "org.nuisance-noise-recorder.evidence-view",
             "data": {"layout_version": __version__, "audio_filter": AUDIO_FILTER,
                      "room": meta.get("room"), "windows": meta.get("windows"),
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
                                   {".mov": "video/quicktime", ".mp4": "video/mp4"}.get(parent.suffix.lower(), "video/mp4"), p)
    with open(src, "rb") as s, open(dst, "w+b") as d:
        builder.sign(signer, "video/mp4", s, d)
    src.unlink()  # keep only the signed evidence view
    res = c2pa_sign.check(dst)
    active = json.loads(c2pa.Reader(str(dst)).json()).get("active_manifest")
    res["manifest_id"] = active
    res["manifest_id_matches_overlay"] = (active == child_id) if child_id else None
    res["parent_manifest_id"] = _manifest_id(parent) if parent.exists() else None
    res["parent_file"] = parent.name
    return res


def _manifest_id(path: Path) -> str | None:
    import c2pa
    try:
        return json.loads(c2pa.Reader(str(path)).json()).get("active_manifest")
    except Exception:  # not a C2PA file
        return None
