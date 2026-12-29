#!/usr/bin/env python3
"""Qt control panel for the local Codex bridge."""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import time
import urllib.request
from dataclasses import dataclass
from pathlib import Path

from PySide6.QtCore import QPointF, QRectF, QSize, QThread, QTimer, QUrl, Qt, Signal
from PySide6.QtGui import (
    QColor,
    QDesktopServices,
    QFont,
    QGuiApplication,
    QImage,
    QLinearGradient,
    QPainter,
    QPainterPath,
    QPen,
)
from PySide6.QtWidgets import (
    QApplication,
    QComboBox,
    QFileDialog,
    QFrame,
    QGridLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMainWindow,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QStackedWidget,
    QToolTip,
    QVBoxLayout,
    QWidget,
)

import bridge
import system_proxy
import usage

PROJECT_DIR = Path(__file__).resolve().parent
BRIDGE_SCRIPT = PROJECT_DIR / "bridge.py"
DEFAULT_KEYS_FILE = PROJECT_DIR / "local-keys.env"
PORTABLE_KEY_NAMES = (
    "API_GPT_DEEPSEEK",
    bridge.TOKEN_PLAN_KEY_ENV,
    "ALIBABA_CLOUD_ACCESS_KEY_ID",
    "ALIBABA_CLOUD_ACCESS_KEY_SECRET",
)
PORTABLE_KEY_LABELS = {
    "API_GPT_DEEPSEEK": "DeepSeek API Key",
    bridge.TOKEN_PLAN_KEY_ENV: "Token Plan API Key",
    "ALIBABA_CLOUD_ACCESS_KEY_ID": "阿里云 AccessKey ID",
    "ALIBABA_CLOUD_ACCESS_KEY_SECRET": "阿里云 AccessKey Secret",
}
PORTABLE_KEY_ALIASES = {
    "DEEPSEEK_API_KEY": "API_GPT_DEEPSEEK",
    "DEEPSEEK_KEY": "API_GPT_DEEPSEEK",
    "TOKEN_PLAN_API_KEY": bridge.TOKEN_PLAN_KEY_ENV,
    "TOKEN_PLAN_KEY": bridge.TOKEN_PLAN_KEY_ENV,
    "ALIYUN_ACCESS_KEY_ID": "ALIBABA_CLOUD_ACCESS_KEY_ID",
    "ALIYUN_ACCESS_KEY_SECRET": "ALIBABA_CLOUD_ACCESS_KEY_SECRET",
}
LOGIN_LINE = re.compile(r"Please visit (\S+) and enter code (\S+) to authenticate\.")
SPEED_CHART_SAMPLES = 120
SPEED_CHART_SEED_SECONDS = 300
SPEED_CHART_SIZE_HINT = QSize(640, 178)
SPEED_ACCENT = QColor("#2563eb")
SPEED_GRID = QColor("#e2e8f0")
SPEED_TEXT = QColor("#64748b")
SPEED_BG = QColor("#ffffff")
SPEED_HEATMAP_COLS = 360
SPEED_HEATMAP_ROWS = 24
SPEED_HEATMAP_BUCKET_SECONDS = 10
SPEED_HEATMAP_SIZE_HINT = QSize(640, 176)
SPEED_HEATMAP_COLORS = (
    "#ebedf0",
    "#fee2e2",
    "#fecaca",
    "#fca5a5",
    "#f87171",
    "#dc2626",
    "#991b1b",
)
SPEED_HEATMAP_LABELS = ("0", "100", "200", "300", "400", "500", ">500")


def _heatmap_level(value: float) -> int:
    if value <= 0:
        return 0
    for level, threshold in enumerate((100, 200, 300, 400, 500), start=1):
        if value <= threshold:
            return level
    return len(SPEED_HEATMAP_COLORS) - 1


class SpeedSeries:
    """Rolling series of sampled output token speeds (tok/s)."""

    def __init__(self, limit: int = SPEED_CHART_SAMPLES) -> None:
        self._limit = max(2, limit)
        self._points: list[tuple[float, float]] = []

    def points(self) -> list[tuple[float, float]]:
        return list(self._points)

    def _append(self, timestamp: float, value: float) -> None:
        if self._points and timestamp <= self._points[-1][0]:
            timestamp = self._points[-1][0] + 1.0
        self._points.append((timestamp, value))

    def update(self, snapshot: dict | None, now: float | None = None) -> bool:
        speed = snapshot.get("speed") if isinstance(snapshot, dict) else None
        if not isinstance(speed, dict):
            return False
        now = float(time.time() if now is None else now)
        changed = False
        if not self._points:
            for item in speed.get("recent") or []:
                if not isinstance(item, dict):
                    continue
                ts = item.get("completed_at")
                value = item.get("tokens_per_second")
                if (
                    isinstance(ts, (int, float))
                    and isinstance(value, (int, float))
                    and value > 0
                    and now - float(ts) <= SPEED_CHART_SEED_SECONDS
                ):
                    self._append(float(ts), float(value))
                    changed = True
        live = speed.get("live")
        live_value = None
        if isinstance(live, dict):
            value = live.get("tokens_per_second")
            if (
                not isinstance(value, bool)
                and isinstance(value, (int, float))
                and value >= 0
            ):
                live_value = float(value)
        if live_value is not None:
            self._append(now, live_value)
            changed = True
        else:
            latest = speed.get("latest")
            if isinstance(latest, dict):
                value = latest.get("tokens_per_second")
                if isinstance(value, (int, float)) and value > 0:
                    self._append(now, float(value))
                    changed = True
        if len(self._points) > self._limit:
            self._points = self._points[-self._limit:]
        return changed


def _speed_stats(points: list[tuple[float, float]]) -> tuple[float, float, float]:
    if not points:
        return 0.0, 0.0, 0.0
    speeds = [max(0.0, float(value)) for _, value in points]
    active = [value for value in speeds if value > 0]
    average = sum(active) / len(active) if active else 0.0
    return speeds[-1], max(speeds), average


def _nice_ceiling(value: float) -> float:
    if value <= 0:
        return 10.0
    exponent = 10 ** int(len(str(int(value))) - 1) if value >= 1 else 0.1
    for multiplier in (1, 2, 5, 10):
        candidate = multiplier * exponent
        if candidate >= value:
            return candidate
    return 10 * exponent


def _smooth_curve(points: list[QPointF], top: float, bottom: float) -> QPainterPath:
    path = QPainterPath(points[0])
    if len(points) == 1:
        return path
    for index in range(len(points) - 1):
        previous = points[max(index - 1, 0)]
        start = points[index]
        end = points[index + 1]
        following = points[min(index + 2, len(points) - 1)]
        control1 = QPointF(
            start.x() + (end.x() - previous.x()) / 6.0,
            min(bottom, max(top, start.y() + (end.y() - previous.y()) / 6.0)),
        )
        control2 = QPointF(
            end.x() - (following.x() - start.x()) / 6.0,
            min(bottom, max(top, end.y() - (following.y() - start.y()) / 6.0)),
        )
        path.cubicTo(control1, control2, end)
    return path


