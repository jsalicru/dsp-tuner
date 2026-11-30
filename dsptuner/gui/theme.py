"""Dark navy theme with an orange accent."""
import pyqtgraph as pg

BG = "#1f2530"
PANEL = "#2a3140"
PANEL_2 = "#323a4b"
BORDER = "#3d4659"
TEXT = "#e8ebf1"
MUTED = "#9aa3b4"
ACCENT = "#ff5a1f"
ACCENT_SOFT = "#ff5a1f33"
GOOD = "#3ccf8e"
BAD = "#ff5c5c"
BLUE = "#5aa9ff"

QSS = f"""
* {{ font-size: 13px; color: {TEXT}; }}
QMainWindow, QWidget#root {{ background: {BG}; }}
QWidget {{ background: transparent; }}
QFrame#panel, QGroupBox {{ background: {PANEL}; border: 1px solid {BORDER}; border-radius: 10px; }}
QGroupBox {{ margin-top: 14px; padding-top: 6px; }}
QGroupBox::title {{ subcontrol-origin: margin; left: 12px; padding: 0 4px; color: {MUTED}; }}
QLabel#title {{ font-size: 18px; font-weight: 700; letter-spacing: 0.5px; }}
QLabel#section {{ color: {MUTED}; font-size: 11px; font-weight: 700; letter-spacing: 1px; }}
QLabel#muted {{ color: {MUTED}; }}
QLabel#big {{ font-size: 22px; font-weight: 700; }}
QPushButton {{ background: {PANEL_2}; border: 1px solid {BORDER}; border-radius: 8px; padding: 6px 12px; }}
QPushButton:hover {{ border-color: {ACCENT}; }}
QPushButton:pressed {{ background: {BORDER}; }}
QPushButton:disabled {{ color: {MUTED}; border-color: {PANEL_2}; }}
QPushButton#primary {{ background: {ACCENT}; border-color: {ACCENT}; color: white; font-weight: 700; padding: 8px 16px; }}
QPushButton#primary:disabled {{ background: {PANEL_2}; border-color: {BORDER}; color: {MUTED}; }}
QPushButton#nav {{ background: transparent; border: none; border-bottom: 2px solid transparent; border-radius: 0;
                  padding: 8px 14px; color: {MUTED}; font-weight: 600; }}
QPushButton#nav:checked {{ color: {TEXT}; border-bottom: 2px solid {ACCENT}; }}
QPushButton#toggle {{ padding: 4px 8px; min-width: 34px; font-weight: 700; }}
QPushButton#toggle:checked {{ background: {ACCENT}; border-color: {ACCENT}; color: white; }}
QComboBox, QSpinBox, QDoubleSpinBox, QLineEdit {{ background: {BG}; border: 1px solid {BORDER}; border-radius: 6px; padding: 4px 6px; }}
QComboBox QAbstractItemView {{ background: {PANEL}; border: 1px solid {BORDER}; selection-background-color: {ACCENT}; }}
QComboBox:focus, QSpinBox:focus, QDoubleSpinBox:focus, QLineEdit:focus {{ border-color: {ACCENT}; }}
QAbstractSpinBox::up-button, QAbstractSpinBox::down-button {{ width: 0; border: none; }}
QAbstractSpinBox {{ padding-right: 6px; }}
QSlider::groove:vertical {{ background: {BG}; width: 4px; border-radius: 2px; }}
QSlider::sub-page:vertical {{ background: {BG}; border-radius: 2px; }}
QSlider::add-page:vertical {{ background: {ACCENT}; border-radius: 2px; }}
QSlider::handle:vertical {{ background: {TEXT}; height: 12px; margin: 0 -6px; border-radius: 6px; }}
QSlider::groove:horizontal {{ background: {BG}; height: 4px; border-radius: 2px; }}
QSlider::sub-page:horizontal {{ background: {ACCENT}; border-radius: 2px; }}
QSlider::handle:horizontal {{ background: {TEXT}; width: 14px; margin: -6px 0; border-radius: 7px; }}
QTableWidget {{ background: {BG}; gridline-color: {BORDER}; border: 1px solid {BORDER}; border-radius: 6px; }}
QHeaderView::section {{ background: {PANEL_2}; color: {MUTED}; border: none; padding: 4px; }}
QPlainTextEdit {{ background: {BG}; border: 1px solid {BORDER}; border-radius: 6px; }}
QCheckBox::indicator {{ width: 16px; height: 16px; border-radius: 4px; border: 1px solid {BORDER}; background: {BG}; }}
QCheckBox::indicator:checked {{ background: {ACCENT}; border-color: {ACCENT}; }}
QStatusBar {{ background: {PANEL}; color: {MUTED}; }}
QScrollArea {{ border: none; }}
QPushButton#link {{ background: transparent; border: none; color: {ACCENT}; font-weight: 600; padding: 6px; }}
QPushButton#link:hover {{ text-decoration: underline; }}
QTableWidget#mixer {{ background: {PANEL}; border: none; }}
QTableWidget#mixer QTableCornerButton::section {{ background: {PANEL}; border: none; }}
QTableWidget#mixer QHeaderView::section {{ background: transparent; color: {MUTED}; font-weight: 600; padding: 6px; }}
QProgressBar {{ background: {BG}; border: 1px solid {BORDER}; border-radius: 6px; height: 10px; text-align: center; color: transparent; }}
QProgressBar::chunk {{ background: {ACCENT}; border-radius: 5px; }}
QToolTip {{ background: {PANEL}; border: 1px solid {BORDER}; color: {TEXT}; }}
QMenuBar {{ background: {BG}; }} QMenuBar::item:selected {{ background: {PANEL_2}; }}
QMenu {{ background: {PANEL}; border: 1px solid {BORDER}; }} QMenu::item:selected {{ background: {ACCENT}; }}
"""


def setup_pyqtgraph():
    pg.setConfigOptions(antialias=True, background=PANEL, foreground=MUTED)
