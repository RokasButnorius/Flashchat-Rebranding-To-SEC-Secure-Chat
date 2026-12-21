"""
client-desktop/main.py

SEC -- glass UI desktop client. PySide6 + qasync.
Run: python main.py
"""

import sys
import os
import subprocess
import asyncio
import threading
import shutil
import time
import webbrowser
import uuid as uuid_lib
from pathlib import Path

from PySide6.QtWidgets import (QSystemTrayIcon,
    QApplication, QMainWindow, QWidget, QVBoxLayout, QHBoxLayout, QLabel,
    QLineEdit, QPushButton, QListWidget, QListWidgetItem, QScrollArea,
    QFrame, QDialog, QComboBox, QGridLayout, QMessageBox, QInputDialog,
    QCheckBox, QSizePolicy, QSpinBox, QGroupBox, QFileDialog, QRadioButton,
    QMenu, QToolButton, QSlider, QTabWidget, QDialogButtonBox,
    QStackedWidget,
)
from PySide6.QtCore import (Qt, QTimer, QRectF, QPointF, QSize, QEvent, QPoint,
                            Signal, Property, QPropertyAnimation, QEasingCurve)
from PySide6.QtGui import (QImage, QPixmap, QPainter, QPainterPath, QIcon,
                           QColor, QPen, QFont, QPolygon)
import assets
import imageload
import qasync

try:
    import screencapture
except Exception as _sc_error:      # optional: screen sharing is Windows-only
    screencapture = None
    print(f"[screenshare] unavailable: {_sc_error}")

from assets import play_sound, play_looping
from theme import (stylesheet, load_theme, save_theme, theme_names,
                   theme_label, avatar_color, ACCENT)

APP_VERSION = "MUO26 V1.1.1"
UI_STATE = {"theme": "default"}
from session import GuiSession, BUILT_IN_AVATARS, DATA_DIR
from crypto.vault import VaultError
from history import MessageStoreError
from dropbox_backup import BackupManager, list_device_profiles
import calling


