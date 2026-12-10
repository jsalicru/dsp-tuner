"""Custom widgets: car diagram, 31-band EQ strip, channel tiles."""
from __future__ import annotations

from typing import List, Optional

from PySide6 import QtCore, QtGui, QtWidgets

from .. import protocol as P
from . import theme as T


def _short_freq(f: float) -> str:
    if f >= 1000:
        return f"{round(f / 100) / 10:g}k"
    return f"{f:.0f}"


# ------------------------------------------------------------------ car
class CarView(QtWidgets.QWidget):
    """Top-down cabin sketch with a dot for each output. Click a dot to select it."""
    selected = QtCore.Signal(int)

    # (x, y) as fractions of the car body. Front is toward the top.
    POS = {
        "dash-l": (0.22, 0.26), "dash-c": (0.50, 0.22), "dash-r": (0.78, 0.26),
        "front-door-l": (0.10, 0.44), "front-door-r": (0.90, 0.44),
        "rear-door-l": (0.10, 0.64), "rear-door-r": (0.90, 0.64),
        "rear-deck-l": (0.30, 0.80), "rear-deck-c": (0.50, 0.80), "rear-deck-r": (0.70, 0.80),
        "trunk-l": (0.32, 0.93), "trunk-c": (0.50, 0.93), "trunk-r": (0.68, 0.93),
    }

    def __init__(self):
        super().__init__()
        self.setMinimumSize(200, 360)
        self.setSizePolicy(QtWidgets.QSizePolicy.Expanding, QtWidgets.QSizePolicy.Expanding)
        self.channels = []
        self.current = 1
        self._hits = {}

    def set_channels(self, channels, current: int):
        self.channels, self.current = channels, current
        self.update()

    def sizeHint(self):
        return QtCore.QSize(230, 420)

    def _layout(self):
        """Dot positions, spreading out channels that share a spot."""
        used = {}
        out = {}
        for i, c in enumerate(self.channels, start=1):
            x, y = self.POS.get(c.location, (0.50, 0.50))
            n = used.get(c.location, 0)
            used[c.location] = n + 1
            # A second speaker in the same spot steps inward, toward the middle of the car.
            out[i] = (x + (0.07 if x < 0.5 else -0.07) * n, y + 0.05 * n)
        return out

    def paintEvent(self, _):
        p = QtGui.QPainter(self)
        p.setRenderHint(QtGui.QPainter.Antialiasing)
        w, h = self.width(), self.height()
        bw = min(w * 0.78, h * 0.46)
        bh = bw * 2.05
        x0, y0 = (w - bw) / 2, (h - bh) / 2
        body = QtCore.QRectF(x0, y0, bw, bh)
        # body
        p.setPen(QtGui.QPen(QtGui.QColor(T.BORDER), 2))
        p.setBrush(QtGui.QColor(T.PANEL_2))
        p.drawRoundedRect(body, bw * 0.32, bw * 0.32)
        # windscreen and rear window
        p.setBrush(QtGui.QColor(T.BG))
        p.setPen(QtCore.Qt.NoPen)
        p.drawRoundedRect(QtCore.QRectF(x0 + bw * 0.14, y0 + bh * 0.17, bw * 0.72, bh * 0.10), 8, 8)
        p.drawRoundedRect(QtCore.QRectF(x0 + bw * 0.18, y0 + bh * 0.78, bw * 0.64, bh * 0.07), 8, 8)
        # seats
        p.setBrush(QtGui.QColor(T.BORDER))
        for sx in (0.22, 0.56):
            p.drawRoundedRect(QtCore.QRectF(x0 + bw * sx, y0 + bh * 0.34, bw * 0.22, bh * 0.13), 6, 6)
        p.drawRoundedRect(QtCore.QRectF(x0 + bw * 0.22, y0 + bh * 0.56, bw * 0.56, bh * 0.12), 6, 6)
        # listener
        p.setBrush(QtGui.QColor(T.MUTED))
        p.drawEllipse(QtCore.QPointF(x0 + bw * 0.33, y0 + bh * 0.39), bw * 0.045, bw * 0.045)
        # speakers
        self._hits = {}
        font = p.font(); font.setPointSizeF(8.5); font.setBold(True); p.setFont(font)
        for ch, (fx, fy) in self._layout().items():
            c = self.channels[ch - 1]
            cx, cy = x0 + bw * fx, y0 + bh * fy
            r = bw * (0.085 if c.role == "sub" else 0.065)
            sel = ch == self.current
            unused = c.role == "unused"
            col = QtGui.QColor(T.ACCENT if sel else (T.MUTED if unused or c.muted else T.TEXT))
            if sel:
                p.setPen(QtCore.Qt.NoPen)
                p.setBrush(QtGui.QColor(255, 90, 31, 60))
                p.drawEllipse(QtCore.QPointF(cx, cy), r * 1.9, r * 1.9)
            pen = QtGui.QPen(col, 2)
            pen.setStyle(QtCore.Qt.DashLine if unused else QtCore.Qt.SolidLine)
            p.setPen(pen)
            p.setBrush(QtGui.QColor(T.BG))
            p.drawEllipse(QtCore.QPointF(cx, cy), r, r)
            p.setPen(col)
            p.drawText(QtCore.QRectF(cx - r, cy - r, 2 * r, 2 * r), QtCore.Qt.AlignCenter, str(ch))
            if c.inverted:
                p.drawText(QtCore.QRectF(cx + r * 0.6, cy - r * 1.9, r * 2, r * 1.2), QtCore.Qt.AlignLeft, "Ø")
            self._hits[ch] = (cx, cy, r * 1.6)
        p.end()

    def mousePressEvent(self, e):
        pos = e.position()
        for ch, (cx, cy, r) in self._hits.items():
            if (pos.x() - cx) ** 2 + (pos.y() - cy) ** 2 <= r * r:
                self.selected.emit(ch)
                return


