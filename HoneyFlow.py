import sys
import os
import json
import time
import math
import ctypes
import threading
import shutil
import wave

from ctypes import wintypes
from pathlib import Path
from datetime import datetime


if os.name != "nt":
    raise SystemExit("Windows 10/11 required")


# ==========================================================
# DPI AWARENESS — ДО ІМПОРТУ QT, MSS ТА PYNPUT
# ==========================================================

def _current_dpi_awareness(user32):
    try:
        get_context = user32.GetThreadDpiAwarenessContext
        get_context.argtypes = []
        get_context.restype = ctypes.c_void_p

        get_awareness = user32.GetAwarenessFromDpiAwarenessContext
        get_awareness.argtypes = [ctypes.c_void_p]
        get_awareness.restype = ctypes.c_int

        context = get_context()
        return int(get_awareness(context)) if context else -1
    except Exception:
        return -1


def enable_dpi_awareness():
    user32 = ctypes.WinDLL("user32", use_last_error=True)

    # DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2 = (HANDLE)-4
    try:
        set_context = user32.SetProcessDpiAwarenessContext
        set_context.argtypes = [ctypes.c_void_p]
        set_context.restype = wintypes.BOOL

        if set_context(ctypes.c_void_p(-4)):
            return "Per-monitor v2"
    except Exception:
        pass

    if _current_dpi_awareness(user32) == 2:
        return "Per-monitor aware"

    try:
        shcore = ctypes.WinDLL("shcore", use_last_error=True)
        set_awareness = shcore.SetProcessDpiAwareness
        set_awareness.argtypes = [ctypes.c_int]
        set_awareness.restype = ctypes.c_long

        if set_awareness(2) == 0:
            return "Per-monitor aware"
    except Exception:
        pass

    current = _current_dpi_awareness(user32)

    if current == 2:
        return "Per-monitor aware"
    if current == 1:
        return "System aware"

    try:
        set_system_aware = user32.SetProcessDPIAware
        set_system_aware.argtypes = []
        set_system_aware.restype = wintypes.BOOL

        if set_system_aware():
            return "System aware"
    except Exception:
        pass

    current = _current_dpi_awareness(user32)

    return {
        0: "DPI unaware",
        1: "System aware",
        2: "Per-monitor aware",
    }.get(current, "DPI awareness unavailable")


DPI_MODE = enable_dpi_awareness()


# DPI-awareness має бути встановлений до цих імпортів.
import cv2
import numpy as np
import mss

try:
    import soundcard as sc
except ImportError:
    sc = None

from pynput import mouse, keyboard

from PySide6.QtCore import (
    Qt,
    QTimer,
    QSettings,
    Signal,
    QObject,
    QUrl,
    QRectF,
    QSize,
)

from PySide6.QtGui import (
    QPainter,
    QColor,
    QFont,
    QPen,
    QLinearGradient,
    QIcon,
    QPixmap,
)

from PySide6.QtWidgets import (
    QApplication,
    QWidget,
    QPushButton,
    QLabel,
    QVBoxLayout,
    QHBoxLayout,
    QGridLayout,
    QDialog,
    QCheckBox,
    QComboBox,
    QSpinBox,
    QSlider,
    QFileDialog,
    QMessageBox,
    QFrame,
    QSizePolicy,
)

from PySide6.QtMultimedia import (
    QMediaPlayer,
    QAudioOutput,
)

from PySide6.QtMultimediaWidgets import QVideoWidget


# ==========================================================
# МОНІТОРИ ТА DPI
# ==========================================================

class _WIN_RECT(ctypes.Structure):
    _fields_ = [
        ("left", wintypes.LONG),
        ("top", wintypes.LONG),
        ("right", wintypes.LONG),
        ("bottom", wintypes.LONG),
    ]


class _MONITORINFOEXW(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.DWORD),
        ("rcMonitor", _WIN_RECT),
        ("rcWork", _WIN_RECT),
        ("dwFlags", wintypes.DWORD),
        ("szDevice", wintypes.WCHAR * 32),
    ]


def _get_monitor_dpi(hmonitor):
    try:
        shcore = ctypes.WinDLL("shcore", use_last_error=True)
        get_dpi = shcore.GetDpiForMonitor
        get_dpi.argtypes = [
            ctypes.c_void_p,
            ctypes.c_int,
            ctypes.POINTER(wintypes.UINT),
            ctypes.POINTER(wintypes.UINT),
        ]
        get_dpi.restype = ctypes.c_long

        dpi_x = wintypes.UINT()
        dpi_y = wintypes.UINT()

        # MDT_EFFECTIVE_DPI = 0
        result = get_dpi(
            hmonitor,
            0,
            ctypes.byref(dpi_x),
            ctypes.byref(dpi_y),
        )

        if result == 0 and dpi_x.value and dpi_y.value:
            return int(dpi_x.value), int(dpi_y.value)
    except Exception:
        pass

    try:
        shcore = ctypes.WinDLL("shcore", use_last_error=True)
        get_scale = shcore.GetScaleFactorForMonitor
        get_scale.argtypes = [
            ctypes.c_void_p,
            ctypes.POINTER(ctypes.c_int),
        ]
        get_scale.restype = ctypes.c_long

        scale = ctypes.c_int()

        if get_scale(hmonitor, ctypes.byref(scale)) == 0 and scale.value > 0:
            dpi = int(round(96 * scale.value / 100))
            return dpi, dpi
    except Exception:
        pass

    return 96, 96


def get_display_layout():
    """Отримує фізичні розміри, розташування та DPI моніторів."""
    displays = []

    try:
        user32 = ctypes.WinDLL("user32", use_last_error=True)

        get_info = user32.GetMonitorInfoW
        get_info.argtypes = [
            ctypes.c_void_p,
            ctypes.POINTER(_MONITORINFOEXW),
        ]
        get_info.restype = wintypes.BOOL

        monitor_enum_type = ctypes.WINFUNCTYPE(
            wintypes.BOOL,
            ctypes.c_void_p,
            ctypes.c_void_p,
            ctypes.POINTER(_WIN_RECT),
            ctypes.c_ssize_t,
        )

        def enum_monitor(hmonitor, _hdc, _rect, _data):
            info = _MONITORINFOEXW()
            info.cbSize = ctypes.sizeof(_MONITORINFOEXW)

            if not get_info(hmonitor, ctypes.byref(info)):
                return True

            left = int(info.rcMonitor.left)
            top = int(info.rcMonitor.top)
            right = int(info.rcMonitor.right)
            bottom = int(info.rcMonitor.bottom)
            dpi_x, dpi_y = _get_monitor_dpi(hmonitor)

            displays.append({
                "index": len(displays),
                "device": info.szDevice.rstrip("\0"),
                "left": left,
                "top": top,
                "width": max(1, right - left),
                "height": max(1, bottom - top),
                "primary": bool(info.dwFlags & 1),
                "dpi_x": dpi_x,
                "dpi_y": dpi_y,
                "scale_percent": int(round(dpi_x * 100 / 96)),
            })

            return True

        callback = monitor_enum_type(enum_monitor)

        enum_monitors = user32.EnumDisplayMonitors
        enum_monitors.argtypes = [
            ctypes.c_void_p,
            ctypes.POINTER(_WIN_RECT),
            monitor_enum_type,
            ctypes.c_ssize_t,
        ]
        enum_monitors.restype = wintypes.BOOL

        enum_monitors(None, None, callback, 0)

    except Exception:
        pass

    if displays:
        return displays

    # Запасний варіант, якщо Windows API не знайшов монітори.
    try:
        mss_class = getattr(mss, "MSS", mss.mss)

        with mss_class() as capture:
            for index, monitor in enumerate(capture.monitors[1:]):
                displays.append({
                    "index": index,
                    "device": f"MSS-{index + 1}",
                    "left": int(monitor["left"]),
                    "top": int(monitor["top"]),
                    "width": int(monitor["width"]),
                    "height": int(monitor["height"]),
                    "primary": index == 0,
                    "dpi_x": 96,
                    "dpi_y": 96,
                    "scale_percent": 100,
                })
    except Exception:
        pass

    return displays


def normalize_display_layout(items):
    if not isinstance(items, (list, tuple)):
        return []

    result = []

    for fallback_index, item in enumerate(items):
        if not isinstance(item, dict):
            continue

        try:
            left = int(item["left"])
            top = int(item["top"])
            width = int(item["width"])
            height = int(item["height"])
            index = int(item.get("index", fallback_index))
        except (KeyError, TypeError, ValueError, OverflowError):
            continue

        if width <= 0 or height <= 0:
            continue

        result.append({
            "index": index,
            "device": str(item.get("device", "")),
            "left": left,
            "top": top,
            "width": width,
            "height": height,
            "primary": bool(item.get("primary", False)),
        })

    return result