def round_pixmap(pm: QPixmap, size: int) -> QPixmap:
    """Crop to a square and clip into a circle."""
    scaled = pm.scaled(size, size, Qt.KeepAspectRatioByExpanding, Qt.SmoothTransformation)
    out = QPixmap(size, size)
    out.fill(Qt.transparent)
    painter = QPainter(out)
    painter.setRenderHint(QPainter.Antialiasing, True)
    path = QPainterPath()
    path.addEllipse(QRectF(0, 0, size, size))
    painter.setClipPath(path)
    x = max(0, (scaled.width() - size) // 2)
    y = max(0, (scaled.height() - size) // 2)
    painter.drawPixmap(0, 0, scaled, x, y, size, size)
    painter.end()
    return out


def picture_pixmap(path: str | None, size: int) -> QPixmap | None:
    if not path:
        return None
    pm = QPixmap(path)
    if pm.isNull():
        return None
    return round_pixmap(pm, size)


def apply_avatar(lbl: QLabel, user_id: str, avatar_id: str = "default", size: int = 36,
                 picture_path: str | None = None) -> None:
    lbl.clear()
    lbl.setPixmap(QPixmap())
    pm = picture_pixmap(picture_path, size)
    if pm is not None:
        lbl.setPixmap(pm)
        lbl.setStyleSheet("background: transparent;")
        return
    pm = assets.avatar_pixmap(avatar_id, size=size) if hasattr(assets, "avatar_pixmap") else None
    if pm is not None and not pm.isNull():
        lbl.setPixmap(pm)
        lbl.setStyleSheet(
            f"background-color: {avatar_color(user_id)}; border-radius: {size // 2}px;"
        )
    else:
        lbl.setText((user_id[:1] or "?").upper())
        lbl.setStyleSheet(
            f"background-color: {avatar_color(user_id)}; border-radius: {size // 2}px; "
            f"font-size: {int(size * 0.45)}px; font-weight: 700; color: white;"
        )


def avatar_widget(user_id: str, avatar_id: str = "default", size: int = 36,
                  picture_path: str | None = None) -> QLabel:
    lbl = QLabel()
    lbl.setAlignment(Qt.AlignCenter)
    lbl.setFixedSize(size, size)
    apply_avatar(lbl, user_id, avatar_id, size, picture_path)
    return lbl


def avatar_qicon(user_id: str, avatar_id: str = "default", picture_path: str | None = None,
                 size: int = 24) -> QIcon | None:
    pm = picture_pixmap(picture_path, size)
    if pm is not None:
        return QIcon(pm)
    if hasattr(assets, "avatar_icon"):
        return assets.avatar_icon(avatar_id)
    return None


# ---------- presence status ----------

STATUS_COLORS = {
    "online": "#3dd68c",
    "away": "#f5c542",
    "dnd": "#ff5c5c",
    "offline": "#6b7a8f",
    "invisible": "#6b7a8f",
}
STATUS_LABELS = {
    "online": "Online",
    "away": "Away",
    "dnd": "Do not disturb",
    "offline": "Offline",
    "invisible": "Invisible",
}
STATUS_CHOICES = [
    ("online", "Online"),
    ("away", "Away"),
    ("dnd", "Do not disturb"),
    ("invisible", "Invisible - appear offline"),
]


def status_color(status: str) -> str:
    return STATUS_COLORS.get(status or "offline", STATUS_COLORS["offline"])


def status_label(status: str) -> str:
    return STATUS_LABELS.get(status or "offline", "Offline")


def plain_avatar_pixmap(user_id: str, avatar_id: str, picture_path: str | None,
                        size: int) -> QPixmap:
    """Round avatar: custom picture, built-in emoji, or a coloured letter."""
    pm = picture_pixmap(picture_path, size)
    if pm is not None:
        return pm
    builtin = assets.avatar_pixmap(avatar_id, size=size) if hasattr(assets, "avatar_pixmap") else None
    out = QPixmap(size, size)
    out.fill(Qt.transparent)
    painter = QPainter(out)
    painter.setRenderHint(QPainter.Antialiasing, True)
    painter.setPen(Qt.NoPen)
    painter.setBrush(QColor(avatar_color(user_id)))
    painter.drawEllipse(0, 0, size, size)
    if builtin is not None and not builtin.isNull():
        path = QPainterPath()
        path.addEllipse(QRectF(0, 0, size, size))
        painter.setClipPath(path)
        painter.drawPixmap(0, 0, builtin.scaled(size, size, Qt.KeepAspectRatioByExpanding,
                                                Qt.SmoothTransformation))
    else:
        font = QFont("Carlito")
        font.setPixelSize(int(size * 0.44))
        font.setBold(True)
        painter.setFont(font)
        painter.setPen(QColor("white"))
        painter.drawText(QRectF(0, 0, size, size), Qt.AlignCenter,
                         (user_id[:1] or "?").upper())
    painter.end()
    return out


def contact_icon(user_id: str, avatar_id: str = "default", picture_path: str | None = None,
                 status: str = "offline", size: int = 40) -> QIcon:
    """Avatar with a coloured status dot, used in the friends list."""
    out = QPixmap(size, size)
    out.fill(Qt.transparent)
    painter = QPainter(out)
    painter.setRenderHint(QPainter.Antialiasing, True)
    painter.drawPixmap(0, 0, plain_avatar_pixmap(user_id, avatar_id, picture_path, size))
    dot = max(9, int(size * 0.30))
    x = size - dot - 1
    y = size - dot - 1
    painter.setPen(QPen(QColor("#0b1220"), 2))
    painter.setBrush(QColor(status_color(status)))
    painter.drawEllipse(x, y, dot, dot)
    painter.end()
    return QIcon(out)


class MessageBubble(QFrame):
    def __init__(self, sender: str, text: str, mine: bool, picture_path: str | None = None):
        super().__init__()
        layout = QHBoxLayout(self)
        layout.setContentsMargins(4, 2, 4, 2)

        bubble = QLabel(text)
        bubble.setWordWrap(True)
        bubble.setMaximumWidth(420)
        bubble.setMinimumWidth(0)
        bubble.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Preferred)
        bg = ACCENT if mine else "rgba(30, 50, 80, 200)"
        bubble.setStyleSheet(
            f"background-color: {bg}; color: white; border-radius: 14px; padding: 8px 12px;"
        )
        if mine:
            layout.addStretch()
            layout.addWidget(bubble)
        else:
            layout.addWidget(avatar_widget(sender, size=28, picture_path=picture_path))
            layout.addWidget(bubble)
            layout.addStretch()


class SystemNote(QFrame):
    def __init__(self, text: str):
        super().__init__()
        layout = QHBoxLayout(self)
        lbl = QLabel(text)
        lbl.setStyleSheet("color: #5a7399; font-style: italic; font-size: 11px;")
        lbl.setAlignment(Qt.AlignCenter)
        layout.addWidget(lbl)


class SettingsPanel(QWidget):
    """Profile and backup settings, shown inside the main window.

    Deliberately not a dialog: a nested window would sit on top of the call
    view and steal focus while a call is running."""

    closed = Signal()
    saved = Signal()

    def __init__(self, session: GuiSession, current_bio: str, current_avatar: str,
                 parent=None, backup: BackupManager | None = None,
                 current_picture: str | None = None,
                 current_status: str = "online"):
        super().__init__(parent)
        self.session = session
        self.backup = backup
        self.custom_picture_path = current_picture
        self.initial_status = current_status or "online"
        self.selected_status = self.initial_status
        self.setObjectName("SettingsPanel")

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)

        header = QWidget()
        header.setObjectName("SettingsHeader")
        hl = QHBoxLayout(header)
        hl.setContentsMargins(12, 10, 12, 10)
        self.back_btn = QPushButton("Back")
        self.back_btn.setObjectName("IconButton")
        self.back_btn.clicked.connect(self._go_back)
        self.back_btn.setVisible(False)
        hl.addWidget(self.back_btn)
        self.title_lbl = QLabel("Settings")
        self.title_lbl.setStyleSheet(
            "font-size: 18px; font-weight: 700; color: #e8f1ff;")
        hl.addWidget(self.title_lbl)
        hl.addStretch()
        close_btn = QPushButton("Close")
        close_btn.clicked.connect(self.close_panel)
        hl.addWidget(close_btn)
        outer.addWidget(header)

        self.pages = QStackedWidget()
        outer.addWidget(self.pages, stretch=1)

        page_main = QWidget()
        layout = QVBoxLayout(page_main)
        layout.setContentsMargins(16, 6, 16, 16)
        layout.setSpacing(10)

        # ---------------- Profile ----------------
        profile_box = QGroupBox("Profile")
        pl = QVBoxLayout(profile_box)

        status_row = QHBoxLayout()
        status_row.addWidget(QLabel("Status"))
        self.status_combo = QComboBox()
        for value, text in STATUS_CHOICES:
            self.status_combo.addItem(text, value)
        idx = self.status_combo.findData(self.initial_status)
        if idx >= 0:
            self.status_combo.setCurrentIndex(idx)
        status_row.addWidget(self.status_combo, stretch=1)
        pl.addLayout(status_row)
        status_note = QLabel(
            "Invisible keeps you connected (you still get messages) but "
            "contacts see you as offline."
        )
        status_note.setWordWrap(True)
        status_note.setStyleSheet("color: #6f86a6; font-size: 10px;")
        pl.addWidget(status_note)

        pl.addWidget(QLabel("Profile picture"))
        pic_row = QHBoxLayout()
        self.avatar_preview = QLabel()
        self.avatar_preview.setFixedSize(64, 64)
        self.avatar_preview.setAlignment(Qt.AlignCenter)
        pic_row.addWidget(self.avatar_preview)

        pic_col = QVBoxLayout()
        self.upload_pic_btn = QPushButton("Upload pictureâ€¦")
        self.upload_pic_btn.clicked.connect(self._upload_picture)
        self.remove_pic_btn = QPushButton("Remove picture")
        self.remove_pic_btn.clicked.connect(self._remove_picture)
        pic_col.addWidget(self.upload_pic_btn)
        pic_col.addWidget(self.remove_pic_btn)
        pic_col.addStretch()
        pic_row.addLayout(pic_col)
        pic_row.addStretch()
        pl.addLayout(pic_row)

        pic_note = QLabel(
            "Pictures are encrypted before they leave this PC. The server only "
            "stores the locked file; your contacts get the key through your "
            "end-to-end encrypted chat."
        )
        pic_note.setWordWrap(True)
        pic_note.setStyleSheet("color: #6f86a6; font-size: 10px;")
        pl.addWidget(pic_note)

        self.selected_avatar = current_avatar
        layout.addWidget(profile_box)
        self._refresh_picture_preview()

        # ---------------- Appearance ----------------
        look_box = QGroupBox("Appearance")
        ll = QVBoxLayout(look_box)
        theme_row = QHBoxLayout()
        theme_row.addWidget(QLabel("Theme"))
        self.theme_combo = QComboBox()
        for name in theme_names():
            self.theme_combo.addItem(theme_label(name), name)
        idx = self.theme_combo.findData(UI_STATE["theme"])
        if idx >= 0:
            self.theme_combo.setCurrentIndex(idx)
        self.theme_combo.currentIndexChanged.connect(self._on_theme_changed)
        theme_row.addWidget(self.theme_combo, 1)
        ll.addLayout(theme_row)
        theme_note = QLabel("The same four themes as the phone. Changes apply immediately.")
        theme_note.setWordWrap(True)
        theme_note.setStyleSheet("color: #8aa4c8; font-size: 10px;")
        ll.addWidget(theme_note)
        layout.addWidget(look_box)

        # ---------------- Backup settings (page 2) ----------------
        backup_box = QGroupBox("Backup settings")
        bl = QVBoxLayout(backup_box)

        intro = QLabel(
            "Messages are saved on this PC automatically, encrypted with your "
            "passphrase. Cloud backup is optional and goes to storage you own â€” "
            "we never receive a copy."
        )
        intro.setWordWrap(True)
        intro.setStyleSheet("color: #8aa4c8; font-size: 11px;")
        bl.addWidget(intro)

        self.backup_check = QCheckBox("Back up my messages")
        self.backup_check.toggled.connect(self._on_backup_toggle)
        bl.addWidget(self.backup_check)

        self.backup_status_lbl = QLabel("")
        self.backup_status_lbl.setWordWrap(True)
        self.backup_status_lbl.setStyleSheet("color: #8aa4c8; font-size: 11px;")
        bl.addWidget(self.backup_status_lbl)

        # ---- where ----
        self.where_box = QGroupBox("Save a copy in")
        wl = QVBoxLayout(self.where_box)

        self.drive_radio = QRadioButton(
            "Dropbox — sign in with your own Dropbox account"
        )
        self.folder_radio = QRadioButton(
            "A folder on this PC - OneDrive, Dropbox, a USB stick..."
        )
        self.drive_radio.toggled.connect(self._on_provider_changed)
        self.folder_radio.toggled.connect(self._on_provider_changed)
        wl.addWidget(self.drive_radio)
        wl.addWidget(self.folder_radio)

        self.drive_row = QWidget()
        dr = QHBoxLayout(self.drive_row)
        dr.setContentsMargins(24, 0, 0, 0)
        self.signin_btn = QPushButton("Connect Dropbox")
        self.signin_btn.setObjectName("AccentButton")
        self.signin_btn.clicked.connect(self._link)
        self.signout_btn = QPushButton("Disconnect")
        self.signout_btn.clicked.connect(self._unlink)
        dr.addWidget(self.signin_btn)
        dr.addWidget(self.signout_btn)
        dr.addStretch()
        wl.addWidget(self.drive_row)

        self.folder_row = QWidget()
        fr = QHBoxLayout(self.folder_row)
        fr.setContentsMargins(24, 0, 0, 0)
        self.choose_folder_btn = QPushButton("Choose folder...")
        self.choose_folder_btn.clicked.connect(self._choose_folder)
        self.folder_label = QLabel("")
        self.folder_label.setStyleSheet("color: #8aa4c8; font-size: 10px;")
        self.folder_label.setWordWrap(True)
        fr.addWidget(self.choose_folder_btn)
        fr.addWidget(self.folder_label)
        fr.addStretch()
        wl.addWidget(self.folder_row)

        bl.addWidget(self.where_box)

        interval_row = QHBoxLayout()
        self.interval_label = QLabel(
            "Syncs automatically every 10 seconds (devices on the same network "
            "sync directly, otherwise via Dropbox)."
        )
        self.interval_label.setWordWrap(True)
        self.interval_label.setStyleSheet("color: #8aa4c8; font-size: 11px;")
        interval_row.addWidget(self.interval_label)
        bl.addLayout(interval_row)

        actions_row = QHBoxLayout()
        self.backup_now_btn = QPushButton("Sync & back up now")
        self.backup_now_btn.clicked.connect(self._backup_now)
        actions_row.addWidget(self.backup_now_btn)
        actions_row.addStretch()
        bl.addLayout(actions_row)

        local_row = QHBoxLayout()
        self.export_file_btn = QPushButton("Save copy to file...")
        self.export_file_btn.clicked.connect(self._export_file)
        self.import_file_btn = QPushButton("Restore from file...")
        self.import_file_btn.clicked.connect(self._import_file)
        local_row.addWidget(self.export_file_btn)
        local_row.addWidget(self.import_file_btn)
        local_row.addStretch()
        bl.addLayout(local_row)


        note = QLabel(
            "Backups are encrypted with your login passphrase before they leave "
            "this PC, so Dropbox only ever stores ciphertext. The app can only "
            "see its own app folder (Apps > SEC Secure Chat) — not the rest of "
            "your Dropbox."
        )
        note.setWordWrap(True)
        note.setStyleSheet("color: #6f86a6; font-size: 10px;")
        bl.addWidget(note)

        self.backup_box = backup_box

        # ---------------- backup entry (page 0) ----------------
        entry_box = QGroupBox("Message and account backup")
        el = QVBoxLayout(entry_box)
        self.backup_summary_lbl = QLabel("")
        self.backup_summary_lbl.setWordWrap(True)
        self.backup_summary_lbl.setStyleSheet("color: #8aa4c8; font-size: 11px;")
        self.backup_open_btn = QPushButton("Open backup settings")
        self.backup_open_btn.clicked.connect(self._show_picker)
        el.addWidget(self.backup_open_btn)
        el.addWidget(self.backup_summary_lbl)
        layout.addWidget(entry_box)
        layout.addStretch()

        save_btn = QPushButton("Save")
        save_btn.setObjectName("AccentButton")
        save_btn.clicked.connect(self._save)
        layout.addWidget(save_btn)

        password_box = QGroupBox("Password")
        pb = QVBoxLayout(password_box)
        password_note = QLabel(
            "Changing the password re-locks this account's keys on this PC. "
            "Contacts and messages stay the same."
        )
        password_note.setWordWrap(True)
        password_note.setStyleSheet("color: #8aa4c8; font-size: 10px;")
        pb.addWidget(password_note)
        self.change_password_btn = QPushButton("Change password")
        self.change_password_btn.clicked.connect(self._change_password)
        pb.addWidget(self.change_password_btn)
        layout.addWidget(password_box)

        recovery_box = QGroupBox("Account recovery")
        rb = QVBoxLayout(recovery_box)
        recovery_note = QLabel(
            "A twelve-word recovery key lets you reset the password if you "
            "forget it. It is shown once - keep it somewhere safe."
        )
        recovery_note.setWordWrap(True)
        recovery_note.setStyleSheet("color: #8aa4c8; font-size: 10px;")
        rb.addWidget(recovery_note)
        self.recovery_btn = QPushButton("Show my recovery key")
        self.recovery_btn.clicked.connect(self._show_recovery_key)
        rb.addWidget(self.recovery_btn)
        layout.addWidget(recovery_box)

        wipe_box = QGroupBox("This device")
        wb = QVBoxLayout(wipe_box)
        wipe_note = QLabel(
            "Deletes every SEC account, session key and message file stored on "
            "this PC. Backups already in your cloud storage are not touched."
        )
        wipe_note.setWordWrap(True)
        wipe_note.setStyleSheet("color: #8aa4c8; font-size: 10px;")
        wb.addWidget(wipe_note)
        self.wipe_btn = QPushButton("Delete account data on this PC")
        self.wipe_btn.setObjectName("DangerButton")
        self.wipe_btn.clicked.connect(self._wipe_device_data)
        wb.addWidget(self.wipe_btn)
        layout.addWidget(wipe_box)

        version_lbl = QLabel(APP_VERSION)
        version_lbl.setAlignment(Qt.AlignCenter)
        version_lbl.setStyleSheet("color: #6c819f; font-size: 10px; padding-top: 4px;")
        layout.addWidget(version_lbl)

        self.pages.addWidget(page_main)
        self.pages.addWidget(self._build_picker_page())
        self.pages.addWidget(self._build_backup_page())

        if self.backup is not None:
            self.backup.status_changed.connect(self._on_backup_status)
        self._refresh_backup_ui()
        self._set_page(0)

    # ---------------- panel pages ----------------

    def _build_picker_page(self):
        page = QWidget()
        lay = QVBoxLayout(page)
        lay.setContentsMargins(16, 6, 16, 16)
        lay.setSpacing(10)

        intro = QLabel(
            "Backup is set up per account. Choose the profile for this "
            "account, or create one."
        )
        intro.setWordWrap(True)
        intro.setStyleSheet("color: #8aa4c8; font-size: 11px;")
        lay.addWidget(intro)

        self.pick_list = QListWidget()
        self.pick_list.itemDoubleClicked.connect(lambda _item: self._pick_selected())
        lay.addWidget(self.pick_list, stretch=1)

        row = QHBoxLayout()
        self.pick_use_btn = QPushButton("Use profile")
        self.pick_use_btn.clicked.connect(self._pick_selected)
        new_btn = QPushButton("Create profile")
        new_btn.setObjectName("AccentButton")
        new_btn.clicked.connect(self._create_profile)
        row.addWidget(self.pick_use_btn)
        row.addWidget(new_btn)
        row.addStretch()
        lay.addLayout(row)

        self.pick_hint = QLabel(
            "Profiles belonging to other accounts are shown greyed out - each "
            "account keeps one profile on this PC."
        )
        self.pick_hint.setWordWrap(True)
        self.pick_hint.setStyleSheet("color: #6f86a6; font-size: 10px;")
        lay.addWidget(self.pick_hint)
        return page

    def _build_backup_page(self):
        page = QWidget()
        lay = QVBoxLayout(page)
        lay.setContentsMargins(16, 6, 16, 16)
        lay.setSpacing(10)

        self.profile_caption = QLabel("")
        self.profile_caption.setStyleSheet(
            "font-size: 12px; font-weight: 600; color: #cfe2ff;")
        self.profile_caption.setWordWrap(True)
        lay.addWidget(self.profile_caption)

        self.profile_manage_row = QHBoxLayout()
        self.profile_rename_btn = QPushButton("Rename...")
        self.profile_rename_btn.clicked.connect(self._rename_profile)
        self.profile_delete_btn = QPushButton("Delete profile")
        self.profile_delete_btn.clicked.connect(self._delete_profile)
        self.profile_manage_row.addWidget(self.profile_rename_btn)
        self.profile_manage_row.addWidget(self.profile_delete_btn)
        self.profile_manage_row.addStretch()
        lay.addLayout(self.profile_manage_row)

        lay.addWidget(self.backup_box)
        lay.addStretch()
        return page

    def _set_page(self, index: int) -> None:
        index = max(0, min(index, self.pages.count() - 1))
        self.pages.setCurrentIndex(index)
        self.back_btn.setVisible(index > 0)
        self.title_lbl.setText(
            ["Settings", "Backup profiles", "Backup settings"][index])
        if index == 1:
            self._refresh_picker()
        elif index == 2:
            self._refresh_backup_ui()

    def _go_back(self) -> None:
        self._set_page(self.pages.currentIndex() - 1)

    def _show_picker(self) -> None:
        if self.backup is not None and self.backup.has_profile:
            self._set_page(2)
        else:
            self._set_page(1)

    def show_main(self) -> None:
        self._set_page(0)

    def close_panel(self) -> None:
        self.closed.emit()

    # ---------------- profile ----------------
    def _refresh_picture_preview(self):
        size = 64
        pm = picture_pixmap(self.custom_picture_path, size)
        if pm is not None:
            self.avatar_preview.setPixmap(pm)
            self.avatar_preview.setText("")
            self.avatar_preview.setStyleSheet("background: transparent;")
        else:
            self.avatar_preview.setPixmap(QPixmap())
            self.avatar_preview.setText((self.session.user_id[:1] or "?").upper())
            self.avatar_preview.setStyleSheet(
                f"background-color: {avatar_color(self.session.user_id)}; "
                f"border-radius: {size // 2}px; font-size: 26px; "
                f"font-weight: 700; color: #06101c;"
            )
        self.remove_pic_btn.setEnabled(bool(self.custom_picture_path))
        self.upload_pic_btn.setEnabled(self.session.avatar_store.unlocked)
        if not self.session.avatar_store.unlocked:
            self.upload_pic_btn.setToolTip(
                "Custom pictures need a passphrase-protected account"
            )

    def _upload_picture(self):
        path, _ = QFileDialog.getOpenFileName(
            self, "Choose a profile picture", "",
            imageload.IMAGE_FILTER,
        )
        if not path:
            return
        try:
            data = imageload.load_avatar_bytes(path)
        except Exception:
            QMessageBox.warning(
                self, "Couldn't open picture",
                "That image format isn't supported.\n\n"
                "Try PNG, JPEG, WebP, AVIF, HEIC, GIF, BMP, TIFF or SVG.",
            )
            return
        asyncio.ensure_future(self._upload_picture_async(data))

    async def _upload_picture_async(self, data: bytes):
        self.upload_pic_btn.setEnabled(False)
        self.remove_pic_btn.setEnabled(False)
        self.upload_pic_btn.setText("Uploadingâ€¦")
        try:
            await self.session.set_my_avatar(data)
            self.custom_picture_path = self.session.my_avatar_path()
        except Exception as e:
            QMessageBox.warning(self, "Upload failed", str(e))
        finally:
            self.upload_pic_btn.setEnabled(True)
            self.upload_pic_btn.setText("Upload pictureâ€¦")
            self._refresh_picture_preview()

    def _remove_picture(self):
        asyncio.ensure_future(self._remove_picture_async())

    async def _remove_picture_async(self):
        self.remove_pic_btn.setEnabled(False)
        try:
            await self.session.remove_my_avatar()
        except Exception as e:
            QMessageBox.warning(self, "Couldn't remove picture", str(e))
        self.custom_picture_path = self.session.my_avatar_path()
        self._refresh_picture_preview()

    def select_provider(self, provider: str) -> None:
        """Pre-select a storage choice (used by the first-run offer)."""
        if self.backup is not None and not self.backup.has_profile:
            name = (f"{self.session.user_id} Dropbox" if provider != "folder"
                    else f"{self.session.user_id} Backup")
            self.backup.create_profile(name)
        self._set_page(2)
        if provider == "folder":
            self.folder_radio.setChecked(True)
            if self.backup is not None and self.backup.provider != "folder":
                self.backup.set_provider("folder")
        else:
            self.drive_radio.setChecked(True)
            if self.backup is not None and self.backup.provider != "dropbox":
                self.backup.set_provider("dropbox")
        self._refresh_backup_ui()

    def _save(self):
        status = self.status_combo.currentData()
        self.selected_status = status or "online"
        if self.selected_status != self.initial_status:
            asyncio.ensure_future(self.session.set_status(self.selected_status))
        asyncio.ensure_future(self.session.update_profile(
            avatar_id=self.selected_avatar,
        ))
        self.saved.emit()
        self.closed.emit()

    # ---------------- backup UI ----------------

    def _refresh_backup_ui(self):
        b = self.backup
        if b is None:
            self.backup_check.setEnabled(False)
            self.where_box.setEnabled(False)
            self.backup_status_lbl.setText("Backup isn't available for this account.")
            self.backup_summary_lbl.setText("Backup isn't available for this account.")
            return

        if b.has_profile:
            where = b.config.google_email or (
                "a folder" if b.config.provider == "folder" else "not signed in")
            state = "on" if b.config.enabled else "off"
            self.backup_summary_lbl.setText(
                f"Profile '{b.profile}' - {where} - backup {state}.")
            self.profile_caption.setText(
                f"{b.profile}" + (f" - {where}" if where else ""))
        else:
            self.backup_summary_lbl.setText(
                "No backup profile on this account yet.")
            self.profile_caption.setText("No profile yet")

        if not self.session.message_store.enabled:
            for w in (self.backup_check, self.where_box, self.interval_label,
                      self.backup_now_btn,
                      self.export_file_btn, self.import_file_btn,
                      self.profile_rename_btn, self.profile_delete_btn):
                w.setEnabled(False)
            self.backup_status_lbl.setText(
                "Anonymous mode doesn't write messages to disk, so there's "
                "nothing to back up.")
            return

        linked = b.linked
        is_drive = b.provider == "dropbox"

        self.backup_check.blockSignals(True)
        self.backup_check.setChecked(bool(b.config.enabled and linked))
        self.backup_check.blockSignals(False)

        self.drive_radio.blockSignals(True)
        self.folder_radio.blockSignals(True)
        self.drive_radio.setChecked(is_drive)
        self.folder_radio.setChecked(not is_drive)
        self.drive_radio.blockSignals(False)
        self.folder_radio.blockSignals(False)

        self.drive_row.setVisible(is_drive)
        self.folder_row.setVisible(not is_drive)
        self.signin_btn.setVisible(is_drive and not linked)
        self.signout_btn.setVisible(is_drive and linked)
        self.signin_btn.setEnabled(b.sign_in_ready)

        self.folder_label.setText(
            str(b.config.folder_path) if b.config.folder_path else "No folder chosen yet")
        self.choose_folder_btn.setText(
            "Change folder..." if b.config.folder_path else "Choose folder...")

        self.backup_now_btn.setEnabled(linked)

        count = b.message_count
        bits = [f"{count} message{'s' if count != 1 else ''} saved on this PC (encrypted)"]
        if linked:
            bits.append(f"Signed in as {b.email}" if is_drive
                        else "Backing up to your folder")
            if b.config.last_backup_ts:
                bits.append("Last backup " + time.strftime(
                    "%d %b, %H:%M", time.localtime(b.config.last_backup_ts)))
        else:
            bits.append("No cloud backup yet")
        self.backup_status_lbl.setText("  Â·  ".join(bits))

    def _change_password(self):
        current, ok = QInputDialog.getText(
            self, "Change password", "Current password:", QLineEdit.Password)
        if not ok or not current:
            return
        replacement, ok = QInputDialog.getText(
            self, "Change password", "New password:", QLineEdit.Password)
        if not ok or not replacement:
            return
        try:
            self.session.change_password(current, replacement)
        except Exception as e:
            QMessageBox.warning(self, "Could not change password", str(e))
            return
        QMessageBox.information(self, "Password changed",
                                "Use the new password the next time you sign in.")

    def _show_recovery_key(self):
        try:
            phrase = self.session.create_recovery_key()
        except Exception as e:
            QMessageBox.warning(self, "Recovery key", str(e))
            return
        box = QMessageBox(QMessageBox.Information, "Your recovery key",
                          "Write these twelve words down and keep them safe.")
        box.setInformativeText(phrase)
        box.exec()

    def _wipe_device_data(self):
        first = QMessageBox.warning(
            self, "Delete account data",
            "This permanently deletes every SEC account stored on this PC.",
            QMessageBox.Yes | QMessageBox.No, QMessageBox.No,
        )
        if first != QMessageBox.Yes:
            return
        final = QMessageBox.critical(
            self, "Final confirmation",
            "Your accounts, local messages and session keys on this device will "
            "be gone. You will have to sign up again.\n\nThis cannot be undone. "
            "Continue?",
            QMessageBox.Yes | QMessageBox.No, QMessageBox.No,
        )
        if final != QMessageBox.Yes:
            return
        try:
            wipe_local_account_database()
            QMessageBox.information(
                self, "Done",
                "Account data on this PC has been deleted. SEC will close now.",
            )
            QApplication.quit()
        except Exception as e:
            QMessageBox.critical(self, "Delete failed", str(e))

    def _on_theme_changed(self, index: int):
        name = self.theme_combo.itemData(index)
        if name:
            apply_theme(name)

    def _on_backup_status(self, text: str):
        try:
            self.backup_status_lbl.setText(text)
            self._refresh_backup_ui()
        except RuntimeError:
            pass  # dialog was closed while a background operation finished

    # ---------------- backup profiles ----------------

    def _refresh_picker(self):
        self.pick_list.clear()
        if self.backup is None:
            return
        rows = list_device_profiles(self.backup.data_dir)
        own = self.session.user_id
        if not rows:
            item = QListWidgetItem("No profiles yet - create one below")
            item.setFlags(item.flags() & ~Qt.ItemIsEnabled)
            self.pick_list.addItem(item)
            self.pick_use_btn.setEnabled(False)
            return
        self.pick_use_btn.setEnabled(False)
        own_item = None
        for row in rows:
            mine = row["account"] == own
            label = f"{row['name']}  -  {row['account']}"
            if row["google_email"]:
                label += f"  -  {row['google_email']}"
            item = QListWidgetItem(label if mine else label + "   (other account)")
            item.setData(Qt.UserRole, row["account"])
            if mine:
                self.pick_list.addItem(item)
                if own_item is None:
                    own_item = item
                    self.pick_list.setCurrentItem(item)
            else:
                item.setFlags(item.flags() & ~Qt.ItemIsEnabled)
                self.pick_list.addItem(item)
        self.pick_use_btn.setEnabled(own_item is not None)

    def _pick_selected(self):
        if self.backup is None:
            return
        item = self.pick_list.currentItem()
        if item is None:
            QMessageBox.information(
                self, "Select a profile", "Choose a profile first.")
            return
        if not (item.flags() & Qt.ItemIsEnabled):
            QMessageBox.information(
                self, "Another account's profile",
                "That profile belongs to a different account on this PC. "
                "Sign in as that account to use it.")
            return
        self._set_page(2)

    def _create_profile(self):
        if self.backup is None:
            return
        if self.backup.has_profile:
            answer = QMessageBox.question(
                self, "Profile already set up",
                "A Dropbox account is already linked to this profile.\n\n"
                "Would you like to delete the profile and make a new one?",
                QMessageBox.Yes | QMessageBox.No, QMessageBox.No)
            if answer != QMessageBox.Yes:
                return
        name, ok = QInputDialog.getText(
            self, "Create profile", "Name this profile:",
            text=f"{self.session.user_id} Dropbox")
        if not ok or not name.strip():
            return
        created = self.backup.create_profile(name)
        self._set_page(2)
        if self.backup.provider == "dropbox" and not self.backup.linked:
            self._link()
        else:
            self.backup.status_changed.emit(f"Profile '{created}' is ready")

    def _rename_profile(self):
        if self.backup is None or not self.backup.has_profile:
            return
        current = self.backup.profile
        name, ok = QInputDialog.getText(
            self, "Rename profile", "Profile name:", text=current)
        if not ok:
            return
        renamed = self.backup.rename_profile(name)
        self._refresh_backup_ui()
        self.backup.status_changed.emit(f"Profile renamed to '{renamed}'")

    def _delete_profile(self):
        if self.backup is None:
            return
        name = self.backup.profile
        answer = QMessageBox.question(
            self, "Delete profile",
            f"Delete the profile '{name}'?\n\n"
            "Its Dropbox sign-in is removed from this PC. Backups already in "
            "Dropbox are left alone.",
            QMessageBox.Yes | QMessageBox.No, QMessageBox.No)
        if answer != QMessageBox.Yes:
            return
        self.backup.delete_profile()
        self._refresh_backup_ui()
        self._set_page(1)
        self.backup.status_changed.emit(f"Deleted profile '{name}'")

    def _on_backup_toggle(self, checked: bool):
        if self.backup is None:
            return
        if checked and not self.backup.linked:
            # Can't switch on something that isn't connected yet.
            self.backup_check.blockSignals(True)
            self.backup_check.setChecked(False)
            self.backup_check.blockSignals(False)
            if self.backup.provider == "folder":
                self._choose_folder()
            else:
                self._link()
            return
        self.backup.set_enabled(checked)
        self._refresh_backup_ui()

    def _on_provider_changed(self, checked: bool):
        if self.backup is None or not checked:
            return
        provider = "dropbox" if self.drive_radio.isChecked() else "folder"
        if provider == self.backup.provider:
            return
        self.backup.set_provider(provider)
        self._refresh_backup_ui()

    def _choose_folder(self):
        if self.backup is None:
            return
        start = self.backup.config.folder_path or str(Path.home())
        folder = QFileDialog.getExistingDirectory(
            self, "Choose a folder for backups", start)
        if not folder:
            return
        self.backup.set_provider("folder", folder)
        self.backup.set_enabled(True)
        self._refresh_backup_ui()
        asyncio.ensure_future(self.backup.link())

    def _link(self):
        if self.backup is None:
            return
        if not self.backup.sign_in_ready:
            QMessageBox.information(
                self, "Dropbox backup not configured",
                "Dropbox backup isn't available in this build. "
                "Pick 'A folder on this PC' instead.",
            )
            return
        asyncio.ensure_future(self.backup.link())
        self.backup_status_lbl.setText("Opening Dropbox sign-in in your browser...")

    def _unlink(self):
        if self.backup is None:
            return
        where = "Dropbox" if self.backup.provider == "dropbox" else "this folder"
        if QMessageBox.question(
            self, "Stop backing up",
            f"Stop backing up to {where}?\n\nMessages already saved stay where "
            "they are, and this PC keeps its encrypted copy.",
        ) != QMessageBox.Yes:
            return
        self.backup.unlink()
        self._refresh_backup_ui()

    def _backup_now(self):
        if self.backup is not None:
            asyncio.ensure_future(self.backup.sync_and_backup(manual=True))

    def _export_file(self):
        store = self.session.message_store
        blob = store.export_blob() or store.export_account(self.backup._account_files())
        if not blob:
            blob = json.dumps({
                "user_id": self.session.user_id,
                "files": self.backup._account_files(),
            })
        if not blob:
            QMessageBox.information(self, "Nothing to save", "No messages are stored yet.")
            return
        path, _ = QFileDialog.getSaveFileName(
            self, "Save encrypted message copy", "flashchat-messages-backup.json",
            "JSON files (*.json);;All files (*)",
        )
        if not path:
            return
        try:
            Path(path).write_text(blob, encoding="utf-8")
            size = Path(path).stat().st_size
            QMessageBox.information(
                self, "Saved",
                f"Encrypted copy saved ({size // 1024} KB).\n\nIt can only be "
                f"opened with this account's passphrase.",
            )
        except Exception as e:
            QMessageBox.warning(self, "Save failed", str(e))

    def _import_file(self):
        store = self.session.message_store
        path, _ = QFileDialog.getOpenFileName(
            self, "Import encrypted message copy", "",
            "JSON files (*.json);;All files (*)",
        )
        if not path:
            return
        try:
            blob = Path(path).read_text(encoding="utf-8")
            added = store.import_blob(blob)
        except MessageStoreError as e:
            QMessageBox.warning(self, "Import failed", str(e))
            return
        except Exception as e:
            QMessageBox.warning(self, "Import failed", f"{type(e).__name__}: {e}")
            return
        if self.backup is not None:
            self.backup.history_imported.emit(added)
        self._refresh_backup_ui()
        QMessageBox.information(
            self, "Imported",
            f"{added} new message{'s' if added != 1 else ''} added.",
        )

# ---------------------------------------------------------------------------
# Robust device enumeration helpers
# ---------------------------------------------------------------------------

def _ensure_calling_initialized():
    """Best-effort: call a module-level init hook if one exists."""
    for name in ("init", "initialize", "ensure_initialized",
                 "init_audio", "init_devices", "start"):
        fn = getattr(calling, name, None)
        if callable(fn):
            try:
                fn()
            except Exception as e:
                print(f"[calling] {name}() failed: {type(e).__name__}: {e}")
            return


def _normalize_devices(raw):
    """Normalise whatever ``calling.list_*`` returns into (name, value) pairs."""
    out = []
    if not raw:
        return out
    for d in raw:
        name = value = None
        if isinstance(d, str):
            name = value = d
        elif isinstance(d, dict):
            name = (d.get("name") or d.get("device_name")
                    or d.get("label") or d.get("id"))
            # Audio devices hand back an explicit handle ("value", normally the
            # sounddevice index). Using the index instead of the name is what
            # lets playback open the *same* device the user picked on its
            # low-latency host API instead of guessing by name.
            value = d.get("value")
            if value is None:
                value = (d.get("id") or d.get("name")
                         or d.get("device_name") or name)
        elif isinstance(d, (tuple, list)):
            if not d:
                continue
            name = d[0]
            value = d[1] if len(d) >= 2 else d[0]
        else:
            name = getattr(d, "name", None) or getattr(d, "device_name", None)
            value = getattr(d, "id", None) or name
        if name is None:
            continue
        out.append((str(name), value))
    return out


def _safe_list(fn_name, *args, **kwargs):
    """Call a ``calling`` enumeration helper without raising into the UI."""
    fn = getattr(calling, fn_name, None)
    if not callable(fn):
        print(f"[calling] {fn_name}() missing from calling module")
        return []
    try:
        return fn(*args, **kwargs) or []
    except Exception as e:
        print(f"[calling] {fn_name}() failed: {type(e).__name__}: {e}")
        return []