# ------------------------------------------------------------------ EQ strip
class EqStrip(QtWidgets.QWidget):
    """31 vertical gain sliders. Clicking one selects that band for editing."""
    band_selected = QtCore.Signal(int)
    gain_changed = QtCore.Signal(int, float)

    def __init__(self):
        super().__init__()
        lay = QtWidgets.QHBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(2)
        self.sliders: List[QtWidgets.QSlider] = []
        self.labels: List[QtWidgets.QLabel] = []
        self.current = 0
        for i in range(P.NUM_EQ_BANDS):
            col = QtWidgets.QVBoxLayout(); col.setSpacing(2)
            s = QtWidgets.QSlider(QtCore.Qt.Vertical)
            s.setRange(int(P.EQ_GAIN_MIN_DB * 10), int(P.EQ_GAIN_MAX_DB * 10))
            s.setMinimumHeight(110)
            s.setPageStep(10)
            s.sliderPressed.connect(lambda i=i: self.select(i))
            s.sliderReleased.connect(lambda i=i: self.gain_changed.emit(i, self.sliders[i].value() / 10))
            s.valueChanged.connect(lambda v, i=i: self._tip(i, v))
            lab = QtWidgets.QLabel(); lab.setAlignment(QtCore.Qt.AlignCenter); lab.setObjectName("muted")
            lab.setStyleSheet("font-size:9px")
            col.addWidget(s, 1, QtCore.Qt.AlignHCenter); col.addWidget(lab)
            lay.addLayout(col)
            self.sliders.append(s); self.labels.append(lab)

    def _tip(self, i, v):
        self.sliders[i].setToolTip(f"{v / 10:+.1f} dB")

    def select(self, i: int):
        self.current = i
        for j, lab in enumerate(self.labels):
            lab.setStyleSheet(f"font-size:9px; color:{T.ACCENT if j == i else T.MUTED}; font-weight:{700 if j == i else 400}")
        self.band_selected.emit(i)

    def load(self, bands):
        for i, b in enumerate(bands):
            s = self.sliders[i]
            if not s.isSliderDown():
                s.blockSignals(True); s.setValue(int(round(b.gain_db * 10))); s.blockSignals(False)
            self.labels[i].setText(_short_freq(b.freq))