def _monitor_for_point(monitors, x, y):
    for monitor in monitors:
        left = monitor["left"]
        top = monitor["top"]
        right = left + monitor["width"]
        bottom = top + monitor["height"]

        if left <= x < right and top <= y < bottom:
            return monitor

    def distance_squared(monitor):
        left = monitor["left"]
        top = monitor["top"]
        right = left + monitor["width"] - 1
        bottom = top + monitor["height"] - 1

        nearest_x = min(max(x, left), right)
        nearest_y = min(max(y, top), bottom)

        return (x - nearest_x) ** 2 + (y - nearest_y) ** 2

    return min(monitors, key=distance_squared)


def _match_monitor(source, targets):
    source_device = source["device"].casefold()

    if source_device:
        for target in targets:
            if target["device"].casefold() == source_device:
                return target

    if source["primary"]:
        for target in targets:
            if target["primary"]:
                return target

    for target in targets:
        if target["index"] == source["index"]:
            return target

    return min(
        targets,
        key=lambda target: (
            abs(target["width"] - source["width"])
            + abs(target["height"] - source["height"])
        ),
    )


def remap_recorded_point(x, y, source_monitors, target_monitors):
    """Переносить точку на відповідний монітор і його роздільність."""
    if not source_monitors or not target_monitors:
        return x, y

    source = _monitor_for_point(source_monitors, x, y)
    target = _match_monitor(source, target_monitors)

    rx = (x - source["left"]) / max(1, source["width"] - 1)
    ry = (y - source["top"]) / max(1, source["height"] - 1)

    rx = max(0.0, min(1.0, rx))
    ry = max(0.0, min(1.0, ry))

    target_x = target["left"] + round(rx * (target["width"] - 1))
    target_y = target["top"] + round(ry * (target["height"] - 1))

    return int(target_x), int(target_y)


def format_display_summary():
    lines = [f"DPI awareness: {DPI_MODE}"]
    monitors = get_display_layout()

    if not monitors:
        lines.append("Displays: not detected")
        return "\n".join(lines)

    for index, monitor in enumerate(monitors, start=1):
        role = "Primary" if monitor["primary"] else f"Display {index}"

        lines.append(
            f"{role} ({monitor['device']}): "
            f"{monitor['width']}×{monitor['height']} px, "
            f"offset ({monitor['left']}, {monitor['top']}), "
            f"{monitor['scale_percent']}% / {monitor['dpi_x']} DPI"
        )

    return "\n".join(lines)


# ==========================================================
# APPLICATION
# ==========================================================

APP_NAME = "HoneyFlow"
VERSION = "Beta"
DEVELOPER = "Gi7H!B_M9N (bylochka972)"

ROOT = Path.home() / "Documents" / "HoneyFlow"
RECORDINGS = ROOT / "Recordings"

ROOT.mkdir(parents=True, exist_ok=True)
RECORDINGS.mkdir(parents=True, exist_ok=True)


# ==========================================================
# TRANSLATIONS
# ==========================================================

LANGUAGES = {
    "uk": "Українська",
    "en": "English",
    "pl": "Polski",
    "de": "Deutsch",
    "fr": "Français",
    "es": "Español",
    "it": "Italiano",
    "pt": "Português",
    "ja": "日本語",
    "ko": "한국어",
}

KEYS = [
    "open", "save", "record", "play", "stop", "speed",
    "settings", "ready", "recording", "playing", "mode",
    "macro", "video", "both", "repeat", "infinite",
    "language", "quality", "hotkeys", "emergency", "info",
    "version", "developer", "close", "continue", "hide",
    "empty", "saved", "top", "error", "original", "cancel",
    "finishing", "confirm",
]

TRANSLATIONS = {
    "uk": (
        "Відкрити|Зберегти|Запис|Старт|Стоп|Швидкість|"
        "Налаштування|Готово|Записування|Відтворення|"
        "Режим запису|Макрос миші й клавіатури|Відео|Макрос + відео|"
        "Повторення|Нескінченно|Мова|Якість|Гарячі клавіші|"
        "Аварійна зупинка|Інфо|Версія|Розробник|Закрити|"
        "Продовжити|Не показувати це знову|Немає запису|"
        "Збережено|Поверх усіх вікон|Помилка|Оригінальна|"
        "Скасувати|Завершення…|Відтворити дії миші?"
    ),
    "en": (
        "Open|Save|Record|Play|Stop|Speed|Settings|Ready|"
        "Recording|Playing|Recording mode|Mouse & keyboard macro|"
        "Video|Macro + video|Repeats|Infinite|Language|"
        "Quality|Hotkeys|Emergency stop|Info|Version|"
        "Developer|Close|Continue|Don't show this again|"
        "No recording|Saved|Always on top|Error|Original|"
        "Cancel|Finishing…|Replay mouse actions?"
    ),
    "pl": (
        "Otwórz|Zapisz|Nagrywaj|Odtwórz|Stop|Prędkość|"
        "Ustawienia|Gotowe|Nagrywanie|Odtwarzanie|"
        "Tryb nagrywania|Makro myszy i klawiatury|Wideo|Makro + wideo|"
        "Powtórzenia|Bez końca|Język|Jakość|Skróty|"
        "Zatrzymanie awaryjne|Informacje|Wersja|Programista|"
        "Zamknij|Kontynuuj|Nie pokazuj ponownie|Brak nagrania|"
        "Zapisano|Zawsze na wierzchu|Błąd|Oryginalna|"
        "Anuluj|Kończenie…|Odtworzyć działania myszy?"
    ),
    "de": (
        "Öffnen|Speichern|Aufnahme|Start|Stopp|Tempo|"
        "Einstellungen|Bereit|Aufnahme|Wiedergabe|"
        "Aufnahmemodus|Maus- und Tastaturmakro|Video|Makro + Video|"
        "Wiederholungen|Endlos|Sprache|Qualität|Tastenkürzel|"
        "Not-Aus|Info|Version|Entwickler|Schließen|Weiter|"
        "Nicht erneut anzeigen|Keine Aufnahme|Gespeichert|"
        "Immer im Vordergrund|Fehler|Original|Abbrechen|"
        "Abschluss…|Mausaktionen wiedergeben?"
    ),
    "fr": (
        "Ouvrir|Sauver|Enregistrer|Lire|Arrêter|Vitesse|"
        "Paramètres|Prêt|Enregistrement|Lecture|"
        "Mode d’enregistrement|Macro souris et clavier|Vidéo|Macro + vidéo|"
        "Répétitions|Infini|Langue|Qualité|Raccourcis|"
        "Arrêt d’urgence|Infos|Version|Développeur|Fermer|"
        "Continuer|Ne plus afficher|Aucun enregistrement|"
        "Enregistré|Toujours au-dessus|Erreur|Originale|"
        "Annuler|Finalisation…|Rejouer les actions de la souris ?"
    ),
    "es": (
        "Abrir|Guardar|Grabar|Iniciar|Detener|Velocidad|"
        "Ajustes|Listo|Grabando|Reproduciendo|Modo de grabación|"
        "Macro de ratón y teclado|Vídeo|Macro + vídeo|Repeticiones|"
        "Infinito|Idioma|Calidad|Atajos|Parada de emergencia|"
        "Información|Versión|Desarrollador|Cerrar|Continuar|"
        "No volver a mostrar|Sin grabación|Guardado|"
        "Siempre visible|Error|Original|Cancelar|Finalizando…|"
        "¿Reproducir las acciones del ratón?"
    ),
    "it": (
        "Apri|Salva|Registra|Avvia|Ferma|Velocità|"
        "Impostazioni|Pronto|Registrazione|Riproduzione|"
        "Modalità di registrazione|Macro mouse e tastiera|Video|Macro + video|"
        "Ripetizioni|Infinito|Lingua|Qualità|Scorciatoie|"
        "Arresto di emergenza|Informazioni|Versione|Sviluppatore|"
        "Chiudi|Continua|Non mostrare più|Nessuna registrazione|"
        "Salvato|Sempre in primo piano|Errore|Originale|"
        "Annulla|Finalizzazione…|Riprodurre le azioni del mouse?"
    ),
    "pt": (
        "Abrir|Salvar|Gravar|Iniciar|Parar|Velocidade|"
        "Configurações|Pronto|Gravando|Reproduzindo|"
        "Modo de gravação|Macro de mouse e teclado|Vídeo|Macro + vídeo|"
        "Repetições|Infinito|Idioma|Qualidade|Atalhos|"
        "Parada de emergência|Informações|Versão|Desenvolvedor|"
        "Fechar|Continuar|Não mostrar novamente|Sem gravação|"
        "Salvo|Sempre visível|Erro|Original|Cancelar|"
        "Finalizando…|Reproduzir ações do mouse?"
    ),
    "ja": (
        "開く|保存|記録|再生|停止|速度|設定|準備完了|"
        "記録中|再生中|記録モード|マウス・キーボードマクロ|動画|"
        "マクロ＋動画|繰り返し|無限|言語|画質|ホットキー|"
        "緊急停止|情報|バージョン|開発者|閉じる|続行|"
        "次回から表示しない|記録がありません|保存完了|"
        "常に最前面|エラー|オリジナル|キャンセル|"
        "終了処理中…|マウス操作を再生しますか？"
    ),
    "ko": (
        "열기|저장|녹화|재생|정지|속도|설정|준비 완료|"
        "녹화 중|재생 중|녹화 모드|마우스 및 키보드 매크로|비디오|"
        "매크로 + 비디오|반복 횟수|무한 반복|언어|화질|"
        "단축키|긴급 정지|정보|버전|개발자|닫기|계속|"
        "다시 표시하지 않기|녹화 없음|저장 완료|항상 위에|"
        "오류|원본|취소|마무리 중…|마우스 동작을 재생할까요?"
    ),
}

