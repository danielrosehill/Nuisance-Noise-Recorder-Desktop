"""Webcam capture with ffmpeg (V4L2 video + sound-server audio) into a MOV next to the WAV.

The MOV carries H.264 video and the same microphone channel as uncompressed 24-bit PCM, so
the sound in the video is not degraded. ffmpeg runs as a separate process and is stopped by
sending "q" on stdin, which closes the file cleanly.
"""

from __future__ import annotations

import shutil
import subprocess
import threading
from pathlib import Path

# Low-rate JPEG stream on stdout for the on-screen preview (a webcam can only be opened by one
# process, so the recording ffmpeg feeds the preview too).
PREVIEW_OUT = ["-map", "0:v", "-vf", "fps=8,scale=640:-2", "-c:v", "mjpeg", "-q:v", "6",
               "-f", "image2pipe", "pipe:1"]


class _Frames:
    """Keep the latest JPEG from an ffmpeg image2pipe stdout."""

    def __init__(self, stream):
        self.latest: bytes | None = None
        threading.Thread(target=self._read, args=(stream,), daemon=True).start()

    def _read(self, stream):
        buf = b""
        while True:
            chunk = stream.read(65536)
            if not chunk:
                break
            buf += chunk
            while True:
                s = buf.find(b"\xff\xd8")
                e = buf.find(b"\xff\xd9", s + 2) if s >= 0 else -1
                if s < 0 or e < 0:
                    break
                self.latest = buf[s:e + 2]
                buf = buf[e + 2:]
            if len(buf) > 4_000_000:
                buf = b""


def _input(device: str, size: str = "1280x720", fps: int = 30) -> list[str]:
    # MJPEG input: USB webcams usually manage full frame rate at 720p only in MJPEG mode.
    return ["-f", "v4l2", "-input_format", "mjpeg", "-framerate", str(fps), "-video_size", size, "-i", device]


class Preview:
    """Camera preview only (no file), for framing the shot while monitoring."""

    def __init__(self, device: str):
        self.proc = subprocess.Popen(["ffmpeg", "-v", "error", *_input(device), *PREVIEW_OUT],
                                     stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        self.frames = _Frames(self.proc.stdout)

    def stop(self):
        if self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(5)
            except subprocess.TimeoutExpired:
                self.proc.kill()


def list_cameras() -> list[dict]:
    """V4L2 capture devices, one per physical camera (the first node of each)."""
    out, seen = [], set()
    for node in sorted(Path("/sys/class/video4linux").glob("video*"), key=lambda p: int(p.name[5:])):
        name = (node / "name").read_text().strip() if (node / "name").exists() else node.name
        index = (node / "index").read_text().strip() if (node / "index").exists() else "0"
        if index != "0" or name in seen:  # metadata nodes and second nodes of the same camera
            continue
        seen.add(name)
        out.append({"device": f"/dev/{node.name}", "name": name})
    return out


def controls(device: str) -> dict:
    """Focus and zoom controls the camera offers (via v4l2-ctl), e.g. {'focus_absolute': {...}}."""
    if not shutil.which("v4l2-ctl"):
        return {}
    out = subprocess.run(["v4l2-ctl", "-d", device, "--list-ctrls"], capture_output=True, text=True).stdout
    res = {}
    for line in out.splitlines():
        parts = line.split()
        if not parts or parts[0] not in ("focus_absolute", "focus_automatic_continuous", "zoom_absolute"):
            continue
        kv = dict(p.split("=", 1) for p in parts if "=" in p)
        res[parts[0]] = {k: int(v) for k, v in kv.items() if k in ("min", "max", "step", "default", "value")
                         and v.lstrip("-").isdigit()}
    return res


def set_control(device: str, name: str, value: int) -> None:
    subprocess.run(["v4l2-ctl", "-d", device, "-c", f"{name}={int(value)}"], capture_output=True, timeout=5)


def snapshot(device: str, dest: Path) -> Path:
    """One frame from the camera as JPEG, to check framing before recording."""
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "v4l2", "-i", device, "-frames:v", "1",
                    "-update", "1", str(dest)], check=True, capture_output=True, timeout=20)
    return dest


class VideoCapture:
    def __init__(self, device: str, path: Path, source: str | None, channel: int | None,
                 duration_s: float | None = None, size: str = "1280x720", fps: int = 30):
        if not shutil.which("ffmpeg"):
            raise RuntimeError("Video needs ffmpeg.")
        cmd = ["ffmpeg", "-v", "error", "-y", *_input(device, size, fps)]
        if source:
            cmd += ["-f", "pulse", "-i", source]
        if duration_s:
            cmd += ["-t", str(duration_s)]
        if source:
            pick = "c0=c1" if channel == 1 else "c0=c0"
            cmd += ["-af", f"pan=mono|{pick}", "-c:a", "pcm_s24le", "-ar", "48000"]
        cmd += ["-map", "0:v"] + (["-map", "1:a"] if source else [])
        cmd += ["-c:v", "libx264", "-preset", "veryfast", "-crf", "20", "-pix_fmt", "yuv420p", str(path)]
        cmd += (["-t", str(duration_s)] if duration_s else []) + PREVIEW_OUT  # -t is per output
        self.cmd, self.path = cmd, Path(path)
        self.proc: subprocess.Popen | None = None
        self.frames: _Frames | None = None

    def start(self) -> None:
        self.proc = subprocess.Popen(self.cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                     stderr=subprocess.PIPE)
        self.frames = _Frames(self.proc.stdout)

    def stop(self, timeout: float = 15) -> str | None:
        """Stop cleanly; return ffmpeg's error output if it failed, else None."""
        if self.proc is None:
            return None
        if self.proc.poll() is None:
            try:
                self.proc.stdin.write(b"q")
                self.proc.stdin.flush()
            except (BrokenPipeError, OSError):
                pass
            try:
                self.proc.wait(timeout)
            except subprocess.TimeoutExpired:
                self.proc.terminate()
                self.proc.wait(5)
        err = self.proc.stderr.read().decode(errors="replace").strip() if self.proc.stderr else ""
        return err if (self.proc.returncode not in (0, 255) or not self.path.exists()) else None
