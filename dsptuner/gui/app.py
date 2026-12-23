"""Desktop app (PySide6). Run with:  python -m dsptuner"""
from __future__ import annotations

import os
import subprocess
import sys
import threading
import time
import traceback
from typing import List, Optional

import numpy as np
import pyqtgraph as pg
from PySide6 import QtCore, QtGui, QtWidgets

from .. import __version__
from .. import protocol as P
from ..autoeq import PRESET_TARGETS, FitOptions, TargetCurve
from ..autotune import AutoTuner, TuneResult
from ..device import (LOCATION_IDS, LOCATIONS, ROLES, DspDevice, DspState, EqBand,
                       name_after_move)
from ..dspmath import channel_response, db, fractional_octave_smooth, log_freqs
from ..measure import AudioSession, MicCalibration, list_audio_devices
from ..profiles import (CHANNEL_NAME_MAX, PROFILE_NAME_MAX, ProfileStore, clean_channel_name,
                        clean_profile_name, config_dir)
from ..simulator import SimulatedDsp, VirtualCar
from ..transport import Link, SerialTransport, TrafficLog, list_ports
from . import theme as T
from .widgets import CarView, ChannelTile, EqStrip, MixDelegate, QrView, SlotCard, StepCard

SIM_LABEL = "Simulator (virtual car, no hardware)"
APP_NAME = "DSP Tuner"
WIRELESS_HINTS = ("iphone", "ipad", "airpods", "continuity")
PHONE_LABEL = "Phone over Wi-Fi (iPhone or Android)"

T.setup_pyqtgraph()


def log_folder() -> str:
    docs = QtCore.QStandardPaths.writableLocation(QtCore.QStandardPaths.DocumentsLocation) \
        or os.path.expanduser("~")
    return os.path.join(docs, "DSP Tuner logs")


def reveal_file(path: str) -> None:
    """Show a file selected in Finder / Explorer (Linux: open its folder)."""
    try:
        if sys.platform == "darwin":
            subprocess.Popen(["open", "-R", path])
        elif sys.platform == "win32":
            subprocess.Popen(["explorer", "/select,", os.path.normpath(path)])
        else:
            QtGui.QDesktopServices.openUrl(QtCore.QUrl.fromLocalFile(os.path.dirname(path)))
    except Exception:  # pragma: no cover - best effort
        QtGui.QDesktopServices.openUrl(QtCore.QUrl.fromLocalFile(os.path.dirname(path)))


def make_plot(title: str = "") -> pg.PlotWidget:
    w = pg.PlotWidget()
    if title:
        w.setTitle(title, color=T.MUTED, size="10pt")
    w.setLogMode(x=True, y=False)
    w.setXRange(np.log10(20), np.log10(20000), padding=0)
    w.showGrid(x=True, y=True, alpha=0.15)
    ticks = [20, 50, 100, 200, 500, 1000, 2000, 5000, 10000, 20000]
    w.getAxis("bottom").setTicks([[(np.log10(t), f"{t // 1000}k" if t >= 1000 else str(t)) for t in ticks], []])
    w.getAxis("left").setWidth(38)
    w.setMenuEnabled(False)
    w.setMouseEnabled(x=False, y=False)
    w.hideButtons()
    return w


def panel(*widgets, title: str = "", margins=12, stretch: bool = False) -> QtWidgets.QFrame:
    f = QtWidgets.QFrame(); f.setObjectName("panel")
    v = QtWidgets.QVBoxLayout(f); v.setContentsMargins(margins, margins, margins, margins); v.setSpacing(8)
    if title:
        lab = QtWidgets.QLabel(title.upper()); lab.setObjectName("section"); v.addWidget(lab)
    for w in widgets:
        if isinstance(w, QtWidgets.QLayout):
            v.addLayout(w)
        else:
            v.addWidget(w)
    if stretch:
        v.addStretch(1)
    return f


class Bridge(QtCore.QObject):
    frame = QtCore.Signal(object)
    slot_done = QtCore.Signal(str, bool, int)   # action, ok, slot


class TuneWorker(QtCore.QThread):
    done = QtCore.Signal(object)
    failed = QtCore.Signal(str)
    progress = QtCore.Signal(str)

    def __init__(self, tuner: AutoTuner, use_xo: bool):
        super().__init__()
        self.tuner, self.use_xo = tuner, use_xo
        tuner.progress = self.progress.emit

    def run(self):
        try:
            self.done.emit(self.tuner.run(self.use_xo))
        except Exception as exc:  # pragma: no cover - shown to user
            self.failed.emit(f"{exc}\n\n{traceback.format_exc()}")


