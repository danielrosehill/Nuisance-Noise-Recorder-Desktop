"""Capture from a PortAudio input to 24-bit WAV, with a live buffer for the meters.

The callback only copies blocks into a queue; a writer thread puts them on disk, so
the GUI never touches the audio thread. Monitor mode (path=None) feeds the meters
without writing anything. Listen (set_listen) plays the input to an output device for
headphone monitoring through the computer; it never touches what is written to disk.
"""

from __future__ import annotations

import queue
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

import numpy as np
import sounddevice as sd
import soundfile as sf


@dataclass
class CaptureStats:
    frames: int = 0
    sum_sq: float = 0.0
    peak: float = 0.0
    clipped: int = 0
    overflows: int = 0
    status_messages: list = field(default_factory=list)


class Recorder:
    def __init__(self, device: int | None, samplerate: int, channels: int = 1,
                 path: Path | None = None, duration_s: float | None = None,
                 wav_tags: dict | None = None, live_seconds: float = 4.0,
                 input_channel: int | None = None):
        """input_channel: 0-based channel of a multi-channel input to keep (e.g. 0 = input 1
        of a 2-input interface with one mic). None keeps `channels` channels as delivered."""
        self.device = device
        self.input_channel = input_channel
        self.requested_samplerate = samplerate
        self.channels = 1 if input_channel is not None else channels
        self.path = path
        self.duration_s = duration_s
        self.wav_tags = wav_tags or {}
        self.live_seconds = live_seconds
        self.stats = CaptureStats()
        self.samplerate = samplerate
        self.start_utc: datetime | None = None
        self.end_utc: datetime | None = None
        self.start_monotonic: float | None = None
        self.error: str | None = None
        self._q: queue.Queue = queue.Queue()
        self._lock = threading.Lock()
        self._live = np.zeros(1)
        self._stream: sd.InputStream | None = None
        self._writer: threading.Thread | None = None
        self._done = threading.Event()
        self._target_frames: int | None = None
        # Headphone monitoring through the computer (software playthrough).
        self._out = None  # pw-loopback or pacat subprocess while listening
        self._via_loopback = False
        self._feed_listen = False
        self._play_q: queue.Queue = queue.Queue(maxsize=400)
        self.listen_gain = 1.0
        self.listening = False

    # ---- lifecycle -------------------------------------------------------------
    def _open_stream(self, rate: int) -> sd.InputStream:
        n = self.channels if self.input_channel is None else max(2, self.input_channel + 1)
        return sd.InputStream(device=self.device, samplerate=rate, channels=n,
                              dtype="float32", callback=self._callback, blocksize=0)

    def start(self) -> None:
        try:
            self._stream = self._open_stream(self.requested_samplerate)
            self.samplerate = self.requested_samplerate
        except sd.PortAudioError:
            # Device can't do the requested rate; fall back to its native rate.
            rate = int(sd.query_devices(self.device, "input")["default_samplerate"])
            self._stream = self._open_stream(rate)
            self.samplerate = rate
        self._live = np.zeros(int(self.samplerate * self.live_seconds), dtype=np.float32)
        if self.duration_s:
            self._target_frames = int(round(self.duration_s * self.samplerate))
        if self.path is not None:
            self._writer = threading.Thread(target=self._write_loop, daemon=True)
            self._writer.start()
        self.start_utc = datetime.now(timezone.utc)
        self.start_monotonic = time.monotonic()
        self._stream.start()

    # ---- listen (software monitoring) -------------------------------------------
    def set_listen(self, on: bool, sink: str | None = None) -> None:
        """Hear the input in headphones on a sound-server sink (None = default output).

        Preferred route: `pw-loopback`, a PipeWire-level loopback from the capture source to
        the sink, so playback never depends on this process keeping up. Tested 2026-11-28 with
        no gaps; the earlier in-app routes cut in and out (second PortAudio stream: silence;
        pacat fed from the input callback: dropouts at 40 ms latency). Fallback when the input
        is not a sound-server source or pw-loopback is missing: pacat fed from the callback."""
        import shutil
        import subprocess
        if on and self._out is None:
            src = self._source_name()
            if src and shutil.which("pw-loopback"):
                pos = "FR" if self.input_channel == 1 else "FL"
                cmd = ["pw-loopback", "-n", "nnrec-listen", "-C", src, "-c", "1", "-m", "[ MONO ]",
                       "-i", f"audio.position=[ {pos} ]", "-l", "60"]
                if sink:
                    cmd += ["-P", sink]
                self._out = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                self._via_loopback = True
            else:
                if not shutil.which("pacat"):
                    raise RuntimeError("Listen needs pw-loopback (PipeWire) or pacat (pulseaudio-utils).")
                cmd = ["pacat", "--playback", "--raw", "--format=float32le", f"--rate={self.samplerate}",
                       "--channels=1", "--latency-msec=200", "--client-name=Nuisance Noise Recorder (listen)"]
                if sink:
                    cmd.append(f"--device={sink}")
                self._out = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL,
                                             stderr=subprocess.DEVNULL)
                self._via_loopback = False
                self._play_q = queue.Queue(maxsize=400)
                threading.Thread(target=self._listen_loop, args=(self._out, self._play_q), daemon=True).start()
        elif not on and self._out is not None:
            if not self._via_loopback:
                self._play_q.put(None)
            try:
                self._out.terminate()
            except OSError:
                pass
            self._out = None
        self.listening = self._out is not None
        # The loopback gets its audio from the sound server, not from this process.
        self._feed_listen = self.listening and not self._via_loopback

    def set_listen_volume(self, gain: float) -> None:
        """Headphone volume (1.0 = unity). Loopback: set on its playback stream; pacat: in-process."""
        self.listen_gain = gain
        if not (self._out is not None and self._via_loopback):
            return
        import json as _json
        import subprocess
        try:
            out = subprocess.run(["pactl", "-f", "json", "list", "sink-inputs"], capture_output=True,
                                 text=True, timeout=3).stdout
            for s in _json.loads(out or "[]"):
                if s.get("properties", {}).get("node.name") == "output.nnrec-listen":
                    subprocess.run(["pactl", "set-sink-input-volume", str(s["index"]),
                                    f"{max(0, int(gain * 100))}%"], timeout=3)
        except (OSError, subprocess.SubprocessError, ValueError):
            pass

    def _source_name(self) -> str | None:
        """Sound-server source name for the input, or None for direct ALSA devices."""
        import subprocess
        try:
            name = sd.query_devices(self.device if self.device is not None else sd.default.device[0])["name"]
        except Exception:
            return None
        if name.startswith("alsa_input") or name.startswith("bluez_input"):
            return name
        if name in ("Default Source", "default", "pulse", "pipewire"):
            try:
                return subprocess.run(["pactl", "get-default-source"], capture_output=True, text=True,
                                      timeout=3).stdout.strip() or None
            except (OSError, subprocess.SubprocessError):
                return None
        return None

    def _listen_loop(self, proc, q):
        while True:
            block = q.get()
            if block is None:
                break
            try:
                proc.stdin.write((block * self.listen_gain).astype("<f4").tobytes())
                proc.stdin.flush()
            except (BrokenPipeError, OSError, ValueError):
                break

    def stop(self) -> None:
        self.set_listen(False)
        if self._stream is not None:
            try:
                self._stream.stop()
                self._stream.close()
            except sd.PortAudioError:
                pass
        if self.end_utc is None:
            self.end_utc = datetime.now(timezone.utc)
        self._q.put(None)
        if self._writer is not None:
            self._writer.join(timeout=10)
        self._done.set()

    @property
    def finished(self) -> bool:
        """True once a timed recording has captured all its frames."""
        return self._target_frames is not None and self.stats.frames >= self._target_frames

    def wait(self, timeout: float | None = None) -> bool:
        deadline = None if timeout is None else time.monotonic() + timeout
        while not self.finished:
            if deadline and time.monotonic() > deadline:
                return False
            time.sleep(0.05)
        self.stop()
        return True

    # ---- audio thread ----------------------------------------------------------
    def _callback(self, indata, frames, time_info, status):
        if status:
            self.stats.overflows += 1
            if len(self.stats.status_messages) < 50:
                self.stats.status_messages.append(str(status))
        block = indata.copy() if self.input_channel is None else indata[:, [self.input_channel]].copy()
        if self._target_frames is not None:
            remaining = self._target_frames - self.stats.frames
            if remaining <= 0:
                raise sd.CallbackStop
            block = block[:remaining]
        mono = block.mean(axis=1)
        st = self.stats
        st.frames += len(block)
        st.sum_sq += float(np.dot(mono, mono))
        a = float(np.max(np.abs(block))) if len(block) else 0.0
        st.peak = max(st.peak, a)
        st.clipped += int(np.sum(np.abs(block) >= 0.999))
        with self._lock:
            n = len(mono)
            if n >= len(self._live):
                self._live[:] = mono[-len(self._live):]
            else:
                self._live = np.roll(self._live, -n)
                self._live[-n:] = mono
        if self._feed_listen:
            try:
                self._play_q.put_nowait(mono.astype(np.float32))
            except queue.Full:  # listener behind: drop audio rather than build up latency
                pass
        if self.path is not None:
            self._q.put(block)
        if self._target_frames is not None and st.frames >= self._target_frames:
            self.end_utc = datetime.now(timezone.utc)
            raise sd.CallbackStop

    def _write_loop(self):
        try:
            with sf.SoundFile(str(self.path), "w", samplerate=self.samplerate,
                              channels=self.channels, subtype="PCM_24", format="WAV") as f:
                for k, v in self.wav_tags.items():
                    try:
                        setattr(f, k, str(v)[:1000])
                    except Exception:  # libsndfile refuses some tags for some formats
                        pass
                while True:
                    block = self._q.get()
                    if block is None:
                        break
                    f.write(block)
        except Exception as e:  # surfaced to the GUI
            self.error = f"writer: {e}"

    # ---- live data -------------------------------------------------------------
    def live(self, n: int) -> np.ndarray:
        with self._lock:
            return self._live[-n:].copy()

    def elapsed(self) -> float:
        return self.stats.frames / self.samplerate if self.samplerate else 0.0

    def leq_dbfs(self) -> float:
        if not self.stats.frames:
            return float("-inf")
        return 10 * np.log10(max(self.stats.sum_sq / self.stats.frames, 1e-20))