def _default_device_name(*fn_names):
    """Return the first non-empty default device name from the given helpers."""
    for fn_name in fn_names:
        fn = getattr(calling, fn_name, None)
        if not callable(fn):
            continue
        try:
            result = fn()
        except Exception as e:
            print(f"[calling] {fn_name}() failed: {type(e).__name__}: {e}")
            continue
        if not result:
            continue
        if isinstance(result, str):
            return result
        if isinstance(result, dict):
            return (result.get("name") or result.get("device_name")
                    or result.get("id"))
        return getattr(result, "name", None) or getattr(result, "id", None)
    return None


def _probe_hardware(kind: str) -> bool:
    """Actually try to open the device to force the OS permission prompt.

    On Windows/macOS the privacy toggle for an app only appears in the OS
    settings AFTER the app has requested access at least once.  Just visiting
    the settings page is not enough.  This function performs a minimal open
    so the OS registers the request and (on macOS) shows the Allow/Deny
    dialog automatically.

    Returns True if we managed to touch the hardware, False otherwise.
    """
    kind = kind.lower()

    # 1) Try the calling module's own probe/open helpers first
    probe_names = {
        "microphone": ("probe_microphone", "open_microphone", "test_microphone",
                       "probe_audio_input", "open_audio_input"),
        "camera":     ("probe_camera", "open_camera", "test_camera",
                       "probe_video", "open_video"),
    }.get(kind, ())
    for name in probe_names:
        fn = getattr(calling, name, None)
        if callable(fn):
            try:
                fn()
                return True
            except Exception as e:
                print(f"[probe] calling.{name}() failed: {type(e).__name__}: {e}")

    # 2) Fall back to direct library probes
    if kind == "camera":
        try:
            import cv2  # type: ignore
            cap = cv2.VideoCapture(0)
            opened = cap.isOpened()
            if opened:
                # Grab one frame so the OS prompt actually fires on macOS
                try:
                    cap.read()
                except Exception:
                    pass
            cap.release()
            return opened
        except Exception as e:
            print(f"[probe] cv2 camera probe failed: {type(e).__name__}: {e}")

    if kind == "microphone":
        # sounddevice is gentler than pyaudio and works cross-platform
        try:
            import sounddevice as sd  # type: ignore
            try:
                sd.query_devices()
            except Exception as e:
                print(f"[probe] sounddevice query failed: {type(e).__name__}: {e}")
            # Actually try to open a short stream to force the prompt
            try:
                with sd.InputStream(blocksize=512):
                    pass
                return True
            except Exception as e:
                print(f"[probe] sounddevice open failed: {type(e).__name__}: {e}")
        except Exception:
            pass
        try:
            import pyaudio  # type: ignore
            p = pyaudio.PyAudio()
            try:
                p.get_default_input_device_info()
            finally:
                p.terminate()
            return True
        except Exception as e:
            print(f"[probe] pyaudio mic probe failed: {type(e).__name__}: {e}")

    return False


def open_os_privacy_settings(kind: str) -> bool:
    """Open the OS privacy page for the given device kind.

    kind is one of: "microphone", "camera".
    Returns True if we launched something, False if we don't know how.
    """
    kind = kind.lower()
    system = sys.platform

    try:
        # ---------------- Windows ----------------
        if system.startswith("win"):
            uri = {
                "microphone": "ms-settings:privacy-microphone",
                "camera":     "ms-settings:privacy-webcam",
            }.get(kind)
            if uri:
                os.startfile(uri)  # type: ignore[attr-defined]
                return True

        # ---------------- macOS ----------------
        elif system == "darwin":
            anchor = {
                "microphone": "Privacy_Microphone",
                "camera":     "Privacy_Camera",
            }.get(kind)
            if anchor:
                subprocess.Popen([
                    "open",
                    f"x-apple.systempreferences:com.apple.preference.security?{anchor}",
                ])
                return True

        # ---------------- Linux ----------------
        else:
            if kind == "microphone":
                candidates = [
                    ["gnome-control-center", "sound"],
                    ["gnome-control-center", "privacy"],
                    ["kcmshell5", "kcm_pulseaudio"],
                    ["systemsettings5", "kcm_pulseaudio"],
                ]
            else:
                candidates = [
                    ["gnome-control-center", "privacy"],
                    ["gnome-control-center", "camera"],
                    ["kcmshell5", "kcm_kamera"],
                    ["systemsettings5", "kcm_kamera"],
                ]
            for cmd in candidates:
                try:
                    subprocess.Popen(cmd)
                    return True
                except FileNotFoundError:
                    continue
            webbrowser.open(
                "https://help.ubuntu.com/community/"
                + ("Sound" if kind == "microphone" else "Webcam")
            )
            return True

    except Exception as e:
        print(f"[settings] could not open {kind} settings: {type(e).__name__}: {e}")

    return False


# ---------------------------------------------------------------------------
# In-window calling (no separate window)
# ---------------------------------------------------------------------------

def glyph_icon(kind: str, color: str = "#e8f1ff", off: bool = False,
               size: int = 44) -> QIcon:
    """Hand-drawn control icons so calls don't depend on icon files."""
    pm = QPixmap(size, size)
    pm.fill(Qt.transparent)
    painter = QPainter(pm)
    painter.setRenderHint(QPainter.Antialiasing, True)
    w = float(size)
    pen = QPen(QColor(color), max(2.0, w * 0.07))
    pen.setCapStyle(Qt.RoundCap)
    pen.setJoinStyle(Qt.RoundJoin)
    painter.setPen(pen)
    painter.setBrush(Qt.NoBrush)

    if kind == "mic":
        painter.drawRoundedRect(QRectF(w * 0.37, w * 0.12, w * 0.26, w * 0.40),
                                w * 0.13, w * 0.13)
        painter.drawArc(QRectF(w * 0.24, w * 0.26, w * 0.52, w * 0.42),
                        180 * 16, -180 * 16)
        painter.drawLine(QPointF(w * 0.5, w * 0.68), QPointF(w * 0.5, w * 0.86))
        painter.drawLine(QPointF(w * 0.33, w * 0.87), QPointF(w * 0.67, w * 0.87))
    elif kind == "headphones":
        painter.drawArc(QRectF(w * 0.16, w * 0.18, w * 0.68, w * 0.62),
                        0, 180 * 16)
        painter.setBrush(QColor(color))
        painter.drawRoundedRect(QRectF(w * 0.16, w * 0.50, w * 0.14, w * 0.28),
                                w * 0.06, w * 0.06)
        painter.drawRoundedRect(QRectF(w * 0.70, w * 0.50, w * 0.14, w * 0.28),
                                w * 0.06, w * 0.06)
    elif kind == "camera":
        painter.drawRoundedRect(QRectF(w * 0.10, w * 0.32, w * 0.56, w * 0.40),
                                w * 0.08, w * 0.08)
        lens = QPainterPath()
        lens.moveTo(w * 0.66, w * 0.46)
        lens.lineTo(w * 0.86, w * 0.34)
        lens.lineTo(w * 0.86, w * 0.70)
        lens.lineTo(w * 0.66, w * 0.58)
        lens.closeSubpath()
        painter.drawPath(lens)
    elif kind == "monitor":
        # A little screen with a stand -- "share your screen".
        painter.drawRoundedRect(QRectF(w * 0.12, w * 0.18, w * 0.76, w * 0.50),
                                w * 0.07, w * 0.07)
        painter.drawLine(QPointF(w * 0.50, w * 0.68), QPointF(w * 0.50, w * 0.80))
        painter.drawLine(QPointF(w * 0.32, w * 0.82), QPointF(w * 0.68, w * 0.82))
    elif kind == "volume":
        painter.setBrush(QColor(color))
        speaker = QPainterPath()
        speaker.moveTo(w * 0.16, w * 0.38)
        speaker.lineTo(w * 0.30, w * 0.38)
        speaker.lineTo(w * 0.46, w * 0.22)
        speaker.lineTo(w * 0.46, w * 0.78)
        speaker.lineTo(w * 0.30, w * 0.62)
        speaker.lineTo(w * 0.16, w * 0.62)
        speaker.closeSubpath()
        painter.drawPath(speaker)
        painter.setBrush(Qt.NoBrush)
        painter.drawArc(QRectF(w * 0.38, w * 0.30, w * 0.34, w * 0.40),
                        -60 * 16, 120 * 16)
        painter.drawArc(QRectF(w * 0.34, w * 0.20, w * 0.52, w * 0.60),
                        -55 * 16, 110 * 16)
    elif kind == "screen_audio":
        # Tiny speaker inside a screen frame: "share computer sound".
        painter.drawRoundedRect(QRectF(w * 0.08, w * 0.10, w * 0.84, w * 0.72),
                                w * 0.08, w * 0.08)
        painter.setBrush(QColor(color))
        speaker = QPainterPath()
        speaker.moveTo(w * 0.30, w * 0.40)
        speaker.lineTo(w * 0.39, w * 0.40)
        speaker.lineTo(w * 0.50, w * 0.28)
        speaker.lineTo(w * 0.50, w * 0.66)
        speaker.lineTo(w * 0.39, w * 0.54)
        speaker.lineTo(w * 0.30, w * 0.54)
        speaker.closeSubpath()
        painter.drawPath(speaker)
        painter.setBrush(Qt.NoBrush)
        painter.drawArc(QRectF(w * 0.46, w * 0.36, w * 0.24, w * 0.24),
                        -60 * 16, 120 * 16)
        painter.drawLine(QPointF(w * 0.42, w * 0.84), QPointF(w * 0.42, w * 0.90))
        painter.drawLine(QPointF(w * 0.58, w * 0.84), QPointF(w * 0.58, w * 0.90))

    elif kind == "settings":
        painter.drawEllipse(QRectF(w * 0.34, w * 0.34, w * 0.32, w * 0.32))
        painter.drawEllipse(QRectF(w * 0.44, w * 0.44, w * 0.12, w * 0.12))
        for step in range(8):
            painter.save()
            painter.translate(w * 0.5, w * 0.5)
            painter.rotate(step * 45)
            painter.drawRoundedRect(
                QRectF(-w * 0.055, -w * 0.47, w * 0.11, w * 0.15),
                w * 0.03, w * 0.03)
            painter.restore()
    elif kind == "phone":
        painter.save()
        painter.translate(w * 0.5, w * 0.5)
        painter.rotate(-45)
        painter.drawRoundedRect(QRectF(-w * 0.30, -w * 0.11, w * 0.60, w * 0.22),
                                w * 0.11, w * 0.11)
        painter.restore()
    elif kind == "send":
        plane = QPainterPath()
        plane.moveTo(w * 0.14, w * 0.20)
        plane.lineTo(w * 0.88, w * 0.50)
        plane.lineTo(w * 0.14, w * 0.80)
        plane.lineTo(w * 0.30, w * 0.50)
        plane.closeSubpath()
        painter.drawPath(plane)

    if off:
        painter.setPen(QPen(QColor("#ff6b6b"), max(2.4, w * 0.09)))
        painter.drawLine(QPointF(w * 0.18, w * 0.16), QPointF(w * 0.82, w * 0.84))

    painter.end()
    return QIcon(pm)


class VolumeSlider(QSlider):
    """Compact 0-200% slider used on the remote participant's card."""

    def __init__(self, parent=None):
        super().__init__(Qt.Horizontal, parent)
        self.setRange(0, 200)
        self.setValue(100)
        self.setFixedHeight(16)
        self.setToolTip("Their volume â€” drag to make them louder or quieter")
        self.setStyleSheet(
            "QSlider { background: transparent; }"
            "QSlider::groove:horizontal { height: 4px; border-radius: 2px;"
            " background: rgba(120, 165, 220, 80); }"
            "QSlider::sub-page:horizontal { height: 4px; border-radius: 2px;"
            " background: rgba(79, 195, 255, 190); }"
            "QSlider::handle:horizontal { width: 11px; height: 11px;"
            " margin: -4px 0px; border-radius: 5px; background: #cfe6ff; }"
            "QSlider::handle:horizontal:hover { background: #ffffff; }"
        )


class ParticipantTile(QWidget):
    """Avatar + name card in the call bar. Glows green while that person talks."""

    def __init__(self, name: str, avatar: QPixmap | None, subtitle: str = "",
                 parent=None, with_volume: bool = False):
        super().__init__(parent)
        self.name = name
        self.avatar = avatar
        self.subtitle = subtitle
        self.level = 0.0
        self.muted = False
        self.setMinimumWidth(200)
        self.setFixedHeight(64)
        self.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Fixed)
        self.setStyleSheet("background: transparent;")

        # The remote card carries a small volume slider, so you can turn the
        # other person up or down without touching Windows' mixer.
        self.volume = None
        if with_volume:
            self.volume = VolumeSlider(self)
            self.volume.move(0, 0)      # repositioned in resizeEvent
            self.setCursor(Qt.PointingHandCursor)
            self.setToolTip("Their volume â€” scroll or drag the bar to adjust")

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if self.volume is None:
            return
        left = 68
        self.volume.setGeometry(left, 42, max(40, self.width() - left - 18), 16)

    def wheelEvent(self, event):
        if self.volume is None:
            super().wheelEvent(event)
            return
        step = 5 if event.angleDelta().y() > 0 else -5
        self.volume.setValue(self.volume.value() + step)
        event.accept()

    def volume_ratio(self) -> float:
        return 1.0 if self.volume is None else self.volume.value() / 100.0

    def set_level(self, level: float):
        level = max(0.0, min(1.0, float(level)))
        if abs(level - self.level) > 0.015:
            self.level = level
            self.update()

    def set_subtitle(self, text: str):
        if text != self.subtitle:
            self.subtitle = text
            self.update()

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing, True)
        rect = QRectF(self.rect()).adjusted(3, 3, -3, -3)

        painter.setPen(Qt.NoPen)
        painter.setBrush(QColor(13, 22, 38, 245))
        painter.drawRoundedRect(rect, 14, 14)

        border = QColor("#23324d")
        width = 1.5
        if self.level > 0.03:
            strength = min(1.0, self.level * 5.0)
            border = QColor("#3dd68c")
            border.setAlphaF(0.45 + 0.55 * strength)
            width = 2.0 + 1.6 * strength
            painter.setBrush(Qt.NoBrush)
            for spread, alpha in ((5.5, 0.10), (3.0, 0.20)):
                glow = QColor("#3dd68c")
                glow.setAlphaF(alpha * (0.4 + 0.6 * strength))
                painter.setPen(QPen(glow, width + spread))
                painter.drawRoundedRect(rect, 14, 14)

        painter.setPen(QPen(border, width))
        painter.setBrush(Qt.NoBrush)
        painter.drawRoundedRect(rect, 14, 14)

        size = 42
        x = rect.x() + 12
        y = rect.y() + (rect.height() - size) / 2
        if self.avatar is not None and not self.avatar.isNull():
            scaled = self.avatar.scaled(size, size, Qt.KeepAspectRatioByExpanding,
                                        Qt.SmoothTransformation)
            painter.setPen(Qt.NoPen)
            painter.drawPixmap(int(x), int(y), scaled)

        text_x = x + size + 11
        text_w = max(20.0, rect.right() - text_x - 10)
        top = 5 if self.volume is not None else 11

        name_font = QFont("Segoe UI")
        name_font.setPixelSize(13)
        name_font.setBold(True)
        painter.setFont(name_font)
        painter.setPen(QColor("#e8f1ff"))
        metrics = painter.fontMetrics()
        painter.drawText(QRectF(text_x, rect.y() + top, text_w, 17),
                         Qt.AlignLeft | Qt.AlignVCenter,
                         metrics.elidedText(self.name, Qt.ElideRight, int(text_w)))

        sub_font = QFont("Segoe UI")
        sub_font.setPixelSize(11)
        painter.setFont(sub_font)
        painter.setPen(QColor("#ff9090") if self.muted else QColor("#8aa4c8"))
        subtitle = "Muted" if self.muted else self.subtitle
        painter.drawText(QRectF(text_x, rect.y() + top + 18, text_w, 15),
                         Qt.AlignLeft | Qt.AlignVCenter,
                         metrics.elidedText(subtitle or "", Qt.ElideRight, int(text_w)))
        painter.end()


class VideoThumb(QWidget):
    """Small live preview square that sits above the call controls.

    Double-clicking it hands the feed to the big stage; double-clicking the
    stage (or the square again) puts it back here.
    """

    doubleClicked = Signal()

    def __init__(self, label: str, parent=None):
        super().__init__(parent)
        self._label = label
        self._pixmap = None
        self.expanded = False
        self.setFixedSize(136, 82)
        self.setCursor(Qt.PointingHandCursor)
        self.setToolTip(f"{label} â€” double-click to enlarge")
        self.setStyleSheet("background: transparent;")

    def set_pixmap(self, pixmap: QPixmap | None):
        if pixmap is None or pixmap.isNull():
            if self._pixmap is not None:
                self._pixmap = None
                self.update()
            return
        self._pixmap = pixmap
        self.update()

    def has_video(self) -> bool:
        return self._pixmap is not None

    def mouseDoubleClickEvent(self, event):
        self.doubleClicked.emit()
        event.accept()

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing, True)
        rect = QRectF(self.rect()).adjusted(1.5, 1.5, -1.5, -1.5)
        border = QColor("#4fc3ff") if self.expanded else QColor("#223552")
        painter.setPen(QPen(border, 1.6))
        painter.setBrush(QColor(10, 17, 30))
        painter.drawRoundedRect(rect, 10, 10)
        inner = rect.adjusted(2, 2, -2, -2)
        if self._pixmap is not None:
            scaled = self._pixmap.scaled(inner.size().toSize(),
                                         Qt.KeepAspectRatioByExpanding,
                                         Qt.SmoothTransformation)
            clip = QPainterPath()
            clip.addRoundedRect(inner, 8, 8)
            painter.setClipPath(clip)
            painter.drawPixmap(int(inner.x()), int(inner.y()), scaled)
            painter.end()
            return

        font = QFont("Carlito")
        font.setPixelSize(10)
        painter.setFont(font)
        painter.setPen(QColor("#6a83a6"))
        painter.drawText(rect, Qt.AlignCenter, self._label)
        painter.end()


class RemoteStage(QWidget):
    """Big remote view: grey pulsing avatar while ringing, live video after."""

    doubleClicked = Signal()

    def __init__(self, name: str, avatar: QPixmap | None, parent=None):
        super().__init__(parent)
        self.name = name
        self.avatar = avatar if avatar is not None else QPixmap()
        if not self.avatar.isNull():
            self.avatar_grey = self._to_grey(self.avatar)
        else:
            self.avatar_grey = QPixmap()
        self.video: QPixmap | None = None
        self.answered = False
        self.level = 0.0
        self._pulse = 1.0
        self.setMinimumHeight(200)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        self.setStyleSheet("background: transparent;")

        self._anim = QPropertyAnimation(self, b"pulse", self)
        self._anim.setStartValue(0.93)
        self._anim.setEndValue(1.09)
        self._anim.setDuration(1400)
        self._anim.setEasingCurve(QEasingCurve.InOutSine)
        self._anim.setLoopCount(-1)

    def _get_pulse(self):
        return self._pulse

    @staticmethod
    def _to_grey(source: QPixmap) -> QPixmap:
        """Grey copy that keeps the original transparency (no dark square)."""
        src = source.toImage().convertToFormat(QImage.Format_ARGB32)
        grey = src.convertToFormat(QImage.Format_Grayscale8)
        out = QImage(src.size(), QImage.Format_ARGB32)
        out.fill(Qt.transparent)
        painter = QPainter(out)
        painter.drawImage(0, 0, grey)
        painter.setCompositionMode(QPainter.CompositionMode_DestinationIn)
        painter.drawImage(0, 0, src)
        painter.end()
        return QPixmap.fromImage(out)

    def _set_pulse(self, value):
        self._pulse = float(value)
        self.update()

    pulse = Property(float, _get_pulse, _set_pulse)

    def start_pulse(self):
        if not self.answered:
            self._anim.start()

    def set_answered(self):
        self.answered = True
        self._anim.stop()
        self._pulse = 1.0
        self.update()

    def set_video(self, pixmap: QPixmap | None):
        # None means "they stopped sending a picture" (camera off and no
        # screen share) -- fall back to the avatar instead of a black box.
        self.video = pixmap
        if not self.answered:
            self.set_answered()
        self.update()

    def set_avatar(self, pixmap: QPixmap):
        if pixmap is None or pixmap.isNull():
            return
        self.avatar = pixmap
        self.avatar_grey = self._to_grey(pixmap)
        self.update()

    def mouseDoubleClickEvent(self, event):
        self.doubleClicked.emit()
        event.accept()

    def set_level(self, level: float):
        level = max(0.0, min(1.0, float(level)))
        if abs(level - self.level) > 0.015:
            self.level = level
            self.update()

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing, True)
        outer = QRectF(self.rect()).adjusted(2, 2, -2, -2)
        painter.setPen(QPen(QColor("#1c2b45"), 1.5))
        painter.setBrush(QColor(10, 17, 30))
        painter.drawRoundedRect(outer, 20, 20)
        inner = outer.adjusted(10, 10, -10, -10)

        if self.video is not None and not self.video.isNull():
            scaled = self.video.scaled(inner.size().toSize(), Qt.KeepAspectRatio,
                                       Qt.SmoothTransformation)
            x = inner.x() + (inner.width() - scaled.width()) / 2
            y = inner.y() + (inner.height() - scaled.height()) / 2
            clip = QPainterPath()
            clip.addRoundedRect(inner, 12, 12)
            painter.setClipPath(clip)
            painter.drawPixmap(int(x), int(y), scaled)
            painter.end()
            return

        if self.avatar.isNull():
            painter.end()
            return
        base = min(inner.width(), inner.height()) * 0.62
        diameter = max(48.0, base * self._pulse)
        pm = self.avatar if self.answered else self.avatar_grey

        if self.answered and self.level > 0.03:
            strength = min(1.0, self.level * 5.0)
            centre = inner.center()
            painter.setBrush(Qt.NoBrush)
            for extra, alpha in ((30, 0.22), (16, 0.38)):
                ring = QColor("#3dd68c")
                ring.setAlphaF(alpha * (0.35 + 0.65 * strength))
                painter.setPen(QPen(ring, 6.0 + extra * 0.25))
                radius = diameter / 2 + extra * (0.4 + strength)
                painter.drawEllipse(centre, radius, radius)

        scaled = pm.scaled(int(diameter), int(diameter), Qt.KeepAspectRatio,
                           Qt.SmoothTransformation)
        x = inner.x() + (inner.width() - scaled.width()) / 2
        y = inner.y() + (inner.height() - scaled.height()) / 2
        painter.setOpacity(1.0 if self.answered else 0.62)
        painter.drawPixmap(int(x), int(y), scaled)
        painter.end()