class MainWindow(QtWidgets.QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle(APP_NAME)
        self.resize(1360, 860)
        self.device: Optional[DspDevice] = None
        self.sim: Optional[SimulatedDsp] = None
        self.car = VirtualCar()
        self.offline_state = DspState()
        self.profiles = ProfileStore.open(config_dir())
        self.profiles.apply_to(self.offline_state)
        self.result: Optional[TuneResult] = None
        self.audio: Optional[AudioSession] = None
        self.mic_cal: Optional[MicCalibration] = None
        self.phone_server = None
        self.cur_ch = 1
        self.freqs = log_freqs()
        self.bridge = Bridge()
        self.bridge.frame.connect(self._on_frame)
        self.bridge.slot_done.connect(self._slot_done)
        self._slot_busy = False
        self._last_traffic: Optional[TrafficLog] = None
        self._last_port = ""
        self.worker: Optional[TuneWorker] = None
        self._traffic_timer: Optional[QtCore.QTimer] = None
        self._applying = None
        self._refresh_timer = QtCore.QTimer(self, singleShot=True, interval=120, timeout=self.refresh_all)
        self._build()
        self._reload_cars()
        if self.profiles.replaced_unreadable:
            self.log("Car profiles could not be read, so they were reset to a new \"My car\" profile.")
        self.refresh_ports()
        self.select_channel(1)
        self.show_page(self.WELCOME)

    # ------------------------------------------------ helpers
    @property
    def state(self) -> DspState:
        return self.device.state if self.device else self.offline_state

    @property
    def ch(self):
        return self.state.channels[self.cur_ch - 1]

    def log(self, text: str):
        self.status.showMessage(text, 8000)
        self.log_view.appendPlainText(f"{time.strftime('%H:%M:%S')}  {text}")

    # ------------------------------------------------ layout
    def _build(self):
        root = QtWidgets.QWidget(); root.setObjectName("root"); self.setCentralWidget(root)
        v = QtWidgets.QVBoxLayout(root); v.setContentsMargins(16, 10, 16, 10); v.setSpacing(10)
        v.addLayout(self._build_header())
        self.pages = QtWidgets.QStackedWidget()
        self.pages.addWidget(self._build_tune_page())
        self.pages.addWidget(self._build_mixer_page())
        self.pages.addWidget(self._build_autotune_page())
        self.pages.addWidget(self._build_log_page())
        self.pages.addWidget(self._build_welcome_page())
        self.pages.addWidget(self._build_presets_page())
        v.addWidget(self.pages, 1)
        self.status = self.statusBar()
        m = self.menuBar().addMenu("File")
        m.addAction("Open preset file…", self.load_preset, QtGui.QKeySequence.Open)
        m.addAction("Save preset file…", self.save_preset, QtGui.QKeySequence.Save)
        m.addSeparator()
        m.addAction("Send everything to DSP", self.push_all)
        m.addAction("Read everything from DSP", lambda: self.device and self.device.refresh())
        m.addSeparator()
        m.addAction("Save log and show file", self.send_log)

    def _build_header(self):
        outer = QtWidgets.QVBoxLayout(); outer.setSpacing(8)
        nav_row = QtWidgets.QHBoxLayout(); nav_row.setSpacing(6)
        title = QtWidgets.QLabel("DSP <span style='color:%s'>Tuner</span>" % T.ACCENT); title.setObjectName("title")
        title.setCursor(QtCore.Qt.PointingHandCursor)
        title.setToolTip("Back to the start screen")
        title.installEventFilter(self)
        self._home_title = title
        nav_row.addWidget(title); nav_row.addSpacing(18)
        self.nav = QtWidgets.QButtonGroup(self); self.nav.setExclusive(True)
        for i, name in ((0, "Tune"), (1, "Mixer"), (self.PRESETS, "Presets"), (2, "Auto-tune"), (3, "Log")):
            b = QtWidgets.QPushButton(name); b.setObjectName("nav"); b.setCheckable(True)
            b.clicked.connect(lambda _=False, i=i: self.show_page(i))
            self.nav.addButton(b, i); nav_row.addWidget(b)
        self.nav.button(0).setChecked(True)
        nav_row.addStretch(1)

        tools = QtWidgets.QHBoxLayout(); tools.setSpacing(6)
        tools.addStretch(1)
        car_lab = QtWidgets.QLabel("CAR"); car_lab.setObjectName("section")
        self.car_header = QtWidgets.QComboBox()
        self.car_header.setMinimumContentsLength(12)
        self.car_header.setMaximumWidth(200)
        self.car_header.setSizeAdjustPolicy(
            QtWidgets.QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.car_header.setToolTip("Channel names, types, and locations for this car")
        self.car_header.activated.connect(self._car_chosen)
        tools.addWidget(car_lab); tools.addWidget(self.car_header); tools.addSpacing(12)
        self.port_box = QtWidgets.QComboBox()
        self.port_box.setMinimumContentsLength(22)
        self.port_box.setMinimumWidth(260)
        self.port_box.setMaximumWidth(320)
        self.port_box.setSizeAdjustPolicy(
            QtWidgets.QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.btn_rescan = QtWidgets.QPushButton("↻"); self.btn_rescan.setToolTip("Look for the DSP again")
        self.btn_connect = QtWidgets.QPushButton("Connect"); self.btn_connect.setObjectName("primary")
        self.conn_dot = QtWidgets.QLabel("●"); self.conn_dot.setStyleSheet(f"color:{T.BAD}; font-size:16px")
        self.conn_label = QtWidgets.QLabel("Offline"); self.conn_label.setObjectName("muted")
        for w in (self.port_box, self.btn_rescan, self.btn_connect):
            tools.addWidget(w)
        self.amp_label = QtWidgets.QLabel(); self.amp_label.setObjectName("muted")
        self.amp_label.setMinimumWidth(148)
        self.amp_label.setToolTip("Supply voltage and amplifier temperature from the DSP.")
        tools.addSpacing(8); tools.addWidget(self.conn_dot); tools.addWidget(self.conn_label)
        tools.addSpacing(8); tools.addWidget(self.amp_label); tools.addSpacing(18)
        lab = QtWidgets.QLabel("MASTER"); lab.setObjectName("section"); tools.addWidget(lab)
        self.vol = QtWidgets.QSlider(QtCore.Qt.Horizontal); self.vol.setRange(-60, 0); self.vol.setFixedWidth(120)
        self.vol_lab = QtWidgets.QLabel("0 dB"); self.vol_lab.setFixedWidth(46)
        self.vol.valueChanged.connect(lambda x: self.vol_lab.setText(f"{x} dB"))
        self.vol.sliderReleased.connect(self._master_changed)
        tools.addWidget(self.vol); tools.addWidget(self.vol_lab)
        tools.addSpacing(12)
        sub = QtWidgets.QLabel("SUB"); sub.setObjectName("section"); tools.addWidget(sub)
        self.sub_vol = QtWidgets.QSlider(QtCore.Qt.Horizontal); self.sub_vol.setRange(-60, 0); self.sub_vol.setFixedWidth(120)
        self.sub_vol.setToolTip("Subwoofer level, in addition to the trim on each sub channel.")
        self.sub_lab = QtWidgets.QLabel("0 dB"); self.sub_lab.setFixedWidth(46)
        self.sub_vol.valueChanged.connect(lambda x: self.sub_lab.setText(f"{x} dB"))
        self.sub_vol.sliderReleased.connect(self._sub_changed)
        tools.addWidget(self.sub_vol); tools.addWidget(self.sub_lab)
        tools.addStretch(1)
        self.btn_rescan.clicked.connect(self.refresh_ports)
        self.btn_connect.clicked.connect(self.toggle_connect)
        outer.addLayout(nav_row)
        outer.addLayout(tools)
        return outer

    WELCOME = 4
    PRESETS = 5

    def eventFilter(self, obj, event):
        if obj is getattr(self, "_home_title", None) and event.type() == QtCore.QEvent.MouseButtonRelease:
            if event.button() == QtCore.Qt.LeftButton:
                self.show_page(self.WELCOME)
                return True
        return super().eventFilter(obj, event)

    def show_page(self, i):
        self.pages.setCurrentIndex(i)
        if i == self.WELCOME:
            self.nav.setExclusive(False)
            for b in self.nav.buttons():
                b.setChecked(False)
            self.nav.setExclusive(True)
        else:
            self.nav.button(i).setChecked(True)
        if i == 2 and self._phone_selected():
            self._start_phone_server()

    def _build_welcome_page(self):
        w = QtWidgets.QWidget()
        outer = QtWidgets.QVBoxLayout(w); outer.setContentsMargins(40, 20, 40, 20)
        outer.addStretch(1)
        col = QtWidgets.QVBoxLayout(); col.setSpacing(14)
        hi = QtWidgets.QLabel("Let's tune your car"); hi.setStyleSheet("font-size:32px; font-weight:800")
        sub = QtWidgets.QLabel("Connect your DSP, let the app measure the speakers, then fine-tune by ear.")
        sub.setObjectName("muted"); sub.setStyleSheet("font-size:15px")
        col.addWidget(hi, 0, QtCore.Qt.AlignHCenter); col.addWidget(sub, 0, QtCore.Qt.AlignHCenter)
        col.addSpacing(18)
        col.addWidget(self._build_car_card())
        # connection card
        card = QtWidgets.QFrame(); card.setObjectName("panel")
        ch = QtWidgets.QHBoxLayout(card); ch.setContentsMargins(22, 18, 22, 18); ch.setSpacing(14)
        self.w_dot = QtWidgets.QLabel("●"); self.w_dot.setStyleSheet(f"font-size:22px; color:{T.MUTED}")
        txt = QtWidgets.QVBoxLayout(); txt.setSpacing(2)
        self.w_title = QtWidgets.QLabel(); self.w_title.setStyleSheet("font-size:16px; font-weight:700")
        self.w_text = QtWidgets.QLabel(); self.w_text.setObjectName("muted"); self.w_text.setWordWrap(True)
        txt.addWidget(self.w_title); txt.addWidget(self.w_text)
        self.w_connect = QtWidgets.QPushButton("Connect"); self.w_connect.setObjectName("primary")
        self.w_connect.setMinimumWidth(130)
        self.w_rescan = QtWidgets.QPushButton("Look again")
        self.w_connect.clicked.connect(self._welcome_connect)
        self.w_rescan.clicked.connect(self.refresh_ports)
        ch.addWidget(self.w_dot, 0, QtCore.Qt.AlignTop); ch.addLayout(txt, 1)
        ch.addWidget(self.w_rescan); ch.addWidget(self.w_connect)
        col.addWidget(card)
        steps = QtWidgets.QHBoxLayout(); steps.setSpacing(14)
        for i, (t, b) in enumerate((
                ("Connect", "Turn the car on and plug the DSP's USB cable into this computer. Bluetooth can stay on."),
                ("Auto-tune", "Measure every speaker with your phone or a USB mic. The app sets time alignment, "
                              "levels, polarity, crossovers and EQ. Nothing changes until you press Apply."),
                ("Fine-tune", "Adjust EQ, crossovers and delays by hand on the Tune tab, and save your tune "
                              "as a preset.")), start=1):
            steps.addWidget(StepCard(i, t, b), 1)
        col.addLayout(steps)
        sim = QtWidgets.QPushButton("No DSP handy? Try it with a virtual car")
        sim.setObjectName("link"); sim.setCursor(QtCore.Qt.PointingHandCursor)
        sim.clicked.connect(self._welcome_sim)
        col.addSpacing(10)
        col.addWidget(sim, 0, QtCore.Qt.AlignHCenter)
        box = QtWidgets.QWidget(); box.setLayout(col); box.setMaximumWidth(980)
        outer.addWidget(box, 0, QtCore.Qt.AlignHCenter)
        outer.addStretch(2)
        return w

    def _update_welcome(self, ports):
        dsp = [p for p in ports if p.likely_dsp]
        if dsp:
            self.w_dot.setStyleSheet(f"font-size:22px; color:{T.GOOD}")
            self.w_title.setText("DSP found")
            self.w_text.setText(f"USB adapter on {dsp[0].device}. Press Connect to read its settings.")
            self.w_connect.setEnabled(True)
        else:
            self.w_dot.setStyleSheet(f"font-size:22px; color:{T.MUTED}")
            self.w_title.setText("Looking for your DSP…")
            self.w_text.setText("Turn the car on (ignition), plug in the DSP's USB cable, then press Look again."
                                + {"darwin": "",
                                   "win32": " On Windows, install the CH340 USB driver once if you haven't."}.get(
                                    sys.platform, " On Ubuntu, remove the brltty package if the DSP never "
                                                  "shows up (it grabs CH340 adapters)."))
            self.w_connect.setEnabled(False)

    def _welcome_connect(self):
        for i in range(self.port_box.count()):
            if self.port_box.itemData(i) not in (None, "__sim__"):
                self.port_box.setCurrentIndex(i)
                break
        self.toggle_connect()

    def _welcome_sim(self):
        self.port_box.setCurrentIndex(self.port_box.findData("__sim__"))
        self.toggle_connect()

    def _build_car_card(self):
        card = QtWidgets.QFrame(); card.setObjectName("panel")
        lay = QtWidgets.QVBoxLayout(card); lay.setContentsMargins(22, 18, 22, 18); lay.setSpacing(8)
        title = QtWidgets.QLabel("CAR"); title.setObjectName("section")
        hint = QtWidgets.QLabel(
            "Names, speaker types, and locations for this car. Saved on this computer, one profile per vehicle.")
        hint.setObjectName("muted"); hint.setWordWrap(True)
        row = QtWidgets.QHBoxLayout(); row.setSpacing(8)
        self.car_box = QtWidgets.QComboBox(); self.car_box.setMinimumWidth(220)
        self.car_box.activated.connect(self._car_chosen)
        row.addWidget(self.car_box, 1)
        for label, slot in (("New", self._new_car), ("Rename", self._rename_car), ("Delete", self._delete_car)):
            button = QtWidgets.QPushButton(label)
            button.clicked.connect(slot)
            row.addWidget(button)
        lay.addWidget(title); lay.addWidget(hint); lay.addLayout(row)
        return card

    def _reload_cars(self):
        active = self.profiles.active()
        for box in (self.car_header, self.car_box):
            box.blockSignals(True)
            box.clear()
            for profile in self.profiles.profiles:
                box.addItem(profile.name, profile.id)
            index = box.findData(active.id)
            if index >= 0:
                box.setCurrentIndex(index)
            box.blockSignals(False)
        self.setWindowTitle(f"{APP_NAME} — {active.name}")

    def _car_chosen(self, index: int):
        box = self.sender()
        if box is None:
            return
        pid = box.itemData(index)
        if not pid or pid == self.profiles.active().id:
            return
        self.profiles.select(pid)
        self.profiles.apply_to(self.state)
        self._reload_cars()
        self.refresh_all()
        self.log(f"Car profile \"{self.profiles.active().name}\"")

    def _ask_car_name(self, label: str, current: str) -> Optional[str]:
        dlg = QtWidgets.QInputDialog(self)
        dlg.setWindowTitle(APP_NAME)
        dlg.setLabelText(label)
        dlg.setTextValue(current)
        field = dlg.findChild(QtWidgets.QLineEdit)
        if field:
            field.setMaxLength(PROFILE_NAME_MAX)
            field.selectAll()
        if dlg.exec() != QtWidgets.QDialog.Accepted:
            return None
        name = clean_profile_name(dlg.textValue())
        if not name:
            QtWidgets.QMessageBox.information(self, APP_NAME, "Enter a name for this car.")
            return None
        return name

    def _new_car(self):
        name = self._ask_car_name("Name this car. It starts from the standard front 3-way layout.", "")
        if name is None:
            return
        if self.profiles.name_taken(name):
            QtWidgets.QMessageBox.information(self, APP_NAME, "A car with that name already exists.")
            return
        self.profiles.create(name)
        self.profiles.apply_to(self.state)
        self._reload_cars()
        self.refresh_all()
        self.log(f"Car profile \"{name}\"")

    def _rename_car(self):
        current = self.profiles.active()
        name = self._ask_car_name("Rename this car:", current.name)
        if name is None or name == current.name:
            return
        if self.profiles.name_taken(name):
            QtWidgets.QMessageBox.information(self, APP_NAME, "A car with that name already exists.")
            return
        self.profiles.rename(name)
        self._reload_cars()
        self.log(f"Renamed the car profile to \"{name}\"")

    def _delete_car(self):
        current = self.profiles.active()
        if len(self.profiles.profiles) <= 1:
            QtWidgets.QMessageBox.information(
                self, APP_NAME, "This is the only car profile. Rename it instead of deleting it.")
            return
        if QtWidgets.QMessageBox.question(
                self, APP_NAME,
                f"Delete \"{current.name}\" from this computer?\n\nThe DSP is left as it is."
        ) != QtWidgets.QMessageBox.Yes:
            return
        self.profiles.delete_active()
        self.profiles.apply_to(self.state)
        self._reload_cars()
        self.refresh_all()
        self.log(f"Deleted car profile \"{current.name}\"")

    def _build_tune_page(self):
        w = QtWidgets.QWidget()
        g = QtWidgets.QGridLayout(w); g.setContentsMargins(0, 0, 0, 0); g.setSpacing(10)

        # left: car
        self.carview = CarView(); self.carview.selected.connect(self.select_channel)
        hint = QtWidgets.QLabel("Click a speaker to edit it"); hint.setObjectName("muted"); hint.setAlignment(QtCore.Qt.AlignCenter)
        g.addWidget(panel(self.carview, hint, title="Speakers"), 0, 0, 2, 1)

        # centre: graph + EQ
        self.eq_plot = make_plot()
        self.eq_plot.setMinimumHeight(240)
        self.graph_title = QtWidgets.QLabel(); self.graph_title.setObjectName("big")
        self.eq_strip = EqStrip()
        self.eq_strip.band_selected.connect(self._band_selected)
        self.eq_strip.gain_changed.connect(lambda i, g_: self._set_band(i, gain=g_))
        self.band_lab = QtWidgets.QLabel("Band 1"); self.band_lab.setStyleSheet("font-weight:700")
        self.band_f = QtWidgets.QSpinBox(); self.band_f.setRange(20, 20000); self.band_f.setSuffix(" Hz")
        self.band_g = QtWidgets.QDoubleSpinBox(); self.band_g.setRange(P.EQ_GAIN_MIN_DB, P.EQ_GAIN_MAX_DB); self.band_g.setSingleStep(0.5); self.band_g.setSuffix(" dB")
        self.band_q = QtWidgets.QDoubleSpinBox(); self.band_q.setRange(P.EQ_Q_MIN, P.EQ_Q_MAX); self.band_q.setSingleStep(0.1); self.band_q.setDecimals(1)
        self.band_f.editingFinished.connect(lambda: self._set_band(self.eq_strip.current, freq=self.band_f.value()))
        self.band_g.editingFinished.connect(lambda: self._set_band(self.eq_strip.current, gain=self.band_g.value()))
        self.band_q.editingFinished.connect(lambda: self._set_band(self.eq_strip.current, q=self.band_q.value()))
        b_flat = QtWidgets.QPushButton("Flatten"); b_flat.clicked.connect(self.flatten_eq)
        b_copy = QtWidgets.QPushButton("Copy to…"); b_copy.clicked.connect(self.copy_eq)
        self.eq_link = QtWidgets.QPushButton(); self.eq_link.setObjectName("toggle"); self.eq_link.setCheckable(True)
        self.eq_link.setToolTip("EQ and crossover edits on this pair are written to both channels. "
                                "Level, delay, mute, and phase stay separate.")
        self.eq_link.clicked.connect(self._eq_link_toggled)
        row = QtWidgets.QHBoxLayout()
        for x in (self.band_lab, QtWidgets.QLabel("Freq"), self.band_f, QtWidgets.QLabel("Gain"), self.band_g,
                  QtWidgets.QLabel("Q"), self.band_q):
            row.addWidget(x)
        row.addStretch(1); row.addWidget(self.eq_link); row.addWidget(b_flat); row.addWidget(b_copy)
        g.addWidget(panel(self.graph_title, self.eq_plot), 0, 1)
        g.addWidget(panel(self.eq_strip, row, title="31-band EQ"), 1, 1)

        # right: selected channel
        f = QtWidgets.QFormLayout(); f.setLabelAlignment(QtCore.Qt.AlignRight); f.setVerticalSpacing(8)
        self.channel_form = f
        self.c_name = QtWidgets.QLineEdit(); self.c_name.setMaxLength(CHANNEL_NAME_MAX)
        self.c_role = QtWidgets.QComboBox(); self.c_role.addItems(ROLES)
        self.c_location = QtWidgets.QComboBox()
        for loc, label in LOCATIONS:
            self.c_location.addItem(label, loc)
        self.c_level = QtWidgets.QDoubleSpinBox(); self.c_level.setRange(-40, 12); self.c_level.setSingleStep(0.5); self.c_level.setSuffix(" dB")
        self.c_delay = QtWidgets.QDoubleSpinBox(); self.c_delay.setRange(0, P.DELAY_RAW_MAX * P.DELAY_S_PER_RAW * 1000)
        self.c_delay.setDecimals(2); self.c_delay.setSingleStep(0.05); self.c_delay.setSuffix(" ms")
        self.c_delay_cm = QtWidgets.QLabel(); self.c_delay_cm.setObjectName("muted")
        self.c_hp = QtWidgets.QSpinBox(); self.c_hp.setRange(20, 20000); self.c_hp.setSuffix(" Hz")
        self.c_hps = QtWidgets.QComboBox(); self.c_hps.addItems([f"{s} dB/oct" for s in P.SLOPES_DB_OCT])
        self.c_lp = QtWidgets.QSpinBox(); self.c_lp.setRange(20, 20000); self.c_lp.setSuffix(" Hz")
        self.c_lps = QtWidgets.QComboBox(); self.c_lps.addItems([f"{s} dB/oct" for s in P.SLOPES_DB_OCT])
        self.c_mute = QtWidgets.QPushButton("Mute"); self.c_mute.setObjectName("toggle"); self.c_mute.setCheckable(True)
        self.c_phase = QtWidgets.QPushButton("Invert Ø"); self.c_phase.setObjectName("toggle"); self.c_phase.setCheckable(True)
        tog = QtWidgets.QHBoxLayout(); tog.addWidget(self.c_mute); tog.addWidget(self.c_phase)
        f.addRow("Name", self.c_name); f.addRow("Type", self.c_role); f.addRow("Location", self.c_location)
        f.addRow("Level", self.c_level)
        f.addRow("", tog); f.addRow("Delay", self.c_delay); f.addRow("", self.c_delay_cm)
        sec = QtWidgets.QLabel("CROSSOVER"); sec.setObjectName("section"); f.addRow(sec)
        f.addRow("High-pass", self.c_hp); f.addRow("", self.c_hps); f.addRow("Low-pass", self.c_lp); f.addRow("", self.c_lps)
        right = panel(f, title="Channel", stretch=True); right.setFixedWidth(290)
        g.addWidget(right, 0, 2, 2, 1)
        self.c_name.editingFinished.connect(lambda: self._edit("name", self.c_name.text()))
        self.c_role.activated.connect(lambda _: self._edit("role", self.c_role.currentText()))
        self.c_location.activated.connect(lambda i: self._edit("location", self.c_location.itemData(i)))
        self.c_level.editingFinished.connect(lambda: self._edit("level", self.c_level.value()))
        self.c_delay.editingFinished.connect(lambda: self._edit("delay", self.c_delay.value()))
        self.c_hp.editingFinished.connect(lambda: self._edit("hp", self.c_hp.value()))
        self.c_lp.editingFinished.connect(lambda: self._edit("lp", self.c_lp.value()))
        self.c_hps.activated.connect(lambda i: self._edit("hps", P.SLOPES_DB_OCT[i]))
        self.c_lps.activated.connect(lambda i: self._edit("lps", P.SLOPES_DB_OCT[i]))
        self.c_mute.clicked.connect(lambda v_: self._edit("mute", v_))
        self.c_phase.clicked.connect(lambda v_: self._edit("phase", v_))

        # bottom: channel tiles
        tiles = QtWidgets.QHBoxLayout(); tiles.setSpacing(8)
        self.tiles: List[ChannelTile] = []
        for i in range(1, P.NUM_OUTPUTS + 1):
            t = ChannelTile(i)
            t.clicked.connect(self.select_channel)
            t.mute_toggled.connect(lambda ch, v_: self._edit("mute", v_, ch))
            t.phase_toggled.connect(lambda ch, v_: self._edit("phase", v_, ch))
            t.level_changed.connect(lambda ch, v_: self._edit("level", v_, ch))
            self.tiles.append(t); tiles.addWidget(t)
        g.addLayout(tiles, 2, 0, 1, 3)
        g.setColumnStretch(1, 1); g.setRowStretch(0, 3); g.setRowStretch(1, 2)
        return w

    def _build_mixer_page(self):
        lab = QtWidgets.QLabel("How much of each input feeds each speaker output. Double-click a cell to change it, "
                               "or a column title to rename that input. "
                               "The inputs feeding one output can add up to 100%.")
        lab.setObjectName("muted")
        self.mix = QtWidgets.QTableWidget(P.NUM_OUTPUTS, P.NUM_ANALOG_INPUTS)
        self.mix.setHorizontalHeaderLabels(list(self.profiles.active().inputs))
        self.mix.horizontalHeader().setToolTip("Double-click an input name to rename it. Saved with this car.")
        self.mix.horizontalHeader().sectionDoubleClicked.connect(self._edit_input_name)
        self.mix.horizontalHeader().setSectionResizeMode(QtWidgets.QHeaderView.Stretch)
        self.mix.verticalHeader().setSectionResizeMode(QtWidgets.QHeaderView.Stretch)
        self.mix.setItemDelegate(MixDelegate(self.mix))
        self.mix.setShowGrid(False); self.mix.setMouseTracking(True)
        self.mix.setEditTriggers(QtWidgets.QAbstractItemView.DoubleClicked | QtWidgets.QAbstractItemView.EditKeyPressed
                                 | QtWidgets.QAbstractItemView.AnyKeyPressed)
        self.mix.setSelectionMode(QtWidgets.QAbstractItemView.SingleSelection)
        self.mix.setObjectName("mixer"); self.mix.setCornerButtonEnabled(False)
        self.mix.itemChanged.connect(self.on_mix_edit)
        return panel(lab, self.mix, title="Input mixer")

    def _build_autotune_page(self):
        w = QtWidgets.QWidget(); h = QtWidgets.QHBoxLayout(w); h.setContentsMargins(0, 0, 0, 0); h.setSpacing(10)
        f = QtWidgets.QFormLayout(); f.setLabelAlignment(QtCore.Qt.AlignRight); f.setVerticalSpacing(7)
        self.audio_in = QtWidgets.QComboBox(); self.audio_out = QtWidgets.QComboBox()
        self.mic_ch = QtWidgets.QSpinBox(); self.mic_ch.setRange(1, 8)
        self.wireless = QtWidgets.QCheckBox("Wireless mic (iPhone, Bluetooth)")
        self.wireless.setToolTip("Times every speaker against a reference speaker inside the same recording, "
                                 "so changing wireless lag doesn't upset the time alignment.")
        self.cal_btn = QtWidgets.QPushButton("Load mic calibration…"); self.cal_btn.clicked.connect(self.load_cal)
        self.sweep_level = QtWidgets.QDoubleSpinBox(); self.sweep_level.setRange(-40, 0); self.sweep_level.setValue(-12); self.sweep_level.setSuffix(" dBFS")
        self.target = QtWidgets.QComboBox()
        for k, t in PRESET_TARGETS.items():
            self.target.addItem(t.name, k)
        self.target.setCurrentIndex(1)
        self.bass = QtWidgets.QDoubleSpinBox(); self.bass.setRange(-6, 15); self.bass.setValue(7); self.bass.setSuffix(" dB")
        self.treble = QtWidgets.QDoubleSpinBox(); self.treble.setRange(-3, 1); self.treble.setSingleStep(0.1); self.treble.setValue(-0.6); self.treble.setSuffix(" dB/oct")
        self.target.currentIndexChanged.connect(self._target_changed)
        self.max_boost = QtWidgets.QDoubleSpinBox(); self.max_boost.setRange(0, 10); self.max_boost.setValue(6); self.max_boost.setSuffix(" dB")
        self.max_bands = QtWidgets.QSpinBox(); self.max_bands.setRange(1, 31); self.max_bands.setValue(16)
        self.use_xo = QtWidgets.QCheckBox("Set crossovers from speaker roles"); self.use_xo.setChecked(True)
        self.btn_tune = QtWidgets.QPushButton("Measure and auto-tune"); self.btn_tune.setObjectName("primary")
        self.btn_apply = QtWidgets.QPushButton("Apply to DSP"); self.btn_apply.setEnabled(False)
        self.btn_tune.clicked.connect(self.start_tune); self.btn_apply.clicked.connect(self.apply_tune)
        self.phone_box = self._build_phone_box()
        self.at_form = f
        self.audio_out.setToolTip("Where the test sweep plays. It has to reach the amp through the car stereo: "
                                  "pair this computer with the stereo over Bluetooth, or use its AUX input.")
        self.sweep_level.setToolTip("Start low. Raise it only if the mic level is too quiet.")
        self.adv_toggle = QtWidgets.QPushButton("Show advanced options"); self.adv_toggle.setObjectName("link")
        self.adv_toggle.setCheckable(True)
        sections = (("1   Microphone", [("Input", self.audio_in), ("", self.phone_box), ("Channel", self.mic_ch),
                                        ("", self.wireless), ("", self.cal_btn)]),
                    ("2   Playback", [("Output", self.audio_out), ("Sweep level", self.sweep_level)]),
                    ("3   Sound", [("Style", self.target), ("Bass boost", self.bass), ("Treble tilt", self.treble)]),
                    ("", [("", self.adv_toggle)]),
                    ("Advanced", [("Max boost", self.max_boost), ("Bands / ch", self.max_bands), ("", self.use_xo)]))
        self._adv_rows = []
        for title, rows in sections:
            if title:
                s = QtWidgets.QLabel(title.upper()); s.setObjectName("section"); f.addRow(s)
                if title == "Advanced":
                    self._adv_rows.append(s)
            for lab, wid in rows:
                if wid is self.phone_box:
                    f.addRow(wid)
                else:
                    f.addRow(lab, wid)
                if title == "Advanced":
                    self._adv_rows.append(wid)
        def show_adv(on):
            for wid in self._adv_rows:
                f.setRowVisible(wid, on)
            self.adv_toggle.setText("Hide advanced options" if on else "Show advanced options")
        self.adv_toggle.toggled.connect(show_adv); show_adv(False)
        self.tune_progress = QtWidgets.QProgressBar(); self.tune_progress.setVisible(False)
        self.tune_step = QtWidgets.QLabel(); self.tune_step.setVisible(False); self.tune_step.setWordWrap(True)
        f.addRow(self.btn_tune); f.addRow(self.tune_progress); f.addRow(self.tune_step); f.addRow(self.btn_apply)
        self.tune_info = QtWidgets.QLabel("Simulator mode measures a virtual car. With the real DSP, the mic goes where your head is.")
        self.tune_info.setWordWrap(True); self.tune_info.setObjectName("muted")
        f.addRow(self.tune_info)
        left = panel(f, title="Auto-tune", stretch=True)
        scroll = QtWidgets.QScrollArea(); scroll.setWidget(left); scroll.setWidgetResizable(True)
        scroll.setFixedWidth(520); scroll.setHorizontalScrollBarPolicy(QtCore.Qt.ScrollBarAlwaysOff)
        self.audio_in.addItem(PHONE_LABEL, "phone")
        import re
        for d in list_audio_devices():
            m = re.search(r"\(in (\d+), out (\d+)\)", d)
            n_in, n_out = (int(m.group(1)), int(m.group(2))) if m else (1, 1)
            if n_in:
                self.audio_in.addItem(d)
            if n_out:
                self.audio_out.addItem(d)
        for i in range(self.audio_out.count()):         # the car stereo over Bluetooth is the easy choice
            if "bluetooth" in self.audio_out.itemText(i).lower() or "dsp" in self.audio_out.itemText(i).lower():
                self.audio_out.setCurrentIndex(i); break
        self.audio_in.setCurrentIndex(0)
        self.audio_in.currentTextChanged.connect(self._input_changed)
        self.audio_out.currentTextChanged.connect(self._reset_audio)
        self._input_changed(self.audio_in.currentText())
        h.addWidget(scroll)
        self.tune_plot = make_plot("Listening position")
        self.tune_plot.addLegend(offset=(-10, 10), labelTextColor=T.TEXT)
        self.tune_table = QtWidgets.QTableWidget(0, 7)
        self.tune_table.setHorizontalHeaderLabels(["Channel", "Delay", "Level", "Polarity", "Crossover", "EQ error", "Notes"])
        self.tune_table.horizontalHeader().setStretchLastSection(True)
        self.tune_table.verticalHeader().setVisible(False)
        right_w = QtWidgets.QWidget(); right = QtWidgets.QVBoxLayout(right_w); right.setContentsMargins(0, 0, 0, 0)
        right.setSpacing(10)
        right.addWidget(panel(self.tune_plot), 3); right.addWidget(panel(self.tune_table, title="Plan"), 2)
        self.tune_stack = QtWidgets.QStackedWidget()
        self.tune_stack.addWidget(self._build_tune_empty()); self.tune_stack.addWidget(right_w)
        h.addWidget(self.tune_stack, 1)
        return w

    def _build_log_page(self):
        self.log_view = QtWidgets.QPlainTextEdit(readOnly=True)
        self.traffic_view = QtWidgets.QPlainTextEdit(readOnly=True)
        self.traffic_view.setFont(QtGui.QFontDatabase.systemFont(QtGui.QFontDatabase.FixedFont))
        b = QtWidgets.QPushButton("Save USB log as…"); b.clicked.connect(self.save_traffic)
        send = QtWidgets.QPushButton("Save log and show file"); send.setObjectName("primary")
        send.setToolTip("Saves the log in Documents/DSP Tuner logs and shows it so you can attach it to a message")
        send.clicked.connect(self.send_log)
        show = QtWidgets.QPushButton("Show USB traffic"); show.setCheckable(True)
        lab = QtWidgets.QLabel("If something on the DSP doesn't respond, press Save log and show file, then attach "
                               "the file to a message. It records every message to and from the DSP.")
        lab.setObjectName("muted"); lab.setWordWrap(True)
        row = QtWidgets.QHBoxLayout(); row.addWidget(lab, 1); row.addWidget(show); row.addWidget(b); row.addWidget(send)
        self.traffic_view.setVisible(False)
        show.toggled.connect(self.traffic_view.setVisible)
        show.toggled.connect(lambda on: show.setText("Hide USB traffic" if on else "Show USB traffic"))
        w = QtWidgets.QWidget(); v = QtWidgets.QVBoxLayout(w); v.setContentsMargins(0, 0, 0, 0)
        v.addWidget(panel(self.log_view, title="What happened"), 1)
        v.addWidget(panel(row, self.traffic_view, title="Troubleshooting"), 0)
        return w

    def _build_presets_page(self):
        intro = QtWidgets.QLabel("Your DSP has 8 memory slots. A saved slot stays in the DSP and works without "
                                 "the computer. Load swaps the whole tune in one go.")
        intro.setObjectName("muted"); intro.setWordWrap(True)
        self.slot_status = QtWidgets.QLabel(); self.slot_status.setObjectName("muted")
        grid = QtWidgets.QGridLayout(); grid.setSpacing(10)
        self.slot_cards: List[SlotCard] = []
        for n in range(1, P.NUM_PRESET_SLOTS + 1):
            c = SlotCard(n)
            c.load_clicked.connect(self.recall_slot)
            c.save_clicked.connect(self.save_slot)
            c.rename_clicked.connect(self.rename_slot)
            c.delete_clicked.connect(self.delete_slot)
            self.slot_cards.append(c)
            grid.addWidget(c, (n - 1) // 4, (n - 1) % 4)
        b_log = QtWidgets.QPushButton("Save log and show file")
        b_log.setToolTip("If the slots don't match the old app, send this file")
        b_log.clicked.connect(self.send_log)
        b_reload = QtWidgets.QPushButton("Read slots again")
        b_reload.clicked.connect(lambda: self.device and self.device.refresh())
        top = QtWidgets.QHBoxLayout(); top.addWidget(intro, 1); top.addWidget(self.slot_status); top.addWidget(b_log); top.addWidget(b_reload)
        dsp_panel = panel(top, grid, title="On the DSP")

        files_lab = QtWidgets.QLabel("Keep a copy of a tune on this computer, share it, or move it to another car. "
                                     "Opening a file sends it to the DSP right away. Save it to a slot above "
                                     "to keep it in the DSP.")
        files_lab.setObjectName("muted"); files_lab.setWordWrap(True)
        b_open = QtWidgets.QPushButton("Import from file…"); b_open.clicked.connect(self.load_preset)
        b_save = QtWidgets.QPushButton("Export to file…"); b_save.clicked.connect(self.save_preset)
        row = QtWidgets.QHBoxLayout(); row.addWidget(files_lab, 1); row.addWidget(b_open); row.addWidget(b_save)
        files_panel = panel(row, title="Files on this computer")

        w = QtWidgets.QWidget(); v = QtWidgets.QVBoxLayout(w); v.setContentsMargins(0, 0, 0, 0); v.setSpacing(10)
        v.addWidget(dsp_panel); v.addWidget(files_panel); v.addStretch(1)
        return w

    # ------------------------------------------------ on-device preset slots
    def refresh_slots(self):
        dev = self.device
        infos = dev.slots() if dev else [None] * P.NUM_PRESET_SLOTS
        for card, info in zip(self.slot_cards, infos):
            card.set_info(info, busy=self._slot_busy)
        if not dev:
            self.slot_status.setText("Not connected")
        elif self._slot_busy:
            self.slot_status.setText("Talking to the DSP…")
        elif not dev.params_complete and not dev.slot_map_seen:
            self.slot_status.setText("Reading slots…")
        else:
            used = sum(i.used for i in infos)
            self.slot_status.setText(f"{used} of {len(infos)} slots used")

    def _run_slot(self, action: str, slot: int, fn):
        if not self.device or self._slot_busy:
            return
        self._slot_busy = True
        self.refresh_slots()

        def work():
            try:
                ok = bool(fn())
            except Exception:  # pragma: no cover - reported as a failure
                traceback.print_exc()
                ok = False
            self.bridge.slot_done.emit(action, ok, slot)
        threading.Thread(target=work, daemon=True).start()

    def _slot_done(self, action: str, ok: bool, slot: int):
        self._slot_busy = False
        name = self.device.slots()[slot - 1].label if self.device else f"Slot {slot}"
        if ok:
            self.log({"save": f"Saved the current tune to slot {slot} ({name})",
                      "load": f"Loaded slot {slot} ({name})",
                      "delete": f"Deleted slot {slot}"}[action])
        else:
            what = {"save": "save to", "load": "load", "delete": "delete"}[action]
            self.log(f"The DSP didn't confirm the {action} of slot {slot}")
            box = QtWidgets.QMessageBox(QtWidgets.QMessageBox.Warning, APP_NAME,
                                        f"The DSP didn't confirm it could {what} slot {slot}.\n\n"
                                        "Check the USB cable, press Read slots again, and try once more. "
                                        "If it keeps happening, save the log and send it.", parent=self)
            send = box.addButton("Save log and show file", QtWidgets.QMessageBox.ActionRole)
            box.addButton(QtWidgets.QMessageBox.Close)
            box.exec()
            if box.clickedButton() is send:
                self.send_log()
        self.refresh_slots()
        self.refresh_all()

    def _ask_slot_name(self, slot: int, current: str) -> Optional[str]:
        dlg = QtWidgets.QInputDialog(self)
        dlg.setWindowTitle(APP_NAME)
        dlg.setLabelText(f"Name for slot {slot} (up to {P.PRESET_NAME_MAX} letters):")
        dlg.setTextValue(current)
        le = dlg.findChild(QtWidgets.QLineEdit)
        if le:
            le.setMaxLength(P.PRESET_NAME_MAX)
        if dlg.exec() != QtWidgets.QDialog.Accepted:
            return None
        return P.clean_preset_name(dlg.textValue())

    def save_slot(self, slot: int):
        if not self.device:
            return
        info = self.device.slots()[slot - 1]
        if info.used and QtWidgets.QMessageBox.question(
                self, APP_NAME, f"Slot {slot} already holds \"{info.label}\". Replace it with the current tune?"
        ) != QtWidgets.QMessageBox.Yes:
            return
        name = self._ask_slot_name(slot, info.name if info.used else "")
        if name is None:
            return
        self._run_slot("save", slot, lambda: self.device.save_slot(slot, name))

    def recall_slot(self, slot: int):
        self._run_slot("load", slot, lambda: self.device.recall_slot(slot))

    def rename_slot(self, slot: int):
        if not self.device:
            return
        info = self.device.slots()[slot - 1]
        name = self._ask_slot_name(slot, info.name)
        if name is not None:
            self.device.rename_slot(slot, name)
            self.refresh_slots()

    def delete_slot(self, slot: int):
        if not self.device:
            return
        info = self.device.slots()[slot - 1]
        if QtWidgets.QMessageBox.question(self, APP_NAME, f"Delete slot {slot} (\"{info.label}\") from the DSP?"
                                          ) != QtWidgets.QMessageBox.Yes:
            return
        self._run_slot("delete", slot, lambda: self.device.delete_slot(slot))

    # ------------------------------------------------ connection
    def refresh_ports(self):
        self.port_box.clear()
        try:
            ports = list_ports()
        except Exception as exc:
            ports = []
            self.log(f"Could not list serial ports: {exc}")
        for p in ports:
            self.port_box.addItem(p.label(), p.device)
        self.port_box.addItem(SIM_LABEL, "__sim__")
        if not any(p.likely_dsp for p in ports):
            self.port_box.setCurrentIndex(self.port_box.count() - 1)
        if hasattr(self, "w_title"):
            self._update_welcome(ports)

    def _set_conn(self, text, ok):
        self.conn_label.setText(text)
        self.conn_dot.setStyleSheet(f"color:{T.GOOD if ok else T.BAD}; font-size:16px")

    def _port_report(self) -> List[str]:
        """Every serial port the computer has, with USB IDs, for the log."""
        try:
            from serial.tools import list_ports as lp
            rows = [f"port {p.device}: {p.description} [{p.hwid}]" for p in lp.comports()]
        except Exception as exc:  # pragma: no cover
            rows = [f"could not list ports: {exc}"]
        return rows or ["no serial ports at all"]

    def _run_connect(self, dev: DspDevice) -> bool:
        """Run the handshake off the UI thread (it can take ~15 s when the app has
        to try other USB line settings) while keeping the window responsive."""
        result = {}
        status = {"text": ""}

        def work():
            try:
                result["ok"] = dev.connect(progress=lambda t: status.__setitem__("text", t))
            except Exception as exc:  # pragma: no cover
                dev.link.traffic.note(f"connect failed: {exc!r}")
                result["ok"] = False

        t = threading.Thread(target=work, name="dsp-connect", daemon=True)
        t.start()
        shown = ""
        QtWidgets.QApplication.setOverrideCursor(QtCore.Qt.WaitCursor)
        try:
            while t.is_alive():
                if status["text"] != shown:
                    shown = status["text"]
                    self.log(shown)
                QtWidgets.QApplication.processEvents(QtCore.QEventLoop.ExcludeUserInputEvents, 50)
                t.join(0.03)
        finally:
            QtWidgets.QApplication.restoreOverrideCursor()
        return bool(result.get("ok"))

    def _autosave_log(self) -> Optional[str]:
        try:
            folder = log_folder()
            os.makedirs(folder, exist_ok=True)
            path = os.path.join(folder, f"dsp-tuner-log-{time.strftime('%Y-%m-%d-%H%M%S')}.txt")
            with open(path, "w", encoding="utf-8") as fh:
                fh.write(self._log_text())
        except OSError:
            return None
        self.log(f"Log saved to {path}")
        return path

    def _tuning(self) -> bool:
        return self.worker is not None and self.worker.isRunning()

    def _ok_to_disconnect(self) -> bool:
        """Leaving mid-measurement would keep the test mutes and flat EQ on the DSP, and
        leaving mid-send would keep half a tune."""
        if not self.device or not self.device.link.alive:
            return True
        if self._tuning():
            QtWidgets.QMessageBox.information(
                self, APP_NAME, "Auto-tune is still measuring. Wait until it has put your settings back, "
                                "then disconnect.")
            return False
        QtWidgets.QApplication.setOverrideCursor(QtCore.Qt.WaitCursor)
        try:
            self.device.link.settle(20.0)
        finally:
            QtWidgets.QApplication.restoreOverrideCursor()
        return True

    def toggle_connect(self):
        if self.device:
            if not self._ok_to_disconnect():
                return
            if self._traffic_timer:
                self._traffic_timer.stop(); self._traffic_timer = None
            self._dsp_silent = False
            self._download_warned = False
            self._applying = None
            self.device.close(); self.device = None; self.sim = None
            self.profiles.apply_to(self.offline_state)
            self._set_conn("Offline", False); self.btn_connect.setText("Connect")
            self.log("Disconnected"); self.refresh_all()
            self.refresh_ports(); self.show_page(self.WELCOME)
            return
        target = self.port_box.currentData()
        try:
            if target == "__sim__":
                self.sim = SimulatedDsp(DspState.from_json(self.offline_state.to_json()))
                transport = self.sim
            else:
                transport = SerialTransport(target)
            traffic = TrafficLog()
            traffic.note(f"DSP Tuner {sys.platform}, connecting to {self.port_box.currentText()}")
            for line in self._port_report():
                traffic.note(line)
            dev = DspDevice(Link(transport, traffic=traffic), on_change=self.bridge.frame.emit)
            if self.sim:
                dev.PACE_S = 0.0
            self._last_traffic = traffic
            self._last_port = self.port_box.currentText()
            self.log(f"Connecting to {self.port_box.currentText()} …")
            ok = self._run_connect(dev)
            if not ok:
                dev.close(); self.sim = None
                self.log("The DSP did not answer. Check it is powered (ignition on) and the USB cable is in.")
                path = self._autosave_log()
                box = QtWidgets.QMessageBox(QtWidgets.QMessageBox.Warning, APP_NAME,
                                            "No answer from the DSP on that port.", parent=self)
                box.setInformativeText(
                    "Make sure the DSP is powered (ignition on), the USB cable is connected and the JBL app "
                    "is closed, then press ↻ and try again."
                    + (f"\n\nA log of this attempt was saved to:\n{path}\nPlease send that file." if path else ""))
                show = box.addButton("Show log file", QtWidgets.QMessageBox.ActionRole) if path else None
                box.addButton(QtWidgets.QMessageBox.Ok)
                box.exec()
                if show is not None and box.clickedButton() is show:
                    reveal_file(path)
                return
        except Exception as exc:
            self.sim = None
            hint = ""
            if sys.platform.startswith("linux") and isinstance(exc, PermissionError):
                hint = ("\n\nOn Linux, your user needs permission to use serial ports. Run\n"
                        "    sudo usermod -aG dialout $USER\n"
                        "then log out and back in.")
            elif sys.platform == "win32" and "denied" in str(exc).lower():
                hint = "\n\nAnother program has the port open. Close the JBL DSP app and try again."
            self.log(f"Could not open the port: {exc}")
            QtWidgets.QMessageBox.critical(self, APP_NAME, f"Could not open the port:\n{exc}{hint}")
            return
        self.device = dev
        self.profiles.apply_to(dev.state)
        dev.link.traffic.note(f"car profile: {self.profiles.active().name}")
        self._set_conn("Simulator" if self.sim else "Connected", True)
        self.btn_connect.setText("Disconnect")
        if dev.link.mcu_type is not None:
            self.log(f"Connected to {P.model_name(dev.link.mcu_type)} (firmware {dev.link.mcu_version}). "
                     "Reading its settings; nothing is changed on the DSP.")
        else:
            self.log("Connected. Reading settings from the DSP.")
        self.log(f"Channel names from car profile \"{self.profiles.active().name}\".")
        if self.pages.currentIndex() == self.WELCOME:
            self.show_page(0)
        self._traffic_timer = QtCore.QTimer(self, interval=500, timeout=self._update_traffic); self._traffic_timer.start()
        self.refresh_all()

    def _update_traffic(self):
        if self.device:
            self.traffic_view.setPlainText("\n".join(self.device.link.traffic.lines[-400:]))
            self.traffic_view.verticalScrollBar().setValue(self.traffic_view.verticalScrollBar().maximum())
            self._sync_amp()
            link = self.device.link
            self.device.check_download()
            if self.device.download_failed and not getattr(self, "_download_warned", False):
                self._download_warned = True
                self.log("The DSP's settings did not finish loading, so changes are held back. "
                         "Use File → Read everything from DSP to try again.")
            elif self.device.params_complete:
                self._download_warned = False
            self._check_applied()
            if not link.alive:
                self.log("Lost the USB connection to the DSP")
                self.toggle_connect()
                return
            # The DSP sends status frames many times a second. The vendor DLL
            # treats about 4 s without any frame as a lost link.
            silent = link.heartbeats and time.monotonic() - link.last_rx > 4.0
            if silent and not getattr(self, "_dsp_silent", False):
                self._dsp_silent = True
                link.traffic.note("nothing from the DSP for 4 s")
                self.log("The DSP stopped answering. Check the ignition and the USB cable.")
                self._set_conn("No signal", False)
            elif not silent and getattr(self, "_dsp_silent", False):
                self._dsp_silent = False
                link.traffic.note("the DSP is answering again")
                self.log("The DSP is answering again.")
                self._set_conn("Connected", True)

    def _on_frame(self, _frame):
        if not self._refresh_timer.isActive():
            self._refresh_timer.start()

    # ------------------------------------------------ refresh views
    def select_channel(self, ch: int):
        if ch != self.cur_ch:
            # The name box (and the other channel editors) stay put while they have
            # focus, so a click on the diagram would leave the previous channel's
            # text in the field. Finish that edit on the channel it belongs to first.
            self._commit_open_editor()
            self.cur_ch = ch
        self.refresh_all()

    def _commit_open_editor(self):
        fw = QtWidgets.QApplication.focusWidget()
        if fw in (self.c_name, self.c_level, self.c_delay, self.c_hp, self.c_lp,
                  self.band_f, self.band_g, self.band_q):
            fw.clearFocus()

    def refresh_all(self):
        self.refresh_slots()
        st = self.state
        c = self.ch
        self.carview.set_channels(st.channels, self.cur_ch)
        for t, cc in zip(self.tiles, st.channels):
            t.load(cc, t.ch == self.cur_ch)
        if not self.vol.isSliderDown():
            self.vol.blockSignals(True); self.vol.setValue(int(round(st.main_volume_db))); self.vol.blockSignals(False)
            self.vol_lab.setText(f"{int(round(st.main_volume_db))} dB")
        if not self.sub_vol.isSliderDown():
            self.sub_vol.blockSignals(True); self.sub_vol.setValue(int(round(st.sub_level_db))); self.sub_vol.blockSignals(False)
            self.sub_lab.setText(f"{int(round(st.sub_level_db))} dB")
        self._sync_amp()
        self.graph_title.setText(f"CH{self.cur_ch}  ·  {c.name}")
        self._sync_eq_link()
        if not self.c_name.hasFocus():
            self.c_name.setText(c.name)
        self.c_role.setCurrentText(c.role)
        loc = self.c_location.findData(c.location)
        self.c_location.setCurrentIndex(loc if loc >= 0 else 0)
        self.channel_form.setRowVisible(self.c_location, c.role != "unused")
        for wid, val in ((self.c_level, c.level_db), (self.c_delay, c.delay_ms), (self.c_hp, c.hp_freq), (self.c_lp, c.lp_freq)):
            if not wid.hasFocus():
                wid.setValue(val)
        self.c_delay_cm.setText(f"≈ {c.delay_cm:.0f} cm  ·  {c.delay_cm / 2.54:.1f} in")
        self.c_hps.setCurrentIndex(P.SLOPES_DB_OCT.index(c.hp_slope) if c.hp_slope in P.SLOPES_DB_OCT else 1)
        self.c_lps.setCurrentIndex(P.SLOPES_DB_OCT.index(c.lp_slope) if c.lp_slope in P.SLOPES_DB_OCT else 1)
        self.c_mute.setChecked(c.muted); self.c_phase.setChecked(c.inverted)
        self.eq_strip.load(c.eq)
        self._band_selected(self.eq_strip.current, plot=False)
        self.mix.blockSignals(True)
        for o in range(P.NUM_OUTPUTS):
            for i in range(P.NUM_ANALOG_INPUTS):
                it = QtWidgets.QTableWidgetItem(str(st.analog_mix[o][i])); it.setTextAlignment(QtCore.Qt.AlignCenter)
                self.mix.setItem(o, i, it)
        self.mix.setVerticalHeaderLabels([f"CH{i}  {cc.name}" for i, cc in enumerate(st.channels, start=1)])
        self.mix.setHorizontalHeaderLabels(list(self.profiles.active().inputs))
        self.mix.blockSignals(False)
        self.plot_eq()

    def plot_eq(self):
        c = self.ch
        p = self.eq_plot; p.clear()
        for i, other in enumerate(self.state.channels, start=1):
            if i != self.cur_ch and other.role != "unused":
                p.plot(self.freqs, db(channel_response(self.freqs, other, include_delay=False), -60),
                       pen=pg.mkPen(T.BORDER, width=1))
        if self.result and self.cur_ch in self.result.measurements:
            m = self.result.measurements[self.cur_ch]
            sm = fractional_octave_smooth(m.freqs, m.mag_db, 6)
            sm = sm - np.median(sm[sm > sm.max() - 25])
            p.plot(m.freqs, np.where(sm > -30, sm, np.nan), pen=pg.mkPen(T.MUTED, width=1, style=QtCore.Qt.DotLine),
                   connect="finite")
        h = channel_response(self.freqs, c, include_delay=False)
        p.plot(self.freqs, db(h, -60), pen=pg.mkPen(T.ACCENT, width=2.5),
               fillLevel=-60, brush=pg.mkBrush(255, 90, 31, 28))
        cur = self.eq_strip.current
        xs = [np.log10(b.freq) for b in c.eq]
        ys = [b.gain_db for b in c.eq]
        sc = pg.ScatterPlotItem(x=xs, y=ys, size=[11 if i == cur else 6 for i in range(len(xs))],
                                brush=[pg.mkBrush(T.ACCENT if i == cur else T.TEXT) for i in range(len(xs))],
                                pen=pg.mkPen(None))
        sc.sigClicked.connect(lambda _it, pts, *_: len(pts) and self.eq_strip.select(int(pts[0].index())))
        p.addItem(sc)
        p.setYRange(-30, 15, padding=0)

    def _band_selected(self, i, plot=True):
        b = self.ch.eq[i]
        self.band_lab.setText(f"Band {i + 1}")
        for wid, val in ((self.band_f, int(b.freq)), (self.band_g, b.gain_db), (self.band_q, b.q)):
            if not wid.hasFocus():
                wid.setValue(val)
        if plot:
            self.plot_eq()

    # ------------------------------------------------ edits
    def _master_changed(self):
        v = float(self.vol.value())
        if self.device:
            self.device.set_main_volume(v)
        else:
            self.offline_state.main_volume_db = v

    def _sub_changed(self):
        v = float(self.sub_vol.value())
        if self.device:
            self.device.set_sub_level(v)
        else:
            self.offline_state.sub_level_db = v

    def _sync_amp(self):
        reading = P.amp_reading(self.device.amp_status) if self.device and self.device.amp_status else None
        self.amp_label.setText(f"{reading[0]:.1f} V · {reading[1]}°C" if reading else "")

    def _edit(self, what, value, ch: Optional[int] = None):
        ch = ch or self.cur_ch
        c = self.state.channels[ch - 1]
        d = self.device
        if what == "name":
            c.name = clean_channel_name(str(value), c.name)
            self.c_name.setText(c.name)
        elif what == "role":
            c.role = value if value in ROLES else c.role
        elif what == "location":
            if value in LOCATION_IDS and value != c.location:
                others = [other.name for i, other in enumerate(self.state.channels) if i != ch - 1]
                c.name = name_after_move(c.name, c.location, value, others)
                c.location = value
        elif what == "level":
            d.set_level(ch, value) if d else setattr(c, "level_db", value)
        elif what == "mute":
            d.set_mute(ch, value) if d else setattr(c, "muted", value)
        elif what == "phase":
            d.set_phase(ch, value) if d else setattr(c, "inverted", value)
        elif what == "delay":
            raw = P.delay_seconds_to_raw(value / 1000.0)
            d.set_delay_raw(ch, raw) if d else setattr(c, "delay_raw", raw)
        elif what in ("hp", "hps"):
            freq = int(value) if what == "hp" else c.hp_freq
            slope = int(value) if what == "hps" else c.hp_slope
            self._write_highpass(self._eq_channels(ch), freq, slope)
        elif what in ("lp", "lps"):
            freq = int(value) if what == "lp" else c.lp_freq
            slope = int(value) if what == "lps" else c.lp_slope
            self._write_lowpass(self._eq_channels(ch), freq, slope)
        if what in ("name", "role", "location"):
            self.profiles.capture(self.state)
        self.refresh_all()

    def _partner(self, ch: int) -> int:
        return ch + 1 if ch % 2 else ch - 1

    def _eq_channels(self, ch: int) -> List[int]:
        """Channels an EQ edit should write. A linked pair is both members."""
        if self.profiles.active().eq_links[(ch - 1) // 2]:
            return [ch, self._partner(ch)]
        return [ch]

    def _sync_eq_link(self):
        ch = self.cur_ch
        partner = self._partner(ch)
        lo, hi = min(ch, partner), max(ch, partner)
        self.eq_link.blockSignals(True)
        self.eq_link.setChecked(self.profiles.active().eq_links[(ch - 1) // 2])
        self.eq_link.setText(f"Link CH{lo}+CH{hi}")
        self.eq_link.blockSignals(False)

    def _eq_link_toggled(self, on: bool):
        ch = self.cur_ch
        partner = self._partner(ch)
        lo, hi = min(ch, partner), max(ch, partner)
        self.profiles.set_eq_link((ch - 1) // 2, on)
        if on:
            bands = [EqBand(b.freq, b.gain_db, b.q, b.eq_type, b.shelf_q) for b in self.ch.eq]
            self._write_eq([ch, partner], bands)
            self._write_highpass([ch, partner], self.ch.hp_freq, self.ch.hp_slope)
            self._write_lowpass([ch, partner], self.ch.lp_freq, self.ch.lp_slope)
            self.log(f"Linked CH{lo} and CH{hi}. CH{partner} EQ and crossover now match CH{ch}.")
        else:
            self.log(f"CH{lo} and CH{hi} are no longer linked.")
        self.refresh_all()

    def _write_highpass(self, channels: List[int], freq: int, slope: int) -> None:
        if self.device:
            self.device.set_highpass_on(channels, freq, slope)
        else:
            for ch in channels:
                c = self.state.channels[ch - 1]
                c.hp_freq, c.hp_slope = int(freq), int(slope)

    def _write_lowpass(self, channels: List[int], freq: int, slope: int) -> None:
        if self.device:
            self.device.set_lowpass_on(channels, freq, slope)
        else:
            for ch in channels:
                c = self.state.channels[ch - 1]
                c.lp_freq, c.lp_slope = int(freq), int(slope)

    def _write_eq(self, channels: List[int], bands: List[EqBand]):
        if self.device:
            self.device.set_eq_on(channels, bands)
        else:
            for ch in channels:
                self.state.channels[ch - 1].eq = [EqBand(b.freq, b.gain_db, b.q, b.eq_type, b.shelf_q) for b in bands]

    def _set_band(self, i, freq=None, gain=None, q=None):
        b = self.ch.eq[i]
        freq = P.eq_freq_clamp(b.freq if freq is None else freq)
        gain = max(P.EQ_GAIN_MIN_DB, min(P.EQ_GAIN_MAX_DB, round(b.gain_db if gain is None else gain, 1)))
        q = max(P.EQ_Q_MIN, min(P.EQ_Q_MAX, round(b.q if q is None else q, 1)))
        channels = self._eq_channels(self.cur_ch)
        if self.device:
            self.device.set_eq_band_on(channels, i + 1, freq, gain, q)
        else:
            for ch in channels:
                band = self.state.channels[ch - 1].eq[i]
                band.freq, band.gain_db, band.q = float(freq), gain, q
        self.refresh_all()

    def flatten_eq(self):
        bands = [EqBand(float(f)) for f in P.DEFAULT_EQ_FREQS]
        self._write_eq(self._eq_channels(self.cur_ch), bands)
        self.refresh_all()

    def copy_eq(self):
        src = self.cur_ch
        items = [f"CH{i}  {c.name}" for i, c in enumerate(self.state.channels, start=1) if i != src]
        item, ok = QtWidgets.QInputDialog.getItem(self, APP_NAME, "Copy this EQ to:", items, 0, False)
        if not ok:
            return
        dst = int(item.split()[0][2:])
        bands = [EqBand(b.freq, b.gain_db, b.q, b.eq_type, b.shelf_q) for b in self.state.channels[src - 1].eq]
        targets = [dst]
        partner = self._partner(dst)
        if partner != src and self.profiles.active().eq_links[(dst - 1) // 2]:
            targets.append(partner)
        self._write_eq(targets, bands)
        extra = f" and CH{partner}" if len(targets) > 1 else ""
        self.log(f"Copied EQ from CH{src} to CH{dst}{extra}")

    def _edit_input_name(self, index: int):
        names = self.profiles.active().inputs
        if not 0 <= index < len(names):
            return
        header = self.mix.horizontalHeader()

        class HeaderNameEdit(QtWidgets.QLineEdit):
            def keyPressEvent(self, e):
                if e.key() == QtCore.Qt.Key_Escape:
                    self.setProperty("cancel", True)
                    self.clearFocus()
                    return
                super().keyPressEvent(e)

        edit = HeaderNameEdit(names[index], header.viewport())
        edit.setMaxLength(CHANNEL_NAME_MAX)
        edit.selectAll()
        edit.setGeometry(header.sectionViewportPosition(index), 0, header.sectionSize(index), header.viewport().height())
        done = {"v": False}

        def finish():
            if done["v"]:
                return
            done["v"] = True
            if not edit.property("cancel"):
                self.profiles.set_input_name(index, edit.text())
                self.mix.setHorizontalHeaderLabels(list(self.profiles.active().inputs))
            edit.hide()
            edit.deleteLater()

        edit.editingFinished.connect(finish)
        edit.show()
        edit.setFocus()

    def on_mix_edit(self, item):
        o = item.row()
        try:
            vals = [int(float(self.mix.item(o, i).text())) for i in range(P.NUM_ANALOG_INPUTS)]
        except (ValueError, AttributeError):
            self.refresh_all(); return
        vals = [max(0, min(100, x)) for x in vals]
        if sum(vals) > 100:
            QtWidgets.QMessageBox.information(self, APP_NAME, "The inputs feeding one output can add up to 100% at most.")
            self.refresh_all(); return
        if self.device:
            self.device.set_mix(o + 1, vals)
        else:
            self.state.analog_mix[o] = vals

    def push_all(self):
        if self.device:
            self.device.push_all(); self.log("Sent all settings to the DSP")

    # ------------------------------------------------ presets
    def save_preset(self):
        path, _ = QtWidgets.QFileDialog.getSaveFileName(self, "Save preset", "my-tune.json", "Preset (*.json)")
        if path:
            with open(path, "w", encoding="utf-8") as fh:
                fh.write(self.state.to_tune_json())
            self.log(f"Saved {os.path.basename(path)}")

    def load_preset(self):
        path, _ = QtWidgets.QFileDialog.getOpenFileName(self, "Open preset", "", "Preset (*.json)")
        if not path:
            return
        try:
            with open(path, encoding="utf-8") as fh:
                st = DspState.from_json(fh.read())
        except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
            QtWidgets.QMessageBox.warning(self, APP_NAME, f"That file isn't a DSP Tuner tune:\n{exc}")
            return
        if self.device and not self.device.params_complete:
            QtWidgets.QMessageBox.information(self, APP_NAME, "The DSP's settings are still loading. "
                                              "Wait a moment, then open the file again.")
            return
        st.keep_layout_of(self.state)
        if self.device:
            st.keep_band_types_of(self.state)
            self.device.state = st
            self.device.push_all()
        else:
            self.offline_state = st
        self.refresh_all(); self.log(f"Loaded {os.path.basename(path)}")

    def _log_text(self) -> str:
        out = [f"{APP_NAME} log, saved {time.strftime('%Y-%m-%d %H:%M:%S')}",
               f"App version: {__version__}",
               f"Computer: {sys.platform}, Python {sys.version.split()[0]}",
               f"Port: {self._last_port or 'never connected'}",
               f"Car profile: {self.profiles.active().name}",
               f"Connected now: {'yes' if self.device else 'no'}"]
        dev = self.device
        if dev:
            out.append(f"Settings download complete: {'yes' if dev.params_complete else 'no'}")
            if dev.slot_map_seen:
                out.append(f"Slot map: 0x{dev.slot_map:04X}  " + ", ".join(
                    f"{s.slot}:{s.label}{'*' if s.active else ''}" for s in dev.slots() if s.used))
            else:
                out.append("Slot map: not reported by the DSP")
            out += dev.describe()
        out += ["", "== What happened ==", self.log_view.toPlainText(), "", "== USB traffic =="]
        out += self._last_traffic.lines if self._last_traffic else ["(nothing yet: press Connect first)"]
        return "\n".join(out) + "\n"

    def send_log(self):
        """Save the log to Documents/DSP Tuner logs without asking, then show it."""
        folder = log_folder()
        try:
            os.makedirs(folder, exist_ok=True)
            path = os.path.join(folder, f"dsp-tuner-log-{time.strftime('%Y-%m-%d-%H%M%S')}.txt")
            with open(path, "w", encoding="utf-8") as fh:
                fh.write(self._log_text())
        except OSError as exc:
            QtWidgets.QMessageBox.warning(self, APP_NAME, f"Could not save the log:\n{exc}")
            return None
        self.log(f"Log saved to {path}")
        reveal_file(path)
        return path

    def save_traffic(self):
        if not self.device:
            return
        path, _ = QtWidgets.QFileDialog.getSaveFileName(self, "Save USB log", "dsp-usb-log.txt", "Text (*.txt)")
        if path:
            with open(path, "w", encoding="utf-8") as fh:
                fh.write("\n".join(self.device.link.traffic.lines))

    # ------------------------------------------------ auto-tune
    def _target_changed(self):
        t = PRESET_TARGETS[self.target.currentData()]
        self.bass.setValue(t.bass_db); self.treble.setValue(t.treble_db_per_oct)

    def _build_tune_empty(self):
        f = QtWidgets.QFrame(); f.setObjectName("panel")
        v = QtWidgets.QVBoxLayout(f); v.setContentsMargins(40, 30, 40, 30); v.addStretch(1)
        t = QtWidgets.QLabel("How auto-tune works"); t.setStyleSheet("font-size:22px; font-weight:800")
        v.addWidget(t, 0, QtCore.Qt.AlignHCenter); v.addSpacing(16)
        steps = [
            ("Place the mic", "Where your head is in the driver's seat, pointing at the roof. A phone works: "
                              "pick Phone over Wi-Fi and scan the code."),
            ("Turn the volume down", "Head unit volume low, engine off, doors closed."),
            ("Press Measure", "A short sweep plays through each speaker in turn. Tweeters are protected "
                              "with a high-pass first."),
            ("Review and apply", "You'll see the before and after here. Nothing changes on the DSP until "
                                 "you press Apply."),
        ]
        grid = QtWidgets.QGridLayout(); grid.setHorizontalSpacing(14); grid.setVerticalSpacing(16)
        for r, (a, b) in enumerate(steps):
            n = QtWidgets.QLabel(str(r + 1)); n.setFixedSize(28, 28); n.setAlignment(QtCore.Qt.AlignCenter)
            n.setStyleSheet(f"background:{T.ACCENT}; color:white; border-radius:14px; font-weight:800")
            tl = QtWidgets.QLabel(a); tl.setStyleSheet("font-weight:700")
            bl = QtWidgets.QLabel(b); bl.setObjectName("muted"); bl.setWordWrap(True); bl.setFixedWidth(440)
            bl.setMinimumHeight(bl.heightForWidth(440))
            cell = QtWidgets.QVBoxLayout(); cell.setSpacing(2); cell.addWidget(tl); cell.addWidget(bl)
            grid.addWidget(n, r, 0, QtCore.Qt.AlignTop); grid.addLayout(cell, r, 1)
        box = QtWidgets.QWidget(); box.setLayout(grid); box.setFixedWidth(500)
        v.addWidget(box, 0, QtCore.Qt.AlignHCenter); v.addStretch(2)
        return f

    def _build_phone_box(self):
        box = QtWidgets.QFrame()
        g = QtWidgets.QGridLayout(box); g.setContentsMargins(0, 4, 0, 4); g.setHorizontalSpacing(10)
        self.phone_qr = QrView(132)
        self.phone_steps = QtWidgets.QLabel(
            "1. Join the phone to the same Wi-Fi as this computer.\n"
            "2. Scan this code with the phone's camera.\n"
            "3. Accept the \"not private\" warning. It's your own computer.\n"
            "4. Tap Start microphone.")
        self.phone_steps.setToolTip("The app makes its own security certificate, so the phone warns once.\n"
                                    "iPhone: tap Show Details, then visit this website.\n"
                                    "Android: tap Advanced, then Proceed.")
        self.phone_steps.setWordWrap(True); self.phone_steps.setObjectName("muted")
        self.phone_steps.setStyleSheet("font-size:11px")
        self.phone_url = QtWidgets.QLabel(); self.phone_url.setWordWrap(True)
        self.phone_url.setTextInteractionFlags(QtCore.Qt.TextSelectableByMouse)
        self.phone_url.setStyleSheet("font-size:11px")
        self.phone_status = QtWidgets.QLabel("Waiting for the phone…"); self.phone_status.setWordWrap(True)
        for lab in (self.phone_steps, self.phone_url, self.phone_status):
            lab.setMinimumWidth(0)
            lab.setSizePolicy(QtWidgets.QSizePolicy.Ignored, QtWidgets.QSizePolicy.Preferred)
        g.addWidget(self.phone_qr, 0, 0, QtCore.Qt.AlignTop); g.addWidget(self.phone_steps, 0, 1)
        g.addWidget(self.phone_url, 1, 0, 1, 2); g.addWidget(self.phone_status, 2, 0, 1, 2)
        box.setVisible(False)
        self._phone_timer = QtCore.QTimer(self, interval=400, timeout=self._update_phone_status)
        return box

    def _phone_selected(self) -> bool:
        return self.audio_in.currentData() == "phone"

    def _start_phone_server(self) -> bool:
        if self.phone_server is None:
            try:
                from ..phonemic import PhoneMicServer
                self.phone_server = PhoneMicServer()
            except Exception as exc:
                self.phone_status.setText(f"Couldn't start the phone link: {exc}")
                return False
            self.log(f"Phone mic link ready at {self.phone_server.url}")
        self.phone_qr.set_text(self.phone_server.url)
        others = self.phone_server.urls()[1:]
        extra = ("\nOther addresses: " + ", ".join(u.split("/?")[0] for u in others)) if others else ""
        self.phone_url.setText(f"Or type: {self.phone_server.url}{extra}")
        self._phone_timer.start()
        self._update_phone_status()
        return True

    def _update_phone_status(self):
        srv = self.phone_server
        if not srv:
            return
        if srv.connected:
            lvl = srv.level_db
            self.phone_status.setText(f"<span style='color:{T.GOOD}'>●</span> {srv.device_name or 'Phone'} connected, "
                                      f"{srv.rate} Hz, level {lvl:.0f} dB")
        elif srv.rate:
            self.phone_status.setText(f"<span style='color:{T.BAD}'>●</span> The phone stopped sending. "
                                      "Keep its page open with the screen on.")
        else:
            self.phone_status.setText("Waiting for the phone… (On Windows, allow DSP Tuner through the firewall "
                                      "on private networks if asked.)")

    def _reset_audio(self, *_):
        if self.audio is not None:
            try:
                self.audio.close()
            except Exception:
                pass
            self.audio = None

    def _input_changed(self, text):
        self._reset_audio()
        phone = self._phone_selected()
        self.phone_box.setVisible(phone)
        self.at_form.setRowVisible(self.mic_ch, not phone)
        self.at_form.setRowVisible(self.wireless, not phone)
        if phone:
            self.wireless.setChecked(True)
            self.wireless.setEnabled(False)
            if getattr(self, "pages", None) is not None and self.pages.currentIndex() == 2:
                self._start_phone_server()
            else:
                self.phone_status.setText("The QR code appears here.")
            self.tune_info.setText("Phone mic: expect about ±2 dB from 60 Hz to 10 kHz. Deep bass and the top octave "
                                   "are less reliable, so the EQ leaves them alone unless you load a calibration file. "
                                   "iPhone: set Mic Mode to Standard in Control Center.")
            return
        self.wireless.setEnabled(True)
        self._phone_timer.stop()
        if any(h in text.lower() for h in WIRELESS_HINTS):
            self.wireless.setChecked(True)
            self.tune_info.setText("iPhone mic: in Control Center set Mic Mode to Standard or Wide Spectrum, not Voice "
                                   "Isolation. Expect about ±2 dB from 60 Hz to 10 kHz. Deep bass and the top octave "
                                   "are less reliable, so the EQ leaves them alone.")

    def load_cal(self):
        path, _ = QtWidgets.QFileDialog.getOpenFileName(self, "Mic calibration file", "", "Calibration (*.txt *.cal *.frd);;All (*)")
        if path:
            try:
                self.mic_cal = MicCalibration.load(path)
                self.cal_btn.setText(f"Calibration: {os.path.basename(path)}")
            except Exception as exc:
                QtWidgets.QMessageBox.warning(self, APP_NAME, f"Could not read that file:\n{exc}")

    def _measure_fn(self):
        if self.sim:
            def sim_measure(ch, switch=None):
                if switch is not None:
                    switch()
                return self.car.measure(self.device.state, ch)
            return sim_measure
        if self.audio is None:
            dev_out = int(self.audio_out.currentText().split(":")[0])
            if self._phone_selected():
                from ..phonemic import PhoneAudioSession
                if not self._start_phone_server():
                    raise RuntimeError(self.phone_status.text())
                self.audio = PhoneAudioSession(self.phone_server, dev_out)
            else:
                dev_in = int(self.audio_in.currentText().split(":")[0])
                self.audio = AudioSession(dev_in, dev_out, mic_channel=self.mic_ch.value() - 1)
        level = 10 ** (self.sweep_level.value() / 20)
        names = {i: c.name for i, c in enumerate(self.state.channels, start=1)}

        def measure(ch, switch=None):
            if switch is not None:
                return self.audio.measure_with_reference(switch, label=names[ch], mic_cal=self.mic_cal, level=level)
            return self.audio.measure(label=names[ch], mic_cal=self.mic_cal, level=level)
        return measure

    def start_tune(self):
        if not self.device:
            QtWidgets.QMessageBox.information(self, APP_NAME, "Connect to the DSP (or the simulator) first.")
            return
        if not self.sim:
            ok = QtWidgets.QMessageBox.question(
                self, APP_NAME,
                "A test sweep will play through each speaker in turn.\n\n"
                "• Turn the head unit volume down low first\n"
                "• Put the mic where your head is, pointing at the roof\n"
                "• Engine off, doors closed, car quiet\n\n"
                "Tweeters always get a 2 kHz high-pass before they are measured. Continue?")
            if ok != QtWidgets.QMessageBox.Yes:
                return
        tgt = TargetCurve(self.target.currentText(), self.bass.value(), 90.0, self.treble.value())
        opts = FitOptions(max_boost_db=self.max_boost.value(), max_bands=self.max_bands.value())
        if self.wireless.isChecked() and not self.mic_cal:
            opts.fmin, opts.fmax = 45.0, 12000.0          # phone mics are unreliable at the extremes
        try:
            tuner = AutoTuner(self.device, self._measure_fn(), tgt, opts)
        except Exception as exc:
            QtWidgets.QMessageBox.critical(self, APP_NAME, f"Audio device problem:\n{exc}")
            return
        if self.wireless.isChecked():
            refs = [i for i, c in enumerate(self.state.channels, start=1) if c.role in ("woofer", "midrange", "full")]
            tuner.reference_ch = refs[0] if refs else 1
        self.tuner = tuner
        self.worker = TuneWorker(tuner, self.use_xo.isChecked())
        self.worker.progress.connect(self.log)
        self.worker.progress.connect(self._tune_progress)
        self.worker.done.connect(self.show_result)
        self.worker.failed.connect(self._tune_failed)
        self.btn_tune.setEnabled(False); self.btn_apply.setEnabled(False)
        n = sum(1 for c in self.state.channels if c.role != "unused")
        self.tune_progress.setRange(0, n + 2); self.tune_progress.setValue(0)
        self.tune_progress.setVisible(True); self.tune_step.setVisible(True)
        self.tune_step.setText("Getting ready…")
        self.btn_tune.setText("Measuring…")
        self.worker.start()

    def _tune_progress(self, msg):
        self.tune_step.setText(msg)
        self.tune_progress.setValue(min(self.tune_progress.maximum() - 1, self.tune_progress.value() + 1))

    def _tune_ui_done(self):
        self.btn_tune.setText("Measure again")
        self.tune_progress.setVisible(False); self.tune_step.setVisible(False)

    def _tune_failed(self, msg):
        self.btn_tune.setEnabled(True); self._tune_ui_done(); self.btn_tune.setText("Measure and auto-tune")
        short, _, detail = msg.partition("\n\n")
        if detail:
            self.log_view.appendPlainText(detail)
        QtWidgets.QMessageBox.warning(self, APP_NAME, f"The measurement stopped.\n\n{short}\n\n"
                                      "Your DSP settings were put back. Details are on the Log tab.")

    def show_result(self, res: TuneResult):
        self.result = res
        self.tune_stack.setCurrentIndex(1)
        self.btn_tune.setEnabled(True); self.btn_apply.setEnabled(True); self._tune_ui_done()
        p = self.tune_plot; p.clear()
        p.plot(res.freqs, res.target_db, pen=pg.mkPen(T.GOOD, width=2, style=QtCore.Qt.DashLine), name="Target")
        p.plot(res.freqs, res.before_db, pen=pg.mkPen(T.MUTED, width=1.5), name="Before")
        p.plot(res.freqs, res.after_db, pen=pg.mkPen(T.ACCENT, width=3), name="After (predicted)")
        mid = float(np.median(res.after_db)); p.setYRange(mid - 25, mid + 20)
        t = self.tune_table; t.setRowCount(len(res.reports))
        for r, rep in enumerate(res.reports):
            hp, hps, lp, lps = rep.crossover
            xo = f"HP {hp} Hz / {hps}" + ("" if lp >= 20000 else f", LP {lp} Hz / {lps}")
            vals = [f"CH{rep.ch} {rep.name}", f"{rep.delay_ms:.2f} ms", f"{rep.level_trim_db:+.1f} dB",
                    "inverted" if rep.inverted else "normal", xo,
                    f"{rep.eq_rms_before:.1f} → {rep.eq_rms_after:.1f} dB ({rep.bands_used} bands)", "; ".join(rep.notes)]
            for c, v in enumerate(vals):
                t.setItem(r, c, QtWidgets.QTableWidgetItem(v))
        t.resizeColumnsToContents()
        self.log("Auto-tune finished. Review the plan, then press Apply to DSP.")
        self.tune_info.setText("Done. Check the plan on the right, then press <b>Apply to DSP</b>. "
                               "Your previous settings stay on the DSP until you do.")
        self.refresh_all()

    def apply_tune(self):
        if not (self.result and self.device):
            return
        self._applying = self.device.link.unconfirmed
        self.tuner.apply(self.result)
        self.log("Sending the auto-tune to the DSP")
        self.tune_info.setText("Sending the new settings to the DSP. Keep the USB cable in…")
        self.btn_apply.setEnabled(False)
        self.refresh_all()

    def _check_applied(self):
        """Report the outcome once the DSP has answered every setting of an applied tune."""
        if self._applying is None or not self.device.link.idle():
            return
        missed = self.device.link.unconfirmed - self._applying
        self._applying = None
        if missed:
            self.log(f"The DSP did not confirm {missed} of the auto-tune settings")
            self.tune_info.setText(f"The DSP did not confirm {missed} settings. Check the USB cable, then press "
                                   "<b>Apply to DSP</b> again.")
            self.btn_apply.setEnabled(self.result is not None)
        else:
            self.log("Applied the auto-tune. The DSP confirmed every setting.")
            self.tune_info.setText("Applied. Fine-tune by ear on the Tune tab, and save your tune to a slot on the "
                                   "Presets tab.")

    def closeEvent(self, e):
        if not self._ok_to_disconnect():
            e.ignore()
            return
        if self.device:
            self.device.close()
        if self.phone_server:
            self.phone_server.close()
        if self.audio:
            self.audio.close()
        super().closeEvent(e)


def main(argv=None):
    app = QtWidgets.QApplication(argv or sys.argv)
    app.setApplicationName(APP_NAME)
    app.setStyle("Fusion")
    icon = os.path.join(os.path.dirname(os.path.abspath(__file__)), "icon.png")
    if os.path.exists(icon):
        app.setWindowIcon(QtGui.QIcon(icon))
    app.setStyleSheet(T.QSS)
    w = MainWindow(); w.show()
    selftest = os.environ.get("DSPTUNER_SELFTEST")
    if selftest:  # used by CI: open the window, then write "ok" and quit
        def _done():
            try:
                import sounddevice  # noqa: F401
                audio = "audio library loaded"
            except Exception as exc:
                audio = f"audio library missing: {exc}"
            with open(selftest, "w") as f:
                f.write(f"ok ({audio})")
            app.quit()
        QtCore.QTimer.singleShot(1500, _done)
    return app.exec()