TEXT = {
    code: dict(zip(KEYS, row.split("|")))
    for code, row in TRANSLATIONS.items()
}

DISCLAIMER_TEXT = (
    "Застереження: HoneyFlow — незалежний проєкт, "
    "не пов’язаний із творцями TinyTask і не схвалений ними. "
    "Назву TinyTask згадано лише для довідки.\n"
    "Офіційний сайт оригінального TinyTask: https://tinytask.net/"
)

DISCLAIMER = {
    code: DISCLAIMER_TEXT
    for code in LANGUAGES
}


# ==========================================================
# STYLE
# ==========================================================

STYLE = """
QWidget {
    background-color: #11151e;
    color: #edf1f8;
    font-family: "Segoe UI";
    font-size: 14px;
}
QLabel {
    background: transparent;
    border: none;
}
QLabel#title {
    color: #ffcc68;
    font-size: 25px;
    font-weight: 800;
}
QLabel#muted {
    color: #96a2b8;
    font-size: 13px;
}
QFrame#card {
    background: #1b2230;
    border: 1px solid #2b3548;
    border-radius: 20px;
}
QComboBox, QSpinBox {
    background: #273246;
    border: 1px solid #3b4961;
    border-radius: 11px;
    padding: 8px;
    min-height: 23px;
}
QComboBox:hover, QSpinBox:hover {
    border: 1px solid #ffcc68;
}
QComboBox QAbstractItemView {
    background: #222b3c;
    color: white;
    selection-background-color: #a67831;
}
QSlider {
    min-height: 32px;
    background: transparent;
}
QSlider::groove:horizontal {
    background: #354158;
    height: 8px;
    border-radius: 4px;
}
QSlider::sub-page:horizontal {
    background: #ffc453;
    border-radius: 4px;
}
QSlider::handle:horizontal {
    background: #ffe1a6;
    border: 3px solid #ffbd42;
    width: 18px;
    margin: -7px 0;
    border-radius: 11px;
}
QCheckBox {
    background: transparent;
    spacing: 10px;
}
QCheckBox::indicator {
    width: 20px;
    height: 20px;
    background: #283348;
    border: 1px solid #46556e;
    border-radius: 7px;
}
QCheckBox::indicator:checked {
    background: #ffca62;
    border: 2px solid #ffe0a3;
}
QPushButton {
    background: #344158;
    color: #ffffff;
    border: none;
    border-radius: 12px;
    padding: 10px;
}
QPushButton:hover {
    background: #485976;
}
QToolTip {
    background: #283348;
    color: #ffffff;
    border: 1px solid #596884;
    padding: 7px;
}
"""


def make_icon():
    pixmap = QPixmap(128, 128)
    pixmap.fill(Qt.GlobalColor.transparent)

    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.setPen(Qt.PenStyle.NoPen)

    painter.setBrush(QColor("#1b2230"))
    painter.drawRoundedRect(4, 4, 120, 120, 32, 32)

    painter.setBrush(QColor("#ffca62"))
    painter.drawRoundedRect(20, 20, 88, 88, 27, 27)

    painter.setPen(QColor("#302006"))
    painter.setFont(QFont("Segoe UI", 41, QFont.Weight.Bold))
    painter.drawText(
        pixmap.rect(),
        Qt.AlignmentFlag.AlignCenter,
        "H",
    )

    painter.end()
    return QIcon(pixmap)


# ==========================================================
# BUTTON
# ==========================================================

class HoneyButton(QPushButton):

    def __init__(
        self,
        text="",
        color="#344158",
        foreground="#ffffff",
        height=67,
    ):
        super().__init__(text)

        self.base = QColor(color)
        self.fg = QColor(foreground)

        self.position = 0.0
        self.velocity = 0.0
        self.target = 0.0

        self.hovered = False
        self.last = time.perf_counter()

        self.setMinimumHeight(height)
        self.setSizePolicy(
            QSizePolicy.Policy.Expanding,
            QSizePolicy.Policy.Fixed,
        )
        self.setCursor(Qt.CursorShape.PointingHandCursor)

        self.timer = QTimer(self)
        self.timer.setInterval(8)
        self.timer.setTimerType(Qt.TimerType.PreciseTimer)
        self.timer.timeout.connect(self.animate)

        self.pressed.connect(lambda: self.move_to(-1.2))
        self.released.connect(self.spring_back)

    def sizeHint(self):
        return QSize(
            max(
                82,
                self.fontMetrics().horizontalAdvance(self.text()) + 32,
            ),
            self.minimumHeight(),
        )

    def move_to(self, value):
        self.target = value

        if not self.timer.isActive():
            self.last = time.perf_counter()
            self.timer.start()

    def spring_back(self):
        self.velocity += 4
        self.move_to(1 if self.hovered else 0)

    def enterEvent(self, event):
        self.hovered = True

        if not self.isDown():
            self.move_to(1)

        super().enterEvent(event)

    def leaveEvent(self, event):
        self.hovered = False

        if not self.isDown():
            self.move_to(0)

        super().leaveEvent(event)

    def animate(self):
        now = time.perf_counter()
        dt = min(now - self.last, 0.025)
        self.last = now

        acceleration = (
            320 * (self.target - self.position)
            - 23 * self.velocity
        )

        self.velocity += acceleration * dt
        self.position += self.velocity * dt

        if (
            abs(self.target - self.position) < 0.002
            and abs(self.velocity) < 0.02
        ):
            self.position = self.target
            self.velocity = 0
            self.timer.stop()

        self.update()

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)

        if not self.isEnabled():
            painter.setOpacity(0.4)

        value = self.position

        rect = QRectF(
            5 - value,
            7 - value * 3,
            self.width() - 10 + value * 2,
            self.height() - 16,
        )

        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(0, 0, 0, 70))
        painter.drawRoundedRect(rect.translated(0, 5), 17, 17)

        painter.setBrush(self.base.darker(135))
        painter.drawRoundedRect(rect.translated(0, 3), 17, 17)

        color = self.base.lighter(max(85, int(100 + value * 9)))
        gradient = QLinearGradient(rect.topLeft(), rect.bottomLeft())
        gradient.setColorAt(0, color.lighter(115))
        gradient.setColorAt(0.5, color)
        gradient.setColorAt(1, color.darker(107))

        painter.setBrush(gradient)
        painter.drawRoundedRect(rect, 17, 17)

        painter.setPen(QPen(QColor(255, 255, 255, 40), 1))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawRoundedRect(rect, 17, 17)

        font = QFont("Segoe UI")
        font.setPixelSize(14)
        font.setWeight(QFont.Weight.DemiBold)

        painter.setFont(font)
        painter.setPen(self.fg)
        painter.drawText(
            rect,
            Qt.AlignmentFlag.AlignCenter,
            self.text(),
        )


# ==========================================================
# SIGNALS
# ==========================================================