class DeviceControl(QWidget):
    """Round icon button with a corner arrow that opens its own device menu."""

    def __init__(self, kind: str, tooltip: str, parent=None):
        super().__init__(parent)
        self.kind = kind
        self.setFixedSize(54, 54)
        self.setStyleSheet("background: transparent;")

        self.button = QPushButton(self)
        self.button.setGeometry(0, 0, 48, 48)
        self.button.setCursor(Qt.PointingHandCursor)
        self.button.setToolTip(tooltip)
        self.button.setIconSize(QSize(23, 23))
        self._apply_style(False)
        self.set_icon(kind)

        self.corner = QToolButton(self)
        self.corner.setGeometry(33, 32, 20, 20)
        _arrow = QPixmap(12, 12)
        _arrow.fill(Qt.transparent)
        _ap = QPainter(_arrow)
        _ap.setRenderHint(QPainter.Antialiasing, True)
        _ap.setPen(Qt.NoPen)
        _ap.setBrush(QColor("#cfe6ff"))
        _ap.drawPolygon(QPolygon([QPoint(1, 3), QPoint(11, 3), QPoint(6, 9)]))
        _ap.end()
        self.corner.setIcon(QIcon(_arrow))
        self.corner.setIconSize(QSize(12, 12))
        self.corner.setCursor(Qt.PointingHandCursor)
        self.corner.setToolTip("Choose device")
        self.corner.setStyleSheet(
            "QToolButton { background-color: rgba(30, 55, 95, 235);"
            " border: 1px solid rgba(100, 180, 255, 120); border-radius: 8px;"
            " color: #cfe6ff; font-size: 10px; padding: 0px; }"
            "QToolButton:hover { background-color: rgba(50, 90, 150, 245);"
            " border: 1px solid #4fc3ff; }"
        )

    def _apply_style(self, off: bool):
        background = "rgba(180, 45, 45, 225)" if off else "rgba(35, 60, 100, 215)"
        border = "#ff6b6b" if off else "rgba(90, 150, 230, 130)"
        hover = "#d64545" if off else "rgba(50, 85, 140, 235)"
        hover_border = "#ff9a9a" if off else "#4fc3ff"
        self.button.setStyleSheet(
            f"QPushButton {{ background-color: {background};"
            f" border: 1px solid {border}; border-radius: 24px; }}"
            f"QPushButton:hover {{ background-color: {hover};"
            f" border: 1px solid {hover_border}; }}"
        )

    def set_icon(self, kind: str, colour: str = "#e8f1ff", off: bool = False):
        self.kind = kind
        self.button.setIcon(glyph_icon(kind, colour, off=off))

    def set_off(self, off: bool):
        self._apply_style(off)


def _qimage_from_rgb(frame) -> QImage | None:
    """numpy HxWx3 RGB -> QImage (copied, so the buffer can be freed)."""
    try:
        import numpy as _np
        frame = _np.ascontiguousarray(frame)
        height, width = frame.shape[:2]
        return QImage(frame.data, width, height, width * 3,
                      QImage.Format_RGB888).copy()
    except Exception as e:
        print(f"[screenshare] could not convert frame: {e}")
        return None


def _source_thumbnail(source_id: str, width: int = 320) -> QPixmap | None:
    """Small preview of a screen or window, for the share picker."""
    try:
        grabber = screencapture.ScreenGrabber(source_id)
    except Exception:
        return None
    try:
        frame = grabber.grab()
    except Exception:
        frame = None
    finally:
        try:
            grabber.close()
        except Exception:
            pass
    if frame is None:
        return None
    img = _qimage_from_rgb(frame)
    if img is None or img.isNull():
        return None
    return QPixmap.fromImage(img).scaled(
        width, int(width * 0.5625), Qt.KeepAspectRatio, Qt.SmoothTransformation
    )


class ScreenShareDialog(QDialog):
    """Pick what to share: a whole screen or one application window."""

    def __init__(self, parent=None, share_audio: bool = False):
        super().__init__(parent)
        self.setWindowTitle("Share your screen")
        self.setMinimumSize(660, 470)
        self.source_id = None
        self.share_audio = bool(share_audio)
        self._pending: list[tuple[QListWidgetItem, str]] = []

        layout = QVBoxLayout(self)
        layout.setContentsMargins(18, 16, 18, 14)
        layout.setSpacing(12)

        title = QLabel("What do you want to share?")
        title.setStyleSheet("color: #e8f1ff; font-size: 16px; font-weight: 700;")
        layout.addWidget(title)

        self.tabs = QTabWidget()
        self.screens_list = self._make_list()
        self.windows_list = self._make_list()
        self.tabs.addTab(self.screens_list, "Screens")
        self.tabs.addTab(self.windows_list, "Applications")
        layout.addWidget(self.tabs, stretch=1)

        bottom = QHBoxLayout()
        self.audio_check = QCheckBox("Share computer sound")
        self.audio_check.setChecked(self.share_audio)
        self.audio_check.setToolTip(
            "Sends what is playing on this PC (videos, game audio) along with "
            "the picture."
        )
        bottom.addWidget(self.audio_check)
        bottom.addStretch()

        buttons = QDialogButtonBox()
        self.share_btn = buttons.addButton("Share", QDialogButtonBox.AcceptRole)
        self.share_btn.setObjectName("PrimaryButton")
        self.share_btn.setEnabled(False)
        buttons.addButton("Cancel", QDialogButtonBox.RejectRole)
        buttons.accepted.connect(self._accept)
        buttons.rejected.connect(self.reject)
        bottom.addWidget(buttons)
        layout.addLayout(bottom)

        self._populate()

    def _make_list(self) -> QListWidget:
        view = QListWidget()
        view.setViewMode(QListWidget.IconMode)
        view.setIconSize(QSize(168, 95))
        view.setGridSize(QSize(186, 128))
        view.setResizeMode(QListWidget.Adjust)
        view.setMovement(QListWidget.Static)
        view.setSpacing(6)
        view.setWordWrap(True)
        view.setSelectionMode(QListWidget.SingleSelection)
        view.itemSelectionChanged.connect(self._on_selection)
        view.itemDoubleClicked.connect(lambda _: self._accept())
        return view

    def _add(self, view: QListWidget, source_id: str, name: str):
        item = QListWidgetItem(glyph_icon("monitor", "#8aa4c8", size=64).pixmap(160, 92),
                               name)
        item.setData(Qt.UserRole, source_id)
        item.setTextAlignment(Qt.AlignHCenter | Qt.AlignTop)
        view.addItem(item)
        self._pending.append((item, source_id))

    def _populate(self):
        screens = screencapture.list_screens() if screencapture else []
        for screen in screens:
            self._add(self.screens_list, screen["id"], screen["name"])
        windows = screencapture.list_windows() if screencapture else []
        for window in windows:
            self._add(self.windows_list, window["id"], window["name"])
        if windows:
            self.tabs.setTabText(1, f"Applications ({len(windows)})")
        if screens:
            self.screens_list.setCurrentRow(0)
        # Thumbnails are grabbed one per event-loop turn so the dialog
        # appears immediately instead of freezing for a second.
        QTimer.singleShot(0, self._next_thumbnail)

    def _next_thumbnail(self):
        if not self._pending:
            return
        item, source_id = self._pending.pop(0)
        pm = _source_thumbnail(source_id)
        if pm is not None and not pm.isNull():
            item.setIcon(pm)
        QTimer.singleShot(20, self._next_thumbnail)

    def _on_selection(self):
        self.share_btn.setEnabled(self._current() is not None)

    def _current(self) -> str | None:
        view = self.tabs.currentWidget()
        item = view.currentItem() if view is not None else None
        return item.data(Qt.UserRole) if item is not None else None

    def _accept(self):
        source = self._current()
        if not source:
            return
        self.source_id = source
        self.share_audio = self.audio_check.isChecked()
        self.accept()