# ------------------------------------------------------------------ channel tile
class ChannelTile(QtWidgets.QFrame):
    clicked = QtCore.Signal(int)
    mute_toggled = QtCore.Signal(int, bool)
    phase_toggled = QtCore.Signal(int, bool)
    level_changed = QtCore.Signal(int, float)

    def __init__(self, ch: int):
        super().__init__()
        self.ch = ch
        self.setObjectName("panel")
        self.setMinimumWidth(120)
        v = QtWidgets.QVBoxLayout(self); v.setContentsMargins(10, 8, 10, 8); v.setSpacing(4)
        top = QtWidgets.QHBoxLayout()
        self.num = QtWidgets.QLabel(f"CH{ch}"); self.num.setStyleSheet("font-weight:800")
        self.delay = QtWidgets.QLabel(); self.delay.setObjectName("muted"); self.delay.setStyleSheet("font-size:11px")
        top.addWidget(self.num); top.addStretch(1); top.addWidget(self.delay)
        self.name = QtWidgets.QLabel(); self.name.setObjectName("muted"); self.name.setStyleSheet("font-size:11px")
        self.level = QtWidgets.QSlider(QtCore.Qt.Horizontal); self.level.setRange(-400, 120)
        self.level_lab = QtWidgets.QLabel(); self.level_lab.setStyleSheet("font-size:11px")
        self.level.sliderReleased.connect(lambda: self.level_changed.emit(self.ch, self.level.value() / 10))
        self.level.valueChanged.connect(lambda v: self.level_lab.setText(f"{v / 10:+.1f} dB"))
        btns = QtWidgets.QHBoxLayout()
        self.mute = QtWidgets.QPushButton("M"); self.mute.setObjectName("toggle"); self.mute.setCheckable(True)
        self.mute.setToolTip("Mute")
        self.phase = QtWidgets.QPushButton("Ø"); self.phase.setObjectName("toggle"); self.phase.setCheckable(True)
        self.phase.setToolTip("Invert polarity (180°)")
        self.mute.clicked.connect(lambda v: self.mute_toggled.emit(self.ch, v))
        self.phase.clicked.connect(lambda v: self.phase_toggled.emit(self.ch, v))
        btns.addWidget(self.mute); btns.addWidget(self.phase); btns.addStretch(1); btns.addWidget(self.level_lab)
        v.addLayout(top); v.addWidget(self.name); v.addWidget(self.level); v.addLayout(btns)

    def mousePressEvent(self, e):
        self.clicked.emit(self.ch)
        super().mousePressEvent(e)

    def load(self, c, selected: bool):
        self.name.setText(c.name)
        self.delay.setText(f"{c.delay_ms:.2f} ms")
        if not self.level.isSliderDown():
            self.level.blockSignals(True); self.level.setValue(int(round(c.level_db * 10))); self.level.blockSignals(False)
        self.level_lab.setText(f"{c.level_db:+.1f} dB")
        self.mute.setChecked(c.muted); self.phase.setChecked(c.inverted)
        unused = c.role == "unused"
        border = T.ACCENT if selected else (T.MUTED if unused else T.BORDER)
        self.setStyleSheet(f"QFrame#panel {{ border: 1px solid {border}; }}")
        # The tile stays clickable so an unused channel can be selected and
        # given a type again. The level and polarity controls stay off, and
        # clicks on them fall through to the tile.
        self.setEnabled(True)
        for wid in (self.level, self.mute, self.phase):
            wid.setEnabled(not unused)
            wid.setAttribute(QtCore.Qt.WA_TransparentForMouseEvents, unused)
        self.setToolTip("Unused. Click to choose a speaker type." if unused else "")


# ------------------------------------------------------------------ QR code
class QrView(QtWidgets.QWidget):
    """Draws a QR code for a URL (no image libraries needed)."""

    def __init__(self, size: int = 150):
        super().__init__()
        self.setFixedSize(size, size)
        self._matrix = []

    def set_text(self, text: str):
        import qrcode
        q = qrcode.QRCode(border=2, error_correction=qrcode.constants.ERROR_CORRECT_M)
        q.add_data(text)
        q.make(fit=True)
        self._matrix = q.get_matrix()
        self.update()

    def paintEvent(self, _):
        p = QtGui.QPainter(self)
        p.fillRect(self.rect(), QtGui.QColor("white"))
        n = len(self._matrix)
        if n:
            cell = self.width() / n
            p.setPen(QtCore.Qt.NoPen)
            p.setBrush(QtGui.QColor("black"))
            for y, row in enumerate(self._matrix):
                for x, on in enumerate(row):
                    if on:
                        p.drawRect(QtCore.QRectF(x * cell, y * cell, cell + 0.5, cell + 0.5))
        p.end()


# ------------------------------------------------------------------ mixer cells
class MixDelegate(QtWidgets.QStyledItemDelegate):
    """Shows each mix value as a filled bar with a percentage, edited with a spin box."""

    def paint(self, p, option, index):
        try:
            v = int(float(index.data() or 0))
        except ValueError:
            v = 0
        r = option.rect.adjusted(6, 6, -6, -6)
        p.save()
        p.setRenderHint(QtGui.QPainter.Antialiasing)
        hover = bool(option.state & QtWidgets.QStyle.State_MouseOver)
        p.setPen(QtGui.QPen(QtGui.QColor(T.ACCENT if hover else T.BORDER), 1))
        p.setBrush(QtGui.QColor(T.PANEL))
        p.drawRoundedRect(r, 6, 6)
        if v > 0:
            fill = QtCore.QRectF(r.x(), r.y(), r.width() * v / 100.0, r.height())
            p.setPen(QtCore.Qt.NoPen)
            p.setBrush(QtGui.QColor(255, 90, 31, 70 + int(v * 1.3)))
            p.drawRoundedRect(fill, 6, 6)
        f = p.font(); f.setBold(v > 0); p.setFont(f)
        p.setPen(QtGui.QColor(T.TEXT if v > 0 else T.MUTED))
        p.drawText(r, QtCore.Qt.AlignCenter, f"{v}%" if v > 0 else "off")
        p.restore()

    def createEditor(self, parent, option, index):
        sb = QtWidgets.QSpinBox(parent)
        sb.setRange(0, 100); sb.setSingleStep(5); sb.setSuffix(" %"); sb.setAlignment(QtCore.Qt.AlignCenter)
        return sb

    def setEditorData(self, editor, index):
        try:
            editor.setValue(int(float(index.data() or 0)))
        except ValueError:
            editor.setValue(0)

    def setModelData(self, editor, model, index):
        editor.interpretText()
        model.setData(index, str(editor.value()))