class Signals(QObject):
    command = Signal(str)
    finished = Signal()
    error = Signal(str)


# ==========================================================
# RECORDER
# ==========================================================

class Recorder:

    def __init__(self, signals):
        self.signals = signals

        self.folder = None
        self.events = []

        self.started = 0.0
        self.recording = False
        self.duration = 0.0

        self.listener = None
        self.keyboard_listener = None
        self.video_thread = None
        self.audio_thread = None
        self.video_stop = threading.Event()

        self.lock = threading.Lock()

        self.mode = 2
        self.fps = 30
        self.quality = 1080

        self.excluded_rect = None
        self.display_layout = []
        self.ignored_keys = {"f6", "f7", "f8"}
        self.audio_error = None

    def inside_program(self, x, y):
        if not self.excluded_rect:
            return False

        x1, y1, x2, y2 = self.excluded_rect
        return x1 <= x <= x2 and y1 <= y <= y2

    def add(self, event_type, *values):
        if not self.recording:
            return

        timestamp = time.perf_counter() - self.started

        with self.lock:
            if self.recording:
                self.events.append([
                    round(timestamp, 6),
                    event_type,
                    *values,
                ])

    def on_move(self, x, y):
        if not self.inside_program(x, y):
            self.add("move", int(x), int(y))

    def on_click(self, x, y, button, pressed):
        if self.inside_program(x, y):
            return

        if button.name in ("left", "right", "middle"):
            self.add(
                "click",
                int(x),
                int(y),
                button.name,
                bool(pressed),
            )

    def on_scroll(self, x, y, dx, dy):
        if not self.inside_program(x, y):
            self.add(
                "scroll",
                int(x),
                int(y),
                int(dx),
                int(dy),
            )

    @staticmethod
    def _key_token(key):
        name = getattr(key, "name", None)

        if name:
            return str(name).casefold()

        if isinstance(key, keyboard.KeyCode):
            if key.vk is not None:
                return f"vk_{int(key.vk)}"
            if key.char:
                return str(key.char).casefold()

        return ""

    @staticmethod
    def _serialize_key(key):
        if isinstance(key, keyboard.KeyCode):
            data = {"type": "code"}

            if key.char is not None:
                data["char"] = key.char

            if key.vk is not None:
                data["vk"] = int(key.vk)

            return data if len(data) > 1 else None

        name = getattr(key, "name", None)

        if name:
            return {
                "type": "special",
                "value": str(name),
            }

        return None

    def _record_key(self, event_type, key):
        if not self.recording:
            return

        if self._key_token(key) in self.ignored_keys:
            return

        data = self._serialize_key(key)

        if data is not None:
            self.add(event_type, data)

    def on_key_press(self, key):
        self._record_key("key_down", key)

    def on_key_release(self, key):
        self._record_key("key_up", key)

    def start(self, mode, fps, quality):
        timestamp = datetime.now().strftime(
            "%Y-%m-%d_%H-%M-%S_%f"
        )

        self.folder = RECORDINGS / timestamp
        self.folder.mkdir(parents=True, exist_ok=False)

        self.mode = mode
        self.fps = fps
        self.quality = quality
        self.display_layout = get_display_layout()

        self.events = []
        self.listener = None
        self.keyboard_listener = None
        self.video_thread = None
        self.audio_thread = None
        self.audio_error = None

        self.video_stop.clear()
        self.started = time.perf_counter()
        self.recording = True

        # Режим 0 — макрос, режим 2 — макрос і відео.
        if mode in (0, 2):
            self.listener = mouse.Listener(
                on_move=self.on_move,
                on_click=self.on_click,
                on_scroll=self.on_scroll,
            )

            self.keyboard_listener = keyboard.Listener(
                on_press=self.on_key_press,
                on_release=self.on_key_release,
            )

            self.listener.start()
            self.keyboard_listener.start()

        # У режимі відео записуються MP4 та окремий WAV зі звуком.
        if mode in (1, 2):
            self.video_thread = threading.Thread(
                target=self.record_video,
                daemon=True,
            )
            self.audio_thread = threading.Thread(
                target=self.record_audio,
                daemon=True,
            )

            self.video_thread.start()
            self.audio_thread.start()

    def record_video(self):
        writer = None

        try:
            mss_class = getattr(mss, "MSS", mss.mss)

            with mss_class() as screen:
                monitor = screen.monitors[1]
                width_original = monitor["width"]
                height_original = monitor["height"]

                scale = (
                    min(1.0, self.quality / height_original)
                    if self.quality else 1.0
                )

                width = max(2, int(width_original * scale) // 2 * 2)
                height = max(2, int(height_original * scale) // 2 * 2)

                filename = self.folder / "video.mp4"

                writer = cv2.VideoWriter(
                    str(filename),
                    cv2.VideoWriter_fourcc(*"mp4v"),
                    self.fps,
                    (width, height),
                )

                if not writer.isOpened():
                    raise RuntimeError("MP4 encoder unavailable")

                frame_number = 0

                while not self.video_stop.is_set():
                    deadline = self.started + frame_number / self.fps
                    remaining = deadline - time.perf_counter()

                    if remaining > 0:
                        if self.video_stop.wait(remaining):
                            break

                    image = np.asarray(screen.grab(monitor))
                    frame = cv2.cvtColor(image, cv2.COLOR_BGRA2BGR)

                    if (width, height) != (
                        width_original,
                        height_original,
                    ):
                        frame = cv2.resize(
                            frame,
                            (width, height),
                            interpolation=cv2.INTER_AREA,
                        )

                    expected = int(
                        (time.perf_counter() - self.started)
                        * self.fps
                    )

                    while frame_number <= expected:
                        if self.video_stop.is_set():
                            break

                        writer.write(frame)
                        frame_number += 1

        except Exception as exc:
            self.signals.error.emit(str(exc))

        finally:
            if writer is not None:
                writer.release()

    def record_audio(self):
        if sc is None:
            self.audio_error = (
                "Модуль soundcard не встановлений для цього Python. "
                "Встанови його командою: "
                "python -m pip install soundcard"
            )
            return

        try:
            speaker = sc.default_speaker()

            if speaker is None:
                raise RuntimeError(
                    "Не знайдено пристрій виведення звуку"
                )

            loopback = sc.get_microphone(
                id=str(speaker.name),
                include_loopback=True,
            )

            filename = self.folder / "audio.wav"
            sample_rate = 48000
            chunk_frames = sample_rate // 10

            with wave.open(str(filename), "wb") as wav_file:
                wav_file.setnchannels(2)
                wav_file.setsampwidth(2)
                wav_file.setframerate(sample_rate)

                with loopback.recorder(
                    samplerate=sample_rate
                ) as audio_recorder:
                    while not self.video_stop.is_set():
                        samples = audio_recorder.record(
                            numframes=chunk_frames
                        )

                        samples = np.asarray(
                            samples,
                            dtype=np.float32,
                        )

                        if samples.size == 0:
                            continue

                        if samples.ndim == 1:
                            samples = samples.reshape(-1, 1)

                        if samples.shape[1] == 1:
                            samples = np.repeat(
                                samples,
                                2,
                                axis=1,
                            )
                        elif samples.shape[1] > 2:
                            samples = samples[:, :2]

                        samples = np.nan_to_num(samples)
                        pcm = (
                            np.clip(samples, -1.0, 1.0) * 32767
                        ).astype("<i2")

                        wav_file.writeframesraw(pcm.tobytes())

        except Exception as exc:
            self.audio_error = str(exc)

    def stop(self):
        self.recording = False
        self.video_stop.set()
        self.duration = time.perf_counter() - self.started

        for listener in (self.listener, self.keyboard_listener):
            if listener:
                listener.stop()

        for listener in (self.listener, self.keyboard_listener):
            if listener:
                try:
                    listener.join(timeout=1.0)
                except RuntimeError:
                    pass

        if self.video_thread:
            self.video_thread.join()

        if self.audio_thread:
            self.audio_thread.join()

        with self.lock:
            events = list(self.events)

        events.sort(key=lambda event: float(event[0]))

        if self.mode in (0, 2):
            macro_file = self.folder / "macro.hflow"

            macro_file.write_text(
                json.dumps(
                    {
                        "format": "HoneyFlow",
                        "version": 2,
                        "coordinate_space": "physical-pixels",
                        "screen": {
                            "dpi_mode": DPI_MODE,
                            "monitors": self.display_layout,
                        },
                        "duration": self.duration,
                        "events": events,
                    },
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )

        project = {
            "application": APP_NAME,
            "version": VERSION,
            "mode": self.mode,
            "duration": self.duration,
            "events": len(events),
            "fps": self.fps,
            "created": datetime.now().isoformat(),
            "screen": {
                "dpi_mode": DPI_MODE,
                "monitors": self.display_layout,
            },
            "audio_file": (
                "audio.wav"
                if (self.folder / "audio.wav").exists()
                else None
            ),
        }

        (self.folder / "project.json").write_text(
            json.dumps(
                project,
                indent=2,
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )

        if self.audio_error:
            self.signals.error.emit(
                "Не вдалося записати системний звук у WAV:\n"
                + self.audio_error
            )


# ==========================================================
# MACRO PLAYER
# ==========================================================

class MacroPlayer:

    def __init__(self, signals):
        self.signals = signals
        self.stop_event = threading.Event()
        self.thread = None
        self.speed = 1.0

    def start(self, filename, speed, repeats):
        self.speed = speed
        self.stop_event.clear()

        self.thread = threading.Thread(
            target=self.run,
            args=(filename, repeats),
            daemon=True,
        )
        self.thread.start()

    def stop(self):
        self.stop_event.set()

    def wait_for(self, duration):
        remaining = duration

        while remaining > 0:
            if self.stop_event.is_set():
                return False

            speed = max(0.25, min(5.0, self.speed))
            interval = min(0.01, remaining / speed)
            before = time.perf_counter()

            if self.stop_event.wait(interval):
                return False

            remaining -= (
                time.perf_counter() - before
            ) * speed

        return not self.stop_event.is_set()

    @staticmethod
    def _key_id(data):
        if not isinstance(data, dict):
            raise ValueError("Invalid keyboard event")

        key_type = data.get("type")

        if key_type == "special":
            return "special", str(data.get("value"))

        if key_type == "code":
            vk = data.get("vk")

            if vk is not None:
                return "vk", str(int(vk))

            return "char", str(data.get("char", ""))

        raise ValueError("Unknown keyboard event")

    @staticmethod
    def _decode_key(data):
        if not isinstance(data, dict):
            raise ValueError("Invalid keyboard event")

        key_type = data.get("type")

        if key_type == "special":
            name = data.get("value")

            if not isinstance(name, str):
                raise ValueError("Invalid special key")

            key = getattr(keyboard.Key, name, None)

            if key is None:
                raise ValueError(f"Unknown key: {name}")

            return key

        if key_type == "code":
            vk = data.get("vk")

            if vk is not None:
                try:
                    vk = int(vk)
                except (TypeError, ValueError):
                    raise ValueError("Invalid virtual key")

                if not 0 <= vk <= 0xFFFF:
                    raise ValueError("Invalid virtual key")

                return keyboard.KeyCode.from_vk(vk)

            char = data.get("char")

            if isinstance(char, str) and len(char) == 1:
                return keyboard.KeyCode.from_char(char)

        raise ValueError("Invalid keyboard key")

    @staticmethod
    def _has_held_modifier(held_keys):
        modifier_names = {
            "shift", "shift_l", "shift_r",
            "ctrl", "ctrl_l", "ctrl_r",
            "alt", "alt_l", "alt_r", "alt_gr",
            "cmd", "cmd_l", "cmd_r",
        }

        for key in held_keys.values():
            if getattr(key, "name", None) in modifier_names:
                return True

        return False

    def run(self, filename, repeats):
        mouse_controller = mouse.Controller()
        keyboard_controller = keyboard.Controller()

        held_buttons = set()
        held_keys = {}

        buttons = {
            "left": mouse.Button.left,
            "right": mouse.Button.right,
            "middle": mouse.Button.middle,
        }

        def release_all():
            for button in list(held_buttons):
                try:
                    mouse_controller.release(button)
                except Exception:
                    pass
            held_buttons.clear()

            for key in list(held_keys.values()):
                try:
                    keyboard_controller.release(key)
                except Exception:
                    pass
            held_keys.clear()

        try:
            if filename.stat().st_size > 100_000_000:
                raise ValueError("Project is too large")

            project = json.loads(
                filename.read_text(encoding="utf-8")
            )

            if project.get("format") != "HoneyFlow":
                raise ValueError("Invalid project")

            screen_info = project.get("screen", {})
            raw_source_monitors = (
                screen_info.get("monitors", [])
                if isinstance(screen_info, dict)
                else []
            )

            source_monitors = normalize_display_layout(
                raw_source_monitors
            )
            target_monitors = normalize_display_layout(
                get_display_layout()
            )

            events = project.get("events", [])
            duration = float(project.get("duration", 0))

            if not isinstance(events, list):
                raise ValueError("Invalid events")

            if not math.isfinite(duration) or duration < 0:
                raise ValueError("Invalid duration")

            if not events:
                return

            cycle = 0

            while not self.stop_event.is_set():
                if repeats and cycle >= repeats:
                    break

                cycle += 1
                previous = 0.0

                for event in events:
                    if self.stop_event.is_set():
                        return

                    if not isinstance(event, (list, tuple)) or len(event) < 2:
                        raise ValueError("Invalid event")

                    timestamp = float(event[0])

                    if (
                        not math.isfinite(timestamp)
                        or timestamp < previous
                        or timestamp > duration + 0.2
                    ):
                        raise ValueError("Invalid timeline")

                    if not self.wait_for(timestamp - previous):
                        return

                    previous = timestamp
                    kind = event[1]

                    if kind in ("key_down", "key_up"):
                        if len(event) < 3:
                            raise ValueError("Invalid keyboard event")

                        key_data = event[2]
                        key_id = self._key_id(key_data)

                        if kind == "key_down":
                            char = key_data.get("char")
                            can_type_text = (
                                key_data.get("type") == "code"
                                and isinstance(char, str)
                                and len(char) == 1
                                and char.isprintable()
                                and not self._has_held_modifier(held_keys)
                            )

                            if can_type_text:
                                try:
                                    keyboard_controller.type(char)
                                    continue
                                except Exception:
                                    pass

                            key = self._decode_key(key_data)
                            keyboard_controller.press(key)
                            held_keys[key_id] = key

                        else:
                            key = held_keys.pop(key_id, None)

                            if key is not None:
                                keyboard_controller.release(key)

                        continue

                    if kind not in ("move", "click", "scroll"):
                        raise ValueError("Unknown action")

                    if len(event) < 4:
                        raise ValueError("Invalid mouse event")

                    x = int(event[2])
                    y = int(event[3])

                    if abs(x) > 100000 or abs(y) > 100000:
                        raise ValueError("Invalid position")

                    x, y = remap_recorded_point(
                        x,
                        y,
                        source_monitors,
                        target_monitors,
                    )

                    mouse_controller.position = (x, y)

                    if kind == "click":
                        if len(event) < 6:
                            raise ValueError("Invalid click event")

                        button = buttons.get(event[4])

                        if button is None:
                            raise ValueError("Unknown mouse button")

                        if event[5] is True:
                            mouse_controller.press(button)
                            held_buttons.add(button)

                        elif event[5] is False and button in held_buttons:
                            mouse_controller.release(button)
                            held_buttons.discard(button)

                    elif kind == "scroll":
                        if len(event) < 6:
                            raise ValueError("Invalid scroll event")

                        dx = max(-100, min(100, int(event[4])))
                        dy = max(-100, min(100, int(event[5])))

                        mouse_controller.scroll(dx, dy)

                release_all()

                # Після останнього циклу не чекаємо зайвий час.
                if repeats and cycle >= repeats:
                    break

                remaining = max(0.0, duration - previous)

                if not self.wait_for(remaining):
                    return

                if self.stop_event.wait(0.05):
                    return

        except Exception as exc:
            self.signals.error.emit(str(exc))

        finally:
            release_all()
            self.signals.finished.emit()


# ==========================================================
# VIDEO PLAYER
# ==========================================================

class VideoPlayer(QWidget):

    def __init__(self):
        super().__init__()

        self.setWindowTitle("HoneyFlow Player")
        self.resize(960, 600)

        self.player = QMediaPlayer(self)
        self.audio = QAudioOutput(self)
        self.player.setAudioOutput(self.audio)

        self.video = QVideoWidget()
        self.player.setVideoOutput(self.video)

        layout = QVBoxLayout(self)
        layout.addWidget(self.video, 1)

        self.timeline = QSlider(Qt.Orientation.Horizontal)
        layout.addWidget(self.timeline)

        controls = QHBoxLayout()

        for text, function in [
            ("▶", self.player.play),
            ("❚❚", self.player.pause),
            ("■", self.player.stop),
            ("−10", lambda: self.seek(-10000)),
            ("+10", lambda: self.seek(10000)),
        ]:
            button = HoneyButton(text, height=58)
            button.clicked.connect(function)
            controls.addWidget(button)

        self.time_label = QLabel("00:00 / 00:00")
        controls.addWidget(self.time_label)

        self.rate = QComboBox()

        for speed in (0.25, 0.5, 0.75, 1, 1.25, 1.5, 2, 3, 4, 5):
            self.rate.addItem(f"{speed}×", speed)

        self.rate.setCurrentIndex(3)
        self.rate.currentIndexChanged.connect(self.change_speed)
        controls.addWidget(self.rate)

        fullscreen = HoneyButton("⛶", height=58)
        fullscreen.clicked.connect(self.toggle_fullscreen)
        controls.addWidget(fullscreen)

        layout.addLayout(controls)

        self.timeline.sliderMoved.connect(self.player.setPosition)

        self.player.durationChanged.connect(
            lambda value: self.timeline.setRange(0, value)
        )
        self.player.positionChanged.connect(self.update_time)

    def open(self, filename, speed, repeats):
        self.player.stop()
        self.player.setSource(
            QUrl.fromLocalFile(str(filename.resolve()))
        )
        self.player.setPlaybackRate(speed)

        index = self.rate.findData(speed)
        if index >= 0:
            self.rate.setCurrentIndex(index)

        self.show()
        self.raise_()
        self.player.play()

    def change_speed(self):
        self.player.setPlaybackRate(
            float(self.rate.currentData())
        )

    def seek(self, difference):
        self.player.setPosition(
            max(
                0,
                min(
                    self.player.duration(),
                    self.player.position() + difference,
                ),
            )
        )

    def update_time(self, value):
        if not self.timeline.isSliderDown():
            self.timeline.setValue(value)

        def fmt(milliseconds):
            seconds = milliseconds // 1000
            return f"{seconds // 60:02}:{seconds % 60:02}"

        self.time_label.setText(
            f"{fmt(value)} / {fmt(self.player.duration())}"
        )

    def toggle_fullscreen(self):
        if self.isFullScreen():
            self.showNormal()
        else:
            self.showFullScreen()

    def keyPressEvent(self, event):
        if event.key() == Qt.Key.Key_Escape:
            self.showNormal()
        else:
            super().keyPressEvent(event)

    def closeEvent(self, event):
        self.player.stop()
        event.accept()


# ==========================================================
# DISCLAIMER
# ==========================================================

class DisclaimerDialog(QDialog):

    def __init__(self, language):
        super().__init__()

        self.setWindowTitle(APP_NAME)
        self.setMinimumWidth(540)
        self.resize(580, 390)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(26, 26, 26, 26)
        layout.setSpacing(18)

        title = QLabel("⬡ HoneyFlow")
        title.setObjectName("title")
        layout.addWidget(title)

        self.combo = QComboBox()

        for code, name in LANGUAGES.items():
            self.combo.addItem(name, code)

        self.combo.setCurrentIndex(self.combo.findData(language))
        layout.addWidget(self.combo)

        self.description = QLabel()
        self.description.setWordWrap(True)
        self.description.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse
        )
        layout.addWidget(self.description, 1)

        self.checkbox = QCheckBox()
        layout.addWidget(self.checkbox)

        self.accept_button = HoneyButton(
            "",
            "#ffca62",
            "#291b03",
        )
        self.accept_button.clicked.connect(self.accept)
        layout.addWidget(self.accept_button)

        self.combo.currentIndexChanged.connect(self.translate)
        self.translate()

    def translate(self):
        self.language = self.combo.currentData()
        self.description.setText(DISCLAIMER[self.language])
        self.checkbox.setText(TEXT[self.language]["hide"])
        self.accept_button.setText(TEXT[self.language]["continue"])


# ==========================================================
# MAIN WINDOW
# ==========================================================

class HoneyFlow(QWidget):

    def __init__(self, settings):
        super().__init__()

        self.settings = settings
        self.language = self.settings.value("language", "uk", str)
        self.state = "ready"

        self.speed = self.settings.value("speed", 100, int) / 100
        self.repeats = self.settings.value("repeats", 1, int)
        self.mode = self.settings.value("mode", 2, int)
        self.fps = self.settings.value("fps", 30, int)
        self.quality = self.settings.value("quality", 1080, int)
        self.top = self.settings.value("top", False, bool)

        self.project = None
        self.started = 0.0

        self.signals = Signals()
        self.recorder = Recorder(self.signals)
        self.macro_player = MacroPlayer(self.signals)
        self.video_player = VideoPlayer()

        self.signals.command.connect(self.command)
        self.signals.finished.connect(self.finished)
        self.signals.error.connect(self.error)

        self.hotkeys = {
            "record": self.settings.value("hk_record", "f6", str),
            "play": self.settings.value("hk_play", "f7", str),
            "stop": self.settings.value("hk_stop", "f8", str),
        }

        self.held_hotkeys = set()
        self.listener = None

        self.setWindowTitle(f"{APP_NAME} — {VERSION}")
        self.resize(840, 245)

        self.setWindowFlag(
            Qt.WindowType.WindowStaysOnTopHint,
            self.top,
        )

        self.build_ui()
        self.translate()
        self.start_hotkeys()

        self.timer = QTimer(self)
        self.timer.setInterval(80)
        self.timer.timeout.connect(self.refresh)
        self.timer.start()

    def t(self, key):
        return TEXT[self.language].get(key, key)

    def build_ui(self):
        root = QVBoxLayout(self)
        root.setContentsMargins(20, 16, 20, 16)
        root.setSpacing(12)

        header = QHBoxLayout()

        title = QLabel("⬡ HoneyFlow")
        title.setObjectName("title")
        header.addWidget(title)

        beta = QLabel("Beta")
        beta.setObjectName("muted")
        header.addWidget(beta)
        header.addStretch()

        self.info_button = HoneyButton("ⓘ", height=52)
        self.info_button.setMaximumWidth(70)
        self.info_button.clicked.connect(self.info)
        header.addWidget(self.info_button)

        root.addLayout(header)

        buttons = QHBoxLayout()
        buttons.setSpacing(2)

        self.buttons = {}
        self.symbols = {}

        actions = [
            ("open", "📂", "#344158", "#ffffff", self.open_project),
            ("save", "💾", "#344158", "#ffffff", self.save_as),
            ("record", "●", "#ff687e", "#380b16", self.record),
            ("play", "▶", "#ffca62", "#291b04", self.play),
            ("stop", "■", "#485a76", "#ffffff", self.stop),
            ("speed", "⏩", "#344158", "#ffffff", self.speed_dialog),
            ("settings", "⚙", "#344158", "#ffffff", self.options),
        ]

        for key, symbol, color, foreground, action in actions:
            button = HoneyButton(
                symbol,
                color,
                foreground,
                78,
            )
            button.clicked.connect(action)

            self.buttons[key] = button
            self.symbols[key] = symbol
            buttons.addWidget(button)

        root.addLayout(buttons)

        status_frame = QFrame()
        status_frame.setObjectName("card")

        status = QHBoxLayout(status_frame)
        status.setContentsMargins(17, 13, 17, 13)

        self.status = QLabel()
        self.time_label = QLabel("00:00:00")
        self.repeat_label = QLabel()
        self.speed_label = QLabel()

        status.addWidget(self.status)
        status.addStretch()
        status.addWidget(self.time_label)
        status.addStretch()
        status.addWidget(self.repeat_label)
        status.addSpacing(20)
        status.addWidget(self.speed_label)

        root.addWidget(status_frame)

        self.filename = QLabel("")
        self.filename.setObjectName("muted")
        root.addWidget(self.filename)

    def translate(self):
        for key, button in self.buttons.items():
            button.setText(f"{self.symbols[key]}  {self.t(key)}")
            button.setToolTip(self.t(key))

        self.info_button.setToolTip(self.t("info"))
        self.refresh()

    def start_hotkeys(self):
        if self.listener:
            try:
                self.listener.stop()
            except Exception:
                pass

        self.held_hotkeys.clear()

        def pressed(key):
            name = getattr(key, "name", None)

            if name is None or name in self.held_hotkeys:
                return

            for action, assigned in self.hotkeys.items():
                if name == assigned:
                    self.held_hotkeys.add(name)
                    self.signals.command.emit(action)
                    break

        def released(key):
            name = getattr(key, "name", None)

            if name:
                self.held_hotkeys.discard(name)

        self.listener = keyboard.Listener(
            on_press=pressed,
            on_release=released,
        )
        self.listener.start()

    def command(self, command):
        if command == "stop":
            self.stop()
            return

        if QApplication.activeModalWidget() is not None:
            return

        if command == "record":
            self.record()
        elif command == "play":
            self.play()

    def set_state(self, state):
        self.state = state
        idle = state == "ready"

        for key in ("open", "save", "settings"):
            self.buttons[key].setEnabled(idle)

        self.buttons["record"].setEnabled(
            state in ("ready", "recording")
        )
        self.buttons["play"].setEnabled(
            state in ("ready", "playing")
        )
        self.buttons["speed"].setEnabled(
            state in ("ready", "playing")
        )
        self.info_button.setEnabled(idle)

        self.refresh()

    def refresh(self):
        if self.state == "recording":
            color = "#ff687e"
        elif self.state == "playing":
            color = "#ffca62"
        else:
            color = "#61e0ac"

        self.status.setText(f"●  {self.t(self.state)}")
        self.status.setStyleSheet(
            f"color: {color}; font-weight: 600;"
        )

        if self.state in ("recording", "playing"):
            elapsed = int(time.perf_counter() - self.started)
            self.time_label.setText(
                f"{elapsed // 3600:02}:"
                f"{elapsed // 60 % 60:02}:"
                f"{elapsed % 60:02}"
            )

        repeat_text = "∞" if self.repeats == 0 else str(self.repeats)
        self.repeat_label.setText(f"↻ {repeat_text}")
        self.speed_label.setText(f"⏩ {self.speed:.2f}×")

        if self.isVisible() and not self.isMinimized():
            rect = wintypes.RECT()

            ctypes.windll.user32.GetWindowRect(
                ctypes.c_void_p(int(self.winId())),
                ctypes.byref(rect),
            )

            self.recorder.excluded_rect = (
                rect.left,
                rect.top,
                rect.right,
                rect.bottom,
            )
        else:
            self.recorder.excluded_rect = None

    def record(self):
        if self.state == "recording":
            self.stop()
            return

        if self.state != "ready":
            return

        self.video_player.player.stop()
        self.started = time.perf_counter()
        self.set_state("recording")

        try:
            self.recorder.ignored_keys = {
                str(key).casefold()
                for key in self.hotkeys.values()
                if key
            }

            self.recorder.start(
                self.mode,
                self.fps,
                self.quality,
            )

            self.project = self.recorder.folder
            self.filename.setText(self.project.name)

        except Exception as exc:
            self.set_state("ready")
            self.error(str(exc))

    def stop(self):
        self.video_player.player.stop()

        if self.state == "recording":
            self.set_state("finishing")

            def finish_recording():
                try:
                    self.recorder.stop()
                except Exception as exc:
                    self.signals.error.emit(str(exc))
                finally:
                    self.signals.finished.emit()

            threading.Thread(
                target=finish_recording,
                daemon=True,
            ).start()

        elif self.state == "playing":
            self.macro_player.stop()

    def finished(self):
        self.set_state("ready")

        if self.project:
            self.filename.setText(str(self.project))

    def open_project(self):
        filename, _ = QFileDialog.getOpenFileName(
            self,
            self.t("open"),
            str(RECORDINGS),
            "HoneyFlow (project.json *.hflow *.mp4 *.wav)",
        )

        if not filename:
            return

        path = Path(filename)

        if path.suffix.lower() == ".mp4":
            self.video_player.open(path, self.speed, self.repeats)
            return

        if path.suffix.lower() == ".wav":
            try:
                os.startfile(str(path))
            except Exception as exc:
                self.error(str(exc))
            return

        self.project = path.parent
        self.filename.setText(str(self.project))

    def save_as(self):
        if not self.project or not self.project.exists():
            self.message(self.t("empty"))
            return

        video = self.project / "video.mp4"
        audio = self.project / "audio.wav"

        if not video.exists() and not audio.exists():
            self.save_project_copy()
            return

        dialog = QMessageBox(self)
        dialog.setWindowTitle(self.t("save"))
        dialog.setText("Вибери, що зберегти:")

        mp4_button = None
        wav_button = None

        if video.exists():
            mp4_button = dialog.addButton(
                "Зберегти відео MP4",
                QMessageBox.ButtonRole.ActionRole,
            )

        if audio.exists():
            wav_button = dialog.addButton(
                "Зберегти звук WAV",
                QMessageBox.ButtonRole.ActionRole,
            )

        project_button = dialog.addButton(
            "Зберегти весь проєкт",
            QMessageBox.ButtonRole.ActionRole,
        )

        dialog.addButton(QMessageBox.StandardButton.Cancel)
        dialog.exec()

        selected = dialog.clickedButton()

        if mp4_button is not None and selected == mp4_button:
            self.export_media_file(video)
        elif wav_button is not None and selected == wav_button:
            self.export_media_file(audio)
        elif selected == project_button:
            self.save_project_copy()

    def export_media_file(self, source):
        extension = source.suffix.lower()

        if extension == ".mp4":
            description = "Відео MP4"
        elif extension == ".wav":
            description = "Аудіо WAV"
        else:
            self.error("Невідомий формат файлу")
            return

        filename, _ = QFileDialog.getSaveFileName(
            self,
            "Експортувати файл",
            str(RECORDINGS / source.name),
            f"{description} (*{extension})",
        )

        if not filename:
            return

        destination = Path(filename)

        if destination.suffix.lower() != extension:
            destination = destination.with_suffix(extension)

        try:
            destination.parent.mkdir(parents=True, exist_ok=True)

            if source.resolve() == destination.resolve():
                self.message(f"Файл уже збережений тут:\n{destination}")
                return

            shutil.copy2(source, destination)
            self.message(f"{self.t('saved')}:\n{destination}")

        except Exception as exc:
            self.error(str(exc))

    def save_project_copy(self):
        if not self.project or not self.project.exists():
            self.message(self.t("empty"))
            return

        filename, _ = QFileDialog.getSaveFileName(
            self,
            self.t("save"),
            str(RECORDINGS / "MyProject"),
        )

        if not filename:
            return

        destination = Path(filename)

        try:
            if destination.exists():
                raise FileExistsError(str(destination))

            destination.mkdir(parents=True)

            for name in (
                "project.json",
                "macro.hflow",
                "video.mp4",
                "audio.wav",
            ):
                source = self.project / name

                if source.is_file():
                    shutil.copy2(source, destination / name)

            self.project = destination
            self.filename.setText(str(destination))
            self.message(self.t("saved"))

        except Exception as exc:
            self.error(str(exc))

    def play(self):
        if self.state == "playing":
            self.stop()
            return

        if self.state != "ready":
            return

        if not self.project:
            self.message(self.t("empty"))
            return

        video = self.project / "video.mp4"
        macro = self.project / "macro.hflow"

        if not video.exists() and not macro.exists():
            self.message(self.t("empty"))
            return

        dialog = QDialog(self)
        dialog.setMinimumWidth(380)
        dialog.setWindowTitle(self.t("play"))

        layout = QVBoxLayout(dialog)
        layout.setContentsMargins(22, 22, 22, 22)

        title = QLabel(self.t("play"))
        title.setObjectName("title")
        layout.addWidget(title)

        if video.exists():
            video_button = HoneyButton(
                "▶  " + self.t("video"),
                "#ffca62",
                "#291b03",
            )
            video_button.clicked.connect(lambda: dialog.done(10))
            layout.addWidget(video_button)

        if macro.exists():
            macro_button = HoneyButton(
                "◉  " + self.t("macro")
            )
            macro_button.clicked.connect(lambda: dialog.done(20))
            layout.addWidget(macro_button)

        cancel = HoneyButton(self.t("cancel"))
        cancel.clicked.connect(dialog.reject)
        layout.addWidget(cancel)

        result = dialog.exec()

        if result == 10:
            self.video_player.open(video, self.speed, self.repeats)

        elif result == 20:
            answer = QMessageBox.question(
                self,
                APP_NAME,
                self.t("confirm")
                + "\n\n"
                + self.t("emergency")
                + ": "
                + self.hotkeys["stop"].upper(),
            )

            if answer != QMessageBox.StandardButton.Yes:
                return

            self.started = time.perf_counter()
            self.set_state("playing")

            self.macro_player.start(
                macro,
                self.speed,
                self.repeats,
            )

    def speed_dialog(self):
        dialog = QDialog(self)
        dialog.setWindowTitle(self.t("speed"))
        dialog.setMinimumWidth(440)

        layout = QVBoxLayout(dialog)
        layout.setContentsMargins(24, 24, 24, 24)
        layout.setSpacing(14)

        value = QLabel(f"{self.speed:.2f}×")
        value.setObjectName("title")
        value.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(value)

        slider = QSlider(Qt.Orientation.Horizontal)
        slider.setRange(25, 500)
        slider.setValue(round(self.speed * 100))
        layout.addWidget(slider)

        def change_speed(number):
            self.speed = number / 100
            value.setText(f"{self.speed:.2f}×")
            self.macro_player.speed = self.speed
            self.video_player.player.setPlaybackRate(self.speed)
            self.settings.setValue("speed", number)
            self.refresh()

        slider.valueChanged.connect(change_speed)

        presets = QGridLayout()

        for index, number in enumerate(
            (25, 50, 100, 150, 200, 300, 400, 500)
        ):
            button = HoneyButton(
                f"{number / 100:g}×",
                height=55,
            )
            button.clicked.connect(
                lambda checked=False, n=number: slider.setValue(n)
            )
            presets.addWidget(button, index // 4, index % 4)

        layout.addLayout(presets)
        layout.addWidget(QLabel(self.t("repeat")))

        repeat = QSpinBox()
        repeat.setRange(1, 999999)
        repeat.setValue(max(1, self.repeats))
        layout.addWidget(repeat)

        infinite = QCheckBox("∞  " + self.t("infinite"))
        infinite.setChecked(self.repeats == 0)
        repeat.setEnabled(not infinite.isChecked())
        infinite.toggled.connect(
            lambda checked: repeat.setEnabled(not checked)
        )
        layout.addWidget(infinite)

        save = HoneyButton(
            self.t("save"),
            "#ffca62",
            "#291b03",
        )

        def apply():
            self.repeats = 0 if infinite.isChecked() else repeat.value()
            self.settings.setValue("repeats", self.repeats)
            self.refresh()
            dialog.accept()

        save.clicked.connect(apply)
        layout.addWidget(save)
        dialog.exec()

    def options(self):
        dialog = QDialog(self)
        dialog.setWindowTitle(self.t("settings"))
        dialog.setMinimumWidth(460)

        layout = QVBoxLayout(dialog)
        layout.setContentsMargins(24, 20, 24, 20)
        layout.setSpacing(10)

        title = QLabel("⚙  " + self.t("settings"))
        title.setObjectName("title")
        layout.addWidget(title)

        def add_row(text, widget):
            row = QHBoxLayout()
            row.addWidget(QLabel(text))
            row.addStretch()
            row.addWidget(widget)
            layout.addLayout(row)

        mode = QComboBox()
        mode.addItems([
            self.t("macro"),
            self.t("video"),
            self.t("both"),
        ])
        mode.setCurrentIndex(self.mode)
        add_row(self.t("mode"), mode)

        fps = QComboBox()
        for number in (24, 30, 60):
            fps.addItem(str(number), number)
        fps.setCurrentIndex(fps.findData(self.fps))
        add_row("FPS", fps)

        quality = QComboBox()
        quality.addItem("720p", 720)
        quality.addItem("1080p", 1080)
        quality.addItem(self.t("original"), 0)
        quality.setCurrentIndex(quality.findData(self.quality))
        add_row(self.t("quality"), quality)

        language = QComboBox()
        for code, name in LANGUAGES.items():
            language.addItem(name, code)
        language.setCurrentIndex(language.findData(self.language))
        add_row(self.t("language"), language)

        layout.addWidget(QLabel(self.t("hotkeys")))

        hotkey_boxes = {}
        names = {
            "record": self.t("record"),
            "play": self.t("play"),
            "stop": self.t("emergency"),
        }

        for action in ("record", "play", "stop"):
            box = QComboBox()

            for index in range(1, 13):
                box.addItem(f"F{index}", f"f{index}")

            for name in (
                "pause",
                "insert",
                "home",
                "end",
                "scroll_lock",
            ):
                if hasattr(keyboard.Key, name):
                    box.addItem(
                        name.replace("_", " ").title(),
                        name,
                    )

            box.setCurrentIndex(
                max(0, box.findData(self.hotkeys[action]))
            )
            hotkey_boxes[action] = box
            add_row(names[action], box)

        top = QCheckBox(self.t("top"))
        top.setChecked(self.top)
        layout.addWidget(top)

        save = HoneyButton(
            self.t("save"),
            "#ffca62",
            "#291b03",
        )

        def apply():
            selected = {
                action: widget.currentData()
                for action, widget in hotkey_boxes.items()
            }

            if len(set(selected.values())) != 3:
                self.error(
                    self.t("hotkeys") + ": F6 / F7 / F8"
                )
                return

            self.mode = mode.currentIndex()
            self.fps = fps.currentData()
            self.quality = quality.currentData()
            self.language = language.currentData()
            self.top = top.isChecked()
            self.hotkeys = selected

            for action, key in selected.items():
                self.settings.setValue(f"hk_{action}", key)

            for key, value in [
                ("mode", self.mode),
                ("fps", self.fps),
                ("quality", self.quality),
                ("language", self.language),
                ("top", self.top),
            ]:
                self.settings.setValue(key, value)

            self.settings.sync()
            dialog.accept()

            self.setWindowFlag(
                Qt.WindowType.WindowStaysOnTopHint,
                self.top,
            )

            self.show()
            self.start_hotkeys()
            self.translate()

        save.clicked.connect(apply)
        layout.addWidget(save)
        dialog.exec()

    def info(self):
        dialog = QDialog(self)
        dialog.setWindowTitle(self.t("info"))
        dialog.setMinimumWidth(560)
        dialog.resize(620, 500)

        layout = QVBoxLayout(dialog)
        layout.setContentsMargins(24, 24, 24, 24)
        layout.setSpacing(16)

        title = QLabel("⬡ HoneyFlow")
        title.setObjectName("title")
        layout.addWidget(title)

        layout.addWidget(
            QLabel(f"{self.t('version')}: {VERSION}")
        )
        layout.addWidget(
            QLabel(f"{self.t('developer')}: {DEVELOPER}")
        )

        description = QLabel(DISCLAIMER[self.language])
        description.setWordWrap(True)
        description.setObjectName("muted")
        layout.addWidget(description)

        display_info = QLabel(format_display_summary())
        display_info.setWordWrap(True)
        display_info.setObjectName("muted")
        layout.addWidget(display_info)

        close = HoneyButton(
            self.t("close"),
            "#ffca62",
            "#291b03",
        )
        close.clicked.connect(dialog.accept)
        layout.addWidget(close)

        dialog.exec()

    def message(self, text):
        QMessageBox.information(self, APP_NAME, text)

    def error(self, text):
        QMessageBox.warning(self, self.t("error"), text)

    def closeEvent(self, event):
        if self.state == "finishing":
            event.ignore()
            return

        self.timer.stop()
        self.macro_player.stop()

        if self.macro_player.thread:
            self.macro_player.thread.join(timeout=2)

        if self.recorder.recording:
            try:
                self.recorder.stop()
            except Exception as exc:
                self.error(str(exc))

        if self.listener:
            self.listener.stop()

        self.video_player.close()
        self.settings.sync()
        event.accept()


# ==========================================================
# START
# ==========================================================

def main():
    app = QApplication(sys.argv)

    app.setApplicationName(APP_NAME)
    app.setApplicationVersion(VERSION)
    app.setStyle("Fusion")
    app.setStyleSheet(STYLE)
    app.setWindowIcon(make_icon())

    settings = QSettings(
        QSettings.Format.IniFormat,
        QSettings.Scope.UserScope,
        "HoneyFlow",
        "HoneyFlow",
    )

    language = settings.value("language", "uk", str)

    if language not in LANGUAGES:
        language = "uk"
        settings.setValue("language", language)

    hidden = settings.value("hide_disclaimer", False, bool)

    if not hidden:
        disclaimer = DisclaimerDialog(language)

        if disclaimer.exec() != QDialog.DialogCode.Accepted:
            return 0

        settings.setValue("language", disclaimer.language)
        settings.setValue(
            "hide_disclaimer",
            disclaimer.checkbox.isChecked(),
        )
        settings.sync()

    window = HoneyFlow(settings)
    window.show()

    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
    