class CallOverlay(QWidget):
    """Discord-style call screen that lives inside the main window."""

    closed = Signal()
    fullscreenChanged = Signal(bool)

    def __init__(self, window, peer_id: str, incoming_offer: str | None = None,
                 prefer_video: bool = False):
        super().__init__(getattr(window, "call_host", None) or window.chat_panel)
        self.window = window
        self.session = window.session
        self.peer_id = peer_id
        self.incoming_offer = incoming_offer
        self.video_call = bool(prefer_video or (
            incoming_offer is not None and "m=video" in incoming_offer))
        self.answered = False
        self.muted = False
        self.deafened = False
        self.camera_on = self.video_call
        self._closing = False
        self._ended = False
        self._failure = False
        self._end_note = None

        # Screen sharing state. Quality / fps / audio / last source are
        # remembered on the window so the next call starts the same way.
        share = getattr(window, "share_settings", None)
        if share is None:
            share = {}
            window.share_settings = share
        self.sharing = False
        self.share_source = share.get("source")
        self.share_source_name = share.get("source_name", "")
        self.share_quality = share.get("quality", "720p")
        self.share_fps = int(share.get("fps", 24))
        self.share_audio = bool(share.get("audio", False))
        self._camera_before_share = None
        self._share_pending = False

        self.setObjectName("CallOverlay")
        self.setAttribute(Qt.WA_StyledBackground, True)
        self.setStyleSheet(
            "#CallOverlay { background-color: rgba(7, 13, 24, 250);"
            " border-left: 1px solid rgba(80, 150, 255, 55); }"
        )
        self.parent_widget = self.parentWidget()

        # Device selections are remembered between calls.
        devices = window.call_devices
        self.mic_device = devices.get("mic")
        self.speaker_device = devices.get("speaker")
        self.camera_device = devices.get("camera")
        self._refresh_device_lists()
        if self.video_call and self.camera_device is None:
            # The probe can miss a camera that another app is still holding.
            # Trying the first index anyway lets the track recover by itself
            # once the device is free instead of staying silent all call.
            self.camera_device = self._first_camera()
            if self.camera_device is None:
                self.camera_device = 0
            devices["camera"] = self.camera_device

        root = QVBoxLayout(self)
        root.setContentsMargins(22, 16, 22, 14)
        root.setSpacing(10)

        # ---- header (wordmark left, name centred) ----
        self.header_bar = QWidget(self)
        header = QHBoxLayout(self.header_bar)
        header.setContentsMargins(0, 0, 0, 0)
        kind_text = "VIDEO CALL" if self.video_call else "VOICE CALL"
        kind_lbl = QLabel(kind_text)
        kind_lbl.setStyleSheet(
            "color: #4fc3ff; font-size: 10px; font-weight: 700;"
            " letter-spacing: 1px; background: transparent;"
        )
        header.addWidget(kind_lbl)
        header.addStretch()
        title = QLabel(peer_id)
        title.setStyleSheet(
            "color: #e8f1ff; font-size: 22px; font-weight: 700;"
            " background: transparent;"
        )
        header.addWidget(title)
        header.addStretch()
        balance = QLabel(kind_text)
        balance.setStyleSheet(
            "color: transparent; font-size: 10px; font-weight: 700;"
            " letter-spacing: 1px; background: transparent;"
        )
        header.addWidget(balance)
        root.addWidget(self.header_bar)

        # ---- big remote stage ----
        contact = window.contacts.get(peer_id, {})
        remote_pm = plain_avatar_pixmap(
            peer_id, contact.get("avatar_id", "default"),
            window._peer_picture(peer_id), 256,
        )
        if remote_pm is None:
            remote_pm = QPixmap()
        self.stage = RemoteStage(peer_id, remote_pm, self)
        self.stage.doubleClicked.connect(self._collapse_stage)
        root.addWidget(self.stage, stretch=1)

        # ---- live preview squares, right above the control bar ----
        # The big stage stays on the profile picture; the live pictures live
        # here (Discord-style) and can be double-clicked to take over the
        # stage.
        self._expanded = None
        self.remote_pixmap = None
        self.local_pixmap = None

        self.thumbs_bar = QWidget(self)
        thumbs_row = QHBoxLayout(self.thumbs_bar)
        thumbs_row.setContentsMargins(0, 0, 0, 0)
        thumbs_row.setSpacing(8)
        thumbs_row.addStretch()

        self.remote_thumb = VideoThumb("Their video", self)
        self.remote_thumb.doubleClicked.connect(lambda: self._toggle_expand("remote"))
        self.remote_thumb.setVisible(False)
        thumbs_row.addWidget(self.remote_thumb)

        self.local_thumb = VideoThumb("Your camera", self)
        self.local_thumb.doubleClicked.connect(lambda: self._toggle_expand("local"))
        self.local_thumb.setVisible(False)
        thumbs_row.addWidget(self.local_thumb)

        root.addWidget(self.thumbs_bar)

        # ---- control bar ----
        bar = QWidget(self)
        bar.setObjectName("CallBar")
        bar.setAttribute(Qt.WA_StyledBackground, True)
        bar.setFixedHeight(88)
        bar.setStyleSheet(
            "#CallBar { background-color: rgba(17, 28, 46, 246);"
            " border: 1px solid rgba(80, 150, 255, 70); border-radius: 18px; }"
        )
        bar_layout = QHBoxLayout(bar)
        bar_layout.setContentsMargins(12, 10, 12, 10)
        bar_layout.setSpacing(10)

        self.remote_tile = ParticipantTile(
            peer_id,
            remote_pm.scaled(42, 42, Qt.KeepAspectRatioByExpanding,
                             Qt.SmoothTransformation),
            "Incoming call" if incoming_offer is not None else "Ringingâ€¦",
            with_volume=True,
        )
        self.remote_tile.volume.valueChanged.connect(self._on_remote_volume)
        bar_layout.addWidget(self.remote_tile, stretch=1)

        own_pm = plain_avatar_pixmap(
            self.session.user_id, self.window.my_avatar_id,
            self.session.my_avatar_path(), 42,
        )
        if own_pm is None:
            own_pm = QPixmap()
        self.own_tile = ParticipantTile(
            "You", own_pm.scaled(42, 42, Qt.KeepAspectRatioByExpanding,
                                 Qt.SmoothTransformation),
            status_label(self.window.my_status),
        )
        bar_layout.addWidget(self.own_tile, stretch=1)

        bar_layout.addSpacing(4)

        self.mic_ctl = DeviceControl("mic", "Mute / unmute microphone")
        self.mic_ctl.button.clicked.connect(self._toggle_mute)
        self.mic_ctl.corner.clicked.connect(self._show_mic_menu)
        bar_layout.addWidget(self.mic_ctl)

        self.speaker_ctl = DeviceControl("headphones", "Deafen / undeafen")
        self.speaker_ctl.button.clicked.connect(self._toggle_deafen)
        self.speaker_ctl.corner.clicked.connect(self._show_speaker_menu)
        bar_layout.addWidget(self.speaker_ctl)

        self.camera_ctl = DeviceControl("camera", "Camera on / off")
        self.camera_ctl.button.clicked.connect(self._toggle_camera)
        self.camera_ctl.corner.clicked.connect(self._show_camera_menu)
        bar_layout.addWidget(self.camera_ctl)

        self.share_ctl = DeviceControl("monitor", "Share your screen")
        self.share_ctl.button.clicked.connect(self._toggle_share)
        self.share_ctl.corner.clicked.connect(self._show_share_menu)
        if screencapture is None:
            self.share_ctl.setEnabled(False)
            self.share_ctl.setToolTip("Screen sharing is not available on this system.")
        bar_layout.addWidget(self.share_ctl)

        self.accept_btn = self._round_button("", "#2f9e63", "#3ecf82")
        self.accept_btn.setIcon(glyph_icon("phone", "#ffffff", size=26))
        self.accept_btn.setIconSize(QSize(26, 26))
        self.accept_btn.setToolTip("Accept call")
        self.accept_btn.clicked.connect(self._accept_incoming)
        self.accept_btn.clicked.connect(lambda: self._stop_ring_for_window())
        self.accept_btn.setVisible(incoming_offer is not None)
        bar_layout.addWidget(self.accept_btn)

        _end_pm = QPixmap(26, 26)
        _end_pm.fill(Qt.transparent)
        _end_painter = QPainter(_end_pm)
        _end_painter.setRenderHint(QPainter.Antialiasing, True)
        _end_painter.setPen(QPen(QColor("#ffffff"), 3.4, Qt.SolidLine, Qt.RoundCap))
        _end_painter.drawLine(7, 7, 19, 19)
        _end_painter.drawLine(19, 7, 7, 19)
        _end_painter.end()
        self.end_btn = self._round_button("", "#c0392b", "#ff6b6b")
        self.end_btn.setIcon(QIcon(_end_pm))
        self.end_btn.setIconSize(QSize(26, 26))
        self.end_btn.setToolTip("End call")
        self.end_btn.clicked.connect(self.end_call)
        bar_layout.addWidget(self.end_btn)

        root.addWidget(bar)

        # ---- status / debug, centred directly under the bar ----
        self.status_lbl = QLabel("")
        self.status_lbl.setAlignment(Qt.AlignCenter)
        self.status_lbl.setWordWrap(True)
        self.status_lbl.setStyleSheet(
            "color: #8aa4c8; font-size: 12px; background: transparent;"
        )
        root.addWidget(self.status_lbl)

        link_row = QHBoxLayout()
        self.link_lbl = QLabel("")
        self.link_lbl.setAlignment(Qt.AlignCenter)
        self.link_lbl.setVisible(False)
        link_row.addStretch()
        link_row.addWidget(self.link_lbl)
        link_row.addStretch()
        root.addLayout(link_row)

        self.call_manager = calling.CallManager(
            self.session,
            on_remote_track=self._on_remote_track,
            on_call_ended=self._on_call_ended,
            on_state_change=self._on_state_change,
            on_video_frame=self._on_video_frame,
            on_link_quality=self._on_link_quality,
        )

        # 60 ms tick drives the green voice edges
        self._level_timer = QTimer(self)
        self._level_timer.setInterval(60)
        self._level_timer.timeout.connect(self._tick_levels)
        self._level_timer.start()

        self.stage.start_pulse()
        if incoming_offer is not None:
            self.set_status(f"{peer_id} is calling youâ€¦")
        else:
            self.set_status(f"Calling {peer_id}â€¦")

    # ------------------------------------------------------------------
    # Small helpers
    # ------------------------------------------------------------------

    @staticmethod
    def _round_button(glyph: str, colour: str, hover: str) -> QPushButton:
        btn = QPushButton(glyph)
        btn.setFixedSize(48, 48)
        btn.setCursor(Qt.PointingHandCursor)
        btn.setStyleSheet(
            f"QPushButton {{ background-color: {colour}; border: 1px solid {hover};"
            f" border-radius: 24px; color: white; font-size: 19px;"
            f" font-weight: 700; padding: 0px; }}"
            f"QPushButton:hover {{ background-color: {hover}; }}"
        )
        return btn

    def set_status(self, text: str, kind: str = "muted"):
        colours = {
            "muted": "#8aa4c8",
            "good": "#3dd68c",
            "warn": "#f5c542",
            "error": "#ff8080",
        }
        self.status_lbl.setStyleSheet(
            f"color: {colours.get(kind, '#8aa4c8')}; font-size: 12px;"
            f" background: transparent;"
        )
        self.status_lbl.setText(text)

    def refresh_remote_avatar(self):
        """A freshly decrypted profile picture arrived mid-call."""
        contact = self.window.contacts.get(self.peer_id, {})
        pm = plain_avatar_pixmap(
            self.peer_id, contact.get("avatar_id", "default"),
            self.window._peer_picture(self.peer_id), 256,
        )
        if pm is None or pm.isNull():
            return
        self.stage.set_avatar(pm)
        self.remote_tile.avatar = pm.scaled(
            42, 42, Qt.KeepAspectRatioByExpanding, Qt.SmoothTransformation)
        self.remote_tile.update()

    # ------------------------------------------------------------------
    # Device lists / menus
    # ------------------------------------------------------------------

    def _refresh_device_lists(self, probe: bool = False):
        _ensure_calling_initialized()
        if probe and getattr(self.call_manager, "pc", None) is None:
            # Listing cameras opens every one of them, which on Windows takes
            # the device away from a call that is already using it. Only do
            # that while nothing is live.
            _safe_list("refresh_camera_devices")
        self.mic_entries = [("System default", None)] + _normalize_devices(
            _safe_list("list_audio_input_devices"))
        self.speaker_entries = [("System default", None)] + _normalize_devices(
            _safe_list("list_audio_output_devices"))
        self.camera_entries = [("No camera (voice only)", None)] + _normalize_devices(
            _safe_list("list_camera_devices"))

    def _device_menu(self, title: str, entries, current, on_pick) -> QMenu:
        menu = QMenu(self)
        heading = menu.addAction(title)
        heading.setEnabled(False)
        menu.addSeparator()
        seen = set()
        for name, value in entries:
            key = (name, str(value))
            if key in seen:
                continue
            seen.add(key)
            action = menu.addAction(name)
            action.setCheckable(True)
            action.setChecked(value == current)
            action.triggered.connect(lambda _=False, v=value: on_pick(v))
        menu.addSeparator()
        menu.addAction("Refresh devices").triggered.connect(self._refresh_devices)
        return menu

    def _refresh_devices(self):
        self._refresh_device_lists(probe=True)
        self.set_status("Device list refreshed", "muted")

    def _popup(self, menu: QMenu, anchor: QWidget):
        menu.exec(anchor.mapToGlobal(QPoint(-60, anchor.height() + 2)))

    def _show_mic_menu(self):
        self._refresh_device_lists()
        self._popup(self._device_menu("Microphone", self.mic_entries,
                                      self.mic_device, self._pick_mic),
                    self.mic_ctl.corner)

    def _show_speaker_menu(self):
        self._refresh_device_lists()
        self._popup(self._device_menu("Speaker / headphones", self.speaker_entries,
                                      self.speaker_device, self._pick_speaker),
                    self.speaker_ctl.corner)

    def _show_camera_menu(self):
        self._refresh_device_lists()
        self._popup(self._device_menu("Camera", self.camera_entries,
                                      self.camera_device, self._pick_camera),
                    self.camera_ctl.corner)

    def _pick_mic(self, value):
        self.mic_device = value
        self.window.call_devices["mic"] = value
        if self.call_manager.pc is not None:
            asyncio.ensure_future(self._switch_mic(value))
        self.set_status("Microphone changed", "good")

    async def _switch_mic(self, value):
        ok = await self.call_manager.switch_mic(value)
        if self._closing:
            return
        if not ok:
            self.set_status("Couldn't switch microphone â€” try another device.", "warn")

    def _pick_speaker(self, value):
        self.speaker_device = value
        self.window.call_devices["speaker"] = value
        asyncio.ensure_future(self.call_manager.switch_output(value))
        self.set_status("Output changed", "good")

    def _pick_camera(self, value):
        self.camera_device = value
        self.window.call_devices["camera"] = value
        self.camera_on = value is not None
        self.camera_ctl.set_icon("camera", off=not self.camera_on)
        self.camera_ctl.set_off(not self.camera_on)
        if value is None:
            self.set_status("Camera off", "muted")
        elif self.sharing:
            # The screen owns the picture right now; the pick is remembered
            # for the moment the share ends.
            self._camera_before_share = value
            self.set_status("Camera set â€” it comes back when you stop sharing.", "muted")
            return
        else:
            self.set_status("Camera changed", "good")
        if self.call_manager.pc is not None:
            asyncio.ensure_future(self._apply_camera())

    # ------------------------------------------------------------------
    # Buttons
    # ------------------------------------------------------------------

    def _toggle_mute(self):
        self.muted = not self.muted
        self.call_manager.set_muted(self.muted)
        self.mic_ctl.set_icon("mic", "#ffb4b4" if self.muted else "#e8f1ff",
                              off=self.muted)
        self.mic_ctl.set_off(self.muted)
        self.own_tile.muted = self.muted
        if not self.muted:
            self.own_tile.set_subtitle(status_label(self.window.my_status))

    def _toggle_deafen(self):
        self.deafened = not self.deafened
        self.call_manager.set_deafened(self.deafened)
        self.speaker_ctl.set_icon("headphones",
                                  "#ffb4b4" if self.deafened else "#e8f1ff",
                                  off=self.deafened)
        self.speaker_ctl.set_off(self.deafened)
        if self.deafened:
            self.remote_tile.set_subtitle("Deafened")
        elif self.answered:
            self.remote_tile.set_subtitle("Connected")
        else:
            self.remote_tile.set_subtitle("Ringingâ€¦")

    def _toggle_camera(self):
        if self.sharing:
            # Turning the camera on takes the video stream back from the share.
            self.set_status("Camera on â€” your screen share has stopped.", "muted")
            asyncio.ensure_future(self._switch_to_camera())
            return
        self.camera_on = not self.camera_on
        self.camera_ctl.set_icon("camera", off=not self.camera_on)
        self.camera_ctl.set_off(not self.camera_on)
        if self.call_manager.pc is not None:
            asyncio.ensure_future(self._apply_camera())

    async def _switch_to_camera(self):
        self._camera_before_share = None
        await self._stop_share(notify=False)
        self.camera_on = True
        self.camera_ctl.set_icon("camera", off=False)
        self.camera_ctl.set_off(False)
        if self.call_manager.pc is not None:
            await self._apply_camera()

    async def _apply_camera(self):
        if self.sharing:
            return
        device = self.camera_device if self.camera_on else None
        if self.camera_on and device is None:
            # Started from a voice call: no camera was picked yet, so take the
            # first one instead of falling back to "no video".
            device = self._first_camera()
            if device is None:
                self.set_status("No camera found on this PC.", "warn")
                self.camera_on = False
                self.camera_ctl.set_icon("camera", off=True)
                self.camera_ctl.set_off(True)
                return
            self.camera_device = device
            self.window.call_devices["camera"] = device
        ok = await self.call_manager.switch_camera(device, enabled=self.camera_on)
        if self._closing:
            return
        if not ok and self.call_manager.pc is not None and self.camera_on:
            self.set_status("Camera isn't part of this call.", "warn")

    def _first_camera(self):
        for label, value in self.camera_entries:
            if value is not None:
                return value
        return None

    # ------------------------------------------------------------------
    # Screen sharing
    # ------------------------------------------------------------------

    def _on_remote_volume(self, value: int):
        self.call_manager.set_playback_volume(value / 100.0)
        self.remote_tile.setToolTip(f"Your volume â€” playing them at {value}%")

    # ------------------------------------------------------------------
    # Preview squares (camera / screen share)
    # ------------------------------------------------------------------

    def _toggle_expand(self, key: str):
        """Double-click a square to fill the window; double-click again to go back."""
        self._expanded = None if self._expanded == key else key
        expanded = self._expanded is not None
        for thumb, name in ((self.remote_thumb, "remote"),
                            (self.local_thumb, "local")):
            thumb.expanded = self._expanded == name
            thumb.update()
        # Enlarged picture gets the whole window: header, preview squares and
        # the chat underneath all step aside (they come back on double-click).
        self.header_bar.setVisible(not expanded)
        self.thumbs_bar.setVisible(not expanded)
        self.fullscreenChanged.emit(expanded)
        self._refresh_stage()

    def _collapse_stage(self):
        if self._expanded is not None:
            self._toggle_expand(self._expanded)

    def _refresh_stage(self):
        if self._expanded == "remote":
            self.stage.set_video(self.remote_pixmap)
        elif self._expanded == "local":
            self.stage.set_video(self.local_pixmap)
        else:
            # Nothing expanded: the big area shows the profile.
            self.stage.set_video(None)

    @staticmethod
    def _thumb_pixmap(pixmap: QPixmap | None) -> QPixmap | None:
        if pixmap is None or pixmap.isNull():
            return None
        return pixmap.scaled(272, 164, Qt.KeepAspectRatioByExpanding,
                             Qt.SmoothTransformation)

    def _tick_previews(self):
        kind, frame = self.call_manager.local_preview()
        pixmap = None
        if frame is not None:
            img = _qimage_from_rgb(frame)
            if img is not None and not img.isNull():
                pixmap = QPixmap.fromImage(img)
        self.local_pixmap = pixmap
        self.local_thumb.set_pixmap(self._thumb_pixmap(pixmap))
        self.local_thumb.setVisible(pixmap is not None)
        self.local_thumb._label = "Your screen" if kind == "screen" else "Your camera"
        self.local_thumb.setToolTip(
            f"{self.local_thumb._label} â€” double-click to enlarge")
        if self._expanded == "local":
            if pixmap is None:
                self._toggle_expand("local")
            else:
                self.stage.set_video(self.local_pixmap)

    def _save_share_settings(self):
        share = getattr(self.window, "share_settings", None)
        if share is None:
            return
        share.update({
            "source": self.share_source,
            "source_name": self.share_source_name,
            "quality": self.share_quality,
            "fps": self.share_fps,
            "audio": self.share_audio,
        })

    def _toggle_share(self):
        if self.sharing:
            asyncio.ensure_future(self._stop_share())
        elif self.call_manager.pc is None and self.share_source:
            # Still ringing: remember it and start as soon as it connects.
            self._share_pending = True
            self.set_status(
                f"Will share {self.share_source_name or 'your screen'} when the "
                f"call connects.", "muted")
        else:
            self._ask_share_source()

    def _ask_share_source(self):
        if screencapture is None:
            self.set_status("Screen sharing is not available on this system.", "warn")
            return
        existing = getattr(self, "_share_dialog", None)
        if existing is not None:
            existing.raise_()
            existing.activateWindow()
            return
        # Non-modal: the call keeps sending voice/video while the picker is
        # open (exec() would freeze the asyncio loop until it closes).
        dlg = ScreenShareDialog(self.window, share_audio=self.share_audio)
        dlg.setModal(False)
        self._share_dialog = dlg
        dlg.finished.connect(lambda code, d=dlg: self._on_share_picked(code, d))
        dlg.show()

    def _on_share_picked(self, code: int, dlg):
        self._share_dialog = None
        source = dlg.source_id if code == QDialog.Accepted else None
        share_audio = dlg.share_audio if source else self.share_audio
        dlg.deleteLater()
        if not source:
            return
        self.share_source = source
        self.share_source_name = self._source_label(source)
        self.share_audio = share_audio
        self._save_share_settings()
        if self.call_manager.pc is None:
            self._share_pending = True
            self.set_status(
                f"Will share {self.share_source_name} when the call connects.",
                "muted")
            return
        asyncio.ensure_future(self._start_share())

    @staticmethod
    def _source_label(source_id: str) -> str:
        if not source_id or screencapture is None:
            return ""
        kind, _, _raw = str(source_id).partition(":")
        if kind == "window":
            for window in screencapture.list_windows():
                if window["id"] == source_id:
                    return window["name"]
            return "an application"
        for screen in screencapture.list_screens():
            if screen["id"] == source_id:
                return screen["name"]
        return "your screen"

    async def _start_share(self):
        if self.call_manager.pc is None:
            self._share_pending = True
            return
        if not self.share_source:
            self._ask_share_source()
            return
        self._share_pending = False
        if self.call_manager.video_mode == "camera" and self.camera_on:
            self._camera_before_share = self.camera_device
        ok = await self.call_manager.start_screen_share(
            self.share_source, quality=self.share_quality,
            fps=self.share_fps, with_audio=self.share_audio,
        )
        if self._closing:
            return
        if not ok:
            self._failure = False
            if getattr(self.call_manager, "_camera_sender", None) is None:
                self.set_status(
                    "This call has no video channel â€” the other side's app may "
                    "be out of date.", "error")
            else:
                self.set_status("Couldn't share that screen â€” try another one.",
                                "warn")
            return
        self.sharing = True
        self.camera_on = False        # the video stream is the screen now
        self.camera_ctl.set_icon("camera", off=True)
        self.camera_ctl.set_off(True)
        self.share_ctl.set_icon("monitor", "#8fe3ff")
        self._apply_share_badge()
        label = self.share_source_name or "your screen"
        extra = " with sound" if self.share_audio else ""
        self.set_status(f"Sharing {label}{extra} Â· {self.share_quality} Â· "
                        f"{self.share_fps} fps", "good")

    async def _stop_share(self, notify: bool = True):
        resume = self._camera_before_share
        self._camera_before_share = None
        await self.call_manager.stop_screen_share(
            resume_camera=bool(resume and not self._closing),
            camera_device=resume,
        )
        if self._closing:
            return
        self.sharing = False
        self.camera_on = bool(resume)
        self.camera_ctl.set_icon("camera", off=not self.camera_on)
        self.camera_ctl.set_off(not self.camera_on)
        self.share_ctl.set_icon("monitor")
        self._apply_share_badge()
        if self._expanded == "local":
            self._toggle_expand("local")
        if notify:
            self.set_status("Stopped sharing your screen", "muted")

    def _apply_share_badge(self):
        if self.sharing:
            self.own_tile.set_subtitle("Sharing screen")
        else:
            self.own_tile.set_subtitle(status_label(self.window.my_status))

    def _set_share_quality(self, quality: str):
        self.share_quality = quality
        self.call_manager.set_screen_quality(quality)
        self._save_share_settings()
        if self.sharing:
            self.set_status(f"Sharing at {quality} Â· {self.share_fps} fps", "good")

    def _set_share_fps(self, fps: int):
        self.share_fps = int(fps)
        self.call_manager.set_screen_fps(fps)
        self._save_share_settings()
        if self.sharing:
            self.set_status(f"Sharing at {self.share_quality} Â· {self.share_fps} fps",
                            "good")

    def _toggle_share_audio(self):
        self.share_audio = not self.share_audio
        self._save_share_settings()
        if not self.sharing:
            return
        ok = self.call_manager.set_share_audio(self.share_audio)
        if self.share_audio and not ok:
            self.set_status("Computer sound isn't available on this system.", "warn")
        elif self.share_audio:
            self.set_status("Computer sound is now being shared", "good")
        else:
            self.set_status("Computer sound is off", "muted")

    def _show_share_menu(self):
        menu = self.build_share_menu()
        menu.exec(self.share_ctl.corner.mapToGlobal(
            QPoint(-110, self.share_ctl.corner.height() + 2)))

    def build_share_menu(self) -> QMenu:
        menu = QMenu(self)
        heading = menu.addAction("Screen share")
        heading.setEnabled(False)
        menu.addSeparator()

        if self.sharing:
            menu.addAction("Stop sharing").triggered.connect(
                lambda: asyncio.ensure_future(self._stop_share()))
            menu.addAction("Change what you shareâ€¦").triggered.connect(
                self._ask_share_source)
        else:
            last_name = self.share_source_name or "last screen"
            start = menu.addAction(f"Share {last_name}")
            start.setEnabled(bool(self.share_source))
            start.triggered.connect(lambda: asyncio.ensure_future(self._start_share()))
            menu.addAction("Choose screen or appâ€¦").triggered.connect(
                self._ask_share_source)
        menu.addSeparator()

        quality = menu.addMenu("Quality")
        for name in ("480p", "720p", "900p", "1080p"):
            action = quality.addAction(name)
            action.setCheckable(True)
            action.setChecked(name == self.share_quality)
            action.triggered.connect(lambda _=False, n=name: self._set_share_quality(n))

        fps_menu = menu.addMenu("Frame rate")
        for value in (15, 24, 30, 45, 60):
            action = fps_menu.addAction(f"{value} fps")
            action.setCheckable(True)
            action.setChecked(value == self.share_fps)
            action.triggered.connect(lambda _=False, v=value: self._set_share_fps(v))

        sound = menu.addAction("Share computer sound")
        sound.setCheckable(True)
        sound.setChecked(self.share_audio)
        sound.triggered.connect(self._toggle_share_audio)
        return menu

    # ------------------------------------------------------------------
    # Call lifecycle
    # ------------------------------------------------------------------

    def begin_outgoing(self):
        cam = self.camera_device if self.video_call else None
        if self.video_call and cam is None:
            self.set_status("No camera found â€” starting voice only.", "warn")
        asyncio.ensure_future(self.call_manager.start_call(
            self.peer_id, mic_device=self.mic_device, camera_device=cam,
            speaker_device=self.speaker_device, with_video=self.video_call,
        ))

    def _accept_incoming(self):
        if self.incoming_offer is None:
            return
        try:
            import assets as _assets
            _assets.stop_looping()
        except Exception:
            pass
        self.accept_btn.setVisible(False)
        self.remote_tile.set_subtitle("Connectingâ€¦")
        self.set_status("Connectingâ€¦")
        asyncio.ensure_future(self._do_accept(
            self.incoming_offer,
            self.mic_device,
            self.camera_device if self.video_call else None,
            self.speaker_device,
        ))

    async def _do_accept(self, offer, mic, cam, speaker):
        try:
            await self.call_manager.handle_offer(
                self.peer_id, offer, mic_device=mic,
                camera_device=cam, speaker_device=speaker,
            )
        except calling.CallSecurityError as e:
            print(f"[calling] {e}")
            if self._closing:
                return
            self._failure = True
            reason = str(e)
            if "no signed DTLS fingerprint" in reason:
                self._end_note = "Call rejected: the other app is too old to verify calls."
            elif "could not fetch" in reason:
                self._end_note = "Call rejected: could not reach the relay to check the caller."
            else:
                self._end_note = "Call rejected: could not verify the caller's identity."
            self.set_status(self._end_note, "error")
            await self.call_manager.end_call()
        except Exception as e:
            print(f"[calling] could not answer call: {e}")
            if self._closing:
                return
            self._failure = True
            self._end_note = f"Could not answer: {e}"
            self.set_status(self._end_note, "error")
            await self.call_manager.end_call()

    def accept_answer(self, payload):
        async def _do():
            try:
                await self.call_manager.handle_answer(payload, from_user=self.peer_id)
            except calling.CallSecurityError as e:
                print(f"[calling] {e}")
                if self._closing:
                    return
                self._failure = True
                self._end_note = "Call ended: identity check failed."
                self.set_status(self._end_note, "error")
                await self.call_manager.end_call()
            except Exception as e:
                print(f"[calling] answer failed: {e}")
                if self._closing:
                    return
                self._failure = True
                self._end_note = f"Call failed: {e}"
                self.set_status(self._end_note, "error")
                await self.call_manager.end_call()
        asyncio.ensure_future(_do())

    def _on_remote_track(self, track):
        if getattr(track, "kind", "") == "video":
            self.answered = True
            self.stage.set_answered()

    def _on_link_quality(self, label):
        if not label:
            self.link_lbl.setVisible(False)
            return
        poor = label.startswith("Poor")
        colour = "#ff8080" if poor else "#f5c542"
        fill = "rgba(255, 128, 128, 30)" if poor else "rgba(245, 197, 66, 26)"
        edge = "rgba(255, 128, 128, 95)" if poor else "rgba(245, 197, 66, 90)"
        self.link_lbl.setStyleSheet(
            f"color: {colour}; font-size: 12px; font-weight: 600;"
            f" background: {fill}; border: 1px solid {edge};"
            " border-radius: 11px; padding: 3px 10px;"
        )
        self.link_lbl.setText(label)
        self.link_lbl.setVisible(True)

    def _on_video_frame(self, pil_image):
        if pil_image is None:
            # They stopped sending pictures (camera off, share stopped).
            self.remote_pixmap = None
        else:
            try:
                img = pil_image.convert("RGB")
                data = img.tobytes("raw", "RGB")
                qimg = QImage(data, img.width, img.height, img.width * 3,
                              QImage.Format_RGB888).copy()
                self.remote_pixmap = QPixmap.fromImage(qimg)
            except Exception as e:
                print(f"[calling] could not render video frame: {e}")
                return
        self.remote_thumb.set_pixmap(self._thumb_pixmap(self.remote_pixmap))
        self.remote_thumb.setVisible(self.remote_pixmap is not None)
        if self.remote_pixmap is None and self._expanded == "remote":
            # The picture we were showing full-size just went away.
            self._toggle_expand("remote")
        elif self._expanded == "remote":
            self.stage.set_video(self.remote_pixmap)

    def _stop_ring_for_window(self):
        try:
            window = self.window()
            if hasattr(window, "_stop_ring"):
                window._stop_ring()
        except Exception:
            pass

    def _on_state_change(self, state):
        if self._closing or self._ended:
            return
        if state == "connected":
            self.answered = True
            try:
                window = self.window()
                if hasattr(window, "_stop_ring"):
                    window._stop_ring()
            except Exception:
                pass
            self.stage.set_answered()
            self.accept_btn.setVisible(False)
            self.remote_tile.set_subtitle("Deafened" if self.deafened else "Connected")
            if self.call_manager._mic_track is None:
                self.own_tile.set_subtitle("No microphone")
                self.set_status("Connected â€” no microphone, so the other side can't hear you.",
                                "warn")
            elif self.camera_on and self.call_manager.video_mode != "camera":
                self.set_status("Connected â€” your camera isn't available. Another app "
                                "may be using it.", "warn")
            else:
                self.set_status("Connected", "good")
            # A share that was chosen while the call was still ringing starts
            # now that there is a connection to send it over.
            if self._share_pending:
                self._share_pending = False
                asyncio.ensure_future(self._start_share())
        elif state in ("new", "connecting"):
            self.set_status("Connectingâ€¦")
        elif state == "disconnected":
            self.set_status("Reconnectingâ€¦", "warn")
        elif state == "failed":
            self._failure = True
            try:
                self.stage.set_answered()
            except Exception:
                pass
            self.set_status(
                "Connection failed â€” a firewall or NAT may be blocking the call.",
                "error",
            )
        elif state == "timeout":
            self._failure = True
            try:
                self.stage.set_answered()
            except Exception:
                pass
            self.set_status(
                "Timed out after 20s â€” check Windows Firewall allows the app.",
                "error",
            )
        elif state == "closed":
            self.set_status("Call ended", "muted")
            try:
                self.stage.set_answered()
                self.remote_tile.set_subtitle("Call ended")
                self.accept_btn.setVisible(False)
            except Exception:
                pass

    def _on_call_ended(self):
        if self._closing:
            return
        self._ended = True
        self.accept_btn.setVisible(False)
        self.stage.set_answered()
        self.remote_tile.set_subtitle("Call ended")
        self.remote_thumb.setVisible(False)
        self.local_thumb.setVisible(False)
        if self._expanded is not None:
            self._toggle_expand(self._expanded)
        if self._end_note:
            self.set_status(self._end_note, "error")
        else:
            self.set_status("Call ended â€” press âœ• to close")
        # A finished/cancelled call should not leave the overlay blocking the
        # chat. Failures stay visible so the reason can actually be read.
        if not self._failure:
            QTimer.singleShot(2200, self._auto_close)

    def _auto_close(self):
        if not self._closing:
            self.close()

    def _tick_levels(self):
        if self._closing:
            return
        own = max(self.call_manager.mic_level(),
                  self.call_manager.screen_audio_level())
        remote = self.call_manager.remote_audio_level()
        self.own_tile.set_level(own)
        self.remote_tile.set_level(remote)
        self.stage.set_level(remote)
        self._tick_previews()

    def end_call(self):
        self._ended = True
        self.close()

    def shutdown(self):
        if self._closing:
            return
        self._closing = True
        self._level_timer.stop()
        # Detach UI callbacks first: the teardown finishes on the event loop,
        # after this widget may already be gone.
        self.call_manager.on_call_ended = None
        self.call_manager.on_state_change = None
        self.call_manager.on_video_frame = None
        self.call_manager.on_remote_track = None
        try:
            coro = self.call_manager.end_call()
        except Exception:
            coro = None
        if coro is not None:
            try:
                asyncio.ensure_future(coro)
            except Exception:
                coro.close()
        self.closed.emit()
        self.deleteLater()

    def closeEvent(self, event):
        self.shutdown()
        event.accept()