class SpeedChart(QWidget):
    """Smooth token-speed line chart painted directly with QPainter."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._points: list[tuple[float, float]] = []
        self.setMinimumHeight(150)
        self.setObjectName("speedChart")

    def sizeHint(self) -> QSize:
        return SPEED_CHART_SIZE_HINT

    def set_points(self, points: list[tuple[float, float]]) -> None:
        self._points = list(points)
        self.update()

    def points(self) -> list[tuple[float, float]]:
        return list(self._points)

    def paintEvent(self, event) -> None:  # noqa: N802
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.fillRect(self.rect(), SPEED_BG)

        width = float(self.width())
        height = float(self.height())
        left, right, top, bottom = 52.0, 18.0, 30.0, 24.0
        plot_left, plot_right = left, max(left + 1.0, width - right)
        plot_top, plot_bottom = top, max(top + 1.0, height - bottom)

        label_font = QFont(self.font())
        label_font.setPointSizeF(max(7.5, label_font.pointSizeF() - 1.5))
        painter.setFont(label_font)

        if not self._points:
            painter.setPen(SPEED_TEXT)
            painter.drawText(
                self.rect(),
                Qt.AlignmentFlag.AlignCenter,
                "暂无速度数据，完成一轮对话后将显示曲线",
            )
            painter.end()
            return

        latest_speed, peak_speed, average_speed = _speed_stats(self._points)
        axis_max = _nice_ceiling(peak_speed)
        timestamps = [ts for ts, _ in self._points]
        time_min = min(timestamps)
        time_max = max(timestamps)
        time_span = time_max - time_min

        painter.setPen(QPen(SPEED_GRID, 1))
        for step in range(5):
            ratio = step / 4.0
            y = plot_bottom - (plot_bottom - plot_top) * ratio
            painter.drawLine(QPointF(plot_left, y), QPointF(plot_right, y))
            painter.setPen(SPEED_TEXT)
            value = axis_max * ratio
            label = f"{value:.0f}" if abs(value - round(value)) < 0.05 else f"{value:.1f}"
            painter.drawText(
                QRectF(6.0, y - 8.0, left - 12.0, 16.0),
                int(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter),
                label,
            )
            painter.setPen(QPen(SPEED_GRID, 1))

        plot_points: list[QPointF] = []
        for index, (timestamp, speed) in enumerate(self._points):
            if time_span > 0:
                x_ratio = (timestamp - time_min) / time_span
            elif len(self._points) > 1:
                x_ratio = index / (len(self._points) - 1)
            else:
                x_ratio = 0.5
            x = plot_left + (plot_right - plot_left) * x_ratio
            y = plot_bottom - (plot_bottom - plot_top) * (speed / axis_max)
            plot_points.append(QPointF(x, y))

        curve = _smooth_curve(plot_points, plot_top, plot_bottom)
        fill = QPainterPath(curve)
        fill.lineTo(plot_points[-1].x(), plot_bottom)
        fill.lineTo(plot_points[0].x(), plot_bottom)
        fill.closeSubpath()
        gradient = QLinearGradient(0, plot_top, 0, plot_bottom)
        gradient.setColorAt(0.0, QColor(37, 99, 235, 80))
        gradient.setColorAt(1.0, QColor(37, 99, 235, 0))
        painter.fillPath(fill, gradient)

        painter.setPen(QPen(SPEED_ACCENT, 2.2, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
        painter.drawPath(curve)

        marker = plot_points[-1]
        painter.setPen(QPen(QColor("#ffffff"), 2))
        painter.setBrush(SPEED_ACCENT)
        painter.drawEllipse(marker, 4.5, 4.5)

        title_font = QFont(self.font())
        title_font.setPointSizeF(max(8.5, title_font.pointSizeF() - 0.5))
        title_font.setBold(True)
        painter.setFont(title_font)
        painter.setPen(SPEED_ACCENT)
        latest_label = (
            f"最新 {latest_speed:.0f} · 最高 {peak_speed:.0f} · 平均 {average_speed:.0f} tok/s"
        )
        if latest_speed <= 0:
            latest_label += "（空闲）"
        painter.drawText(
            QRectF(left, 0.0, plot_right - left, top - 2.0),
            int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter),
            latest_label,
        )

        painter.setFont(label_font)
        painter.setPen(SPEED_TEXT)
        painter.drawText(
            QRectF(plot_left, 0.0, plot_right - plot_left, top - 2.0),
            int(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter),
            f"近 {len(self._points)} 个采样点",
        )
        start_label = time.strftime("%H:%M:%S", time.localtime(time_min))
        end_label = time.strftime("%H:%M:%S", time.localtime(time_max))
        painter.drawText(
            QPointF(plot_left, plot_bottom + 16.0),
            start_label,
        )
        painter.drawText(
            QPointF(plot_right - 60.0, plot_bottom + 16.0),
            end_label,
        )
        painter.end()



class TokenHeatmap(QWidget):
    """24-hour heatmap of 4-second average token speeds painted with QPainter."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._values: dict[int, float] = {}
        self._now = time.time()
        self._first_hour = (
            int(self._now) // 3600 - (SPEED_HEATMAP_ROWS - 1)
        ) * 3600
        self._image: QImage | None = None
        self._hover: tuple[int, int] | None = None
        self.setMinimumHeight(SPEED_HEATMAP_SIZE_HINT.height())
        self.setMouseTracking(True)
        self.setObjectName("tokenHeatmap")

    def sizeHint(self) -> QSize:
        return SPEED_HEATMAP_SIZE_HINT

    def set_values(self, values, now: float | None = None) -> None:
        now = float(time.time() if now is None else now)
        mapping: dict[int, float] = {}
        for item in values or []:
            if not isinstance(item, (list, tuple)) or len(item) != 2:
                continue
            ts, value = item
            if isinstance(ts, bool) or isinstance(value, bool):
                continue
            if not isinstance(ts, (int, float)) or not isinstance(value, (int, float)):
                continue
            if float(value) <= 0:
                continue
            bucket = int(ts) // SPEED_HEATMAP_BUCKET_SECONDS * SPEED_HEATMAP_BUCKET_SECONDS
            mapping[bucket] = float(value)
        first_hour = (int(now) // 3600 - (SPEED_HEATMAP_ROWS - 1)) * 3600
        if (
            mapping == self._values
            and first_hour == self._first_hour
            and self._image is not None
        ):
            self._now = now
            return
        end_hour = first_hour + SPEED_HEATMAP_ROWS * 3600
        self._values = {
            ts: value for ts, value in mapping.items() if first_hour <= ts < end_hour
        }
        self._now = now
        self._first_hour = first_hour
        self._image = self._build_image()
        self.update()

    def _build_image(self) -> QImage:
        image = QImage(
            SPEED_HEATMAP_COLS,
            SPEED_HEATMAP_ROWS,
            QImage.Format.Format_RGB32,
        )
        image.fill(QColor(SPEED_HEATMAP_COLORS[0]))
        for ts, value in self._values.items():
            hour_start = ts - ts % 3600
            row = (hour_start - self._first_hour) // 3600
            col = (ts - hour_start) // SPEED_HEATMAP_BUCKET_SECONDS
            if 0 <= row < SPEED_HEATMAP_ROWS and 0 <= col < SPEED_HEATMAP_COLS:
                color = QColor(SPEED_HEATMAP_COLORS[_heatmap_level(value)])
                image.setPixelColor(col, row, color)
        return image

    def values(self) -> dict[int, float]:
        return dict(self._values)

    def _plot_rect(self) -> tuple[float, float, float, float]:
        left, right, top, bottom = 44.0, 12.0, 26.0, 20.0
        plot_left = left
        plot_top = top
        plot_width = max(1.0, float(self.width()) - left - right)
        plot_height = max(1.0, float(self.height()) - top - bottom)
        return plot_left, plot_top, plot_width, plot_height

    def cell_at(self, x: float, y: float) -> tuple[int, int] | None:
        plot_left, plot_top, plot_width, plot_height = self._plot_rect()
        if not (
            plot_left <= x < plot_left + plot_width
            and plot_top <= y < plot_top + plot_height
        ):
            return None
        col = int((x - plot_left) / plot_width * SPEED_HEATMAP_COLS)
        row = int((y - plot_top) / plot_height * SPEED_HEATMAP_ROWS)
        col = min(SPEED_HEATMAP_COLS - 1, max(0, col))
        row = min(SPEED_HEATMAP_ROWS - 1, max(0, row))
        return row, col

    def cell_info(self, row: int, col: int) -> tuple[int, float]:
        ts = self._first_hour + row * 3600 + col * SPEED_HEATMAP_BUCKET_SECONDS
        return ts, self._values.get(ts, 0.0)

    def tooltip_for_cell(self, row: int, col: int) -> str:
        ts, speed = self.cell_info(row, col)
        start = time.strftime("%m-%d %H:%M:%S", time.localtime(ts))
        end = time.strftime(
            "%H:%M:%S", time.localtime(ts + SPEED_HEATMAP_BUCKET_SECONDS)
        )
        return f"{start}–{end}  平均 {speed:.1f} tok/s"

    def mouseMoveEvent(self, event) -> None:  # noqa: N802
        cell = self.cell_at(event.position().x(), event.position().y())
        if cell != self._hover:
            self._hover = cell
            self.update()
            if cell is None:
                QToolTip.hideText()
            else:
                QToolTip.showText(
                    event.globalPosition().toPoint(),
                    self.tooltip_for_cell(*cell),
                    self,
                )
        super().mouseMoveEvent(event)

    def leaveEvent(self, event) -> None:  # noqa: N802
        if self._hover is not None:
            self._hover = None
            self.update()
        QToolTip.hideText()
        super().leaveEvent(event)

    def paintEvent(self, event) -> None:  # noqa: N802
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.fillRect(self.rect(), SPEED_BG)
        plot_left, plot_top, plot_width, plot_height = self._plot_rect()
        plot_right = plot_left + plot_width
        plot_bottom = plot_top + plot_height

        label_font = QFont(self.font())
        label_font.setPointSizeF(max(7.5, label_font.pointSizeF() - 1.5))
        painter.setFont(label_font)
        painter.setPen(SPEED_TEXT)
        painter.drawText(
            QRectF(8.0, 0.0, plot_width, 20.0),
            int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter),
            "每点 = 10 秒平均速度（最近 24 小时）",
        )
        metrics = painter.fontMetrics()
        swatch = 10.0
        item_gap = 8.0
        widths = [
            swatch + 4.0 + metrics.horizontalAdvance(label) + item_gap
            for label in SPEED_HEATMAP_LABELS
        ]
        x = plot_right - sum(widths)
        for label, color, item_width in zip(
            SPEED_HEATMAP_LABELS, SPEED_HEATMAP_COLORS, widths
        ):
            painter.fillRect(QRectF(x, 6.0, swatch, swatch), QColor(color))
            painter.setPen(SPEED_TEXT)
            painter.drawText(
                QRectF(x + swatch + 4.0, 2.0, item_width - swatch - 4.0, 18.0),
                int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter),
                label,
            )
            x += item_width

        if self._image is not None:
            painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, False)
            painter.drawImage(
                QRectF(plot_left, plot_top, plot_width, plot_height), self._image
            )
            painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)

        row_height = plot_height / SPEED_HEATMAP_ROWS
        painter.setPen(QPen(QColor(255, 255, 255, 170), 0.7))
        for row in range(1, SPEED_HEATMAP_ROWS):
            y = plot_top + row * row_height
            painter.drawLine(QPointF(plot_left, y), QPointF(plot_right, y))
        painter.setPen(QPen(SPEED_GRID, 1))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawRect(QRectF(plot_left, plot_top, plot_width, plot_height))

        if not self._values:
            painter.setPen(SPEED_TEXT)
            painter.drawText(
                QRectF(plot_left, plot_top, plot_width, plot_height),
                int(Qt.AlignmentFlag.AlignCenter),
                "暂无 24 小时速度数据，生成时每 10 秒记录一个点",
            )

        painter.setFont(label_font)
        painter.setPen(SPEED_TEXT)
        for row in range(0, SPEED_HEATMAP_ROWS, 4):
            hour = time.localtime(self._first_hour + row * 3600).tm_hour
            y = plot_top + (row + 0.5) * row_height
            painter.drawText(
                QRectF(4.0, y - 7.0, plot_left - 10.0, 14.0),
                int(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter),
                f"{hour:02d}:00",
            )
        label_width = 34.0
        for minute in range(0, 61, 10):
            col = min(
                SPEED_HEATMAP_COLS - 1,
                minute * 60 // SPEED_HEATMAP_BUCKET_SECONDS,
            )
            x = plot_left + (col / SPEED_HEATMAP_COLS) * plot_width
            left = min(
                max(plot_left, x - label_width / 2.0),
                plot_right - label_width,
            )
            painter.drawText(
                QRectF(left, plot_bottom + 2.0, label_width, 16.0),
                int(Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignVCenter),
                f"{minute}分",
            )

        if self._hover is not None:
            row, col = self._hover
            col_width = plot_width / SPEED_HEATMAP_COLS
            x = plot_left + col * col_width
            y = plot_top + row * row_height
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.setPen(QPen(QColor("#f97316"), 1.5))
            painter.drawRect(
                QRectF(
                    x - 1.0,
                    y - 1.0,
                    max(3.0, col_width + 2.0),
                    max(3.0, row_height + 2.0),
                )
            )
        painter.end()


def _python_has_modules(python: Path, modules: tuple[str, ...]) -> bool:
    if not python.is_file():
        return False
    code = (
        "import importlib.util, sys\n"
        f"modules = {list(modules)!r}\n"
        "sys.exit(0 if all(importlib.util.find_spec(name) for name in modules) else 1)\n"
    )
    try:
        return subprocess.run([str(python), "-c", code], capture_output=True, check=False).returncode == 0
    except OSError:
        return False


def bridge_python() -> str:
    candidates: list[Path] = []
    override = os.environ.get("CODEX_BRIDGE_PYTHON")
    if override:
        candidates.append(Path(override).expanduser())
    candidates.extend([PROJECT_DIR / ".venv" / "bin" / "python", Path(sys.executable)])
    seen: set[str] = set()
    for candidate in candidates:
        key = str(candidate)
        if key in seen:
            continue
        seen.add(key)
        if _python_has_modules(candidate, ("litellm", "tomlkit", "yaml")):
            return str(candidate)
    return sys.executable


@dataclass
class Status:
    gateway_active: bool
    gateway_models: int
    token_ok: bool
    deepseek_key_ok: bool
    token_plan_key_ok: bool
    aliyun_access_key_ok: bool
    catalog: list[tuple[str, str, str]]
    default_model: str
    service_installed: bool
    usage: dict | None = None


def read_deepseek_key() -> str:
    try:
        for line in bridge.DEEPSEEK_ENV.read_text(encoding="utf-8").splitlines():
            if line.startswith("API_GPT_DEEPSEEK="):
                return line.partition("=")[2].strip()
    except OSError:
        pass
    return ""


def valid_deepseek_key(key: str) -> bool:
    return key.startswith("sk-") and len(key) > 3 and not any(c in key for c in "\r\n")


def save_deepseek_key(key: str) -> None:
    bridge.atomic_write(bridge.DEEPSEEK_ENV, "API_GPT_DEEPSEEK=" + key + "\n")


def read_token_plan_key() -> str:
    return bridge.read_env_value(bridge.TOKEN_PLAN_ENV, bridge.TOKEN_PLAN_KEY_ENV)


def valid_token_plan_key(key: str) -> bool:
    return bridge.valid_token_plan_key(key)


def save_token_plan_key(key: str) -> None:
    bridge.write_env_value(bridge.TOKEN_PLAN_ENV, bridge.TOKEN_PLAN_KEY_ENV, key)


