"""SEC desktop -- the same four palettes the phone ships with.

Every widget is styled from one stylesheet that is rebuilt when the theme
changes, so switching takes effect immediately instead of at the next launch.
"""

import json
from pathlib import Path

GREEN = "#19b57a"

THEMES = {
    "default": {
        "label": "Midnight Blue",
        "paper": "#05070a",
        "sidebar": "#0a1626",
        "header": "#0a1626",
        "panel": "#0e1a2b",
        "input": "#10243c",
        "hover": "#16324f",
        "raised": "#122338",
        "accent": "#62b6ff",
        "accent_bright": "#8fd0ff",
        "accent_dim": "#123c6b",
        "border": "#24415f",
        "border_strong": "#2f5a80",
    },
    "purple": {
        "label": "Royal Purple",
        "paper": "#05070a",
        "sidebar": "#140d24",
        "header": "#140d24",
        "panel": "#1a1230",
        "input": "#241738",
        "hover": "#2f1f4a",
        "raised": "#231840",
        "accent": "#c08bff",
        "accent_bright": "#dcb8ff",
        "accent_dim": "#3b2260",
        "border": "#4a3168",
        "border_strong": "#63448a",
    },
    "orange": {
        "label": "Ember",
        "paper": "#05070a",
        "sidebar": "#1f1207",
        "header": "#1f1207",
        "panel": "#22160c",
        "input": "#311d0e",
        "hover": "#402613",
        "raised": "#2e1d0f",
        "accent": "#ffb067",
        "accent_bright": "#ffd0a0",
        "accent_dim": "#5a2e12",
        "border": "#5c3a20",
        "border_strong": "#7a4d2b",
    },
    "teal": {
        "label": "Teal",
        "paper": "#05070a",
        "sidebar": "#06201e",
        "header": "#06201e",
        "panel": "#0b2320",
        "input": "#0d2e2a",
        "hover": "#12403a",
        "raised": "#10302c",
        "accent": "#5fe0c8",
        "accent_bright": "#8ff0de",
        "accent_dim": "#0f4a46",
        "border": "#1f4a45",
        "border_strong": "#2c635c",
    },
}

TEXT_MAIN = "#eaf2ff"
TEXT_MUTED = "#9db3d2"
TEXT_DIM = "#6c819f"

DEFAULT = "default"
_CONFIG = Path.home() / ".privacy-messenger" / "ui.json"


def theme_names() -> list[str]:
    return list(THEMES)


def theme_label(name: str) -> str:
    return THEMES.get(name, THEMES[DEFAULT])["label"]


def _rgba(hex_colour: str, alpha: int) -> str:
    value = hex_colour.lstrip("#")
    r, g, b = int(value[0:2], 16), int(value[2:4], 16), int(value[4:6], 16)
    return f"rgba({r}, {g}, {b}, {alpha})"


def load_theme() -> str:
    try:
        name = json.loads(_CONFIG.read_text(encoding="utf-8")).get("theme", DEFAULT)
    except Exception:
        return DEFAULT
    return name if name in THEMES else DEFAULT


def save_theme(name: str) -> None:
    try:
        _CONFIG.parent.mkdir(parents=True, exist_ok=True)
        _CONFIG.write_text(json.dumps({"theme": name}), encoding="utf-8")
    except Exception:
        pass