def wipe_local_account_database() -> None:
    data = Path(DATA_DIR)
    if data.exists():
        shutil.rmtree(data, ignore_errors=True)


class LoginDialog(QDialog):
    def __init__(self):
        super().__init__()
        self.setWindowTitle("SEC -- Sign In")
        self.setMinimumWidth(380)
        self.result_user_id = None
        self.result_passphrase = None
        self.result_anonymous = False
        self.result_is_signup = False
        self.result_remember = False

        layout = QVBoxLayout(self)

        title = QLabel("SEC")
        title.setStyleSheet(f"font-size: 26px; font-weight: 800; color: {ACCENT}; letter-spacing: 2px;")
        title.setAlignment(Qt.AlignCenter)
        layout.addWidget(title)

        sub = QLabel("Secure Chat")
        sub.setStyleSheet("color: #8aa4c8; font-size: 11px;")
        sub.setAlignment(Qt.AlignCenter)
        layout.addWidget(sub)

        layout.addSpacing(8)
        layout.addWidget(QLabel("Username"))
        self.user_input = QLineEdit()
        layout.addWidget(self.user_input)

        layout.addWidget(QLabel("Password"))
        self.pass_input = QLineEdit()
        self.pass_input.setEchoMode(QLineEdit.Password)
        layout.addWidget(self.pass_input)

        self.remember_check = QCheckBox("Stay signed in on this PC")
        self.remember_check.setToolTip(
            "Keeps this account unlocked until you sign out. Uses Windows' "
            "own data protection, not a stored password."
        )
        layout.addWidget(self.remember_check)

        self.anon_check = QCheckBox("Anonymous mode (temporary identity, not saved to disk)")
        self.anon_check.stateChanged.connect(self._toggle_anon)
        layout.addWidget(self.anon_check)

        recover_row = QHBoxLayout()
        recover_row.setSpacing(10)
        recover_row.addStretch()
        recover_btn = QPushButton("Use a recovery key")
        recover_btn.setFlat(True)
        recover_btn.setStyleSheet(
            f"color: {ACCENT}; font-size: 11px; background: transparent; border: none;")
        recover_btn.setCursor(Qt.PointingHandCursor)
        recover_btn.clicked.connect(self._recover_account)
        two_step_btn = QPushButton("Permanent 14-word key")
        two_step_btn.setFlat(True)
        two_step_btn.setStyleSheet(
            f"color: {ACCENT}; font-size: 11px; background: transparent; border: none;")
        two_step_btn.setCursor(Qt.PointingHandCursor)
        two_step_btn.clicked.connect(self._recover_two_step)
        recover_row.addWidget(recover_btn)
        recover_row.addWidget(two_step_btn)
        restore_file_btn = QPushButton("Restore from file")
        restore_file_btn.setFlat(True)
        restore_file_btn.setStyleSheet(
            f"color: {ACCENT}; font-size: 11px; background: transparent; border: none;")
        restore_file_btn.setCursor(Qt.PointingHandCursor)
        restore_file_btn.clicked.connect(self._restore_from_file)
        recover_row.addWidget(restore_file_btn)
        restore_db_btn = QPushButton("Restore from Dropbox")
        restore_db_btn.setFlat(True)
        restore_db_btn.setStyleSheet(
            f"color: {ACCENT}; font-size: 11px; background: transparent; border: none;")
        restore_db_btn.setCursor(Qt.PointingHandCursor)
        restore_db_btn.clicked.connect(self._restore_from_dropbox)
        recover_row.addWidget(restore_db_btn)
        recover_row.addStretch()
        layout.addLayout(recover_row)

        btn_row = QHBoxLayout()
        login_btn = QPushButton("Log In")
        login_btn.clicked.connect(self._submit_login)
        btn_row.addWidget(login_btn)

        signup_btn = QPushButton("Sign Up")
        signup_btn.setObjectName("AccentButton")
        signup_btn.clicked.connect(self._submit_signup)
        btn_row.addWidget(signup_btn)
        layout.addLayout(btn_row)

    def _restore_from_file(self):
        path, _ = QFileDialog.getOpenFileName(
            self, "Restore an SEC account", "", "JSON files (*.json);;All files (*)")
        if not path:
            return
        try:
            payload = Path(path).read_text(encoding="utf-8")
        except Exception as e:
            QMessageBox.critical(self, "Could not read that file", str(e))
            return
        password, ok = QInputDialog.getText(
            self, "Restore account", "Password for this backup:", QLineEdit.Password)
        if not ok:
            return
        from session import restore_bundle
        try:
            user_id = restore_bundle(payload, password)
        except Exception as e:
            QMessageBox.critical(self, "Could not restore", str(e))
            return
        QMessageBox.information(
            self, "Account restored",
            f"{user_id} is now on this PC. Sign in with its password.",
        )
        self.user_input.setText(user_id)
        self.pass_input.setText(password)

    def _restore_from_dropbox(self):
        from dropbox_backup import DropboxClient, TokenStore, app_key, ProfileSet, _safe
        from session import DATA_DIR, restore_bundle

        user = self.user_input.text().strip()
        if not user:
            user, ok = QInputDialog.getText(self, "Restore from Dropbox", "Username:")
            if not ok or not user.strip():
                return
            user = user.strip()

        tmp_token = Path(DATA_DIR) / "dropbox_login_token.json"
        store = TokenStore(tmp_token)
        try:
            client = DropboxClient(app_key(), store)
            if not client.linked:
                QMessageBox.information(
                    self, "Restore from Dropbox",
                    "Your browser will open so you can sign in to Dropbox.\n"
                    "Keep this window open until it finishes.")
                client.link()
            name = f"sec-account-{_safe(user)}.json"
            payload = client.download_named(name)
            if not payload:
                raise RuntimeError(
                    f"No Dropbox backup found for {user}.\n\n"
                    "Connect the same Dropbox account that backed the account up.")
            token = store.load() or {}
        except Exception as e:
            try:
                tmp_token.unlink()
            except Exception:
                pass
            QMessageBox.critical(self, "Could not restore from Dropbox", str(e))
            return

        password, ok = QInputDialog.getText(
            self, "Restore from Dropbox",
            f"Password for {user}'s backup:", QLineEdit.Password)
        if not ok or not password:
            try:
                tmp_token.unlink()
            except Exception:
                pass
            return
        try:
            user_id = restore_bundle(payload, password)
        except Exception as e:
            try:
                tmp_token.unlink()
            except Exception:
                pass
            QMessageBox.critical(self, "Could not restore", str(e))
            return

        try:
            safe = _safe(user_id)
            TokenStore(Path(DATA_DIR) / f"{safe}_dropbox_token__Default.json").save(token)
            profiles = ProfileSet(Path(DATA_DIR) / f"{safe}_backup.json")
            current = profiles.current
            current.provider = "dropbox"
            current.enabled = True
            current.first_run_done = True
            current.google_email = token.get("email", "") or ""
            profiles.active = current.name
            profiles.save()
        except Exception as e:
            print(f"[restore] could not set up Dropbox backup: {e}")
        try:
            tmp_token.unlink()
        except Exception:
            pass
        QMessageBox.information(
            self, "Account restored",
            f"{user_id} is now on this PC, and Dropbox sync is connected.\n"
            "Sign in with its password.",
        )
        self.user_input.setText(user_id)
        self.pass_input.setText(password)

    def _recover_two_step(self):
        user, ok = QInputDialog.getText(self, "14-word key", "Username:")
        if not ok or not user.strip():
            return
        phrase, ok = QInputDialog.getText(
            self, "14-word key", "Enter your fourteen permanent words:")
        if not ok or not phrase.strip():
            return
        password, ok = QInputDialog.getText(
            self, "New password", "Choose a new password:", QLineEdit.Password)
        if not ok or not password:
            return
        from session import recover_with_two_step
        try:
            asyncio.run(recover_with_two_step(user.strip(), phrase, password))
        except Exception as e:
            QMessageBox.critical(self, "Could not reset", str(e))
            return
        QMessageBox.information(
            self, "Password reset",
            "Your password has been changed. Sign in with the new one.",
        )
        self.user_input.setText(user.strip())
        self.pass_input.setText(password)

    def _recover_account(self):
        user, ok = QInputDialog.getText(
            self, "Recovery key", "Username:")
        if not ok or not user.strip():
            return
        phrase, ok = QInputDialog.getText(
            self, "Recovery key",
            "Enter the twelve words you saved at sign-up:")
        if not ok or not phrase.strip():
            return
        password, ok = QInputDialog.getText(
            self, "New password", "Choose a new password:", QLineEdit.Password)
        if not ok or not password:
            return
        from session import recover_account as _recover
        try:
            _recover(user.strip(), phrase, password)
        except Exception as e:
            QMessageBox.critical(self, "Could not reset", str(e))
            return
        QMessageBox.information(
            self, "Password reset",
            "Your password has been changed. Sign in with the new one.",
        )
        self.user_input.setText(user.strip())
        self.pass_input.setText(password)

    def _toggle_anon(self, state):
        anon = bool(state)
        self.pass_input.setEnabled(not anon)
        if anon:
            self.user_input.setText("anon_" + uuid_lib.uuid4().hex[:8])

    def _validate_common(self) -> bool:
        if not self.user_input.text().strip():
            QMessageBox.warning(self, "Missing info", "Enter a user ID.")
            return False
        if not self.anon_check.isChecked() and not self.pass_input.text():
            QMessageBox.warning(self, "Missing info", "Enter a vault passphrase.")
            return False
        return True

    def _submit_login(self):
        if not self._validate_common():
            return
        user_id = self.user_input.text().strip()
        is_anon = self.anon_check.isChecked()
        if not is_anon:
            probe = GuiSession(user_id, is_anonymous=False)
            if not probe.vault.exists():
                answer = QMessageBox.question(
                    self, "No account on this PC",
                    f'"{user_id}" is not saved on this PC yet.\n\n'
                    "Restore it from a backup file exported by SEC?",
                    QMessageBox.Yes | QMessageBox.No, QMessageBox.Yes,
                )
                if answer == QMessageBox.Yes:
                    self._restore_from_file()
                return
        self.result_user_id = user_id
        self.result_passphrase = self.pass_input.text()
        self.result_anonymous = is_anon
        self.result_is_signup = False
        self.accept()

    def _submit_signup(self):
        if not self._validate_common():
            return
        user_id = self.user_input.text().strip()
        is_anon = self.anon_check.isChecked()
        if not is_anon:
            probe = GuiSession(user_id, is_anonymous=False)
            if probe.vault.exists():
                QMessageBox.warning(
                    self, "Account already exists",
                    f'A local account for "{user_id}" already exists.\nUse Log In instead.',
                )
                return
        self.result_user_id = user_id
        self.result_passphrase = self.pass_input.text()
        self.result_anonymous = is_anon
        self.result_is_signup = True
        self.result_remember = bool(self.remember_check.isChecked()) and not is_anon
        self.accept()