# ------------------------------------------------------------------ welcome
class StepCard(QtWidgets.QFrame):
    def __init__(self, num: int, title: str, text: str):
        super().__init__()
        self.setObjectName("panel")
        self.setMinimumHeight(190)
        v = QtWidgets.QVBoxLayout(self); v.setContentsMargins(20, 18, 20, 18); v.setSpacing(6)
        n = QtWidgets.QLabel(str(num)); n.setFixedSize(32, 32); n.setAlignment(QtCore.Qt.AlignCenter)
        n.setStyleSheet(f"background:{T.ACCENT}; color:white; border-radius:16px; font-weight:800; font-size:15px")
        t = QtWidgets.QLabel(title); t.setStyleSheet("font-size:16px; font-weight:700")
        b = QtWidgets.QLabel(text); b.setWordWrap(True); b.setObjectName("muted")
        v.addWidget(n); v.addSpacing(4); v.addWidget(t); v.addWidget(b); v.addStretch(1)


class SlotCard(QtWidgets.QFrame):
    """One of the DSP's on-device preset slots."""
    load_clicked = QtCore.Signal(int)
    save_clicked = QtCore.Signal(int)
    rename_clicked = QtCore.Signal(int)
    delete_clicked = QtCore.Signal(int)

    def __init__(self, slot: int):
        super().__init__()
        self.slot = slot
        self.setObjectName("panel")
        self.setMinimumHeight(150)
        v = QtWidgets.QVBoxLayout(self); v.setContentsMargins(16, 14, 16, 14); v.setSpacing(4)
        top = QtWidgets.QHBoxLayout()
        num = QtWidgets.QLabel(f"SLOT {slot}"); num.setObjectName("section")
        self.badge = QtWidgets.QLabel("● Playing now")
        self.badge.setStyleSheet(f"color:{T.ACCENT}; font-weight:700; font-size:11px")
        top.addWidget(num); top.addStretch(1); top.addWidget(self.badge)
        self.name = QtWidgets.QLabel(); self.name.setStyleSheet("font-size:17px; font-weight:700")
        self.sub = QtWidgets.QLabel(); self.sub.setObjectName("muted")
        row = QtWidgets.QHBoxLayout(); row.setSpacing(6)
        self.btn_load = QtWidgets.QPushButton("Load"); self.btn_load.setObjectName("primary")
        self.btn_save = QtWidgets.QPushButton("Save here")
        self.btn_more = QtWidgets.QToolButton(); self.btn_more.setText("⋯")
        self.btn_more.setPopupMode(QtWidgets.QToolButton.InstantPopup)
        menu = QtWidgets.QMenu(self.btn_more)
        self.act_rename = menu.addAction("Rename…", lambda: self.rename_clicked.emit(self.slot))
        self.act_delete = menu.addAction("Delete", lambda: self.delete_clicked.emit(self.slot))
        self.btn_more.setMenu(menu)
        self.btn_load.clicked.connect(lambda: self.load_clicked.emit(self.slot))
        self.btn_save.clicked.connect(lambda: self.save_clicked.emit(self.slot))
        row.addWidget(self.btn_load, 1); row.addWidget(self.btn_save, 1); row.addWidget(self.btn_more)
        v.addLayout(top); v.addWidget(self.name); v.addWidget(self.sub); v.addStretch(1); v.addLayout(row)
        self.set_info(None)

    def set_info(self, info, busy: bool = False):
        """info is a device.PresetSlot, or None when no DSP is connected."""
        online = info is not None
        used = online and info.used
        if not online:
            self.name.setText("—"); self.sub.setText("Connect the DSP")
        elif used:
            self.name.setText(info.label); self.sub.setText("Saved on the DSP")
        else:
            self.name.setText("Empty"); self.sub.setText("Nothing saved yet")
        self.badge.setVisible(bool(used and info.active))
        self.setStyleSheet(f"QFrame#panel {{ border-color: {T.ACCENT}; }}" if used and info.active else "")
        self.btn_load.setEnabled(used and not busy)
        self.btn_save.setEnabled(online and not busy)
        self.btn_more.setEnabled(online and not busy)
        self.act_delete.setEnabled(bool(used))
