"""PySide6 + pyqtgraph desktop app: Record, Analysis, AI evaluation, Settings, About."""

from __future__ import annotations

import json
import sys
from concurrent.futures import Future, ThreadPoolExecutor
from datetime import datetime, timezone
from importlib import resources
from pathlib import Path

import numpy as np
import pyqtgraph as pg
from PySide6.QtCore import QRectF, Qt, QTimer, QUrl
from PySide6.QtGui import QDesktopServices, QFont, QPixmap
from PySide6.QtWidgets import (
    QApplication, QButtonGroup, QScrollArea, QToolButton, QCheckBox, QComboBox, QDoubleSpinBox, QFileDialog, QFormLayout, QGridLayout, QGroupBox,
    QHBoxLayout, QHeaderView, QLabel, QLineEdit, QMainWindow, QMessageBox, QPlainTextEdit, QProgressBar,
    QPushButton, QSpinBox, QSplitter, QTableWidget, QTableWidgetItem, QTabWidget, QTextBrowser, QVBoxLayout,
    QWidget,
)
from scipy import signal

from . import APP_NAME, __version__, analysis, config, devices, manifest, openrouter, runs, video
from .recorder import Recorder

pg.setConfigOptions(antialias=True, background="#111418", foreground="#d0d4da")

FFT_N = 8192
WATERFALL_ROWS = 200  # at 20 fps = 10 s of history
ROOM_ICONS = {"Bedroom": "🛏", "Living room": "🛋", "Kitchen": "🍳", "Patio": "🪴", "Balcony": "🌇",
              "Outside": "🌳", "Office": "💻", "Bathroom": "🛁", "Hallway": "🚪"}
NUISANCE_TYPES = ["Bar / amplified music", "Construction", "Traffic", "Mechanical hum / HVAC",
                  "Neighbours / voices", "Dogs / animals", "Aircraft", "Other"]
RANGES = {"0-500 Hz": 500, "0-2 kHz": 2000, "0-8 kHz": 8000, "Full": None}


def _db(x):
    return 10 * np.log10(np.maximum(x, 1e-20))


def big_label(text="--", size=20):
    lab = QLabel(text)
    f = QFont()
    f.setPointSize(size)
    f.setBold(True)
    lab.setFont(f)
    lab.setAlignment(Qt.AlignCenter)
    return lab


class Background:
    """Run callables off the GUI thread; deliver results on it via a polling timer."""

    def __init__(self, parent):
        self.pool = ThreadPoolExecutor(max_workers=2)
        self.jobs: list[tuple[Future, callable, callable]] = []
        self.timer = QTimer(parent)
        self.timer.timeout.connect(self._poll)
        self.timer.start(100)

    def run(self, fn, on_done, on_fail):
        self.jobs.append((self.pool.submit(fn), on_done, on_fail))

    def _poll(self):
        for job in [j for j in self.jobs if j[0].done()]:
            self.jobs.remove(job)
            fut, ok, bad = job
            e = fut.exception()
            if e:
                bad(f"{type(e).__name__}: {e}")
            else:
                ok(fut.result())