class MainWindow(QMainWindow):
    def __init__(self, session: GuiSession):
        super().__init__()
        self.session = session
        self.setWindowTitle(f"SEC -- {session.user_id}")
        self.resize(1100, 680)

        self._ring = None
        self._tray = None
        QTimer.singleShot(900, self._maybe_offer_reset)
        if QSystemTrayIcon.isSystemTrayAvailable():
            icon_path = Path(__file__).parent / "logo.ico"
            tray_icon = QIcon(str(icon_path)) if icon_path.exists() else self.windowIcon()
            self._tray = QSystemTrayIcon(tray_icon, self)
            self._tray.setToolTip("SEC")
            self._tray.show()

        self.active_peer = None
        self.contacts = {}
        self.friend_requests_in = []
        self.friend_requests_out = []
        self.chat_history = {}
        self.my_avatar_id = "default"
        self.my_status = "online"
        self.call_overlay = None
        self.call_devices = {"mic": None, "speaker": None, "camera": None}
        # Remembered across calls: what to share, at what quality / fps.
        self.share_settings = {"source": None, "source_name": "", "quality": "720p",
                               "fps": 24, "audio": False}
        self._notice_timer = QTimer(self)
        self._notice_timer.setSingleShot(True)
        self._notice_timer.timeout.connect(self._hide_live_notice)

        # Decrypt the local history before the UI is built so the first
        # contact you open already shows past messages.
        self._load_local_history()

        self.backup = BackupManager(
            session.message_store, DATA_DIR, session.user_id, session.device_id,
            parent=self,
        )
        self.backup.history_imported.connect(self._on_history_imported)
        self.backup.status_changed.connect(self._on_backup_status)
        try:
            from lan_sync import LanSync
            if session.private_keys:
                self.lan_sync = LanSync(
                    session.user_id,
                    session.device_id or "pc",
                    session.private_keys["identity_x25519_private"],
                    get_blob=lambda: self.backup.store.export_envelope() or "",
                    merge_blob=self._merge_lan_blob,
                    log=lambda message: print(f"[lan] {message}"),
                )
                self.backup.lan = self.lan_sync
        except Exception as exc:
            print(f"[lan] could not initialise LAN sync: {exc}")

        self._build_ui()
        self._wire_session_hooks()

        # Camera discovery opens each device and takes a moment, so it runs
        # once here on a worker thread rather than when a call starts or a
        # device menu is opened.
        QTimer.singleShot(400, lambda: threading.Thread(
            target=lambda: _safe_list("refresh_camera_devices"), daemon=True).start())

        # Friends' profiles and avatar versions are re-checked on launch and
        # every 10 seconds; a picture is only downloaded when its version
        # actually changed (friends only).
        self._avatar_asked = {}
        self._profile_timer = QTimer(self)
        self._profile_timer.setInterval(10_000)
        self._profile_timer.timeout.connect(self._sync_profiles)
        self._profile_timer.start()

        asyncio.ensure_future(self.session.list_contacts())

        # Pull down anything this account backed up from another PC, then
        # start the periodic upload timer.
        asyncio.ensure_future(self.backup.startup())

        # One-time, completely skippable offer.  Local save already works, so
        # "just this PC" is a valid answer and nothing is lost.
        QTimer.singleShot(900, self._maybe_first_run_backup)

    # ------------------------------------------------------------------
    # First-run backup offer
    # ------------------------------------------------------------------

    def _maybe_first_run_backup(self):
        b = self.backup
        if b.config.first_run_done or not self.session.message_store.enabled:
            return
        if b.config.enabled and b.linked:
            b.config.first_run_done = True
            b.save_config()
            return

        box = QMessageBox(self)
        box.setWindowTitle("Keep your messages safe")
        box.setIcon(QMessageBox.Information)
        box.setText("Your messages are now saved on this PC, encrypted with "
                    "your passphrase.")
        box.setInformativeText(
            "Want a spare copy in case this PC is lost or breaks?\n\n"
            "Back it up to your own Dropbox (encrypted, only ciphertext reaches "
            "Dropbox), save it to file, or pick a folder such as OneDrive, "
            "Dropbox or a USB stick. We never get a copy and cannot read it."
        )
        dropbox_btn = box.addButton("Back up to Dropbox", QMessageBox.AcceptRole)
        folder_btn = box.addButton("Back up to a folder", QMessageBox.AcceptRole)
        file_btn = box.addButton("Save a copy to file", QMessageBox.AcceptRole)
        local_btn = box.addButton("Just this PC", QMessageBox.AcceptRole)
        box.addButton("Ask me later", QMessageBox.RejectRole)
        box.setDefaultButton(dropbox_btn)
        box.exec()

        clicked = box.clickedButton()
        if clicked not in (dropbox_btn, folder_btn, file_btn, local_btn):
            return  # "ask me later": record nothing, offer again next launch

        b.config.first_run_done = True
        b.save_config()

        if clicked is dropbox_btn:
            self._open_settings(start="dropbox")
            panel = getattr(self, "_settings_panel", None)
            if panel is not None and not self.backup.linked:
                panel._link()
        elif clicked is folder_btn:
            self._open_settings(start="folder")
        elif clicked is file_btn:
            self._export_file()

    # ------------------------------------------------------------------
    # Message history
    # ------------------------------------------------------------------

    def _load_local_history(self):
        store = self.session.message_store
        if not store.enabled:
            return
        try:
            store.load()
        except MessageStoreError as e:
            print(f"[history] {e}")
            # Don't let the next message silently overwrite a file we failed
            # to read -- keep it for forensics/user recovery.
            try:
                if store.path.exists():
                    bad = store.path.with_suffix(store.path.suffix + f".bad-{int(time.time())}")
                    os.replace(store.path, bad)
                    print(f"[history] unreadable file kept at {bad}")
            except Exception as move_err:
                print(f"[history] could not move unreadable file aside: {move_err}")
            QMessageBox.warning(
                self, "Message history",
                f"Saved messages could not be opened, so this session starts with "
                f"an empty history.\n\n{e}\n\nThe old file was kept, not deleted.",
            )
            return
        self.chat_history = store.by_peer()

    def _on_history_imported(self, added: int):
        self.chat_history = self.session.message_store.by_peer()
        self._rebuild_message_view()
        print(f"[history] imported {added} message(s)")

    def _merge_lan_blob(self, blob: str) -> int:
        added = self.session.message_store.merge_envelope(blob)
        if added > 0:
            self.backup.history_imported.emit(added)
            # Push the union to Dropbox shortly so offline devices get it too.
            self.backup.request_sync(delay=0.8)
            return added
        return max(0, added)

    def _on_backup_status(self, text: str):
        self.statusBar().showMessage(text, 6000)

    def closeEvent(self, event):
        self.backup.shutdown()
        if self.call_overlay is not None:
            self.call_overlay.shutdown()
            self.call_overlay = None
        super().closeEvent(event)

    def _build_ui(self):
        central = QWidget()
        self.setCentralWidget(central)
        outer = QVBoxLayout(central)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)

        self.live_notice = QLabel("")
        self.live_notice.setObjectName("LiveNotice")
        self.live_notice.setAlignment(Qt.AlignCenter)
        self.live_notice.setWordWrap(True)
        self.live_notice.setVisible(False)
        outer.addWidget(self.live_notice)

        root = QHBoxLayout()
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)
        outer.addLayout(root, stretch=1)

        # --- Sidebar ---
        sidebar = QWidget()
        sidebar.setObjectName("Sidebar")
        sidebar.setFixedWidth(300)
        sb_layout = QVBoxLayout(sidebar)

        profile_row = QHBoxLayout()
        self.my_avatar_lbl = avatar_widget(
            self.session.user_id, size=44,
            picture_path=self.session.my_avatar_path(),
        )
        profile_row.addWidget(self.my_avatar_lbl)
        name_col = QVBoxLayout()
        name_row = QHBoxLayout()
        self.my_name_lbl = QLabel(self.session.user_id)
        self.my_name_lbl.setStyleSheet(
            "font-size: 16px; font-weight: 700; color: #e8f1ff;"
        )
        name_row.addWidget(self.my_name_lbl)
        name_row.addStretch()
        name_col.addLayout(name_row)
        self.my_status_lbl = QLabel("")
        self.my_status_lbl.setStyleSheet("font-size: 11px;")
        name_col.addWidget(self.my_status_lbl)
        profile_row.addLayout(name_col)
        profile_row.addStretch()
        settings_btn = QPushButton()
        settings_btn.setIcon(glyph_icon("settings", "#eaf2ff", size=40))
        settings_btn.setObjectName("IconButton")
        settings_btn.clicked.connect(self._open_settings)
        profile_row.addWidget(settings_btn)
        sb_layout.addLayout(profile_row)
        self._refresh_my_status()

        self.search_input = QLineEdit()
        self.search_input.setPlaceholderText("Search people...")
        self.search_input.textChanged.connect(self._on_search_text_changed)
        sb_layout.addWidget(self.search_input)

        self.search_results_list = QListWidget()
        self.search_results_list.setTextElideMode(Qt.ElideNone)
        self.search_results_list.setWordWrap(True)
        self.search_results_list.setMaximumHeight(120)
        self.search_results_list.setVisible(False)
        self.search_results_list.itemClicked.connect(self._on_search_result_clicked)
        sb_layout.addWidget(self.search_results_list)

        self.requests_list = QListWidget()
        self.requests_list.setTextElideMode(Qt.ElideRight)
        self.requests_list.setMaximumHeight(110)
        self.requests_list.setVisible(False)
        self.requests_list.itemClicked.connect(self._on_request_clicked)
        self.requests_list.setContextMenuPolicy(Qt.CustomContextMenu)
        self.requests_list.customContextMenuRequested.connect(self._requests_context_menu)
        sb_layout.addWidget(self.requests_list)

        friends_header = QHBoxLayout()
        friends_header.addWidget(self._section_label("FRIENDS"))
        friends_header.addStretch()
        add_friend_btn = QPushButton("+ Add")
        add_friend_btn.setToolTip("Search for someone and add them")
        add_friend_btn.clicked.connect(self._focus_add_friend)
        friends_header.addWidget(add_friend_btn)
        sb_layout.addLayout(friends_header)
        self.friends_list = QListWidget()
        self.friends_list.setTextElideMode(Qt.ElideRight)
        self.friends_list.setWordWrap(False)
        self.friends_list.setIconSize(QSize(40, 40))
        self.friends_list.setSpacing(3)
        self.friends_list.itemClicked.connect(self._on_friend_clicked)
        self.friends_list.setContextMenuPolicy(Qt.CustomContextMenu)
        self.friends_list.customContextMenuRequested.connect(self._friends_context_menu)
        sb_layout.addWidget(self.friends_list, stretch=1)

        root.addWidget(sidebar)

        # --- Chat panel ---
        chat_panel = QWidget()
        chat_panel.setObjectName("ChatPanel")
        self.chat_panel = chat_panel
        cp_layout = QVBoxLayout(chat_panel)
        cp_layout.setContentsMargins(0, 0, 0, 0)
        cp_layout.setSpacing(0)

        header = QWidget()
        header.setObjectName("ChatHeader")
        header.setFixedHeight(56)
        h_layout = QHBoxLayout(header)
        self.peer_avatar_lbl = QLabel()
        self.peer_avatar_lbl.setFixedSize(44, 44)
        self.peer_avatar_lbl.setVisible(False)
        h_layout.addWidget(self.peer_avatar_lbl)
        name_col2 = QVBoxLayout()
        self.peer_name_lbl = QLabel("Select a contact")
        self.peer_name_lbl.setObjectName("PeerName")
        self.peer_name_lbl.setStyleSheet(
            "font-size: 20px; font-weight: 700; color: #e8f1ff;"
        )
        self.peer_sub_lbl = QLabel("")
        self.peer_sub_lbl.setObjectName("PeerSub")
        self.peer_sub_lbl.setStyleSheet("font-size: 12px;")
        name_col2.addWidget(self.peer_name_lbl)
        name_col2.addWidget(self.peer_sub_lbl)
        h_layout.addLayout(name_col2)
        h_layout.addStretch()

        voice_btn = QPushButton()
        voice_btn.setIcon(glyph_icon("phone", "#eaf2ff", size=40))
        voice_btn.setObjectName("IconButton")
        voice_btn.setToolTip("Voice call")
        voice_btn.clicked.connect(lambda: self._open_call(video=False))
        h_layout.addWidget(voice_btn)

        video_btn = QPushButton()
        video_btn.setIcon(glyph_icon("camera", "#e8f1ff", size=40))
        video_btn.setObjectName("IconButton")
        video_btn.setToolTip("Video call")
        video_btn.clicked.connect(lambda: self._open_call(video=True))
        h_layout.addWidget(video_btn)
        cp_layout.addWidget(header)

        # The call view lives *above* the chat (Discord-style) instead of
        # covering the messages, so you can read and type during a call.
        self.call_host = QWidget()
        self.call_host.setObjectName("CallHost")
        self.call_host_layout = QVBoxLayout(self.call_host)
        self.call_host_layout.setContentsMargins(0, 0, 0, 0)
        self.call_host_layout.setSpacing(0)
        self.call_host.setVisible(False)
        cp_layout.addWidget(self.call_host)

        self.messages_scroll = QScrollArea()
        self.messages_scroll.setWidgetResizable(True)
        self.messages_container = QWidget()
        self.messages_layout = QVBoxLayout(self.messages_container)
        self.messages_layout.addStretch()
        self.messages_scroll.setWidget(self.messages_container)
        cp_layout.addWidget(self.messages_scroll, stretch=1)

        composer = QHBoxLayout()
        self.composer_input = QLineEdit()
        self.composer_input.setPlaceholderText("Message...")
        self.composer_input.setEnabled(False)
        self.composer_input.returnPressed.connect(self._send_message)
        composer.addWidget(self.composer_input)


        for reaction_text in ("\U0001F44D", "\u2764\uFE0F", "\U0001F602"):
            btn = QPushButton(reaction_text)
            btn.setObjectName("ReactionButton")
            btn.setFixedSize(40, 36)
            btn.setToolTip("Send a quick reaction")
            btn.clicked.connect(lambda _, e=reaction_text: self._send_quick_reaction(e))
            composer.addWidget(btn)

        send_btn = QPushButton("Send")
        send_btn.setObjectName("AccentButton")
        send_btn.setIcon(glyph_icon("send", "#06101c", size=32))
        send_btn.clicked.connect(self._send_message)
        composer.addWidget(send_btn)
        cp_layout.addLayout(composer)

        self.content_stack = QStackedWidget()
        self.content_stack.addWidget(chat_panel)
        root.addWidget(self.content_stack, stretch=1)


    def _section_label(self, text):
        lbl = QLabel(text)
        lbl.setObjectName("SectionLabel")
        return lbl

    def _show_live_notice(self, text: str, duration_sec: int = 10, kind: str = "info"):
        style = NOTICE_STYLES.get(kind, NOTICE_STYLES["info"])
        self.live_notice.setStyleSheet(
            f"QLabel#LiveNotice {{ {style} padding: 10px 14px; font-size: 13px; }}"
        )
        self.live_notice.setText(text)
        self.live_notice.setVisible(True)
        self._notice_timer.stop()
        self._notice_timer.start(max(3, duration_sec) * 1000)

    def _hide_live_notice(self):
        self.live_notice.setVisible(False)
        self.live_notice.setText("")

    def _wire_session_hooks(self):
        s = self.session
        s.on_message = self._handle_incoming_message
        s.on_session_established = lambda peer: self._add_system_note(peer, f"Session established with {peer}")
        s.on_presence = self._handle_presence
        s.on_search_results = self._handle_search_results
        s.on_contacts_list = self._handle_contacts_list
        s.on_contact_added = self._handle_contact_added
        s.on_contact_removed = self._handle_contact_removed
        s.on_friend_requests = self._handle_friend_requests
        s.on_friend_event = self._handle_friend_event
        s.on_blocked = self._handle_blocked
        s.on_unblocked = lambda uid: None
        s.on_rtc_signal = self._handle_rtc_signal
        s.on_error = self._handle_session_error
        s.on_avatar = self._handle_avatar
        if hasattr(s, "on_live_notice"):
            s.on_live_notice = self._on_live_notice

    def _on_live_notice(self, message: str, duration_sec: int, kind: str = "info"):
        self._show_live_notice(message, duration_sec, kind)

    def _handle_session_error(self, reason: str):
        """Non-blocking while a call is up, so a modal box can't starve media."""
        if reason == "account_exists":
            reason = "That username already belongs to an account. Sign in instead."
        if self.call_overlay is not None:
            self.call_overlay.set_status(reason, "error")
            self.statusBar().showMessage(reason, 8000)
        else:
            QMessageBox.warning(self, "Error", reason)

    def _on_search_text_changed(self, text):
        if len(text) >= 2:
            asyncio.ensure_future(self.session.search_users(text))
        else:
            self.search_results_list.setVisible(False)

    def _handle_search_results(self, results):
        self.search_results_list.clear()
        self.search_results_list.setVisible(bool(results))
        labels = {
            "friends": "friend - open chat",
            "outgoing": "request sent",
            "incoming": "accept friend request",
            "none": "add friend",
        }
        for r in results:
            uid = r["id"]
            relation = r.get("relation") or "none"
            item = QListWidgetItem(f"{uid}   —   {labels.get(relation, 'add friend')}")
            item.setData(Qt.UserRole, uid)
            item.setData(Qt.UserRole + 1, relation)
            if relation == "friends":
                pm = picture_pixmap(self._peer_picture(uid), 28)
                if pm is None:
                    pm = plain_avatar_pixmap(uid, r.get("avatar_id", "default"), None, 28)
                item.setIcon(QIcon(pm))
            else:
                # Not friends yet: grey card, no photo is fetched or shown.
                item.setIcon(QIcon(plain_avatar_pixmap("?", "default", None, 28)))
                item.setForeground(QColor("#7d8ca3"))
            self.search_results_list.addItem(item)

    def _on_search_result_clicked(self, item):
        contact_id = item.data(Qt.UserRole)
        relation = item.data(Qt.UserRole + 1) or "none"
        if relation == "friends":
            self._select_peer(contact_id)
        elif relation == "incoming":
            asyncio.ensure_future(self.session.accept_friend_request(contact_id))
        elif relation == "outgoing":
            QMessageBox.information(
                self, "Friend request",
                f"Waiting for {contact_id} to accept your friend request.")
        else:
            asyncio.ensure_future(self.session.add_contact(contact_id))
        self.search_input.clear()
        self.search_results_list.setVisible(False)

    def _handle_friend_requests(self, incoming, outgoing):
        self.friend_requests_in = list(incoming or [])
        self.friend_requests_out = list(outgoing or [])
        self._refresh_requests_list()

    def _refresh_requests_list(self):
        requests = getattr(self, "requests_list", None)
        if requests is None:
            return
        requests.clear()
        for uid in self.friend_requests_in:
            item = QListWidgetItem(f"{uid}  —  accept friend request")
            item.setData(Qt.UserRole, "in")
            item.setData(Qt.UserRole + 1, uid)
            item.setIcon(QIcon(plain_avatar_pixmap(uid, "default", None, 28)))
            requests.addItem(item)
        for uid in self.friend_requests_out:
            item = QListWidgetItem(f"{uid}  —  request sent")
            item.setData(Qt.UserRole, "out")
            item.setData(Qt.UserRole + 1, uid)
            item.setIcon(QIcon(plain_avatar_pixmap(uid, "default", None, 28)))
            item.setForeground(QColor("#7d8ca3"))
            requests.addItem(item)
        requests.setVisible(bool(self.friend_requests_in or self.friend_requests_out))

    def _on_request_clicked(self, item):
        kind = item.data(Qt.UserRole)
        uid = item.data(Qt.UserRole + 1)
        if kind == "in":
            asyncio.ensure_future(self.session.accept_friend_request(uid))
        else:
            QMessageBox.information(
                self, "Friend request",
                f"Waiting for {uid} to accept your friend request.")

    def _requests_context_menu(self, pos):
        item = self.requests_list.itemAt(pos)
        if item is None or item.data(Qt.UserRole) != "in":
            return
        uid = item.data(Qt.UserRole + 1)
        menu = QMenu(self)
        decline = menu.addAction("Decline request")
        if menu.exec(self.requests_list.mapToGlobal(pos)) == decline:
            asyncio.ensure_future(self.session.decline_friend_request(uid))

    def _handle_friend_event(self, kind, target=""):
        if kind == "request":
            play_sound("message_received")
            self._notify("Friend request", f"{target} wants to be friends")
            self.statusBar().showMessage(f"Friend request from {target}", 6000)
        elif kind == "accepted":
            self.statusBar().showMessage(f"{target} accepted your friend request", 6000)
        elif kind == "declined":
            self.statusBar().showMessage(f"{target} declined your friend request", 6000)
        asyncio.ensure_future(self.session.list_contacts())

    def _handle_contact_added(self, contact, status):
        self.contacts[contact["id"]] = {
            "bio": "",
            "avatar_id": contact.get("avatar_id", "default"),
            "avatar_version": int(contact.get("avatar_version") or 0),
            "status": status if isinstance(status, str) else "offline",
        }
        self._refresh_friends_list()
        self._request_missing_avatars()

    def _handle_contact_removed(self, peer_id):
        if peer_id in self.contacts:
            del self.contacts[peer_id]
            self._refresh_friends_list()
        if self.active_peer == peer_id:
            self.active_peer = None
            self.peer_name_lbl.setText("Select a contact")
            self.peer_sub_lbl.setText("")
            self.peer_avatar_lbl.clear()
            self.peer_avatar_lbl.setVisible(False)
            self.composer_input.setEnabled(False)
            self._clear_messages_layout()

    # ------------------------------------------------------------------
    # Profile / presence sync
    # ------------------------------------------------------------------

    def _sync_profiles(self):
        relay = getattr(self.session, "relay", None)
        if relay is None:
            return
        asyncio.ensure_future(self.session.list_contacts())
        self._request_missing_avatars()

    def _request_missing_avatars(self, force: bool = False):
        """Ask for a friend's picture only when the server version differs
        from what we already have (or the picture is missing)."""
        import time as _time
        now = _time.monotonic()
        asked = getattr(self, "_avatar_asked", None)
        if asked is None:
            asked = self._avatar_asked = {}
        store = self.session.avatar_store
        for peer_id, info in list(self.contacts.items()):
            version = int(info.get("avatar_version") or 0)
            if version <= 0:
                continue
            entry = store.peer(peer_id)
            if (entry and int(entry.get("version") or 0) == version
                    and self._peer_picture(peer_id)):
                continue
            if not force and now - asked.get(peer_id, 0.0) < 10:
                continue
            asked[peer_id] = now
            asyncio.ensure_future(self.session.request_avatar(peer_id))

    def changeEvent(self, event):
        super().changeEvent(event)
        if event.type() == QEvent.WindowActivate and getattr(self, "contacts", None):
            self._sync_profiles()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        # Keep the call strip in proportion with the window.
        if self.call_overlay is not None and getattr(self, "call_host", None) is not None:
            if getattr(self, "_call_fullscreen", False):
                return   # enlarged feed owns the window; the layout handles it
            height = max(330, min(560, int(self.height() * 0.56)))
            if self.call_host.height() != height:
                self.call_host.setFixedHeight(height)

    def _handle_blocked(self, peer_id):
        self._handle_contact_removed(peer_id)

    def _handle_contacts_list(self, contacts):
        # contacts_list is the authoritative accepted-friend list, including
        # the valid empty case (all friends removed while offline).
        fresh = {}
        for c in contacts:
            uid = c.get("id")
            if not uid:
                continue
            previous = self.contacts.get(uid, {}).get("status")
            status = c.get("status")
            if not status:
                if c.get("online"):
                    status = previous if previous in ("away", "dnd") else "online"
                else:
                    status = "offline"
            fresh[uid] = {
                "bio": "",
                "avatar_id": c.get("avatar_id", "default"),
                "avatar_version": int(c.get("avatar_version") or 0),
                "status": status,
            }
        self.contacts = fresh
        self._refresh_friends_list()
        if self.active_peer and self.active_peer not in self.contacts:
            self._handle_contact_removed(self.active_peer)
        self._request_missing_avatars()

    def _refresh_friends_list(self):
        # Rebuilding the list on every presence/sync tick used to clear the
        # highlight; keep the active friend selected.
        self.friends_list.blockSignals(True)
        self.friends_list.clear()
        own = (self.session.user_id or "").lower()
        for user_id, info in sorted(self.contacts.items(), key=lambda kv: kv[0].lower()):
            if user_id.lower() == own:
                continue
            status = info.get("status", "offline")
            item = QListWidgetItem(user_id)
            item.setData(Qt.UserRole, user_id)
            item.setIcon(contact_icon(
                user_id, info.get("avatar_id", "default"),
                self._peer_picture(user_id), status, size=40,
            ))
            font = QFont("Carlito")
            font.setPixelSize(14)
            font.setBold(True)
            item.setFont(font)
            item.setSizeHint(QSize(0, 48))
            item.setToolTip(f"{user_id} - {status_label(status)}")
            self.friends_list.addItem(item)
            if user_id == self.active_peer:
                self.friends_list.setCurrentItem(item)
        self.friends_list.blockSignals(False)

    def _focus_add_friend(self):
        self.search_input.setFocus()
        self.search_input.setPlaceholderText("Type a username to add...")
        self.search_input.selectAll()

    def _friends_context_menu(self, pos):
        item = self.friends_list.itemAt(pos)
        if item is None:
            return
        peer_id = item.data(Qt.UserRole)
        menu = QMenu(self)
        remove_action = menu.addAction("Remove friend")
        block_action = menu.addAction("Block")
        chosen = menu.exec(self.friends_list.mapToGlobal(pos))
        if chosen == remove_action:
            self._remove_friend(peer_id)
        elif chosen == block_action:
            self._block_friend(peer_id)

    def _remove_friend(self, peer_id):
        answer = QMessageBox.question(
            self, "Remove friend",
            f"Remove {peer_id} from your friends?\n\n"
            "They stay in your message history, but disappear from the list "
            "until you add them again.",
            QMessageBox.Yes | QMessageBox.No, QMessageBox.No,
        )
        if answer == QMessageBox.Yes:
            asyncio.ensure_future(self.session.remove_contact(peer_id))

    def _block_friend(self, peer_id):
        answer = QMessageBox.warning(
            self, "Block",
            f"Block {peer_id}?\n\nThey'll be removed from your friends, their "
            "messages won't reach you, and neither of you can re-add the other "
            "until you unblock them.",
            QMessageBox.Yes | QMessageBox.No, QMessageBox.No,
        )
        if answer == QMessageBox.Yes:
            asyncio.ensure_future(self.session.block_user(peer_id))

    def _handle_presence(self, user_id, status):
        if user_id in self.contacts:
            self.contacts[user_id]["status"] = status
            self._refresh_friends_list()
            if self.active_peer == user_id:
                self._update_peer_header()

    def _refresh_my_status(self):
        status = getattr(self, "my_status", "online")
        self.my_status_lbl.setText(
            f'<span style="color:{status_color(status)};">&#9679;</span> {status_label(status)}'
        )
        if status == "invisible":
            self.my_status_lbl.setToolTip("Contacts see you as offline")
        else:
            self.my_status_lbl.setToolTip("")

    def _on_friend_clicked(self, item):
        self._select_peer(item.data(Qt.UserRole))

    def _select_peer(self, peer_id):
        self.active_peer = peer_id
        self._update_peer_header()
        self.composer_input.setEnabled(True)
        self._rebuild_message_view()
        # Pick up a picture we don't have yet (or that arrived while we were
        # offline) as soon as the chat is opened.
        self._request_missing_avatars()

    def _update_peer_header(self):
        info = self.contacts.get(self.active_peer, {})
        status = info.get("status", "offline")
        self.peer_name_lbl.setText(self.active_peer or "Select a contact")
        if self.active_peer:
            self.peer_sub_lbl.setText(
                f'<span style="color:{status_color(status)};">&#9679;</span> '
                f'{status_label(status)}'
            )
        else:
            self.peer_sub_lbl.setText("")
        pm = picture_pixmap(self._peer_picture(self.active_peer), 44)
        if pm is not None:
            self.peer_avatar_lbl.setPixmap(pm)
            self.peer_avatar_lbl.setStyleSheet("background: transparent;")
            self.peer_avatar_lbl.setVisible(True)
        elif self.active_peer:
            self.peer_avatar_lbl.setPixmap(plain_avatar_pixmap(
                self.active_peer, info.get("avatar_id", "default"), None, 44))
            self.peer_avatar_lbl.setStyleSheet("background: transparent;")
            self.peer_avatar_lbl.setVisible(True)
        else:
            self.peer_avatar_lbl.clear()
            self.peer_avatar_lbl.setVisible(False)

    def _clear_messages_layout(self):
        while self.messages_layout.count() > 1:
            item = self.messages_layout.takeAt(0)
            if item.widget():
                item.widget().deleteLater()

    def _rebuild_message_view(self):
        self._clear_messages_layout()
        picture = self._peer_picture(self.active_peer)
        for sender, text, mine in self.chat_history.get(self.active_peer, []):
            self.messages_layout.insertWidget(
                self.messages_layout.count() - 1,
                MessageBubble(sender, text, mine, picture_path=picture),
            )

    def _peer_picture(self, peer_id) -> str | None:
        # Pictures are shown only for accepted friends and for yourself.
        own = getattr(self.session, "user_id", None)
        if peer_id != own and not self._is_friend(peer_id):
            return None
        try:
            path = self.session.avatar_store.picture_path(peer_id)
        except Exception:
            return None
        return str(path) if path else None

    def _handle_avatar(self, user_id, path):
        own = getattr(self.session, "user_id", None)
        if user_id != own and not self._is_friend(user_id):
            return
        if user_id == self.session.user_id:
            apply_avatar(self.my_avatar_lbl, self.session.user_id, size=44, picture_path=path)
            try:
                self.backup.request_sync()
            except Exception:
                pass
        if user_id == self.active_peer:
            self._update_peer_header()
            self._rebuild_message_view()
        if self.call_overlay is not None and user_id == self.call_overlay.peer_id:
            self.call_overlay.refresh_remote_avatar()
        self._refresh_friends_list()

    def _add_system_note(self, peer_id, text):
        self.chat_history.setdefault(peer_id, [])
        if peer_id == self.active_peer:
            self.messages_layout.insertWidget(
                self.messages_layout.count() - 1, SystemNote(text)
            )

    NOT_FRIEND_MSG = ("Oh! Looks Like This User Hasnt Accepted Your Friend Request! "
                      "Wait Until The Persons Profile Isnt Grayed Out")

    def _is_friend(self, peer_id) -> bool:
        return bool(peer_id) and peer_id in self.contacts

    def _refuse_not_friend(self, peer_id) -> bool:
        if self._is_friend(peer_id):
            return False
        note = self.NOT_FRIEND_MSG
        if peer_id:
            self.chat_history.setdefault(peer_id, [])
            self._add_system_note(peer_id, note)
        if self.active_peer == peer_id:
            self.messages_scroll.verticalScrollBar().setValue(
                self.messages_scroll.verticalScrollBar().maximum())
        QMessageBox.information(self, "Not friends yet", note)
        return True

    def _send_message(self):
        text = self.composer_input.text().strip()
        if not text or not self.active_peer:
            return
        if self._refuse_not_friend(self.active_peer):
            return
        self.composer_input.clear()
        asyncio.ensure_future(self._send_async(self.active_peer, text))

    def _send_quick_reaction(self, emoji):
        if self.active_peer:
            asyncio.ensure_future(self._send_async(self.active_peer, emoji))

    async def _send_async(self, peer_id, text):
        try:
            await self.session.send_to_peer(peer_id, text)
        except Exception as e:
            QMessageBox.warning(self, "Send failed", str(e))

    def _maybe_offer_reset(self):
        message = getattr(self.session, "pending_reset_message", "")
        if not message:
            return
        marker = Path(DATA_DIR) / "reset_seen_v1"
        if marker.exists():
            return
        answer = QMessageBox.question(
            self, "Start fresh",
            f"{message}\n\nYes deletes this PC's SEC account data and the "
            f"Dropbox backup for this account. You will sign up again.",
            QMessageBox.Yes | QMessageBox.No, QMessageBox.Yes,
        )
        try:
            marker.parent.mkdir(parents=True, exist_ok=True)
            marker.write_text("1", encoding="utf-8")
        except Exception:
            pass
        if answer != QMessageBox.Yes:
            return
        removed = self.backup.delete_cloud_backups() if self.backup else 0
        try:
            wipe_local_account_database()
        except Exception as e:
            QMessageBox.warning(self, "Could not delete data", str(e))
            return
        QMessageBox.information(
            self, "Fresh start",
            f"Removed {removed} cloud backup(s) and this PC's data. SEC will close.",
        )
        QApplication.quit()

    def _notify(self, title: str, body: str):
        if self._tray is not None:
            self._tray.showMessage(title, body, QSystemTrayIcon.Information, 6000)
        if not self.isActiveWindow():
            QApplication.alert(self, 1500)

    def _handle_incoming_message(self, peer_id, text, mine):
        self.chat_history.setdefault(peer_id, []).append(
            (peer_id if not mine else self.session.user_id, text, mine)
        )
        # Persist encrypted (local file) -- the Dropbox copy happens on a timer.
        self.backup.record(peer_id, text, mine)
        if peer_id == self.active_peer:
            self.messages_layout.insertWidget(
                self.messages_layout.count() - 1,
                MessageBubble(peer_id, text, mine, picture_path=self._peer_picture(peer_id)),
            )
            self.messages_scroll.verticalScrollBar().setValue(
                self.messages_scroll.verticalScrollBar().maximum()
            )
        if peer_id not in self.contacts:
            self.contacts[peer_id] = {"bio": "", "avatar_id": "default", "status": "online"}
            self._refresh_friends_list()
        if not mine:
            play_sound("message_received")
            if peer_id != self.active_peer or not self.isActiveWindow():
                self._notify(peer_id, text[:180])

    def _open_settings(self, start: str | None = None):
        # Shown inside the main window rather than as its own window, so it
        # behaves like the call view and never steals focus mid-call.
        panel = getattr(self, "_settings_panel", None)
        if panel is not None:
            if start:
                panel.select_provider(start)
            elif panel.pages.currentIndex() == 0:
                self.content_stack.setCurrentWidget(panel)
            else:
                panel.show_main()
                self.content_stack.setCurrentWidget(panel)
            return
        panel = SettingsPanel(
            self.session, "", self.my_avatar_id, self,
            backup=self.backup,
            current_picture=self.session.my_avatar_path(),
            current_status=self.my_status,
        )
        panel.closed.connect(lambda p=panel: self._on_settings_closed(p))
        panel.saved.connect(lambda p=panel: self._apply_panel_settings(p))
        self._settings_panel = panel
        self.content_stack.addWidget(panel)
        self.content_stack.setCurrentWidget(panel)
        if start:
            panel.select_provider(start)
        else:
            panel.show_main()

    def _apply_panel_settings(self, panel):
        self.my_avatar_id = panel.selected_avatar
        self.my_status = panel.selected_status
        self._refresh_my_status()
        apply_avatar(self.my_avatar_lbl, self.session.user_id, size=44,
                     picture_path=self.session.my_avatar_path())

    def _on_settings_closed(self, panel):
        self._settings_panel = None
        if self.content_stack.currentWidget() is panel:
            self.content_stack.setCurrentWidget(self.chat_panel)
        self.content_stack.removeWidget(panel)
        panel.deleteLater()

    def _open_call(self, video: bool):
        if not self.active_peer:
            QMessageBox.information(self, "No contact selected", "Select a friend to call first.")
            return
        if self._refuse_not_friend(self.active_peer):
            return
        if self.call_overlay is not None:
            self.call_overlay.raise_()
            return
        self._show_call_overlay(self.active_peer, incoming_offer=None,
                                prefer_video=video)
        self.call_overlay.begin_outgoing()

    def _show_call_overlay(self, peer_id: str, incoming_offer: str | None = None,
                           prefer_video: bool = False):
        height = max(330, min(540, int(self.height() * 0.56)))
        self.call_host.setFixedHeight(height)
        overlay = CallOverlay(self, peer_id, incoming_offer=incoming_offer,
                              prefer_video=prefer_video)
        overlay.closed.connect(lambda ov=overlay: self._on_call_overlay_closed(ov))
        overlay.fullscreenChanged.connect(self._set_call_fullscreen)
        self.call_overlay = overlay
        if incoming_offer is not None:
            try:
                self._ring = play_looping("call_ringing")
            except Exception as exc:
                print(f"[call] ringtone unavailable: {exc}")
            try:
                self._notify("Incoming call", peer_id)
            except Exception as exc:
                print(f"[call] notification unavailable: {exc}")
        self.call_host_layout.addWidget(overlay)
        self.call_host.setVisible(True)
        overlay.show()
        if incoming_offer is not None:
            overlay.accept_btn.setFocus()

    def _stop_ring(self):
        try:
            import assets as _assets
            _assets.stop_looping()
        except Exception:
            pass
        if self._ring is not None:
            try:
                self._ring.stop()
            except Exception:
                pass
            self._ring = None

    def _on_call_overlay_closed(self, overlay=None):
        self._stop_ring()
        if overlay is None or self.call_overlay is overlay:
            self.call_overlay = None
        if self.call_overlay is None:
            self._set_call_fullscreen(False)
            self.call_host.setVisible(False)

    def _set_call_fullscreen(self, on: bool):
        """An enlarged camera/screen feed takes the whole window."""
        if getattr(self, "call_host", None) is None:
            return
        if on:
            self.call_host.setMinimumHeight(0)
            self.call_host.setMaximumHeight(16777215)   # QWIDGETSIZE_MAX
        else:
            height = max(330, min(560, int(self.height() * 0.56)))
            self.call_host.setFixedHeight(height)
        scroll = getattr(self, "messages_scroll", None)
        if scroll is not None:
            scroll.setVisible(not on)
        self._call_fullscreen = bool(on)

    def _handle_rtc_signal(self, kind, from_user, payload):
        if kind == "offer":
            if self.call_overlay is not None:
                print(f"[calling] already in a call -- ignoring call from {from_user}")
                return
            self._show_call_overlay(from_user, incoming_offer=payload,
                                    prefer_video="m=video" in payload)
            return

        if kind == "end":
            self._stop_ring()
            overlay = self.call_overlay
            if overlay is not None:
                try:
                    overlay._end_note = f"{from_user} ended the call"
                except Exception:
                    pass
                overlay.end_call()
            return

        overlay = self.call_overlay
        if overlay is None or overlay.peer_id != from_user:
            print(f"[calling] received '{kind}' from {from_user} but no active call -- dropping")
            return

        if kind == "answer":
            overlay.accept_answer(payload)
        elif kind == "ice":
            asyncio.ensure_future(overlay.call_manager.handle_ice(payload))