def read_aliyun_credentials() -> tuple[str, str]:
    return (
        bridge.read_env_value(bridge.TOKEN_PLAN_ENV, "ALIBABA_CLOUD_ACCESS_KEY_ID"),
        bridge.read_env_value(bridge.TOKEN_PLAN_ENV, "ALIBABA_CLOUD_ACCESS_KEY_SECRET"),
    )


def valid_aliyun_credentials(access_key_id: str, access_key_secret: str) -> bool:
    return (
        bool(access_key_id)
        and bool(access_key_secret)
        and not any(c in access_key_id + access_key_secret for c in "\r\n")
    )


def save_aliyun_credentials(access_key_id: str, access_key_secret: str) -> None:
    bridge.write_env_value(bridge.TOKEN_PLAN_ENV, "ALIBABA_CLOUD_ACCESS_KEY_ID", access_key_id)
    bridge.write_env_value(bridge.TOKEN_PLAN_ENV, "ALIBABA_CLOUD_ACCESS_KEY_SECRET", access_key_secret)


def _canonical_key_name(name: str) -> str:
    upper = name.strip().upper()
    return PORTABLE_KEY_ALIASES.get(upper, upper)


def parse_portable_keys(text: str) -> dict[str, str]:
    raw: dict[str, str] = {}
    stripped = text.lstrip()
    if stripped.startswith("{"):
        try:
            data = json.loads(text)
        except json.JSONDecodeError as error:
            raise ValueError(f"JSON 格式无效：{error}") from error
        if not isinstance(data, dict):
            raise ValueError("配置文件必须包含 JSON 对象。")
        for key, value in data.items():
            if isinstance(value, str):
                raw[str(key)] = value.strip()
    else:
        for line_number, line in enumerate(text.splitlines(), start=1):
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            if line.startswith("export "):
                line = line[len("export ") :].strip()
            if "=" not in line:
                raise ValueError(f"第 {line_number} 行不是有效的 KEY=VALUE。")
            name, _, value = line.partition("=")
            value = value.strip()
            if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
                value = value[1:-1]
            raw[name.strip()] = value
    keys: dict[str, str] = {}
    for name, value in raw.items():
        canonical = _canonical_key_name(name)
        if canonical in PORTABLE_KEY_NAMES and value:
            keys[canonical] = value
    if not keys:
        raise ValueError("配置文件中没有可导入的 Key。")
    return keys


def validate_portable_keys(keys: dict[str, str]) -> None:
    for name, value in keys.items():
        if any(c in value for c in "\r\n"):
            raise ValueError(f"{PORTABLE_KEY_LABELS.get(name, name)} 不能包含换行。")
    if "API_GPT_DEEPSEEK" in keys and not valid_deepseek_key(keys["API_GPT_DEEPSEEK"]):
        raise ValueError("DeepSeek API key 应以 sk- 开头。")
    if bridge.TOKEN_PLAN_KEY_ENV in keys and not valid_token_plan_key(keys[bridge.TOKEN_PLAN_KEY_ENV]):
        raise ValueError("Token Plan 个人版 API key 应以 sk-sp- 开头。")
    access_key_id = keys.get("ALIBABA_CLOUD_ACCESS_KEY_ID", "")
    access_key_secret = keys.get("ALIBABA_CLOUD_ACCESS_KEY_SECRET", "")
    if (access_key_id or access_key_secret) and not valid_aliyun_credentials(
        access_key_id, access_key_secret
    ):
        raise ValueError("阿里云 AccessKey ID 和 AccessKey Secret 必须同时提供。")


def read_portable_keys(path: Path) -> dict[str, str]:
    return parse_portable_keys(path.read_text(encoding="utf-8"))


def import_portable_keys(path: Path) -> list[str]:
    keys = read_portable_keys(path)
    validate_portable_keys(keys)
    if "API_GPT_DEEPSEEK" in keys:
        bridge.write_env_value(
            bridge.DEEPSEEK_ENV, "API_GPT_DEEPSEEK", keys["API_GPT_DEEPSEEK"]
        )
    if bridge.TOKEN_PLAN_KEY_ENV in keys:
        bridge.write_env_value(
            bridge.TOKEN_PLAN_ENV,
            bridge.TOKEN_PLAN_KEY_ENV,
            keys[bridge.TOKEN_PLAN_KEY_ENV],
        )
    if "ALIBABA_CLOUD_ACCESS_KEY_ID" in keys:
        save_aliyun_credentials(
            keys["ALIBABA_CLOUD_ACCESS_KEY_ID"],
            keys["ALIBABA_CLOUD_ACCESS_KEY_SECRET"],
        )
    return [PORTABLE_KEY_LABELS[name] for name in PORTABLE_KEY_NAMES if name in keys]


def current_portable_keys() -> dict[str, str]:
    keys: dict[str, str] = {}
    deepseek = read_deepseek_key()
    if deepseek:
        keys["API_GPT_DEEPSEEK"] = deepseek
    token_plan = read_token_plan_key()
    if token_plan:
        keys[bridge.TOKEN_PLAN_KEY_ENV] = token_plan
    access_key_id, access_key_secret = read_aliyun_credentials()
    if access_key_id and access_key_secret:
        keys["ALIBABA_CLOUD_ACCESS_KEY_ID"] = access_key_id
        keys["ALIBABA_CLOUD_ACCESS_KEY_SECRET"] = access_key_secret
    return keys


def export_portable_keys(path: Path) -> list[str]:
    keys = current_portable_keys()
    validate_portable_keys(keys)
    if not keys:
        raise ValueError("当前没有可导出的 Key。")
    lines = ["# Codex Bridge 本地 Key 配置（请勿提交到 Git）"]
    lines.extend(f"{name}={keys[name]}" for name in PORTABLE_KEY_NAMES if name in keys)
    bridge.atomic_write(path, "\n".join(lines) + "\n")
    return [PORTABLE_KEY_LABELS[name] for name in PORTABLE_KEY_NAMES if name in keys]


def read_default_model() -> str:
    try:
        doc = bridge.tomlkit.parse((bridge.CODEX / "config.toml").read_text(encoding="utf-8"))
        value = doc.get("model")
        return value if isinstance(value, str) else ""
    except Exception:
        return ""


def load_catalog() -> list[tuple[str, str, str]]:
    try:
        data = json.loads(bridge.CATALOG_FILE.read_text(encoding="utf-8"))
        models = []
        for item in data.get("models", []):
            if not isinstance(item, dict) or not isinstance(item.get("slug"), str):
                continue
            slug = item["slug"]
            display = str(item.get("display_name") or slug)
            visibility = str(item.get("visibility") or "list")
            models.append((slug, display, visibility))
        return models
    except Exception:
        return []


MODEL_GROUP_ORDER = ("DeepSeek", "Token Plan", "GitHub Copilot", "其他")


def model_group(slug: str, display: str = "") -> str:
    if display.startswith("Copilot "):
        return "GitHub Copilot"
    if display.startswith("Token Plan ") or slug.startswith(bridge.TOKEN_PLAN_MODEL_PREFIX):
        return "Token Plan"
    if (
        slug in bridge.DEEPSEEK_MODELS
        or slug.startswith("deepseek")
        or display.startswith("DeepSeek")
    ):
        return "DeepSeek"
    return "其他"


def group_models(
    visible: list[tuple[str, str, str]]
) -> list[tuple[str, list[tuple[str, str]]]]:
    groups: dict[str, list[tuple[str, str]]] = {name: [] for name in MODEL_GROUP_ORDER}
    for slug, display, _ in visible:
        groups[model_group(slug, display)].append((slug, display))
    return [(name, items) for name, items in groups.items() if items]


def model_family(provider: str, slug: str, display: str = "") -> str:
    slug_lower = slug.lower()
    display_lower = display.lower()
    if provider == "Token Plan":
        name = (
            slug[len(bridge.TOKEN_PLAN_MODEL_PREFIX) :]
            if slug.startswith(bridge.TOKEN_PLAN_MODEL_PREFIX)
            else slug
        ).lower()
        if name.startswith("qwen"):
            return "Qwen"
        if name.startswith("glm"):
            return "GLM"
        if name.startswith("deepseek"):
            return "DeepSeek"
        if name == "auto":
            return "自动"
        return "其他"
    if provider == "GitHub Copilot":
        if "claude" in slug_lower or "claude" in display_lower:
            return "Anthropic Claude"
        if (
            slug_lower.startswith(("gpt", "o1", "o3", "o4", "codex"))
            or "gpt" in display_lower
            or "codex" in display_lower
        ):
            return "OpenAI GPT"
        if "gemini" in slug_lower or "gemini" in display_lower:
            return "Google Gemini"
        if "grok" in slug_lower or "grok" in display_lower:
            return "xAI Grok"
        if "deepseek" in slug_lower or "deepseek" in display_lower:
            return "DeepSeek"
        return "其他"
    return ""


def gateway_model_count() -> int:
    try:
        key = next(
            (line.partition("=")[2].strip() for line in bridge.ENV_FILE.read_text(encoding="utf-8").splitlines()
             if line.startswith("LITELLM_MASTER_KEY=")),
            "",
        )
        if not key:
            return 0
        request = urllib.request.Request(
            f"http://127.0.0.1:{bridge.PORT}/v1/models",
            headers={"Authorization": "Bearer " + key},
        )
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), bridge.NoRedirect)
        with opener.open(request, timeout=2) as response:
            data = json.load(response)
        if isinstance(data, dict) and isinstance(data.get("data"), list):
            return len(data["data"])
    except Exception:
        pass
    return 0


class StatusWorker(QThread):
    result = Signal(object)

    def run(self) -> None:
        try:
            active = bridge.gateway_active()
            catalog = load_catalog()
            key = read_deepseek_key()
            token_plan_key = read_token_plan_key()
            aliyun_access_key_id, aliyun_access_key_secret = read_aliyun_credentials()
            token = bridge.TOKEN_FILE.read_text(encoding="utf-8").strip() if bridge.TOKEN_FILE.exists() else ""
            try:
                usage_snapshot = usage.usage_snapshot()
            except Exception:
                usage_snapshot = None
            self.result.emit(
                Status(
                    gateway_active=active,
                    gateway_models=gateway_model_count() if active else 0,
                    token_ok=bool(token),
                    deepseek_key_ok=bool(key) and key != "sk-pending-deepseek-api-key",
                    token_plan_key_ok=bool(token_plan_key) and bridge.valid_token_plan_key(token_plan_key),
                    aliyun_access_key_ok=valid_aliyun_credentials(
                        aliyun_access_key_id, aliyun_access_key_secret
                    ),
                    catalog=catalog,
                    default_model=read_default_model(),
                    service_installed=bridge.LAUNCH_GATEWAY.exists() if bridge.IS_MACOS else bridge.SERVICE_FILE.exists(),
                    usage=usage_snapshot,
                )
            )
        except Exception:
            self.result.emit(None)


class CommandWorker(QThread):
    output = Signal(str)
    completed = Signal(int, str)

    def __init__(self, args: list[str]) -> None:
        super().__init__()
        self.args = args

    def run(self) -> None:
        try:
            env = system_proxy.enriched_environ(os.environ)
            env["PYTHONUNBUFFERED"] = "1"
            process = subprocess.Popen(
                [bridge_python(), "-u", str(BRIDGE_SCRIPT), *self.args],
                cwd=str(PROJECT_DIR),
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                bufsize=1,
                env=env,
            )
            assert process.stdout is not None
            for line in process.stdout:
                self.output.emit(line.rstrip("\r\n"))
            self.completed.emit(process.wait(), "")
        except Exception as error:
            self.completed.emit(-1, str(error))