# =====================================================================================
class RecordTab(QWidget):
    def __init__(self, win: "MainWindow"):
        super().__init__()
        self.win = win
        self.rec: Recorder | None = None
        self.run_dir: Path | None = None
        self.max_a = -np.inf
        self.peak_hold = None
        self.window = np.hanning(FFT_N).astype(np.float32)
        self.enbw = FFT_N * float(np.sum(self.window ** 2)) / float(np.sum(self.window)) ** 2

        # --- 1. devices
        self.device = QComboBox()
        self.device.setToolTip("The microphone or audio interface to record from.")
        refresh = QPushButton("Refresh")
        refresh.setToolTip("Re-scan devices after plugging something in.")
        refresh.clicked.connect(self.load_devices)
        self.in_channel = QComboBox()
        self.in_channel.addItem("Left channel only (ch 1)", 1)
        self.in_channel.addItem("Right channel only (ch 2)", 2)
        self.in_channel.setToolTip("Which channel to record. A 2-input USB interface sends input 1 as the left "
                                   "channel and input 2 as the right. A single USB mic: leave on Left.")
        self.out_device = QComboBox()
        self.out_device.setToolTip("Where Monitor plays the mic: the output your headphones are plugged into.")
        self.listen_btn = QCheckBox("Play mic in headphones while monitoring")
        self.listen_btn.setChecked(True)
        self.listen_btn.setToolTip("Untick if your interface has its own direct-monitor switch on "
                                   "(otherwise you hear the mic twice).")
        self.listen_btn.toggled.connect(self.toggle_listen)
        self.listen_vol = QSpinBox()
        self.listen_vol.setRange(0, 400)
        self.listen_vol.setValue(100)
        self.listen_vol.setSuffix(" %")
        self.listen_vol.setToolTip("Headphone volume for Listen. Does not change what is recorded.")
        self.listen_vol.valueChanged.connect(self._listen_gain)

        dev_row = QHBoxLayout()
        dev_row.addWidget(self.device, 1)
        dev_row.addWidget(refresh)
        out_row = QHBoxLayout()
        out_row.addWidget(self.out_device, 1)
        out_row.addWidget(QLabel("Volume"))
        out_row.addWidget(self.listen_vol)
        dev_form = QFormLayout()
        dev_form.addRow("Record from", dev_row)
        dev_form.addRow("Channel", self.in_channel)
        self.camera = QComboBox()
        self.camera.setToolTip("Optional: also record video (H.264 + the same mic channel) and sign it with C2PA.")
        cam_test = QPushButton("Test camera")
        cam_test.setToolTip("Grab one frame to check what the camera sees.")
        cam_test.clicked.connect(self.test_camera)
        self.camera.currentIndexChanged.connect(
            lambda *_: self._start_preview() if not (self.rec is not None and self.rec.path is not None) else None)
        cam_row = QHBoxLayout()
        cam_row.addWidget(self.camera, 1)
        cam_row.addWidget(cam_test)
        dev_form.addRow("Headphones", out_row)
        dev_form.addRow("", self.listen_btn)
        dev_form.addRow("Camera", cam_row)
        from PySide6.QtWidgets import QSlider
        self.autofocus = QCheckBox("Autofocus")
        self.focus = QSlider(Qt.Horizontal)
        self.zoom = QSlider(Qt.Horizontal)
        self.focus.setToolTip("Manual focus (untick Autofocus first). Night scenes: autofocus often hunts; set it by eye.")
        self.zoom.setToolTip("Digital/optical zoom, if the camera has it.")
        lens = QHBoxLayout()
        lens.addWidget(QLabel("Camera:"))
        lens.addWidget(self.autofocus)
        lens.addWidget(QLabel("Focus"))
        lens.addWidget(self.focus, 1)
        lens.addWidget(QLabel("Zoom"))
        lens.addWidget(self.zoom, 1)
        self.lens_row = QWidget()
        self.lens_row.setLayout(lens)
        self.lens_row.setStyleSheet("QWidget{font-size:13px}")
        self.autofocus.toggled.connect(self._autofocus_changed)
        self.focus.valueChanged.connect(lambda v: self._cam_set("focus_absolute", v))
        self.zoom.valueChanged.connect(lambda v: self._cam_set("zoom_absolute", v))
        self.camera.currentIndexChanged.connect(lambda *_: self._load_lens())
        dev_box = QGroupBox("1. Microphone and headphones")
        dev_box.setLayout(dev_form)

        # --- 2. level
        self.monitor_btn = QPushButton()
        self.monitor_btn.setCheckable(True)
        self.monitor_btn.setMinimumHeight(48)
        self.monitor_btn.setToolTip("On: live meters and spectrum, and the mic in your headphones. Nothing is saved.")
        self._style_monitor(False)
        self.monitor_btn.toggled.connect(self.toggle_monitor)
        self.level_bar = QProgressBar()
        self.level_bar.setRange(-60, 0)
        self.level_bar.setValue(-60)
        self.level_bar.setFormat("peak %v dBFS")
        self.level_bar.setMinimumHeight(28)
        self.level_hint = QLabel("Aim for peaks around -12 dBFS on the loudest sounds; never above -3.")
        self.level_hint.setWordWrap(True)
        lvl = QVBoxLayout()
        lvl.addWidget(self.monitor_btn)
        lvl.addWidget(self.level_bar)
        lvl.addWidget(self.level_hint)
        lvl_box = QGroupBox("Monitor")
        lvl_box.setLayout(lvl)

        # --- 3. describe + record
        self.duration = QSpinBox()
        self.duration.setRange(5, 3600)
        self.duration.setSuffix(" s")
        self.title = QLineEdit()
        self.title.setPlaceholderText("e.g. bar music")
        self.room_group = QButtonGroup(self)
        self.room_group.setExclusive(True)
        self.room_grid = QGridLayout()
        self.room_grid.setSpacing(4)
        self.location = QLineEdit()
        self.location.setPlaceholderText("Address or place (remembered)")
        self.win_open = QPushButton("WINDOW OPEN")
        self.win_closed = QPushButton("WINDOW CLOSED")
        self.win_group = QButtonGroup(self)
        self.win_group.setExclusive(True)
        for b, colour in ((self.win_open, "#ef6c00"), (self.win_closed, "#1565c0")):
            b.setCheckable(True)
            b.setMinimumHeight(40)
            b.setStyleSheet(f"QPushButton{{font-weight:bold}} QPushButton:checked{{background:{colour};color:white}}")
            self.win_group.addButton(b)
            b.clicked.connect(self._window_changed)
        self.window_events = []
        self.nuisance_checks = []
        nuis = QGridLayout()
        for i, name in enumerate(NUISANCE_TYPES):
            cb = QCheckBox(name.split(" / ")[0])
            cb.setProperty("full", name)
            cb.setToolTip(name)
            self.nuisance_checks.append(cb)
            nuis.addWidget(cb, i // 4, i % 4)
        self.notes = QPlainTextEdit()
        self.notes.setPlaceholderText("What you hear, what is switched off, mic position...")
        self.notes.setMaximumHeight(70)

        form = QFormLayout()
        form.addRow("Room", self.room_grid)
        form.addRow("Noise", nuis)
        more = QFormLayout()
        more.addRow("Title", self.title)
        more.addRow("Location", self.location)
        more.addRow("Notes", self.notes)
        self.ev_view = QCheckBox("Make evidence-view video (camera + time/room/window + spectrogram + level)")
        self.ev_view.setChecked(bool(self.win.cfg.get("evidence_view", True)))
        more.addRow("", self.ev_view)

        self.record_btn = QPushButton("● Record")
        self.record_btn.setStyleSheet("QPushButton{background:#b3261e;color:white;font-weight:bold;padding:8px}")
        self.record_btn.clicked.connect(self.start_recording)
        self.stop_btn = QPushButton("■ Stop")
        self.stop_btn.setEnabled(False)
        self.stop_btn.clicked.connect(self.stop_recording)
        self.record_btn.setText("● Record (custom length)")
        dur_row = QHBoxLayout()
        dur_row.addWidget(self.duration)
        dur_row.addWidget(self.record_btn)
        more.addRow("Length", dur_row)
        self.stop_btn.setMinimumHeight(34)
        quick = QHBoxLayout()
        quick.addWidget(QLabel("Record:"))
        self.quick_btns = []
        for label, secs in (("30 s", 30), ("1 min", 60), ("3 min", 180), ("5 min", 300), ("10 min", 600)):
            qb = QPushButton("● " + label)
            qb.setMinimumHeight(34)
            qb.setToolTip(f"Set the duration to {label} and start recording now.")
            qb.setStyleSheet("QPushButton{color:#b3261e;font-weight:bold}")
            qb.clicked.connect(lambda _=False, s=secs: self.quick_record(s))
            quick.addWidget(qb)
            self.quick_btns.append(qb)
        free = QPushButton("● Until Stop")
        free.setMinimumHeight(34)
        free.setToolTip("Record until you press Stop (no fixed length).")
        free.setStyleSheet("QPushButton{color:#b3261e;font-weight:bold}")
        free.clicked.connect(self.free_record)
        quick.addWidget(free)
        self.quick_btns.append(free)
        self.progress = QProgressBar()
        self.status = QLabel("Pick the microphone and headphones, turn MONITOR on, set the gain, then Record.")
        self.status.setWordWrap(True)
        win_row = QHBoxLayout()
        win_row.addWidget(self.win_open)
        win_row.addWidget(self.win_closed)
        rec_v = QVBoxLayout()
        rec_v.addLayout(win_row)
        rec_v.addLayout(form)
        rec_v.addLayout(quick)
        self.discard_btn = QPushButton("✕ Discard take")
        self.discard_btn.setMinimumHeight(34)
        self.discard_btn.setEnabled(False)
        self.discard_btn.setToolTip("Stop now and delete this take (asks first).")
        self.discard_btn.clicked.connect(self.discard_recording)
        stop_row = QHBoxLayout()
        stop_row.addWidget(self.stop_btn, 2)
        stop_row.addWidget(self.discard_btn, 1)
        rec_v.addLayout(stop_row)
        rec_v.addWidget(self.progress)
        more_w = QWidget()
        more_w.setLayout(more)
        rec_v.addWidget(self._fold("More (title, location, notes, custom length)", more_w, False))
        rec_box = QGroupBox("Record")
        rec_box.setLayout(rec_v)

        left = QVBoxLayout()
        dev_box.setTitle("")
        setup_open = not (self.win.cfg.get("device") and self.win.cfg.get("output_device"))
        left.addWidget(self._fold("Setup: microphone, headphones, camera", dev_box, setup_open))
        left.addWidget(lvl_box)
        left.addWidget(rec_box)
        left.addWidget(self.status)

        # --- readouts
        self.lvl_a, self.lvl_z, self.leq, self.lmax, self.peak = (big_label() for _ in range(5))
        self.unit = QLabel()
        self.clip = QLabel("")
        self.clip.setStyleSheet("color:#ff5252;font-weight:bold")
        grid = QGridLayout()
        for i, (name, lab) in enumerate((("Level A", self.lvl_a), ("Level Z", self.lvl_z), ("Leq Z", self.leq),
                                         ("Max A", self.lmax), ("Peak", self.peak))):
            r, col = divmod(i, 3)
            cap = QLabel(name)
            cap.setAlignment(Qt.AlignCenter)
            lab.setMinimumWidth(110)
            grid.addWidget(cap, r * 2, col)
            grid.addWidget(lab, r * 2 + 1, col)
        self.unit.setWordWrap(True)
        grid.addWidget(self.unit, 4, 0, 1, 3)
        grid.addWidget(self.clip, 5, 0, 1, 3)
        meters = QGroupBox("Sound level (fast, ~170 ms)")
        meters.setLayout(grid)
        meters.setVisible(False)
        self.details = QCheckBox("Show details (dB readouts, spectrogram)")
        left.addWidget(self.details)
        left.addWidget(meters)
        left.addStretch(1)

        # --- plots
        self.spec = pg.PlotWidget(title="Live spectrum")
        self.spec.setLogMode(x=True, y=False)
        self.spec.setLabel("bottom", "Frequency", units="Hz")
        self.spec.setLabel("left", "Level (dB per bin)")
        self.spec.setYRange(-130, -10)
        self.spec.setXRange(np.log10(10), np.log10(24000), padding=0)
        self.spec.showGrid(x=True, y=True, alpha=0.3)
        self.curve = self.spec.plot(pen=pg.mkPen("#4fc3f7", width=1.2))
        self.hold_curve = self.spec.plot(pen=pg.mkPen("#ffb74d", width=0.8, style=Qt.DashLine))
        self.wf_range = QComboBox()
        self.wf_range.addItems(list(RANGES))
        self.wf_range.setCurrentText("0-2 kHz")
        self.wf = pg.PlotWidget(title="Spectrogram (last 10 s)")
        self.wf.setLabel("bottom", "Time", units="s")
        self.wf.setLabel("left", "Frequency", units="Hz")
        self.wf_img = pg.ImageItem()
        self.wf_img.setColorMap(pg.colormap.get("inferno"))
        self.wf.addItem(self.wf_img)
        self.wf_data = None

        self.cam_view = QLabel("No camera selected (Setup → Camera)")
        self.cam_view.setAlignment(Qt.AlignCenter)
        self.cam_view.setMinimumHeight(240)
        self.cam_view.setStyleSheet("background:#111418;color:#8a939e")
        self.preview = None
        self.vcap = None
        right = QVBoxLayout()
        right.addWidget(self.cam_view, 5)
        right.addWidget(self.lens_row)
        right.addWidget(self.spec, 2)
        self.spec.setXRange(np.log10(20), np.log10(2000), padding=0)
        self.spec.setTitle("Live spectrum (20 Hz - 2 kHz)")
        r = QHBoxLayout()
        r.addWidget(QLabel("Spectrogram range"))
        r.addWidget(self.wf_range)
        hold_reset = QPushButton("Reset peak hold")
        hold_reset.clicked.connect(lambda: setattr(self, "peak_hold", None))
        r.addWidget(hold_reset)
        r.addStretch(1)
        detail_row = QWidget()
        detail_row.setLayout(r)
        right.addWidget(detail_row)
        right.addWidget(self.wf, 2)
        for w in (detail_row, self.wf):
            w.setVisible(False)
        self.details.toggled.connect(lambda on: [w.setVisible(on) for w in (meters, detail_row, self.wf)])

        lw, rw = QWidget(), QWidget()
        lw.setLayout(left)
        rw.setLayout(right)
        scroll = QScrollArea()
        scroll.setWidget(lw)
        scroll.setWidgetResizable(True)
        scroll.setMinimumWidth(470)
        scroll.setMaximumWidth(520)
        split = QSplitter()
        split.addWidget(scroll)
        split.addWidget(rw)
        split.setStretchFactor(1, 1)
        lay = QHBoxLayout(self)
        lay.addWidget(split)

        self.timer = QTimer(self)
        self.timer.timeout.connect(self.tick)
        self.frame_timer = QTimer(self)  # camera view refresh, independent of monitoring/recording
        self.frame_timer.timeout.connect(self._show_frame)
        self.frame_timer.start(120)
        QTimer.singleShot(300, self._start_preview)
        QTimer.singleShot(400, self._load_lens)
        self.load_devices()
        self.apply_cfg()

    # -------------------------------------------------------------------------------
    def apply_cfg(self):
        cfg = self.win.cfg
        self.duration.setValue(int(cfg.get("duration_s", 60)))
        self.location.setText(cfg.get("location", ""))
        self._build_rooms(list(cfg.get("rooms", [])), cfg.get("room", ""))
        i = self.in_channel.findData(int(cfg.get("input_channel", 1) or 1))
        self.in_channel.setCurrentIndex(max(i, 0))
        off = cfg.get("calibration_offset_db")
        self.unit.setText("Units: dB SPL (calibration offset applied)" if off is not None
                          else "Units: dBFS (uncalibrated; compare takes relatively)")

    def load_devices(self):
        self.device.clear()
        self.device.addItem("System default (sound server)", None)
        for d in devices.list_inputs():
            tag = " [direct, unprocessed]" if "(hw:" in d["name"] else ""
            self.device.addItem(f"{d['label']}{tag}  ·  {d['max_input_channels']} ch", d["name"])
        want = self.win.cfg.get("device", "")
        for i in range(self.device.count()):
            if self.device.itemData(i) == want:
                self.device.setCurrentIndex(i)
        self.camera.clear()
        self.camera.addItem("No video (audio only)", "")
        for c in video.list_cameras():
            self.camera.addItem(f"{c['name']}  ({c['device']})", c["device"])
        i = self.camera.findData(self.win.cfg.get("camera", ""))
        self.camera.setCurrentIndex(max(i, 0))
        self.out_device.clear()
        outs = devices.list_outputs()
        now = devices._run(["pactl", "get-default-sink"]) or ""
        now_label = next((d["label"] for d in outs if d["name"] == now), now or "unknown")
        self.out_device.addItem(f"System default (now: {now_label})", None)
        for d in outs:
            self.out_device.addItem(d["label"], d["name"])
        want = self.win.cfg.get("output_device", "")
        for i in range(self.out_device.count()):
            if self.out_device.itemData(i) == want:
                self.out_device.setCurrentIndex(i)

    def device_index(self):
        name = self.device.currentData()
        return devices.find(name) if name else None

    def offset(self):
        return self.win.cfg.get("calibration_offset_db") or 0.0

    # -------------------------------------------------------------------------------
    def _open(self, path=None, duration=None, tags=None):
        cfg = self.win.cfg
        ch = int(self.in_channel.currentData() or 1)
        rec = Recorder(self.device_index(), int(cfg.get("sample_rate", 48000)), 1,
                       path, duration, tags, input_channel=ch - 1)
        rec.start()
        self.rec = rec
        if self.listen_btn.isChecked():
            self._start_listen()
        if path is None:
            self._style_monitor(True)
        self.max_a = -np.inf
        self.wf_data = None
        self.timer.start(50)
        return rec

    def toggle_monitor(self, on):
        if on:
            if self.rec:
                return
            try:
                self._save_choices()
                self._open()
                self.status.setText(f"Monitoring at {self.rec.samplerate} Hz. Nothing is being saved.")
                self.record_btn.setEnabled(True)
            except Exception as e:
                self.monitor_btn.setChecked(False)
                QMessageBox.critical(self, "Cannot open device", str(e))
        elif self.rec and self.rec.path is None:
            self.rec.stop()
            self.rec = None
            self.timer.stop()
            self._style_monitor(False)
            self.level_bar.setValue(-60)
            self.status.setText("Idle.")

    def _load_lens(self):
        cam = self.camera.currentData()
        ctl = video.controls(cam) if cam else {}
        self.lens_row.setVisible(bool(ctl))
        for w in (self.autofocus, self.focus, self.zoom):
            w.blockSignals(True)
        af = ctl.get("focus_automatic_continuous")
        self.autofocus.setEnabled(af is not None)
        self.autofocus.setChecked(bool(af and af.get("value")))
        for slider, name in ((self.focus, "focus_absolute"), (self.zoom, "zoom_absolute")):
            c = ctl.get(name)
            slider.setEnabled(c is not None)
            if c:
                slider.setRange(c.get("min", 0), c.get("max", 0))
                slider.setSingleStep(c.get("step", 1))
                slider.setValue(c.get("value", c.get("default", 0)))
        self.focus.setEnabled(self.focus.isEnabled() and not self.autofocus.isChecked())
        for w in (self.autofocus, self.focus, self.zoom):
            w.blockSignals(False)

    def _autofocus_changed(self, on):
        self._cam_set("focus_automatic_continuous", 1 if on else 0)
        self.focus.setEnabled(not on)
        if not on:
            self._cam_set("focus_absolute", self.focus.value())

    def _cam_set(self, name, value):
        cam = self.camera.currentData()
        if cam:
            video.set_control(cam, name, value)

    def _start_preview(self):
        self._stop_preview()
        cam = self.camera.currentData()
        if not cam:
            self.cam_view.clear()
            self.cam_view.setText("No camera selected (Setup → Camera)")
        if cam:
            try:
                self.preview = video.Preview(cam)
            except Exception as e:
                self.cam_view.setText(f"Camera preview failed: {e}")

    def _stop_preview(self):
        if self.preview:
            self.preview.stop()
            self.preview = None

    def _show_frame(self):
        src = self.vcap.frames if (self.vcap and self.vcap.frames) else (self.preview.frames if self.preview else None)
        if src and src.latest:
            pm = QPixmap()
            if pm.loadFromData(src.latest, "JPG"):
                self.cam_view.setPixmap(pm.scaled(self.cam_view.size(), Qt.KeepAspectRatio, Qt.SmoothTransformation))

    def test_camera(self):
        dev = self.camera.currentData()
        if not dev:
            QMessageBox.information(self, "Camera", "Pick a camera first.")
            return
        try:
            img = video.snapshot(dev, Path("/tmp") / "nnrec-camera-test.jpg")
        except Exception as e:
            QMessageBox.critical(self, "Camera test failed", str(e))
            return
        box = QMessageBox(self)
        box.setWindowTitle(f"What {self.camera.currentText()} sees")
        box.setIconPixmap(QPixmap(str(img)).scaledToWidth(640, Qt.SmoothTransformation))
        box.exec()

    def _save_choices(self):
        cfg = self.win.cfg
        cfg["camera"] = self.camera.currentData() or ""
        cfg["evidence_view"] = self.ev_view.isChecked()
        cfg["device"] = self.device.currentData() or ""
        cfg["input_channel"] = int(self.in_channel.currentData() or 0)
        cfg["output_device"] = self.out_device.currentData() or ""
        room = self.room_value()
        cfg["room"] = room
        if room and room not in cfg.get("rooms", []):
            cfg["rooms"] = list(cfg.get("rooms", [])) + [room]
        cfg["location"] = self.location.text()
        config.save(cfg)

    def _fold(self, title: str, body: QWidget, open_: bool) -> QWidget:
        btn = QToolButton()
        btn.setText(title)
        btn.setCheckable(True)
        btn.setChecked(open_)
        btn.setToolButtonStyle(Qt.ToolButtonTextBesideIcon)
        btn.setArrowType(Qt.DownArrow if open_ else Qt.RightArrow)
        btn.setStyleSheet("QToolButton{border:none;font-weight:bold}")
        body.setVisible(open_)

        def flip(on):
            body.setVisible(on)
            btn.setArrowType(Qt.DownArrow if on else Qt.RightArrow)
        btn.toggled.connect(flip)
        box = QWidget()
        v = QVBoxLayout(box)
        v.setContentsMargins(0, 0, 0, 0)
        v.addWidget(btn)
        v.addWidget(body)
        return box

    def _build_rooms(self, rooms: list, current: str):
        for b in self.room_group.buttons():
            self.room_group.removeButton(b)
            b.deleteLater()
        names = list(dict.fromkeys(list(rooms) + ["Patio"]))
        for i, name in enumerate(names):
            b = QPushButton(f"{ROOM_ICONS.get(name, '📍')}  {name}")
            b.setCheckable(True)
            b.setMinimumHeight(34)
            b.setProperty("room", name)
            b.setStyleSheet("QPushButton:checked{background:#2e7d32;color:white;font-weight:bold}")
            b.setChecked(name == current)
            self.room_group.addButton(b)
            self.room_grid.addWidget(b, i // 3, i % 3)

    def room_value(self) -> str:
        b = self.room_group.checkedButton()
        return b.property("room") if b else ""

    def window_state(self) -> str:
        return "open" if self.win_open.isChecked() else "closed" if self.win_closed.isChecked() else ""

    def _window_changed(self):
        if self.rec is not None and self.rec.path is not None:
            self.window_events.append({"t_s": round(self.rec.elapsed(), 2), "windows": self.window_state(),
                                       "utc": datetime.now(timezone.utc).isoformat()})
            self.status.setText(f"Marked: window {self.window_state()} at {self.rec.elapsed():.1f} s")

    def _style_monitor(self, on):
        if on:
            self.monitor_btn.setText("🎧  MONITOR: ON   (click to stop)")
            self.monitor_btn.setStyleSheet("QPushButton{background:#2e7d32;color:white;font-size:15px;font-weight:bold}")
        else:
            self.monitor_btn.setText("🎧  MONITOR: OFF   (click to start)")
            self.monitor_btn.setStyleSheet("QPushButton{background:#455a64;color:white;font-size:15px;font-weight:bold}")

    def _start_listen(self):
        try:
            self.rec.set_listen(True, self.out_device.currentData())
            QTimer.singleShot(500, lambda: self.rec and self.rec.set_listen_volume(self.listen_vol.value() / 100))
        except Exception as e:
            self.listen_btn.setChecked(False)
            QMessageBox.critical(self, "Cannot open headphone output", str(e))

    def toggle_listen(self, on):
        if self.rec is not None:
            if on:
                self._start_listen()
            else:
                self.rec.set_listen(False)

    def _listen_gain(self, v):
        if self.rec is not None:
            self.rec.set_listen_volume(v / 100)

    def quick_record(self, secs: int):
        if self.rec is not None and self.rec.path is not None:
            return  # already recording
        self.duration.setValue(secs)
        self.start_recording()

    def _set_quick(self, on: bool):
        for b in self.quick_btns:
            b.setEnabled(on)

    def free_record(self):
        if self.rec is not None and self.rec.path is not None:
            return
        self.start_recording(free=True)

    def start_recording(self, free: bool = False):
        self._stop_preview()
        if self.rec and self.rec.path is None:
            self.monitor_btn.blockSignals(True)
            self.rec.stop()
            self.rec = None
            self.monitor_btn.blockSignals(False)
        self._save_choices()
        self.window_events = []
        self.window_events_start = self.window_state()
        cfg = self.win.cfg
        try:
            self.run_dir = runs.new_run_dir(Path(cfg["runs_dir"]), self.title.text())
            self.free_take = free
            self._open(self.run_dir / "audio.wav", None if free else float(self.duration.value()),
                       runs.wav_tags(self.title.text(), datetime.now(timezone.utc)))
            self.vcap = None
            cam = self.camera.currentData()
            if cam:
                self.vcap = video.VideoCapture(cam, self.run_dir / "video.mov", self.rec._source_name(),
                                               self.rec.input_channel, None if free else float(self.duration.value()))
                self.vcap.start()
                self.vcap_camera = self.camera.currentText()
        except Exception as e:
            QMessageBox.critical(self, "Cannot start recording", str(e))
            return
        self.record_btn.setEnabled(False)
        self._set_quick(False)
        self.monitor_btn.setEnabled(False)
        self.monitor_btn.setText("●  RECORDING" + ("  (mic in headphones)" if self.listen_btn.isChecked() else ""))
        self.monitor_btn.setStyleSheet("QPushButton{background:#b3261e;color:white;font-size:15px;font-weight:bold}")
        self.stop_btn.setEnabled(True)
        self.discard_btn.setEnabled(True)
        self.progress.setRange(0, 0 if free else self.duration.value())  # free take: busy bar
        self.status.setText(f"Recording to {self.run_dir} at {self.rec.samplerate} Hz. Keep still and quiet.")

    def discard_recording(self):
        if not (self.rec and self.rec.path is not None):
            return
        if QMessageBox.question(self, "Discard take?", "Stop now and delete this take? This cannot be undone.") \
                != QMessageBox.Yes:
            return
        run_dir = self.run_dir
        self.rec.stop()
        self.rec = None
        self.timer.stop()
        if getattr(self, "vcap", None):
            self.vcap.stop()
            self.vcap = None
        import shutil
        shutil.rmtree(run_dir, ignore_errors=True)
        self.stop_btn.setEnabled(False)
        self.stop_btn.setText("■ Stop")
        self.discard_btn.setEnabled(False)
        self.record_btn.setEnabled(True)
        self._set_quick(True)
        self.monitor_btn.setEnabled(True)
        self._style_monitor(False)
        self.progress.setValue(0)
        self.level_bar.setValue(-60)
        self._start_preview()
        self.status.setText(f"Discarded: {run_dir.name}")

    def stop_recording(self):
        if self.rec and self.rec.path is not None:
            self._finish()

    def _finish(self):
        rec, run_dir = self.rec, self.run_dir
        rec.stop()
        video_info = None
        if getattr(self, "vcap", None):
            err = self.vcap.stop()
            video_info = {"camera": self.vcap_camera, "file": "video.mov", "ffmpeg_command": self.vcap.cmd,
                          "error": err}
            self.vcap = None
        self.rec = None
        self.timer.stop()
        self.monitor_btn.blockSignals(True)
        self.monitor_btn.setChecked(False)
        self.monitor_btn.blockSignals(False)
        self._style_monitor(False)
        self.level_bar.setValue(-60)
        self.stop_btn.setEnabled(False)
        self.discard_btn.setEnabled(False)
        self.status.setText("Analysing and sealing (hashes, RFC 3161 timestamp)...")
        form = {"title": self.title.text(), "location": self.location.text(), "notes": self.notes.toPlainText(),
                "windows": (self.window_events_start or self.window_state()), "operator": self.win.cfg.get("operator", ""),
                "window_events": list(self.window_events),
                "room": self.room_value(),
                "nuisance_types": [cb.property("full") for cb in self.nuisance_checks if cb.isChecked()]}
        idx = self.device_index()
        cfg = dict(self.win.cfg)
        self.status.setText("Signing (C2PA), building the evidence view, analysing and sealing... "
                            "(the evidence view takes about as long as the take)")
        self.win.bg.run(lambda: runs.finalise(run_dir, rec, idx, cfg, form, video_info), self._finalised, self._failed)

    def _finalised(self, res):
        self._start_preview()
        self._set_quick(True)
        self.progress.setValue(0)
        self.record_btn.setEnabled(True)
        self.monitor_btn.setEnabled(True)
        ts = res["seal"]["timestamp"]
        c2 = res.get("c2pa") or {}
        signed = ", ".join(f"{f.get('file')}: {f.get('state') or f.get('error')}" for f in c2.get("files", []))
        self.status.setText(f"Saved and sealed: {res['run_dir']}\nManifest SHA-256 {res['seal']['manifest_sha256'][:16]}..., "
                            f"timestamp: {ts.get('status')} {ts.get('gen_time') or ''}"
                            + (f"\nC2PA: {signed}" if signed else "")
                            + (f"\nEvidence view: {(res.get('evidence_view') or {}).get('state') or (res.get('evidence_view') or {}).get('error')}"
                               if res.get("evidence_view") else ""))
        self.win.analysis_tab.refresh_runs(select=Path(res["run_dir"]))
        self.win.tabs.setCurrentWidget(self.win.analysis_tab)

    def _failed(self, err):
        self._start_preview()
        self._set_quick(True)
        self.record_btn.setEnabled(True)
        self.monitor_btn.setEnabled(True)
        self.status.setText("Finalising failed: " + err)
        QMessageBox.critical(self, "Finalising failed", err)

    # -------------------------------------------------------------------------------
    def tick(self):
        rec = self.rec
        if rec is None:
            return
        if rec.error:
            self.status.setText("Error: " + rec.error)
        x = rec.live(FFT_N)
        if len(x) < FFT_N:
            return
        sr = rec.samplerate
        X = np.fft.rfft(x * self.window)
        p = (np.abs(X) ** 2) * 2 / (self.window.sum() ** 2)
        f = np.fft.rfftfreq(FFT_N, 1 / sr)
        off = self.offset()
        pdb = _db(p) + off
        self.curve.setData(f[1:], pdb[1:])
        self.peak_hold = pdb if self.peak_hold is None or len(self.peak_hold) != len(pdb) else np.maximum(self.peak_hold, pdb)
        self.hold_curve.setData(f[1:], self.peak_hold[1:])

        z = _db(np.mean(x ** 2)) + off
        # Summed Hann bins over-count power by the window's equivalent noise bandwidth.
        a = _db(np.sum(p[1:] * 10 ** (analysis.a_weight_db(f[1:]) / 10)) / self.enbw) + off
        self.max_a = max(self.max_a, a) if rec.elapsed() > 0.3 else self.max_a
        self.lvl_a.setText(f"{a:.1f}")
        self.lvl_z.setText(f"{z:.1f}")
        self.leq.setText(f"{rec.leq_dbfs() + off:.1f}")
        self.lmax.setText(f"{self.max_a:.1f}" if np.isfinite(self.max_a) else "--")
        self.peak.setText(f"{20 * np.log10(max(rec.stats.peak, 1e-12)):.1f}")
        recent = x[-int(sr * 0.3):]
        pk = 20 * np.log10(max(float(np.max(np.abs(recent))), 1e-6))
        self.level_bar.setValue(int(max(-60, min(0, pk))))
        colour = "#c62828" if pk > -3 else "#f9a825" if pk > -9 else "#2e7d32" if pk > -24 else "#546e7a"
        self.level_bar.setStyleSheet(f"QProgressBar::chunk{{background:{colour}}}")
        self.clip.setText(f"CLIPPING ({rec.stats.clipped} samples): lower the gain" if rec.stats.clipped else "")

        fmax = RANGES[self.wf_range.currentText()] or sr / 2
        m = f <= fmax
        row = pdb[m]
        if self.wf_data is None or self.wf_data.shape[1] != len(row):
            self.wf_data = np.full((WATERFALL_ROWS, len(row)), -140.0, dtype=np.float32)
        self.wf_data = np.roll(self.wf_data, -1, axis=0)
        self.wf_data[-1] = row
        self.wf_img.setImage(self.wf_data, autoLevels=False, levels=(-120 + off, -30 + off))
        self.wf_img.setRect(QRectF(-WATERFALL_ROWS * 0.05, 0, WATERFALL_ROWS * 0.05, f[m][-1]))

        if rec.path is not None:
            self.progress.setValue(int(rec.elapsed()))
            m, s = divmod(int(rec.elapsed()), 60)
            self.stop_btn.setText(f"■ Stop   {m}:{s:02d}")
            if rec.finished:
                self._finish()


# =====================================================================================
class AnalysisTab(QWidget):
    def __init__(self, win: "MainWindow"):
        super().__init__()
        self.win = win
        self.run_dir: Path | None = None
        self.res: analysis.Analysis | None = None

        self.runs = QComboBox()
        self.runs.currentIndexChanged.connect(self._run_changed)
        browse = QPushButton("Open folder...")
        browse.clicked.connect(self.browse)
        self.bg_runs = QComboBox()
        reanalyse = QPushButton("Re-analyse vs background")
        reanalyse.clicked.connect(self.reanalyse)
        verify = QPushButton("Verify integrity")
        verify.clicked.connect(self.verify)
        export = QPushButton("Export ZIP...")
        export.clicked.connect(self.export)
        openf = QPushButton("Open in file manager")
        openf.clicked.connect(lambda: self.run_dir and QDesktopServices.openUrl(QUrl.fromLocalFile(str(self.run_dir))))

        top = QHBoxLayout()
        top.addWidget(QLabel("Run"))
        top.addWidget(self.runs, 2)
        top.addWidget(browse)
        top.addWidget(QLabel("Background"))
        top.addWidget(self.bg_runs, 1)
        top.addWidget(reanalyse)
        bot = QHBoxLayout()
        for b in (verify, export, openf):
            bot.addWidget(b)
        bot.addStretch(1)

        self.summary = QTextBrowser()
        self.plots = QTabWidget()
        self.p_spec = pg.PlotWidget(title="Long-term average spectrum (Welch, ~0.5 Hz bins)")
        self.p_spec.setLogMode(x=True, y=False)
        self.p_spec.showGrid(x=True, y=True, alpha=0.3)
        self.p_spec.setLabel("bottom", "Frequency", units="Hz")
        self.p_spec.addLegend()
        self.p_thirds = pg.PlotWidget(title="1/3-octave bands: unweighted (blue) vs A-weighted (orange)")
        self.p_thirds.showGrid(y=True, alpha=0.3)
        self.p_sg = pg.PlotWidget(title="Spectrogram 0-500 Hz (where most indoor nuisance noise lives)")
        self.p_sg.setLabel("bottom", "Time", units="s")
        self.p_sg.setLabel("left", "Frequency", units="Hz")
        self.sg_img = pg.ImageItem()
        self.sg_img.setColorMap(pg.colormap.get("inferno"))
        self.p_sg.addItem(self.sg_img)
        self.p_sgfull = pg.PlotWidget(title="Spectrogram, full range")
        self.p_sgfull.setLabel("bottom", "Time", units="s")
        self.p_sgfull.setLabel("left", "Frequency", units="Hz")
        self.sgf_img = pg.ImageItem()
        self.sgf_img.setColorMap(pg.colormap.get("inferno"))
        self.p_sgfull.addItem(self.sgf_img)
        self.p_lev = pg.PlotWidget(title="Short-term level (125 ms) with L10 / L50 / L90")
        self.p_lev.setLabel("bottom", "Time", units="s")
        self.p_lev.showGrid(x=True, y=True, alpha=0.3)
        self.peaks = QTableWidget(0, 4)
        self.peaks.setHorizontalHeaderLabels(["Frequency (Hz)", "Level", "Prominence (dB)", "A-weighting (dB)"])
        self.peaks.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)
        for w, name in ((self.p_spec, "Spectrum"), (self.p_thirds, "1/3 octaves"), (self.p_sg, "Low-frequency spectrogram"),
                        (self.p_sgfull, "Full spectrogram"), (self.p_lev, "Level over time"), (self.peaks, "Tonal peaks")):
            self.plots.addTab(w, name)

        split = QSplitter()
        split.addWidget(self.summary)
        split.addWidget(self.plots)
        split.setSizes([380, 900])
        lay = QVBoxLayout(self)
        lay.addLayout(top)
        lay.addWidget(split, 1)
        lay.addLayout(bot)
        self.refresh_runs()

    def refresh_runs(self, select: Path | None = None):
        items = runs.list_runs(Path(self.win.cfg["runs_dir"]))
        self.runs.blockSignals(True)
        self.runs.clear()
        self.bg_runs.clear()
        self.bg_runs.addItem("(none)", None)
        for p in items:
            self.runs.addItem(p.name, str(p))
            self.bg_runs.addItem(p.name, str(p))
        if select is not None and str(select) not in [self.runs.itemData(i) for i in range(self.runs.count())]:
            self.runs.insertItem(0, select.name, str(select))
        self.runs.blockSignals(False)
        if select is not None:
            self.runs.setCurrentIndex([self.runs.itemData(i) for i in range(self.runs.count())].index(str(select)))
            self._run_changed()
        elif self.runs.count():
            self._run_changed()

    def browse(self):
        d = QFileDialog.getExistingDirectory(self, "Open run folder", self.win.cfg["runs_dir"])
        if d:
            self.refresh_runs(select=Path(d))

    def _run_changed(self, *_):
        d = self.runs.currentData()
        if d:
            self.load(Path(d))

    def load(self, run_dir: Path, background: Path | None = None):
        self.run_dir = run_dir
        self.win.ai_tab.set_run(run_dir)
        wav = next(run_dir.glob("*.wav"), None)
        if wav is None:
            self.summary.setPlainText(f"No WAV in {run_dir}")
            return
        cfg = self.win.cfg
        bgwav = next(background.glob("*.wav"), None) if background else None
        self.summary.setPlainText("Analysing...")
        self.win.bg.run(lambda: analysis.analyse(wav, None, bgwav, cfg.get("calibration_offset_db"),
                                                 cfg.get("calibration_file") or None),
                        lambda res: self.show(res), lambda e: self.summary.setPlainText("Analysis failed: " + e))

    def show(self, res: analysis.Analysis):
        self.res = res
        r, off = res.result, res.offset
        rd = self.run_dir
        md = [f"## {rd.name}\n"]
        rec = rd / "recording.json"
        if rec.exists():
            m = json.loads(rec.read_text())
            dev = m.get("device", {})
            md += [f"- **Start:** {m.get('start_local')}", f"- **Duration:** {m.get('duration_s')} s @ {m.get('sample_rate_hz')} Hz",
                   f"- **Mic:** {dev.get('portaudio_name')} ({dev.get('path')})",
                   f"- **Location:** {m.get('location') or '-'} · windows: {m.get('windows') or '-'}"]
            if m.get("notes"):
                md.append(f"- **Notes:** {m['notes']}")
        sr = rd / "timestamp" / "seal-report.json"
        if sr.exists():
            s = json.loads(sr.read_text())
            md.append(f"- **Seal:** manifest `{s['manifest_sha256'][:16]}…`, timestamp {s['timestamp'].get('status')} "
                      f"{s['timestamp'].get('gen_time') or ''}, signature {s['signature'].get('status')}")
        md.append("\n### Measurements\n")
        md += [f"- {line}" for line in analysis.summary_text(r).splitlines()]
        self.summary.setMarkdown("\n".join(md))

        unit = "dB SPL" if r.get("calibration_offset_db") is not None else "dBFS"
        self.p_spec.clear()
        self.p_spec.plot(res.f[1:], analysis.db(res.p[1:]) + off, pen=pg.mkPen("#4fc3f7", width=1), name="recording")
        if res.bg is not None:
            self.p_spec.plot(res.bg[0][1:], analysis.db(res.bg[1][1:]) + off, pen=pg.mkPen("#9e9e9e", width=1), name="background")
        for pk in r["tonal_peaks"][:8]:
            t = pg.TextItem(f"{pk['freq_hz']:g}", color="#ffb74d", anchor=(0.5, 1))
            t.setPos(np.log10(pk["freq_hz"]), pk["level_db"] + off)
            self.p_spec.addItem(t)
        self.p_spec.setLabel("left", f"Level ({unit} per bin)")
        self.p_spec.setXRange(np.log10(10), np.log10(res.sr / 2), padding=0)

        self.p_thirds.clear()
        th = res.thirds
        xs = np.arange(len(th))
        self.p_thirds.addItem(pg.BarGraphItem(x=xs - 0.2, height=[t["level_db"] + off - (-140) for t in th], y0=-140,
                                              width=0.4, brush="#4fc3f7"))
        self.p_thirds.addItem(pg.BarGraphItem(x=xs + 0.2, height=[t["level_dba"] + off - (-140) for t in th], y0=-140,
                                              width=0.4, brush="#ffb74d"))
        lo = min(min(t["level_dba"], t["level_db"]) for t in th) + off - 5
        self.p_thirds.setYRange(lo, max(t["level_db"] for t in th) + off + 5)
        self.p_thirds.getAxis("bottom").setTicks([[(i, f"{t['centre_hz'] / 1000:g}k" if t["centre_hz"] >= 1000 else f"{t['centre_hz']:g}")
                                                   for i, t in enumerate(th)]])
        self.p_thirds.setLabel("left", unit)

        for img, fmax, nper in ((self.sg_img, 500, int(2 ** np.ceil(np.log2(res.sr)))), (self.sgf_img, res.sr / 2, 2048)):
            nper = min(nper, len(res.x))
            ff, tt, S = signal.spectrogram(res.x, fs=res.sr, nperseg=nper, noverlap=nper * 3 // 4)
            m = ff <= fmax
            data = (analysis.db(S[m]) + off).T
            lvl = np.percentile(data, [5, 99.9])
            img.setImage(data, autoLevels=False, levels=(lvl[0], lvl[1]))
            img.setRect(QRectF(0, 0, tt[-1] if len(tt) else 1, ff[m][-1]))

        self.p_lev.clear()
        if len(res.lev):
            self.p_lev.plot(res.t, res.lev + off, pen=pg.mkPen("#4fc3f7", width=1))
            for pct, color in ((90, "#e57373"), (50, "#fff176"), (10, "#81c784")):
                v = np.percentile(res.lev, 100 - pct) + off
                self.p_lev.addItem(pg.InfiniteLine(v, angle=0, pen=pg.mkPen(color, style=Qt.DashLine),
                                                   label=f"L{pct} {v:.1f}", labelOpts={"color": color, "position": 0.95}))
        self.p_lev.setLabel("left", unit)

        self.peaks.setRowCount(len(r["tonal_peaks"]))
        for i, pk in enumerate(r["tonal_peaks"]):
            for j, v in enumerate((pk["freq_hz"], round(pk["level_db"] + off, 1), pk["prominence_db"], pk["a_weighting_db"])):
                self.peaks.setItem(i, j, QTableWidgetItem(str(v)))

    def reanalyse(self):
        if not self.run_dir:
            return
        bg = self.bg_runs.currentData()
        if not bg:
            QMessageBox.information(self, "Background", "Pick a background run: the same spot, same gain, nuisance absent.")
            return
        rd, cfg = self.run_dir, dict(self.win.cfg)
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")

        def job():
            out = rd / "addenda" / f"analysis-vs-background-{stamp}"
            res = analysis.analyse(next(rd.glob("*.wav")), out, next(Path(bg).glob("*.wav")),
                                   cfg.get("calibration_offset_db"), cfg.get("calibration_file") or None)
            manifest.add_addendum(rd, out.name, cfg, {"kind": "analysis-vs-background", "background_run": Path(bg).name,
                                                      "background_manifest_sha256": manifest.sha256_file(Path(bg) / "manifest.json")
                                                      if (Path(bg) / "manifest.json").exists() else None})
            return res
        self.summary.setPlainText("Analysing against background and sealing addendum...")
        self.win.bg.run(job, self.show, lambda e: self.summary.setPlainText("Failed: " + e))

    def verify(self):
        if not self.run_dir:
            return
        rd = self.run_dir
        self.win.bg.run(lambda: manifest.verify(rd), self._verified, lambda e: QMessageBox.critical(self, "Verify", e))

    def _verified(self, rep):
        box = QMessageBox(self)
        box.setWindowTitle("Integrity check")
        box.setIcon(QMessageBox.Information if rep["ok"] else QMessageBox.Critical)
        ts = rep.get("timestamp", {})
        box.setText(("✔ All files match the sealed manifest." if rep["ok"] else "✘ Problems found:\n" + "\n".join(rep["problems"]))
                    + f"\n\nFiles checked: {rep.get('files_checked')}\nManifest SHA-256: {rep.get('manifest_sha256')}"
                    + f"\nRFC 3161 timestamp: {ts.get('status')}\nGPG signature: {rep.get('signature', {}).get('status')}"
                    + f"\nAddenda: {len(rep.get('addenda', []))}")
        box.setDetailedText(json.dumps(rep, indent=2))
        box.exec()

    def export(self):
        if not self.run_dir:
            return
        dest, _ = QFileDialog.getSaveFileName(self, "Export run", str(self.run_dir.with_suffix(".zip")), "ZIP (*.zip)")
        if dest:
            runs.export_zip(self.run_dir, Path(dest))
            QMessageBox.information(self, "Exported", dest)


# =====================================================================================
class AITab(QWidget):
    def __init__(self, win: "MainWindow"):
        super().__init__()
        self.win = win
        self.run_dir: Path | None = None
        self.run_label = QLabel("No run selected (pick one on the Analysis tab).")
        self.model = QComboBox()
        self.model.setEditable(True)
        refresh = QPushButton("List audio models")
        refresh.clicked.connect(self.refresh_models)
        self.preset = QComboBox()
        self.preset.currentTextChanged.connect(self._preset_changed)
        save_preset = QPushButton("Save prompt as preset")
        save_preset.clicked.connect(self.save_preset)
        self.prompt = QPlainTextEdit()
        self.metrics = QCheckBox("Include measured metrics (tonal peaks, bands, levels)")
        self.metrics.setChecked(True)
        self.structured = QCheckBox("Structured output (JSON: sources, tags, character, next steps)")
        self.structured.setChecked(True)
        self.send = QPushButton("Send to model")
        self.send.clicked.connect(self.go)
        self.previous = QComboBox()
        self.previous.currentIndexChanged.connect(self._show_previous)
        self.out = QTextBrowser()
        self.out.setOpenExternalLinks(True)
        self.status = QLabel("")

        form = QFormLayout()
        mrow = QHBoxLayout()
        mrow.addWidget(self.model, 1)
        mrow.addWidget(refresh)
        form.addRow("Model", mrow)
        prow = QHBoxLayout()
        prow.addWidget(self.preset, 1)
        prow.addWidget(save_preset)
        form.addRow("Preset", prow)
        left = QVBoxLayout()
        left.addWidget(self.run_label)
        left.addLayout(form)
        left.addWidget(QLabel("Prompt"))
        left.addWidget(self.prompt, 1)
        left.addWidget(self.metrics)
        left.addWidget(self.structured)
        left.addWidget(self.send)
        left.addWidget(self.status)
        right = QVBoxLayout()
        pr = QHBoxLayout()
        pr.addWidget(QLabel("Saved evaluations"))
        pr.addWidget(self.previous, 1)
        right.addLayout(pr)
        right.addWidget(self.out, 1)
        lw, rw = QWidget(), QWidget()
        lw.setLayout(left)
        rw.setLayout(right)
        split = QSplitter()
        split.addWidget(lw)
        split.addWidget(rw)
        split.setSizes([450, 800])
        QVBoxLayout(self).addWidget(split)
        self.load_presets()
        self.model.addItem(win.cfg.get("openrouter_model", ""))

    def load_presets(self):
        self.preset.blockSignals(True)
        self.preset.clear()
        self.preset.addItems(list(openrouter.PRESETS) + list(self.win.cfg.get("custom_prompts", {})))
        self.preset.blockSignals(False)
        self._preset_changed(self.preset.currentText())

    def _preset_changed(self, name):
        text = openrouter.PRESETS.get(name) or self.win.cfg.get("custom_prompts", {}).get(name, "")
        self.prompt.setPlainText(text)

    def save_preset(self):
        from PySide6.QtWidgets import QInputDialog
        name, ok = QInputDialog.getText(self, "Save preset", "Preset name")
        if ok and name:
            self.win.cfg.setdefault("custom_prompts", {})[name] = self.prompt.toPlainText()
            config.save(self.win.cfg)
            self.load_presets()
            self.preset.setCurrentText(name)

    def refresh_models(self):
        self.status.setText("Fetching models with audio input...")
        cur = self.model.currentText()

        def done(ids):
            self.model.clear()
            self.model.addItems(ids)
            self.model.setCurrentText(cur)
            self.status.setText(f"{len(ids)} audio-capable models.")
        self.win.bg.run(openrouter.audio_models, done, lambda e: self.status.setText("Model list failed: " + e))

    def set_run(self, run_dir: Path):
        self.run_dir = run_dir
        self.run_label.setText(f"Run: <b>{run_dir.name}</b>")
        self.previous.blockSignals(True)
        self.previous.clear()
        for d in sorted((run_dir / "addenda").glob("ai-*"), reverse=True) if (run_dir / "addenda").exists() else []:
            if (d / "evaluation.md").exists():
                self.previous.addItem(d.name, str(d))
        self.previous.blockSignals(False)
        self._show_previous()

    def _show_previous(self, *_):
        d = self.previous.currentData()
        self.out.setMarkdown(Path(d, "evaluation.md").read_text() if d else "")

    def go(self):
        if not self.run_dir:
            QMessageBox.information(self, "No run", "Record or open a run first.")
            return
        cfg = self.win.cfg
        key = config.api_key(cfg)
        if not key:
            QMessageBox.warning(self, "No API key", "Set OPENROUTER_API_KEY in the environment or add a key in Settings.")
            return
        model = self.model.currentText().strip()
        cfg["openrouter_model"] = model
        config.save(cfg)
        rd, prompt = self.run_dir, self.prompt.toPlainText()
        metrics, structured = self.metrics.isChecked(), self.structured.isChecked()
        self.send.setEnabled(False)
        self.status.setText(f"Compressing and sending to {model}...")
        self.win.bg.run(lambda: openrouter.evaluate(rd, prompt, model, key, dict(cfg), metrics, structured),
                        self._done, self._fail)

    def _done(self, res):
        self.send.setEnabled(True)
        u = res.get("usage") or {}
        cost = u.get("cost")
        self.status.setText(f"Saved to {Path(res['dir']).name} · {u.get('prompt_tokens')} in / {u.get('completion_tokens')} out"
                            + (f" · ${cost:.4f}" if isinstance(cost, (int, float)) else ""))
        self.set_run(self.run_dir)

    def _fail(self, err):
        self.send.setEnabled(True)
        self.status.setText("Failed: " + err[:300])


# =====================================================================================
class SettingsTab(QWidget):
    def __init__(self, win: "MainWindow"):
        super().__init__()
        self.win = win
        c = win.cfg
        self.runs_dir = QLineEdit(c["runs_dir"])
        pick = QPushButton("...")
        pick.clicked.connect(lambda: (d := QFileDialog.getExistingDirectory(self, "Runs folder", self.runs_dir.text()))
                             and self.runs_dir.setText(d))
        self.sr = QComboBox()
        self.sr.addItems(["44100", "48000", "96000", "192000"])
        self.sr.setCurrentText(str(c.get("sample_rate", 48000)))
        self.channels = QSpinBox()
        self.channels.setRange(1, 8)
        self.channels.setValue(int(c.get("channels", 1)))
        self.operator = QLineEdit(c.get("operator", ""))
        self.location = QLineEdit(c.get("location", ""))
        self.cal_on = QCheckBox("Apply calibration offset (dB added to dBFS to give dB SPL)")
        self.cal = QDoubleSpinBox()
        self.cal.setRange(-50, 200)
        self.cal.setDecimals(2)
        self.cal_on.setChecked(c.get("calibration_offset_db") is not None)
        self.cal.setValue(c.get("calibration_offset_db") or 0.0)
        self.cal_file = QLineEdit(c.get("calibration_file", ""))
        cal_pick = QPushButton("...")
        cal_pick.clicked.connect(lambda: (f := QFileDialog.getOpenFileName(self, "Mic calibration file")[0])
                                 and self.cal_file.setText(f))
        self.key = QLineEdit(c.get("openrouter_api_key", ""))
        self.key.setEchoMode(QLineEdit.Password)
        self.key.setPlaceholderText("Leave empty to use OPENROUTER_API_KEY from the environment")
        self.model = QLineEdit(c.get("openrouter_model", ""))
        self.ts_on = QCheckBox("Request an RFC 3161 timestamp when sealing (sends only a hash)")
        self.ts_on.setChecked(bool(c.get("rfc3161_enabled", True)))
        self.tsa = QLineEdit(c.get("rfc3161_tsa_url", ""))
        self.gpg = QLineEdit(c.get("gpg_sign_key", ""))
        self.gpg.setPlaceholderText("GPG key ID/email to sign manifests (optional)")

        def row(*ws):
            h = QHBoxLayout()
            for w in ws:
                h.addWidget(w)
            return h
        f = QFormLayout()
        f.addRow("Runs folder", row(self.runs_dir, pick))
        f.addRow("Sample rate (Hz)", self.sr)
        f.addRow("Channels", self.channels)
        f.addRow("Operator name", self.operator)
        f.addRow("Default location", self.location)
        f.addRow(self.cal_on)
        f.addRow("Offset (dB)", self.cal)
        f.addRow("Mic response file", row(self.cal_file, cal_pick))
        f.addRow("OpenRouter API key", self.key)
        f.addRow("Default model", self.model)
        f.addRow(self.ts_on)
        f.addRow("TSA URL", self.tsa)
        f.addRow("GPG signing key", self.gpg)
        save = QPushButton("Save settings")
        save.clicked.connect(self.save)
        f.addRow(save)
        f.addRow(QLabel(f"Config file: {config.CONFIG_FILE}"))
        w = QWidget()
        w.setLayout(f)
        w.setMaximumWidth(800)
        QVBoxLayout(self).addWidget(w)

    def save(self):
        c = self.win.cfg
        c.update({
            "runs_dir": self.runs_dir.text(), "sample_rate": int(self.sr.currentText()), "channels": self.channels.value(),
            "operator": self.operator.text(), "location": self.location.text(),
            "calibration_offset_db": self.cal.value() if self.cal_on.isChecked() else None,
            "calibration_file": self.cal_file.text(), "openrouter_api_key": self.key.text(),
            "openrouter_model": self.model.text(), "rfc3161_enabled": self.ts_on.isChecked(),
            "rfc3161_tsa_url": self.tsa.text(), "gpg_sign_key": self.gpg.text(),
        })
        config.save(c)
        self.win.record_tab.apply_cfg()
        self.win.analysis_tab.refresh_runs()
        QMessageBox.information(self, "Settings", "Saved.")


class AboutTab(QTextBrowser):
    def __init__(self):
        super().__init__()
        self.setOpenExternalLinks(True)
        guide = resources.files("noise_recorder").joinpath("data/microphone-guide.md").read_text()
        self.setMarkdown(
            f"# {APP_NAME} {__version__}\n\nRecord a fixed-length sample of a noise nuisance from an external microphone, "
            "watch its spectrum and level live, analyse it at the frequency level, ask an audio-capable AI model "
            "what it hears, and seal every run with SHA-256 hashes and an RFC 3161 timestamp so the recording can be "
            "shown to be unaltered.\n\nSource: https://github.com/danielrosehill/Nuisance-Noise-Recorder-Desktop\n\n---\n\n"
            + guide)


# =====================================================================================
class MainWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        self.cfg = config.load()
        self.setWindowTitle(f"{APP_NAME} {__version__}")
        self.resize(1400, 860)
        self.bg = Background(self)
        self.tabs = QTabWidget()
        self.ai_tab = AITab(self)
        self.record_tab = RecordTab(self)
        self.analysis_tab = AnalysisTab(self)
        self.tabs.addTab(self.record_tab, "Record")
        self.tabs.addTab(self.analysis_tab, "Analysis")
        self.tabs.addTab(self.ai_tab, "AI evaluation")
        self.tabs.addTab(SettingsTab(self), "Settings")
        self.tabs.addTab(AboutTab(), "About && mic guide")
        self.setCentralWidget(self.tabs)

    def closeEvent(self, e):
        if self.record_tab.rec:
            self.record_tab.rec.stop()
        if getattr(self.record_tab, "vcap", None):
            self.record_tab.vcap.stop()  # finish the video file cleanly
        self.record_tab._stop_preview()  # release the camera
        super().closeEvent(e)


def run() -> int:
    app = QApplication.instance() or QApplication(sys.argv)
    app.setApplicationName(APP_NAME)
    app.setDesktopFileName("nuisance-noise-recorder")
    w = MainWindow()
    w.show()
    return app.exec()