def stylesheet(name: str = DEFAULT) -> str:
    t = THEMES.get(name, THEMES[DEFAULT])
    paper = t["paper"]
    panel = t["panel"]
    input_bg = t["input"]
    accent = t["accent"]
    bright = t["accent_bright"]
    dim = t["accent_dim"]
    border = _rgba(t["border"], 150)
    border_soft = _rgba(t["border"], 90)
    border_strong = _rgba(t["border_strong"], 200)

    return f"""
QWidget {{
    background-color: {paper};
    color: {TEXT_MAIN};
    font-family: "Carlito", "Segoe UI", sans-serif;
    font-size: 13px;
    outline: none;
}}
QMainWindow {{
    background-color: {paper};
}}

#Sidebar {{
    background-color: {t['sidebar']};
    border-right: 1px solid {border_soft};
}}
#ChatPanel {{
    background-color: {_rgba(t['panel'], 235)};
}}
#ChatHeader {{
    background-color: {_rgba(t['header'], 235)};
    border-bottom: 1px solid {border_soft};
}}
#SettingsHeader {{
    background-color: {_rgba(t['header'], 235)};
    border-bottom: 1px solid {border_soft};
}}
#SettingsPanel {{
    background-color: {paper};
}}

QLineEdit, QTextEdit {{
    background-color: {_rgba(input_bg, 210)};
    border: 1px solid {border_soft};
    border-radius: 10px;
    padding: 8px 12px;
    color: {TEXT_MAIN};
}}
QLineEdit:focus, QTextEdit:focus {{
    border: 1px solid {bright};
    background-color: {_rgba(t['hover'], 220)};
}}

QPushButton {{
    background-color: {_rgba(t['raised'], 220)};
    border: 1px solid {border_soft};
    border-radius: 10px;
    padding: 8px 14px;
    color: {TEXT_MAIN};
}}
QPushButton:hover {{
    background-color: {_rgba(t['hover'], 230)};
    border: 1px solid {border};
}}
QPushButton:pressed {{
    background-color: {dim};
    border: 1px solid {accent};
}}
QPushButton:disabled {{
    background-color: {_rgba(panel, 150)};
    color: {TEXT_DIM};
}}

QPushButton#AccentButton {{
    background-color: {accent};
    border: 1px solid {bright};
    font-weight: 600;
    color: #06101c;
}}
QPushButton#AccentButton:hover {{
    background-color: {bright};
}}
QPushButton#AccentButton:disabled {{
    background-color: {_rgba(panel, 150)};
    color: {TEXT_DIM};
}}

QPushButton#DangerButton {{
    background-color: rgba(160, 40, 40, 200);
    border: 1px solid #e05555;
    font-weight: 600;
}}
QPushButton#DangerButton:hover {{
    background-color: #dc2626;
    border: 1px solid #ff7070;
}}

QPushButton#IconButton {{
    background-color: {_rgba(t['raised'], 200)};
    border: 1px solid {border_soft};
    border-radius: 18px;
    min-width: 36px; max-width: 36px;
    min-height: 36px; max-height: 36px;
    padding: 4px;
}}
QPushButton#IconButton:hover {{
    background-color: {_rgba(t['hover'], 230)};
    border: 1px solid {accent};
}}

QPushButton#ReactionButton {{
    background-color: {_rgba(t['raised'], 200)};
    border: 1px solid {border_soft};
    border-radius: 10px;
    min-width: 40px; max-width: 40px;
    min-height: 36px; max-height: 36px;
    padding: 4px;
}}
QPushButton#ReactionButton:hover {{
    background-color: {_rgba(t['hover'], 230)};
    border: 1px solid {accent};
}}

QListWidget {{
    background-color: transparent;
    border: none;
    outline: none;
}}
QListWidget::item {{
    padding: 8px;
    border-radius: 8px;
    margin: 1px 4px;
    border: none;
}}
QListWidget::item:hover {{
    background-color: {_rgba(t['hover'], 170)};
}}
QListWidget::item:selected {{
    background-color: {accent};
    color: #06101c;
}}

QScrollBar:vertical {{
    background: transparent;
    width: 8px;
    border: none;
}}
QScrollBar::handle:vertical {{
    background: {_rgba(t['border_strong'], 130)};
    border-radius: 4px;
    min-height: 24px;
    border: none;
}}
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{ height: 0px; border: none; background: none; }}
QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical {{ background: none; }}

QLabel#SectionLabel {{
    color: {TEXT_DIM};
    font-size: 11px;
    font-weight: 700;
    letter-spacing: 0.5px;
    background: transparent;
}}
QLabel#PeerName {{ font-size: 15px; font-weight: 700; background: transparent; }}
QLabel#PeerSub {{ color: {TEXT_MUTED}; font-size: 11px; background: transparent; }}
QLabel#LiveNotice {{
    background-color: {accent};
    color: #06101c;
    border-radius: 0px;
    padding: 10px 16px;
    font-size: 13px;
    font-weight: 600;
}}
QLabel {{ background: transparent; }}

QDialog {{
    background-color: {_rgba(t['header'], 250)};
    border: 1px solid {border_soft};
}}

QComboBox {{
    background-color: {_rgba(input_bg, 210)};
    border: 1px solid {border_soft};
    border-radius: 8px;
    padding: 6px 10px;
}}
QComboBox:hover {{
    background-color: {_rgba(t['hover'], 220)};
    border: 1px solid {border};
}}
QComboBox::drop-down {{
    border: none;
    background: transparent;
    width: 24px;
}}
QComboBox QAbstractItemView {{
    background-color: {_rgba(t['header'], 250)};
    border: 1px solid {border_soft};
    selection-background-color: {accent};
    outline: none;
}}

QCheckBox {{ background: transparent; spacing: 8px; }}
QCheckBox::indicator {{
    width: 16px; height: 16px;
    border-radius: 4px;
    background-color: {_rgba(input_bg, 210)};
    border: 1px solid {border_soft};
}}
QCheckBox::indicator:checked {{
    background-color: {accent};
    border: 1px solid {bright};
}}

QMessageBox {{ background-color: {_rgba(t['header'], 250)}; }}
QInputDialog {{ background-color: {_rgba(t['header'], 250)}; }}

QGroupBox {{
    border: 1px solid {border_soft};
    border-radius: 12px;
    margin-top: 12px;
    padding-top: 8px;
}}
QGroupBox::title {{
    subcontrol-origin: margin;
    left: 12px;
    padding: 0 4px;
    color: {TEXT_MUTED};
    font-weight: 600;
}}
"""


STYLESHEET = stylesheet(DEFAULT)
ACCENT = THEMES[DEFAULT]["accent"]


def avatar_color(user_id: str) -> str:
    palette = [
        THEMES["default"]["accent"], "#4fc3ff", GREEN,
        "#f0b232", "#9b59b6", "#1abc9c", "#e67e22",
    ]
    return palette[sum(ord(c) for c in user_id) % len(palette)]