class StatusCard(QFrame):
    def __init__(self, title: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("card")
        layout = QVBoxLayout(self)
        layout.setContentsMargins(18, 16, 18, 16)
        layout.setSpacing(5)
        title_label = QLabel(title)
        title_label.setObjectName("cardTitle")
        self.value = QLabel("检查中…")
        self.value.setObjectName("cardValue")
        self.detail = QLabel("")
        self.detail.setObjectName("cardDetail")
        self.detail.setWordWrap(True)
        layout.addWidget(title_label)
        layout.addWidget(self.value)
        layout.addWidget(self.detail)

    def set_state(self, value: str, detail: str, state: str) -> None:
        colors = {"ok": "#15803d", "warn": "#b45309", "bad": "#b91c1c", "idle": "#64748b"}
        self.value.setText(value)
        self.value.setStyleSheet(f"color: {colors.get(state, colors['idle'])};")
        self.detail.setText(detail)
        self.setProperty("state", state)
        self.style().unpolish(self)
        self.style().polish(self)


class ModelListRow(QFrame):
    def __init__(
        self,
        display: str,
        slug: str,
        provider: str,
        family: str,
        is_default: bool,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setObjectName("modelRow")
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(14, 10, 14, 10)
        layout.setSpacing(10)
        text_layout = QVBoxLayout()
        text_layout.setSpacing(2)
        self.name_label = QLabel(display)
        self.name_label.setObjectName("modelName")
        meta_parts = [slug, provider]
        if family:
            meta_parts.append(family)
        self.meta_label = QLabel("  ·  ".join(meta_parts))
        self.meta_label.setObjectName("modelMeta")
        text_layout.addWidget(self.name_label)
        text_layout.addWidget(self.meta_label)
        layout.addLayout(text_layout, 1)
        self.default_badge = QLabel("当前默认")
        self.default_badge.setObjectName("modelBadge")
        self.default_badge.setVisible(is_default)
        layout.addWidget(self.default_badge)
        self.set_selected(False)

    def set_selected(self, selected: bool) -> None:
        self.setProperty("selected", selected)
        self.style().unpolish(self)
        self.style().polish(self)

    def set_default(self, is_default: bool) -> None:
        self.default_badge.setVisible(is_default)


class MainWindow(QMainWindow):
    def __init__(self) -> None:
        super().__init__()
        self.setWindowTitle("Codex Bridge")
        self.resize(1180, 820)
        self.setMinimumSize(980, 680)
        self.status: Status | None = None
        self.busy = False
        self._status_worker: StatusWorker | None = None
        self._command_worker: CommandWorker | None = None
        self._catalog_signature: tuple | None = None
        self._default_model = ""
        self._selected_model = ""
        self._model_rows: dict[str, tuple[QListWidgetItem, ModelListRow]] = {}
        self._model_metadata: dict[str, tuple[str, str, str]] = {}
        self._action_warning = ""
        self._login_banner_url = ""
        self._auto_sync_started = False
        self.speed_series = SpeedSeries()

        self._build_ui()
        self._apply_style()

        self._status_timer = QTimer(self)
        self._status_timer.timeout.connect(self.refresh_status)
        self._status_timer.start(5000)
        self._live_speed_timer = QTimer(self)
        self._live_speed_timer.timeout.connect(self.refresh_live_speed)
        self._live_speed_timer.start(1000)
        QTimer.singleShot(100, self.refresh_status)
        QTimer.singleShot(150, self.refresh_live_speed)

    def _build_ui(self) -> None:
        central = QWidget()
        central.setObjectName("centralRoot")
        self.setCentralWidget(central)
        outer = QHBoxLayout(central)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)
        outer.addWidget(self._build_sidebar())

        content = QWidget()
        content.setObjectName("contentRoot")
        content_layout = QVBoxLayout(content)
        content_layout.setContentsMargins(0, 0, 0, 0)
        content_layout.setSpacing(0)

        self._banner_wrap = QWidget()
        banner_layout = QVBoxLayout(self._banner_wrap)
        banner_layout.setContentsMargins(24, 16, 24, 0)
        self.login_banner = QLabel()
        self.login_banner.setObjectName("banner")
        self.login_banner.setWordWrap(True)
        self.login_banner.setTextInteractionFlags(Qt.TextSelectableByMouse)
        self.login_banner.hide()
        banner_layout.addWidget(self.login_banner)
        self._banner_wrap.hide()
        content_layout.addWidget(self._banner_wrap)

        self.stack = QStackedWidget()
        self.stack.setObjectName("pageStack")
        content_layout.addWidget(self.stack, 1)
        outer.addWidget(content, 1)

        self.stack.addWidget(self._build_overview_page())
        self.stack.addWidget(self._build_models_page())
        self.stack.addWidget(self._build_credentials_page())
        self.stack.addWidget(self._build_monitor_page())
        self.stack.addWidget(self._build_service_page())
        self.stack.addWidget(self._build_logs_page())
        self._connect_signals()
        self._switch_page(0)

    def _build_sidebar(self) -> QWidget:
        sidebar = QFrame()
        sidebar.setObjectName("sidebar")
        sidebar.setFixedWidth(220)
        layout = QVBoxLayout(sidebar)
        layout.setContentsMargins(16, 24, 16, 18)
        layout.setSpacing(6)
        brand = QLabel("Codex Bridge")
        brand.setObjectName("sidebarBrand")
        tag = QLabel("本地模型网关控制台")
        tag.setObjectName("sidebarTag")
        layout.addWidget(brand)
        layout.addWidget(tag)
        layout.addSpacing(20)
        self.nav_buttons: list[QPushButton] = []
        for index, label in enumerate(("概览", "模型", "凭据", "监控", "服务", "日志")):
            button = QPushButton(label)
            button.setObjectName("navButton")
            button.setCheckable(True)
            button.setCursor(Qt.CursorShape.PointingHandCursor)
            button.clicked.connect(lambda checked=False, i=index: self._switch_page(i))
            layout.addWidget(button)
            self.nav_buttons.append(button)
        layout.addStretch(1)
        self.sidebar_status = QLabel("正在检查状态…")
        self.sidebar_status.setObjectName("sidebarStatus")
        self.sidebar_status.setWordWrap(True)
        layout.addWidget(self.sidebar_status)
        return sidebar

    def _page(self, title: str, subtitle: str, scroll: bool = True) -> tuple[QWidget, QVBoxLayout]:
        if scroll:
            container = QScrollArea()
            container.setWidgetResizable(True)
            container.setFrameShape(QFrame.Shape.NoFrame)
            container.setObjectName("pageScroll")
            inner = QWidget()
            inner.setObjectName("page")
            container.setWidget(inner)
        else:
            container = QWidget()
            container.setObjectName("page")
            inner = container
        layout = QVBoxLayout(inner)
        layout.setContentsMargins(28, 24, 28, 24)
        layout.setSpacing(16)
        title_label = QLabel(title)
        title_label.setObjectName("pageTitle")
        subtitle_label = QLabel(subtitle)
        subtitle_label.setObjectName("pageSubtitle")
        subtitle_label.setWordWrap(True)
        layout.addWidget(title_label)
        layout.addWidget(subtitle_label)
        return container, layout

    def _section_title(self, text: str) -> QLabel:
        label = QLabel(text)
        label.setObjectName("sectionTitle")
        return label

    def _build_overview_page(self) -> QWidget:
        page, layout = self._page(
            "概览", "查看本地网关、授权、密钥、模型目录和各平台额度状态。"
        )
        cards = QGridLayout()
        cards.setHorizontalSpacing(14)
        cards.setVerticalSpacing(14)
        self.card_gateway = StatusCard("本地网关")
        self.card_copilot = StatusCard("GitHub Copilot 授权")
        self.card_key = StatusCard("DeepSeek API Key")
        self.card_token_plan_key = StatusCard("Token Plan API Key")
        self.card_catalog = StatusCard("模型目录")
        cards.addWidget(self.card_gateway, 0, 0)
        cards.addWidget(self.card_copilot, 0, 1)
        cards.addWidget(self.card_key, 1, 0)
        cards.addWidget(self.card_token_plan_key, 1, 1)
        cards.addWidget(self.card_catalog, 2, 0, 1, 2)
        layout.addLayout(cards)
        layout.addWidget(self._section_title("额度与余额"))
        usage_row = QHBoxLayout()
        usage_row.setSpacing(14)
        self.card_deepseek = StatusCard("DeepSeek 余额")
        self.card_token_plan_quota = StatusCard("Token Plan 余量")
        self.card_copilot_quota = StatusCard("GitHub Copilot 余量")
        for card in (
            self.card_deepseek,
            self.card_token_plan_quota,
            self.card_copilot_quota,
        ):
            usage_row.addWidget(card, 1)
        layout.addLayout(usage_row)
        layout.addStretch(1)
        return page

    def _build_models_page(self) -> QWidget:
        page, layout = self._page(
            "模型管理", "搜索并选择 Codex 默认模型，或刷新各平台的可用模型列表。", scroll=False
        )
        filter_row = QHBoxLayout()
        filter_row.setSpacing(10)
        self.model_search_input = QLineEdit()
        self.model_search_input.setPlaceholderText("搜索模型名称、ID 或系列…")
        self.model_search_input.setClearButtonEnabled(True)
        filter_row.addWidget(self.model_search_input, 1)
        self.model_provider_filter = QComboBox()
        self.model_provider_filter.setMinimumWidth(170)
        filter_row.addWidget(self.model_provider_filter)
        self.model_family_filter = QComboBox()
        self.model_family_filter.setMinimumWidth(150)
        filter_row.addWidget(self.model_family_filter)
        self.sync_btn = QPushButton("同步模型")
        filter_row.addWidget(self.sync_btn)
        layout.addLayout(filter_row)
        self.model_count_label = QLabel("")
        self.model_count_label.setObjectName("hint")
        layout.addWidget(self.model_count_label)
        self.model_list = QListWidget()
        self.model_list.setObjectName("modelList")
        self.model_list.setSelectionMode(QListWidget.SelectionMode.SingleSelection)
        self.model_list.setVerticalScrollMode(QListWidget.ScrollMode.ScrollPerPixel)
        self.model_list.setUniformItemSizes(False)
        layout.addWidget(self.model_list, 1)
        self.model_empty_label = QLabel("没有匹配的模型")
        self.model_empty_label.setObjectName("emptyHint")
        self.model_empty_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.model_empty_label.setSizePolicy(
            QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding
        )
        self.model_empty_label.hide()
        layout.addWidget(self.model_empty_label)
        selection_bar = QFrame()
        selection_bar.setObjectName("selectionBar")
        selection_layout = QHBoxLayout(selection_bar)
        selection_layout.setContentsMargins(16, 12, 16, 12)
        selection_layout.setSpacing(12)
        selection_text = QVBoxLayout()
        selection_text.setSpacing(2)
        self.selected_model_name = QLabel("尚未选择模型")
        self.selected_model_name.setObjectName("selectedModelName")
        self.selected_model_meta = QLabel("从上方列表中选择一个模型")
        self.selected_model_meta.setObjectName("selectedModelMeta")
        selection_text.addWidget(self.selected_model_name)
        selection_text.addWidget(self.selected_model_meta)
        selection_layout.addLayout(selection_text, 1)
        self.set_default_btn = QPushButton("设为 Codex 默认模型")
        self.set_default_btn.setObjectName("primary")
        selection_layout.addWidget(self.set_default_btn)
        layout.addWidget(selection_bar)
        hint = QLabel("切换默认模型后，请完全退出并重新打开 ChatGPT/Codex 以生效。")
        hint.setObjectName("hint")
        layout.addWidget(hint)
        return page

    def _build_credentials_page(self) -> QWidget:
        page, layout = self._page(
            "凭据", "管理 GitHub Copilot 授权、各平台 API Key 以及用于多台电脑迁移的本地 Key 文件。"
        )
        copilot_box = QGroupBox("GitHub Copilot 授权")
        copilot_layout = QHBoxLayout(copilot_box)
        copilot_layout.setSpacing(12)
        copilot_hint = QLabel(
            "Copilot 授权保存在本机 ~/.config/copilot-chatgpt/github-token/，"
            "不会写入本地 Key 配置文件，需要在每台电脑单独登录。"
        )
        copilot_hint.setObjectName("hint")
        copilot_hint.setWordWrap(True)
        copilot_layout.addWidget(copilot_hint, 1)
        self.login_btn = QPushButton("登录 / 重新授权")
        self.login_btn.setObjectName("primary")
        copilot_layout.addWidget(self.login_btn)
        layout.addWidget(copilot_box)

        key_box = QGroupBox("DeepSeek API Key")
        key_layout = QVBoxLayout(key_box)
        key_layout.setSpacing(10)
        key_row = QHBoxLayout()
        key_row.setSpacing(10)
        self.key_input = QLineEdit()
        self.key_input.setEchoMode(QLineEdit.Password)
        self.key_input.setPlaceholderText("输入 DeepSeek API key（sk-...）")
        key_row.addWidget(self.key_input, 1)
        self.save_key_btn = QPushButton("保存并重启网关")
        self.save_key_btn.setObjectName("primary")
        key_row.addWidget(self.save_key_btn)
        key_layout.addLayout(key_row)
        key_hint = QLabel(
            "Key 仅保存在仅当前用户可读的 ~/.config/copilot-chatgpt/deepseek.env 中；保存后会自动重启网关。"
        )
        key_hint.setObjectName("hint")
        key_hint.setWordWrap(True)
        key_layout.addWidget(key_hint)
        layout.addWidget(key_box)

        token_plan_box = QGroupBox("阿里云百炼 Token Plan（个人版）")
        token_plan_layout = QVBoxLayout(token_plan_box)
        token_plan_layout.setSpacing(10)
        token_plan_row = QHBoxLayout()
        token_plan_row.setSpacing(10)
        self.token_plan_key_input = QLineEdit()
        self.token_plan_key_input.setEchoMode(QLineEdit.Password)
        self.token_plan_key_input.setPlaceholderText("输入 Token Plan 个人版 API key（sk-sp-...）")
        token_plan_row.addWidget(self.token_plan_key_input, 1)
        self.save_token_plan_key_btn = QPushButton("保存 API Key")
        self.save_token_plan_key_btn.setObjectName("primary")
        token_plan_row.addWidget(self.save_token_plan_key_btn)
        token_plan_layout.addLayout(token_plan_row)
        access_key_row = QHBoxLayout()
        access_key_row.setSpacing(10)
        self.aliyun_access_key_id_input = QLineEdit()
        self.aliyun_access_key_id_input.setPlaceholderText("阿里云 AccessKey ID（用于查询余量，可选）")
        access_key_row.addWidget(self.aliyun_access_key_id_input, 1)
        self.aliyun_access_key_secret_input = QLineEdit()
        self.aliyun_access_key_secret_input.setEchoMode(QLineEdit.Password)
        self.aliyun_access_key_secret_input.setPlaceholderText("AccessKey Secret")
        access_key_row.addWidget(self.aliyun_access_key_secret_input, 1)
        self.save_aliyun_key_btn = QPushButton("保存 AccessKey")
        access_key_row.addWidget(self.save_aliyun_key_btn)
        token_plan_layout.addLayout(access_key_row)
        token_plan_hint = QLabel(
            "API Key 和 AccessKey 仅保存在仅当前用户可读的 ~/.config/copilot-chatgpt/token-plan.env 中。"
            "Token Plan 余量查询使用阿里云 AccessKey 生成临时控制台令牌；官方个人版额度接口要求控制台凭据。"
            "保存 API Key 后会自动重启网关。"
        )
        token_plan_hint.setObjectName("hint")
        token_plan_hint.setWordWrap(True)
        token_plan_layout.addWidget(token_plan_hint)
        layout.addWidget(token_plan_box)

        portable_box = QGroupBox("本地 Key 配置文件")
        portable_layout = QVBoxLayout(portable_box)
        portable_layout.setSpacing(10)
        portable_row = QHBoxLayout()
        portable_row.setSpacing(10)
        self.portable_path_input = QLineEdit(str(DEFAULT_KEYS_FILE))
        self.portable_path_input.setPlaceholderText("选择 local-keys.env 或 .json")
        portable_row.addWidget(self.portable_path_input, 1)
        self.browse_portable_btn = QPushButton("选择文件…")
        portable_row.addWidget(self.browse_portable_btn)
        portable_layout.addLayout(portable_row)
        portable_action_row = QHBoxLayout()
        portable_action_row.setSpacing(10)
        self.import_portable_btn = QPushButton("导入到 Bridge")
        self.import_portable_btn.setObjectName("primary")
        portable_action_row.addWidget(self.import_portable_btn)
        self.export_portable_btn = QPushButton("导出当前 Key")
        portable_action_row.addWidget(self.export_portable_btn)
        portable_action_row.addStretch(1)
        portable_layout.addLayout(portable_action_row)
        portable_hint = QLabel(
            "用于在多台电脑之间迁移凭据：文件中保存 DeepSeek API Key、Token Plan API Key "
            "和阿里云 AccessKey（KEY=VALUE 或 JSON）。项目目录的 local-keys.env 已在 .gitignore 中忽略；"
            "导入后更新 ~/.config/copilot-chatgpt/ 下的私有凭据文件，并在网关运行时重启网关。"
        )
        portable_hint.setObjectName("hint")
        portable_hint.setWordWrap(True)
        portable_layout.addWidget(portable_hint)
        layout.addWidget(portable_box)
        layout.addStretch(1)
        return page

    def _build_monitor_page(self) -> QWidget:
        page, layout = self._page("监控", "实时查看 Token 输出速度与 24 小时热力图。")
        action_row = QHBoxLayout()
        action_row.addStretch(1)
        self.open_usage_btn = QPushButton("打开用量面板")
        action_row.addWidget(self.open_usage_btn)
        layout.addLayout(action_row)
        speed_box = QGroupBox("Token 速度曲线（tok/s，实时采样）")
        speed_layout = QVBoxLayout(speed_box)
        speed_layout.setContentsMargins(12, 12, 12, 12)
        self.speed_chart = SpeedChart()
        speed_layout.addWidget(self.speed_chart)
        layout.addWidget(speed_box)
        heatmap_box = QGroupBox("Token 热力图（24 小时，每 10 秒平均速度）")
        heatmap_layout = QVBoxLayout(heatmap_box)
        heatmap_layout.setContentsMargins(12, 12, 12, 12)
        self.token_heatmap = TokenHeatmap()
        heatmap_layout.addWidget(self.token_heatmap)
        layout.addWidget(heatmap_box)
        layout.addStretch(1)
        return page

    def _build_service_page(self) -> QWidget:
        page, layout = self._page("服务", "控制本地网关服务，或一键修复 Bridge 与 Codex 配置。")
        service_box = QGroupBox("本地网关服务")
        service_layout = QGridLayout(service_box)
        service_layout.setHorizontalSpacing(10)
        service_layout.setVerticalSpacing(10)
        self.start_btn = QPushButton("启动网关")
        self.start_btn.setObjectName("primary")
        self.stop_btn = QPushButton("停止网关")
        self.restart_btn = QPushButton("重启网关")
        service_layout.addWidget(self.start_btn, 0, 0)
        service_layout.addWidget(self.stop_btn, 0, 1)
        service_layout.addWidget(self.restart_btn, 0, 2)
        for col in range(3):
            service_layout.setColumnStretch(col, 1)
        service_hint = QLabel(
            "网关仅监听 127.0.0.1:41437。修改 API Key 或系统代理后，可通过“重启网关”刷新配置。"
        )
        service_hint.setObjectName("hint")
        service_hint.setWordWrap(True)
        service_layout.addWidget(service_hint, 1, 0, 1, 3)
        layout.addWidget(service_box)

        setup_box = QGroupBox("一键配置")
        setup_layout = QVBoxLayout(setup_box)
        setup_layout.setSpacing(10)
        setup_hint = QLabel(
            "自动创建或修复 ~/.codex/config.toml、模型目录和后台服务。"
            "执行前请先完全退出 ChatGPT/Codex 客户端（macOS 按 ⌘Q）。"
        )
        setup_hint.setObjectName("hint")
        setup_hint.setWordWrap(True)
        setup_layout.addWidget(setup_hint)
        setup_button_row = QHBoxLayout()
        self.setup_btn = QPushButton("一键配置 Bridge 与 Codex")
        self.setup_btn.setObjectName("primary")
        setup_button_row.addWidget(self.setup_btn)
        setup_button_row.addStretch(1)
        setup_layout.addLayout(setup_button_row)
        layout.addWidget(setup_box)
        layout.addStretch(1)
        return page

    def _build_logs_page(self) -> QWidget:
        page, layout = self._page("日志", "查看最近操作记录，并快速打开配置和日志目录。", scroll=False)
        toolbar = QHBoxLayout()
        toolbar.setSpacing(8)
        toolbar.addStretch(1)
        self.open_config_btn = QPushButton("打开配置目录")
        self.open_logs_btn = QPushButton("打开日志目录")
        self.open_codex_btn = QPushButton("打开 Codex 目录")
        for button in (self.open_config_btn, self.open_logs_btn, self.open_codex_btn):
            button.setObjectName("small")
            toolbar.addWidget(button)
        layout.addLayout(toolbar)
        self.log_view = QPlainTextEdit()
        self.log_view.setReadOnly(True)
        self.log_view.setPlaceholderText("操作记录会显示在这里。")
        layout.addWidget(self.log_view, 1)
        return page

    def _connect_signals(self) -> None:
        self.start_btn.clicked.connect(self.start_gateway)
        self.stop_btn.clicked.connect(self.stop_gateway)
        self.restart_btn.clicked.connect(self.restart_gateway)
        self.sync_btn.clicked.connect(lambda: self.sync_models())
        self.login_btn.clicked.connect(self.login_copilot)
        self.setup_btn.clicked.connect(self.run_setup)
        self.save_key_btn.clicked.connect(self.save_key)
        self.save_token_plan_key_btn.clicked.connect(self.save_token_plan_key)
        self.save_aliyun_key_btn.clicked.connect(self.save_aliyun_credentials)
        self.browse_portable_btn.clicked.connect(self.choose_portable_file)
        self.import_portable_btn.clicked.connect(self.import_portable_config)
        self.export_portable_btn.clicked.connect(self.export_portable_config)
        self.set_default_btn.clicked.connect(self.set_default_model)
        self.open_usage_btn.clicked.connect(self.open_usage_dashboard)
        self.open_config_btn.clicked.connect(lambda: self.open_path(bridge.CONFIG))
        self.open_logs_btn.clicked.connect(self.open_logs)
        self.open_codex_btn.clicked.connect(lambda: self.open_path(bridge.CODEX))
        self.model_search_input.textChanged.connect(self._refresh_model_filter)
        self.model_provider_filter.currentIndexChanged.connect(self._on_model_provider_changed)
        self.model_family_filter.currentIndexChanged.connect(self._refresh_model_filter)
        self.model_list.currentItemChanged.connect(self._on_model_item_changed)

    def _switch_page(self, index: int) -> None:
        if not 0 <= index < self.stack.count():
            return
        self.stack.setCurrentIndex(index)
        for i, button in enumerate(self.nav_buttons):
            button.setChecked(i == index)

    def _apply_style(self) -> None:
        self.setStyleSheet(
            """
            QMainWindow, QWidget { background: #f4f6fb; color: #1e293b; font-size: 13px; }
            QWidget#centralRoot, QWidget#contentRoot, QWidget#page, QScrollArea#pageScroll, QStackedWidget#pageStack { background: #f4f6fb; }
            QScrollArea#pageScroll { border: none; }
            QLabel { background: transparent; }
            QFrame#sidebar { background: #0f172a; border: none; }
            QLabel#sidebarBrand { color: #ffffff; font-size: 20px; font-weight: 700; }
            QLabel#sidebarTag { color: #94a3b8; font-size: 11px; }
            QLabel#sidebarStatus { color: #cbd5e1; background: #1e293b; border-radius: 8px; padding: 10px 12px; font-size: 11px; }
            QPushButton#navButton { background: transparent; border: none; border-radius: 8px; color: #cbd5e1; text-align: left; padding: 10px 14px; font-weight: 500; }
            QPushButton#navButton:hover { background: #1e293b; color: #ffffff; }
            QPushButton#navButton:checked { background: #2563eb; color: #ffffff; font-weight: 600; }
            QLabel#pageTitle { font-size: 22px; font-weight: 700; color: #0f172a; }
            QLabel#pageSubtitle { color: #64748b; font-size: 12px; }
            QLabel#sectionTitle { font-size: 14px; font-weight: 700; color: #0f172a; }
            QLabel#hint { color: #64748b; font-size: 12px; }
            QLabel#emptyHint { color: #94a3b8; font-size: 14px; padding: 24px; }
            QFrame#card { background: #ffffff; border: 1px solid #e2e8f0; border-radius: 12px; }
            QFrame#card[state="ok"] { border-left: 4px solid #16a34a; }
            QFrame#card[state="warn"] { border-left: 4px solid #d97706; }
            QFrame#card[state="bad"] { border-left: 4px solid #dc2626; }
            QFrame#card[state="idle"] { border-left: 4px solid #94a3b8; }
            QLabel#cardTitle { color: #64748b; font-size: 12px; font-weight: 600; }
            QLabel#cardValue { font-size: 19px; font-weight: 700; color: #64748b; }
            QLabel#cardDetail { color: #64748b; font-size: 12px; }
            QGroupBox { background: #ffffff; border: 1px solid #e2e8f0; border-radius: 12px; margin-top: 10px; padding: 16px 14px 14px 14px; font-weight: 600; }
            QGroupBox::title { subcontrol-origin: margin; left: 14px; padding: 0 6px; color: #334155; background: #ffffff; }
            QPushButton { background: #ffffff; border: 1px solid #cbd5e1; border-radius: 8px; padding: 8px 14px; color: #1e293b; }
            QPushButton:hover { background: #f1f5f9; }
            QPushButton:pressed { background: #e2e8f0; }
            QPushButton:disabled { color: #94a3b8; background: #f8fafc; border-color: #e2e8f0; }
            QPushButton#primary { background: #2563eb; border-color: #2563eb; color: #ffffff; font-weight: 600; }
            QPushButton#primary:hover { background: #1d4ed8; }
            QPushButton#primary:disabled { background: #93c5fd; border-color: #93c5fd; color: #ffffff; }
            QPushButton#small { padding: 6px 11px; font-size: 12px; }
            QLineEdit, QComboBox { background: #ffffff; border: 1px solid #cbd5e1; border-radius: 8px; padding: 8px 10px; selection-background-color: #bfdbfe; }
            QLineEdit:focus, QComboBox:focus { border-color: #2563eb; }
            QListWidget#modelList { background: #ffffff; border: 1px solid #e2e8f0; border-radius: 12px; padding: 6px; outline: none; }
            QListWidget#modelList::item { border: none; padding: 0; margin: 2px 0; background: transparent; }
            QListWidget#modelList::item:selected { background: transparent; }
            QFrame#modelRow { background: #ffffff; border: 1px solid transparent; border-radius: 10px; }
            QFrame#modelRow:hover { background: #f8fafc; }
            QFrame#modelRow[selected="true"] { background: #eff6ff; border: 1px solid #93c5fd; }
            QLabel#modelName { font-size: 13px; font-weight: 600; color: #0f172a; }
            QLabel#modelMeta { font-size: 11px; color: #64748b; }
            QLabel#modelBadge { background: #dbeafe; color: #1d4ed8; border-radius: 8px; padding: 3px 9px; font-size: 11px; font-weight: 700; }
            QFrame#selectionBar { background: #ffffff; border: 1px solid #e2e8f0; border-radius: 12px; }
            QLabel#selectedModelName { font-size: 15px; font-weight: 700; color: #0f172a; }
            QLabel#selectedModelMeta { font-size: 12px; color: #64748b; }
            QPlainTextEdit { background: #0f172a; color: #e2e8f0; border: 1px solid #1e293b; border-radius: 10px; padding: 10px; font-family: Menlo, monospace; font-size: 12px; }
            QLabel#banner { background: #eff6ff; border: 1px solid #93c5fd; border-radius: 10px; padding: 10px 12px; color: #1e3a8a; }
            QStatusBar { background: #f4f6fb; color: #475569; }
            """
        )

    def append_log(self, message: str) -> None:
        stamp = time.strftime("%H:%M:%S")
        self.log_view.appendPlainText(f"[{stamp}] {message}")
        scrollbar = self.log_view.verticalScrollBar()
        scrollbar.setValue(scrollbar.maximum())

    def refresh_status(self) -> None:
        if self._status_worker is not None and self._status_worker.isRunning():
            return
        worker = StatusWorker()
        worker.result.connect(self.apply_status)
        worker.finished.connect(self._status_finished)
        self._status_worker = worker
        worker.start()

    def _status_finished(self) -> None:
        worker = self._status_worker
        self._status_worker = None
        if worker is not None:
            worker.deleteLater()

    def apply_status(self, status: Status | None) -> None:
        if status is None:
            return
        self.status = status
        installed = status.service_installed
        if status.gateway_active:
            detail = f"127.0.0.1:{bridge.PORT}"
            if status.gateway_models:
                detail += f" · {status.gateway_models} 个模型"
            self.card_gateway.set_state("运行中", detail, "ok")
            self.sidebar_status.setText(f"网关运行中\n127.0.0.1:{bridge.PORT}")
        elif not installed:
            self.card_gateway.set_state("未安装", "点击“一键配置 Bridge 与 Codex”", "warn")
            self.sidebar_status.setText("网关未安装")
        else:
            self.card_gateway.set_state("已停止", f"127.0.0.1:{bridge.PORT} · 点击“启动网关”", "warn")
            self.sidebar_status.setText("网关已停止")

        self.card_copilot.set_state(
            "已授权" if status.token_ok else "未授权",
            "GitHub Copilot 可用" if status.token_ok else "在“凭据”页登录 GitHub Copilot",
            "ok" if status.token_ok else "warn",
        )
        self.card_key.set_state(
            "已配置" if status.deepseek_key_ok else "未配置",
            "用于 DeepSeek 模型" if status.deepseek_key_ok else "在下方输入 API Key",
            "ok" if status.deepseek_key_ok else "warn",
        )
        self.card_token_plan_key.set_state(
            "已配置" if status.token_plan_key_ok else "未配置",
            "用于 Token Plan 模型" if status.token_plan_key_ok else "可选，在下方输入 API Key",
            "ok" if status.token_plan_key_ok else "warn",
        )
        visible = [item for item in status.catalog if item[2] != "hide"]
        if visible:
            grouped = {name: items for name, items in group_models(visible)}
            deepseek = len(grouped.get("DeepSeek", []))
            token_plan = len(grouped.get("Token Plan", []))
            copilot = len(grouped.get("GitHub Copilot", []))
            other = len(grouped.get("其他", []))
            detail = f"DeepSeek {deepseek} · Token Plan {token_plan} · Copilot {copilot}"
            if other:
                detail += f" · 其他 {other}"
            self.card_catalog.set_state(f"{len(visible)} 个模型", detail, "ok")
        else:
            self.card_catalog.set_state("缺失", "点击“一键配置 Bridge 与 Codex”", "bad")

        if status.deepseek_key_ok:
            self.key_input.setPlaceholderText("已配置（留空保持不变）")
        else:
            self.key_input.setPlaceholderText("输入 DeepSeek API key（sk-...）")
        if status.token_plan_key_ok:
            self.token_plan_key_input.setPlaceholderText("已配置（留空保持不变）")
        else:
            self.token_plan_key_input.setPlaceholderText("输入 Token Plan 个人版 API key（sk-sp-...）")
        if status.aliyun_access_key_ok:
            self.aliyun_access_key_id_input.setPlaceholderText("AccessKey ID 已配置（留空保持不变）")
            self.aliyun_access_key_secret_input.setPlaceholderText("AccessKey Secret 已配置（留空保持不变）")
        else:
            self.aliyun_access_key_id_input.setPlaceholderText("阿里云 AccessKey ID（用于查询余量，可选）")
            self.aliyun_access_key_secret_input.setPlaceholderText("AccessKey Secret")

        self._apply_usage_cards(status.usage)

        self._default_model = status.default_model
        signature = tuple(status.catalog)
        if signature != self._catalog_signature:
            self._catalog_signature = signature
            self._populate_models(visible, status.default_model)
        else:
            self._update_default_badges()
        self._update_buttons()
        self._maybe_auto_sync(status)

    def _maybe_auto_sync(self, status: Status) -> None:
        if self._auto_sync_started:
            return
        if not (
            status.service_installed
            and bridge.CONFIG_FILE.exists()
            and bridge.CATALOG_FILE.exists()
        ):
            self._auto_sync_started = True
            return
        if self.busy:
            return
        self._auto_sync_started = True
        QTimer.singleShot(500, lambda: self.sync_models(auto=True))

    def _populate_models(self, visible: list[tuple[str, str, str]], default_model: str) -> None:
        current = self._selected_model
        entries = list(visible)
        missing = set()
        if default_model and all(slug != default_model for slug, _, _ in entries):
            entries.append((default_model, default_model, "list"))
            missing.add(default_model)
        self.model_list.blockSignals(True)
        self.model_list.clear()
        self._model_rows = {}
        self._model_metadata = {}
        ordered_slugs: list[str] = []
        for slug, display, _ in entries:
            provider = model_group(slug, display)
            family = model_family(provider, slug, display)
            name = f"{slug}（不在目录中）" if slug in missing else display
            item = QListWidgetItem()
            item.setData(Qt.ItemDataRole.UserRole, slug)
            item.setSizeHint(QSize(0, 58))
            row = ModelListRow(name, slug, provider, family, slug == default_model)
            self.model_list.addItem(item)
            self.model_list.setItemWidget(item, row)
            self._model_rows[slug] = (item, row)
            self._model_metadata[slug] = (name, provider, family)
            ordered_slugs.append(slug)
        self.model_list.blockSignals(False)
        self._refresh_model_filter_options()
        target = default_model or current
        if target not in self._model_rows:
            target = ordered_slugs[0] if ordered_slugs else ""
        self._selected_model = ""
        if target:
            item, _ = self._model_rows[target]
            self.model_list.setCurrentItem(item)
            self._select_model(target)
        else:
            self._update_selected_model_panel()
            self.update_model_button()

    def _refresh_model_filter_options(self) -> None:
        counts = {name: 0 for name in MODEL_GROUP_ORDER}
        for _, provider, _ in self._model_metadata.values():
            counts[provider] = counts.get(provider, 0) + 1
        previous_provider = self.model_provider_filter.currentData()
        self.model_provider_filter.blockSignals(True)
        self.model_provider_filter.clear()
        self.model_provider_filter.addItem("全部提供商", None)
        for provider in MODEL_GROUP_ORDER:
            if counts.get(provider):
                self.model_provider_filter.addItem(f"{provider}（{counts[provider]}）", provider)
        provider_index = (
            self.model_provider_filter.findData(previous_provider)
            if previous_provider is not None
            else 0
        )
        self.model_provider_filter.setCurrentIndex(provider_index if provider_index >= 0 else 0)
        self.model_provider_filter.blockSignals(False)
        self._refresh_family_filter_options()
        self._refresh_model_filter()

    def _refresh_family_filter_options(self) -> None:
        provider = self.model_provider_filter.currentData()
        previous_family = self.model_family_filter.currentData()
        families: list[str] = []
        for _, item_provider, family in self._model_metadata.values():
            if family and (provider is None or item_provider == provider) and family not in families:
                families.append(family)
        self.model_family_filter.blockSignals(True)
        self.model_family_filter.clear()
        self.model_family_filter.addItem("全部系列", None)
        for family in families:
            self.model_family_filter.addItem(family, family)
        family_index = (
            self.model_family_filter.findData(previous_family)
            if previous_family is not None
            else 0
        )
        self.model_family_filter.setCurrentIndex(family_index if family_index >= 0 else 0)
        self.model_family_filter.setEnabled(bool(families) and not self.busy)
        self.model_family_filter.blockSignals(False)

    def _on_model_provider_changed(self) -> None:
        self._refresh_family_filter_options()
        self._refresh_model_filter()

    def _refresh_model_filter(self) -> None:
        query = self.model_search_input.text().strip().lower()
        provider = self.model_provider_filter.currentData()
        family = self.model_family_filter.currentData()
        visible_count = 0
        for slug, (item, _) in self._model_rows.items():
            name, item_provider, item_family = self._model_metadata[slug]
            haystack = f"{name} {slug} {item_provider} {item_family}".lower()
            matched = (
                (not query or query in haystack)
                and (provider is None or item_provider == provider)
                and (family is None or item_family == family)
            )
            item.setHidden(not matched)
            if matched:
                visible_count += 1
        total = len(self._model_rows)
        if total:
            self.model_count_label.setText(f"显示 {visible_count} / 共 {total} 个模型")
            self.model_empty_label.setText("没有匹配的模型")
        else:
            self.model_count_label.setText("模型目录为空")
            self.model_empty_label.setText("模型目录为空，请先同步模型或执行一键配置。")
        self.model_list.setVisible(visible_count > 0)
        self.model_empty_label.setVisible(visible_count == 0)

    def _on_model_item_changed(
        self, current: QListWidgetItem | None, previous: QListWidgetItem | None
    ) -> None:
        if current is None:
            return
        slug = current.data(Qt.ItemDataRole.UserRole)
        if isinstance(slug, str):
            self._select_model(slug)

    def _select_model(self, slug: str) -> None:
        if slug not in self._model_rows:
            return
        self._selected_model = slug
        for item_slug, (_, row) in self._model_rows.items():
            row.set_selected(item_slug == slug)
        self._update_selected_model_panel()
        self.update_model_button()

    def _update_selected_model_panel(self) -> None:
        if self._selected_model in self._model_metadata:
            name, provider, family = self._model_metadata[self._selected_model]
            self.selected_model_name.setText(name)
            parts = [self._selected_model, provider]
            if family:
                parts.append(family)
            if self._selected_model == self._default_model:
                parts.append("当前默认")
            self.selected_model_meta.setText("  ·  ".join(parts))
        else:
            self.selected_model_name.setText("尚未选择模型")
            self.selected_model_meta.setText("从上方列表中选择一个模型")

    def _update_default_badges(self) -> None:
        for slug, (_, row) in self._model_rows.items():
            row.set_default(slug == self._default_model)
        self._update_selected_model_panel()
        self.update_model_button()

    def update_model_button(self) -> None:
        slug = self._selected_model
        self.set_default_btn.setEnabled(
            not self.busy and bool(slug) and slug != self._default_model
        )

    def _update_buttons(self) -> None:
        active = bool(self.status and self.status.gateway_active)
        installed = bool(self.status and self.status.service_installed)
        idle = not self.busy and self.status is not None
        self.start_btn.setEnabled(idle and not active and installed)
        self.stop_btn.setEnabled(idle and active)
        self.restart_btn.setEnabled(idle and (active or installed))
        self.sync_btn.setEnabled(not self.busy)
        self.login_btn.setEnabled(not self.busy)
        self.setup_btn.setEnabled(not self.busy)
        self.save_key_btn.setEnabled(not self.busy)
        self.save_token_plan_key_btn.setEnabled(not self.busy)
        self.save_aliyun_key_btn.setEnabled(not self.busy)
        self.browse_portable_btn.setEnabled(not self.busy)
        self.import_portable_btn.setEnabled(not self.busy)
        self.export_portable_btn.setEnabled(not self.busy)
        self.model_list.setEnabled(not self.busy)
        self.model_search_input.setEnabled(not self.busy)
        self.model_provider_filter.setEnabled(not self.busy)
        self.model_family_filter.setEnabled(
            not self.busy and self.model_family_filter.count() > 1
        )
        self.update_model_button()

    def set_busy(self, busy: bool) -> None:
        self.busy = busy
        self._update_buttons()
        if busy:
            self.statusBar().showMessage("操作进行中…")
        else:
            self.statusBar().showMessage("就绪")

    def run_action(
        self, args: list[str], description: str, on_success=None, quiet: bool = False
    ) -> None:
        if self.busy:
            return
        if not BRIDGE_SCRIPT.exists():
            QMessageBox.critical(self, "错误", f"找不到 {BRIDGE_SCRIPT}")
            return
        self._action_warning = ""
        self.set_busy(True)
        self.append_log(f"▶ {description}")
        worker = CommandWorker(args)
        worker.output.connect(self.on_action_output)
        worker.completed.connect(
            lambda rc, err: self.on_action_done(rc, err, description, on_success, quiet)
        )
        worker.finished.connect(self._command_finished)
        self._command_worker = worker
        worker.start()

    def _command_finished(self) -> None:
        worker = self._command_worker
        self._command_worker = None
        if worker is not None:
            worker.deleteLater()

    def on_action_output(self, line: str) -> None:
        if not line.strip():
            return
        self.append_log("  " + line)
        if "deferred" in line.lower():
            self._action_warning = line.strip()
        match = LOGIN_LINE.search(line)
        if match:
            self._show_login_banner(match.group(1), match.group(2))

    def on_action_done(
        self, rc: int, error: str, description: str, on_success, quiet: bool = False
    ) -> None:
        self.set_busy(False)
        if rc == 0:
            self.append_log(f"✔ {description} 完成")
            self.statusBar().showMessage(f"{description}完成", 4000)
            if self._action_warning:
                if quiet:
                    self.append_log(
                        "  模型同步已推迟：请完全退出 ChatGPT/Codex 后点击“同步模型”。"
                    )
                else:
                    QMessageBox.information(
                        self,
                        "同步已推迟",
                        "检测到 ChatGPT/Codex 客户端或网关连接正在使用，模型目录更新已推迟。\n\n"
                        "请完全退出 ChatGPT/Codex（macOS 按 ⌘Q）后再点击“同步模型”。",
                    )
            if self.login_btn.text() == "登录中…":
                self.login_btn.setText("登录 / 重新授权")
            self.login_banner.hide()
            self._banner_wrap.hide()
            if on_success is not None:
                on_success()
        else:
            detail = f"\n{error}" if error else ""
            self.append_log(f"✘ {description} 失败（退出码 {rc}）{detail}")
            if self.login_btn.text() == "登录中…":
                self.login_btn.setText("登录 / 重新授权")
            self.login_banner.hide()
            self._banner_wrap.hide()
            if quiet:
                self.statusBar().showMessage(f"{description}失败，请查看运行日志", 6000)
            else:
                QMessageBox.warning(
                    self,
                    "操作失败",
                    f"{description}失败。\n\n请查看下方运行日志获取详细信息。",
                )
        self.refresh_status()

    def _show_login_banner(self, url: str, code: str) -> None:
        self._login_banner_url = url
        self.login_btn.setText("登录中…")
        QGuiApplication.clipboard().setText(code)
        self.login_banner.setText(
            f"<b>GitHub Copilot 授权：</b>请在浏览器打开 {url}，输入代码 "
            f"<b style='font-size:16px'>{code}</b>（已复制到剪贴板）。授权完成后此提示会自动消失。"
        )
        self.login_banner.show()
        self._banner_wrap.show()
        QDesktopServices.openUrl(QUrl(url))

    def start_gateway(self) -> None:
        self.run_action(["start"], "启动网关")

    def stop_gateway(self) -> None:
        self.run_action(["stop"], "停止网关")

    def restart_gateway(self) -> None:
        self.run_action(["restart"], "重启网关")

    def sync_models(self, auto: bool = False) -> None:
        if auto and self.busy:
            return
        self.run_action(
            ["sync"],
            "启动时同步可用模型" if auto else "同步全部平台模型",
            quiet=auto,
        )

    def login_copilot(self) -> None:
        if self.busy:
            return
        try:
            has_token = bridge.TOKEN_FILE.exists() and bool(bridge.TOKEN_FILE.read_text(encoding="utf-8").strip())
        except OSError:
            has_token = False
        if has_token:
            answer = QMessageBox.question(
                self,
                "重新授权 GitHub Copilot",
                "当前已保存 GitHub Copilot 授权。\n\n重新登录会先移除旧授权，继续吗？",
            )
            if answer != QMessageBox.Yes:
                return
            try:
                bridge.TOKEN_FILE.unlink()
            except OSError as error:
                QMessageBox.critical(self, "错误", f"无法移除旧授权文件：{error}")
                return
        if self._login_banner_url:
            QDesktopServices.openUrl(QUrl(self._login_banner_url))
        self.run_action(["login"], "GitHub Copilot 登录", on_success=self._after_login)

    def _after_login(self) -> None:
        self.append_log("GitHub Copilot 授权已保存。")
        if bridge.CONFIG_FILE.exists() and bridge.CATALOG_FILE.exists():
            QTimer.singleShot(200, self.sync_models)

    def run_setup(self) -> None:
        if not self.status or not self.status.deepseek_key_ok:
            QMessageBox.warning(
                self,
                "缺少 DeepSeek API Key",
                "请先在下方填写并保存 DeepSeek API key，再一键配置。",
            )
            self.key_input.setFocus()
            return
        if not self.status.token_ok:
            QMessageBox.warning(
                self,
                "未授权 GitHub Copilot",
                "请先在“凭据”页登录 GitHub Copilot 完成授权，再一键配置 Bridge 与 Codex。",
            )
            return
        answer = QMessageBox.question(
            self,
            "一键配置 Bridge 与 Codex",
            "此操作会自动创建或修复 ~/.codex/config.toml 和模型目录，并重新安装后台服务。\n\n"
            "请先完全退出 ChatGPT/Codex 客户端（macOS 按 ⌘Q），然后点击“是”继续。",
        )
        if answer != QMessageBox.Yes:
            return
        self.run_action(["setup"], "一键配置 Bridge 与 Codex")

    def save_key(self) -> None:
        key = self.key_input.text().strip()
        if not key:
            if read_deepseek_key():
                self.statusBar().showMessage("DeepSeek API key 未更改", 3000)
            else:
                QMessageBox.warning(self, "缺少 API Key", "请输入 DeepSeek API key。")
            return
        if not valid_deepseek_key(key):
            QMessageBox.warning(self, "格式不正确", "DeepSeek API key 应以 sk- 开头，且不能包含换行。")
            return
        try:
            save_deepseek_key(key)
        except OSError as error:
            QMessageBox.critical(self, "保存失败", f"无法写入 DeepSeek API key：{error}")
            return
        self.key_input.clear()
        self.append_log("DeepSeek API key 已保存。")
        active = bool(self.status and self.status.gateway_active)
        self.refresh_status()
        if active:
            self.run_action(["restart"], "重启网关以应用新的 DeepSeek API key")
        else:
            QMessageBox.information(self, "已保存", "DeepSeek API key 已保存。\n\n点击“启动网关”使其生效。")

    def save_token_plan_key(self) -> None:
        key = self.token_plan_key_input.text().strip()
        if not key:
            if read_token_plan_key():
                self.statusBar().showMessage("Token Plan API key 未更改", 3000)
            else:
                QMessageBox.warning(self, "缺少 API Key", "请输入 Token Plan 个人版 API key。")
            return
        if not valid_token_plan_key(key):
            QMessageBox.warning(self, "格式不正确", "Token Plan 个人版 API key 应以 sk-sp- 开头，且不能包含换行。")
            return
        try:
            save_token_plan_key(key)
        except OSError as error:
            QMessageBox.critical(self, "保存失败", f"无法写入 Token Plan API key：{error}")
            return
        self.token_plan_key_input.clear()
        self.append_log("Token Plan API key 已保存。")
        active = bool(self.status and self.status.gateway_active)
        self.refresh_status()
        if active:
            self.run_action(["restart"], "重启网关以应用新的 Token Plan API key")
        else:
            QMessageBox.information(self, "已保存", "Token Plan API key 已保存。\n\n点击“启动网关”使其生效。")

    def save_aliyun_credentials(self) -> None:
        access_key_id = self.aliyun_access_key_id_input.text().strip()
        access_key_secret = self.aliyun_access_key_secret_input.text().strip()
        if not access_key_id and not access_key_secret:
            if all(read_aliyun_credentials()):
                self.statusBar().showMessage("阿里云 AccessKey 未更改", 3000)
            else:
                QMessageBox.warning(self, "缺少 AccessKey", "请输入阿里云 AccessKey ID 和 AccessKey Secret。")
            return
        if not valid_aliyun_credentials(access_key_id, access_key_secret):
            QMessageBox.warning(
                self,
                "格式不正确",
                "请同时填写阿里云 AccessKey ID 和 AccessKey Secret，且不能包含换行。",
            )
            return
        try:
            save_aliyun_credentials(access_key_id, access_key_secret)
        except OSError as error:
            QMessageBox.critical(self, "保存失败", f"无法写入阿里云 AccessKey：{error}")
            return
        self.aliyun_access_key_id_input.clear()
        self.aliyun_access_key_secret_input.clear()
        self.append_log("阿里云 AccessKey 已保存，用于查询 Token Plan 余量。")
        self.refresh_status()
        self.statusBar().showMessage("阿里云 AccessKey 已保存", 3000)

    def choose_portable_file(self) -> None:
        current = Path(self.portable_path_input.text().strip() or str(DEFAULT_KEYS_FILE)).expanduser()
        start = current.parent if current.parent.exists() else PROJECT_DIR
        path, _ = QFileDialog.getOpenFileName(
            self,
            "选择本地 Key 配置文件",
            str(start),
            "Key 配置文件 (*.env *.json);;所有文件 (*)",
        )
        if path:
            self.portable_path_input.setText(path)

    def import_portable_config(self) -> None:
        if self.busy:
            return
        raw = self.portable_path_input.text().strip()
        if not raw:
            QMessageBox.warning(self, "缺少文件", "请填写或选择本地 Key 配置文件。")
            return
        path = Path(raw).expanduser()
        try:
            labels = import_portable_keys(path)
        except (OSError, ValueError) as error:
            QMessageBox.warning(self, "导入失败", f"无法导入本地 Key 配置：{error}")
            return
        self.append_log(f"已从 {path} 导入：{'、'.join(labels)}")
        self.refresh_status()
        active = bool(self.status and self.status.gateway_active)
        if active:
            self.run_action(["restart"], "重启网关以应用导入的 Key")
        else:
            QMessageBox.information(
                self,
                "已导入",
                f"已导入：{'、'.join(labels)}。\n\n点击“启动网关”使其生效。",
            )

    def export_portable_config(self) -> None:
        if self.busy:
            return
        raw = self.portable_path_input.text().strip()
        path = Path(raw).expanduser() if raw else DEFAULT_KEYS_FILE
        if path.exists():
            answer = QMessageBox.question(
                self,
                "覆盖本地配置文件",
                f"{path} 已存在，确定覆盖吗？",
            )
            if answer != QMessageBox.Yes:
                return
        try:
            labels = export_portable_keys(path)
        except (OSError, ValueError) as error:
            QMessageBox.warning(self, "导出失败", f"无法导出当前 Key：{error}")
            return
        self.portable_path_input.setText(str(path))
        self.append_log(f"已导出当前 Key（{'、'.join(labels)}）到 {path}")
        self.statusBar().showMessage("当前 Key 已导出", 4000)

    def set_default_model(self) -> None:
        slug = self._selected_model
        if not isinstance(slug, str) or not slug:
            return
        if slug.startswith(bridge.TOKEN_PLAN_MODEL_PREFIX) and not (
            self.status and self.status.token_plan_key_ok
        ):
            answer = QMessageBox.question(
                self,
                "Token Plan API Key 未配置",
                "所选 Token Plan 模型需要 Token Plan 个人版 API key，当前尚未配置。\n\n仍然设为默认模型吗？",
            )
            if answer != QMessageBox.Yes:
                return
        if slug.startswith("deepseek") and not (self.status and self.status.deepseek_key_ok):
            answer = QMessageBox.question(
                self,
                "DeepSeek API Key 未配置",
                "所选 DeepSeek 模型需要 DeepSeek API key，当前尚未配置。\n\n仍然设为默认模型吗？",
            )
            if answer != QMessageBox.Yes:
                return
        config_path = bridge.CODEX / "config.toml"
        try:
            doc = bridge.tomlkit.parse(config_path.read_text(encoding="utf-8"))
            doc["model"] = slug
            bridge.atomic_write(config_path, bridge.tomlkit.dumps(doc))
        except Exception as error:
            QMessageBox.critical(self, "切换失败", f"无法修改 Codex 默认模型：{error}")
            return
        self._default_model = slug
        self._update_default_badges()
        self.append_log(f"默认模型已设置为 {slug}。请完全退出并重新打开 ChatGPT/Codex。")
        QMessageBox.information(
            self,
            "默认模型已切换",
            f"默认模型已设置为：{slug}\n\n请完全退出并重新打开 ChatGPT/Codex 以加载新默认模型。",
        )
        self.refresh_status()

    def open_path(self, path: Path) -> None:
        try:
            path.mkdir(parents=True, exist_ok=True)
        except OSError:
            pass
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(path)))

    def open_logs(self) -> None:
        if bridge.IS_MACOS:
            self.open_path(bridge.LOG_DIR)
        else:
            self.open_path(bridge.CONFIG)

    def open_usage_dashboard(self) -> None:
        QDesktopServices.openUrl(QUrl(f"http://127.0.0.1:{bridge.USAGE_PORT}/dashboard"))

    def _apply_usage_cards(self, snapshot: dict | None) -> None:
        data = snapshot if isinstance(snapshot, dict) else {}
        deepseek = data.get("deepseek") or {}
        token_plan = data.get("token_plan") or {}
        copilot = data.get("copilot") or {}
        if deepseek.get("ok"):
            state = "ok" if deepseek.get("available") else "warn"
            if deepseek.get("stale"):
                state = "warn"
            self.card_deepseek.set_state(usage.deepseek_summary(deepseek), usage.deepseek_detail(deepseek), state)
        else:
            self.card_deepseek.set_state("不可用", usage.deepseek_detail(deepseek), "bad")

        if token_plan.get("ok"):
            if not token_plan.get("has_quota"):
                state = "idle"
            else:
                remaining = usage._to_float(token_plan.get("remaining_percent"))
                if remaining <= 0:
                    state = "bad"
                elif remaining < 15:
                    state = "warn"
                else:
                    state = "ok"
            if token_plan.get("stale"):
                state = "warn"
            self.card_token_plan_quota.set_state(
                usage.token_plan_summary(token_plan),
                usage.token_plan_detail(token_plan),
                state,
            )
        else:
            error = str(token_plan.get("error") or "")
            state = "warn" if "未配置" in error else "bad"
            self.card_token_plan_quota.set_state(
                "未配置" if "未配置" in error else "不可用",
                usage.token_plan_detail(token_plan),
                state,
            )

        if copilot.get("ok"):
            premium = copilot.get("premium") or {}
            percent = usage._to_float(premium.get("percent_remaining"))
            if premium.get("unlimited") or percent >= 15:
                state = "ok"
            elif percent <= 0 or premium.get("has_quota") is False:
                state = "bad"
            else:
                state = "warn"
            if copilot.get("stale"):
                state = "warn"
            self.card_copilot_quota.set_state(
                usage.copilot_summary(copilot), usage.copilot_detail(copilot), state
            )
        else:
            self.card_copilot_quota.set_state("不可用", usage.copilot_detail(copilot), "bad")

        monitor = usage.read_live_speed()
        if not (isinstance(monitor, dict) and monitor.get("fresh")):
            self.speed_series.update(data)
            self.speed_chart.set_points(self.speed_series.points())

    def refresh_live_speed(self) -> None:
        live = usage.read_live_speed()
        if isinstance(live, dict) and live.get("fresh"):
            series = live.get("series") or []
            if series:
                self.speed_chart.set_points(series)
        self.token_heatmap.set_values(usage.read_speed_heatmap())

    def closeEvent(self, event) -> None:
        if self._command_worker is not None and self._command_worker.isRunning():
            answer = QMessageBox.question(
                self,
                "操作进行中",
                "后台操作尚未完成，确定退出吗？",
            )
            if answer != QMessageBox.Yes:
                event.ignore()
                return
            self._command_worker.wait(3000)
        if self._status_worker is not None and self._status_worker.isRunning():
            self._status_worker.wait(1000)
        event.accept()


def main() -> int:
    app = QApplication(sys.argv)
    QGuiApplication.setDesktopFileName("codex-bridge")
    app.setApplicationName("Codex Bridge")
    app.setOrganizationName("copilot-chatgpt")
    window = MainWindow()
    window.show()
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