def _last_user_path() -> Path:
    return DATA_DIR / "last_user.txt"


def try_auto_session() -> "GuiSession | None":
    """Unlock the last account with the remember-me blob, without a password."""
    path = _last_user_path()
    if not path.exists():
        return None
    user = path.read_text(encoding="utf-8").strip()
    if not user:
        return None
    session = GuiSession(user, is_anonymous=False)
    if not session.has_remembered_login():
        return None
    try:
        if session.try_auto_login():
            session.device_id = session.load_device_id()
            return session
    except Exception as e:
        print(f"[login] saved sign-in could not be restored: {e}")
    return None


async def do_connect(
    user_id: str,
    passphrase: str,
    is_anonymous: bool,
    is_signup: bool,
    session_holder: dict,
    remember: bool = False,
    preunlocked: "GuiSession | None" = None,
):
    session = preunlocked or GuiSession(user_id, is_anonymous=is_anonymous)
    public_reg = None
    is_new_identity = False

    if preunlocked is not None:
        pass
    elif is_anonymous or is_signup:
        public_reg = session.setup_new_identity(passphrase if not is_anonymous else None)
        is_new_identity = True
    else:
        try:
            session.unlock_existing_identity(passphrase, remember_me=remember)
        except VaultError as e:
            QMessageBox.critical(
                None, "Unlock failed",
                f"{e}\n\nIf you have your recovery key, use "
                f"\"Use a recovery key\" on the sign-in window to reset the password.",
            )
            return
        session.device_id = session.load_device_id()

    try:
        _last_user_path().parent.mkdir(parents=True, exist_ok=True)
        _last_user_path().write_text(session.user_id, encoding="utf-8")
    except Exception:
        pass

    await session.connect()

    if is_signup and not is_anonymous:
        try:
            await session.upload_recovery_keys()
        except Exception as e:
            print(f"[login] could not store the two-step key: {e}")

    relay = session.relay
    if relay is not None:
        @relay.on("reset_prompt")
        async def _(msg):
            session.pending_reset_message = msg.get("message", "")

        @relay.on("live_notice")
        async def _(msg):
            if session.on_live_notice:
                session.on_live_notice(
                    msg.get("message", ""),
                    int(msg.get("duration_sec") or 10),
                    msg.get("kind") or "info",
                )

        @relay.on("all_users_list")
        async def _(msg):
            if session.on_all_users_list:
                session.on_all_users_list(msg.get("users", []))

    # Register on every launch, not just on the first one. A bundle request
    # only ever reads a user's newest registration, so an install that
    # registered once and then sat unused is left behind as soon as the same
    # account signs in somewhere else -- and from then on every call it makes
    # looks unverifiable. Re-registering the same identity key updates its
    # existing row instead of adding one.
    if public_reg is None:
        public_reg = session.rebuild_public_registration()
    try:
        await session.register(public_reg)
    except Exception as e:
        if is_new_identity or not session.device_id:
            raise
        print(f"[session] could not re-register with the relay, keeping the saved device id: {e}")

    session.on_live_notice = None

    session_holder["session"] = session


NOTICE_STYLES = {
    "info": "background: #10243C; color: #8FC8FF;",
    "success": "background: #0C2A20; color: #6FE3B4;",
    "warning": "background: #33260A; color: #FFC24B;",
    "critical": "background: #2A1418; color: #FF8A8A;",
}


def ensure_firewall_permission():
    """First launch on Windows: offer to add an inbound rule for this exe.

    Without it Windows silently drops the phone's UDP media, so calls ring
    and connect at the signalling level but carry no audio/video.
    """
    if sys.platform != "win32":
        return
    import ctypes
    import subprocess
    from pathlib import Path

    data = Path.home() / ".privacy-messenger"
    data.mkdir(parents=True, exist_ok=True)
    marker = data / "firewall_asked"
    if marker.exists():
        return

    try:
        check = subprocess.run(
            ["netsh", "advfirewall", "firewall", "show", "rule", "name=SEC"],
            capture_output=True, text=True, timeout=10,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        if check.returncode == 0 and "SEC" in (check.stdout or ""):
            marker.write_text("exists")
            return
    except Exception:
        pass

    box = QMessageBox()
    box.setIcon(QMessageBox.Information)
    box.setWindowTitle("SEC - Windows Firewall")
    box.setText("Allow SEC through Windows Firewall?")
    box.setInformativeText(
        "Voice and video calls need Windows to accept incoming connections for SEC.\n\n"
        "Choose Yes and approve the administrator prompt so SEC can add its own "
        "inbound firewall rule."
    )
    box.setStandardButtons(QMessageBox.Yes | QMessageBox.No)
    box.setDefaultButton(QMessageBox.Yes)
    if box.exec_() != QMessageBox.Yes:
        marker.write_text("declined")
        return

    try:
        result = ctypes.windll.shell32.ShellExecuteW(
            None, "runas", "netsh.exe",
            'advfirewall firewall add rule name="SEC" dir=in action=allow '
            f'program="{sys.executable}" enable=yes profile=private,domain',
            None, 1,
        )
        if result > 32:
            marker.write_text("added")
    except Exception as e:
        print(f"[firewall] could not add rule: {e}")


def redirect_output() -> None:
    """A windowed build has no console, so keep a rolling log instead of
    writing everything into the void."""
    if not getattr(sys, "frozen", False):
        return
    try:
        folder = Path.home() / ".privacy-messenger"
        folder.mkdir(parents=True, exist_ok=True)
        stream = open(folder / "app.log", "a", encoding="utf-8", buffering=1)
        sys.stdout = stream
        sys.stderr = stream
    except Exception:
        pass


def load_app_font() -> None:
    from PySide6.QtGui import QFontDatabase
    import assets
    folder = assets.SOURCE_DIR / "fonts"
    for name in ("carlito.ttf", "carlito_bold.ttf"):
        path = folder / name
        if path.exists():
            QFontDatabase.addApplicationFont(str(path))


def apply_theme(name: str) -> None:
    if name not in theme_names():
        name = "default"
    UI_STATE["theme"] = name
    save_theme(name)
    app = QApplication.instance()
    if app is not None:
        app.setStyleSheet(stylesheet(name))


def main():
    redirect_output()
    app = QApplication(sys.argv)
    app.setStyle("Fusion")
    load_app_font()
    UI_STATE["theme"] = load_theme()
    app.setStyleSheet(stylesheet(UI_STATE["theme"]))
    app.setApplicationName("SEC")
    icon_path = Path(__file__).parent / "logo.ico"
    if icon_path.exists():
        app.setWindowIcon(QIcon(str(icon_path)))

    ensure_firewall_permission()

    auto_session = try_auto_session()

    if auto_session is not None:
        user_id = auto_session.user_id
        passphrase = ""
        is_anonymous = False
        is_signup = False
        remember = False
    else:
        login = LoginDialog()
        if login.exec() != QDialog.Accepted:
            return
        user_id = login.result_user_id
        passphrase = login.result_passphrase
        is_anonymous = login.result_anonymous
        is_signup = login.result_is_signup
        remember = getattr(login, "result_remember", False)

    loop = qasync.QEventLoop(app)
    asyncio.set_event_loop(loop)

    session_holder = {}
    with loop:
        try:
            loop.run_until_complete(
                do_connect(
                    user_id, passphrase, is_anonymous, is_signup, session_holder,
                    remember=remember, preunlocked=auto_session,
                )
            )
        except Exception as e:
            import traceback
            print("REAL ERROR during connect/register:")
            traceback.print_exc()
            QMessageBox.critical(None, "Connection failed", f"{type(e).__name__}: {e}")
            return

        session = session_holder.get("session")
        if not session:
            print("No session created.")
            return

        phrase = getattr(session, "new_recovery_phrase", "")
        two_step = getattr(session, "new_two_step_phrase", "")
        if phrase or two_step:
            session.new_recovery_phrase = ""
            session.new_two_step_phrase = ""
            box = QMessageBox(QMessageBox.Information, "Your recovery keys",
                              "Keep both of these somewhere safe and offline. The "
                              "twelve-word key can be changed later; the fourteen-word "
                              "key is permanent and can also delete the account.")
            text = ""
            if phrase:
                text += f"12-word recovery key:\n{phrase}\n\n"
            if two_step:
                text += f"Permanent 14-word key:\n{two_step}"
            box.setInformativeText(text)
            box.exec()

        window = MainWindow(session)
        window.show()
        loop.run_forever()


if __name__ == "__main__":
    main()
