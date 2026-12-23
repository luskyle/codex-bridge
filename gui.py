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
    QFrame,
    QGridLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMainWindow,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QScrollArea,
    QToolTip,
    QVBoxLayout,
    QWidget,
)

import bridge
import system_proxy
import usage

PROJECT_DIR = Path(__file__).resolve().parent
BRIDGE_SCRIPT = PROJECT_DIR / "bridge.py"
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
        layout.setContentsMargins(16, 14, 16, 14)
        layout.setSpacing(4)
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


class MainWindow(QMainWindow):
    def __init__(self) -> None:
        super().__init__()
        self.setWindowTitle("Codex Bridge")
        self.resize(1040, 1160)
        self.setMinimumSize(900, 780)
        self.status: Status | None = None
        self.busy = False
        self._status_worker: StatusWorker | None = None
        self._command_worker: CommandWorker | None = None
        self._catalog_signature: tuple | None = None
        self._default_model = ""
        self._action_warning = ""
        self._login_banner_url = ""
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
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setObjectName("scroll")
        central = QWidget()
        scroll.setWidget(central)
        self.setCentralWidget(scroll)
        root = QVBoxLayout(central)
        root.setContentsMargins(22, 20, 22, 16)
        root.setSpacing(12)

        header = QHBoxLayout()
        title_box = QVBoxLayout()
        title_box.setSpacing(2)
        title = QLabel("Codex Bridge")
        title.setObjectName("title")
        subtitle = QLabel("本地网关 · DeepSeek、Token Plan 与 GitHub Copilot")
        subtitle.setObjectName("subtitle")
        title_box.addWidget(title)
        title_box.addWidget(subtitle)
        header.addLayout(title_box)
        header.addStretch(1)
        root.addLayout(header)

        self.login_banner = QLabel()
        self.login_banner.setObjectName("banner")
        self.login_banner.setWordWrap(True)
        self.login_banner.setTextInteractionFlags(Qt.TextSelectableByMouse)
        self.login_banner.hide()
        root.addWidget(self.login_banner)

        cards = QGridLayout()
        cards.setHorizontalSpacing(12)
        cards.setVerticalSpacing(12)
        self.card_gateway = StatusCard("本地网关")
        self.card_copilot = StatusCard("GitHub Copilot 授权")
        self.card_key = StatusCard("DeepSeek API Key")
        self.card_token_plan_key = StatusCard("Token Plan API Key")
        self.card_catalog = StatusCard("模型目录")
        for index, card in enumerate((
            self.card_gateway,
            self.card_copilot,
            self.card_key,
            self.card_token_plan_key,
            self.card_catalog,
        )):
            cards.addWidget(card, 0, index)
        root.addLayout(cards)

        usage_row = QHBoxLayout()
        usage_row.setSpacing(12)
        self.card_deepseek = StatusCard("DeepSeek 余额")
        self.card_token_plan_quota = StatusCard("Token Plan 余量")
        self.card_copilot_quota = StatusCard("GitHub Copilot 余量")
        for card in (
            self.card_deepseek,
            self.card_token_plan_quota,
            self.card_copilot_quota,
        ):
            usage_row.addWidget(card, 1)
        root.addLayout(usage_row)

        speed_box = QGroupBox("Token 速度曲线（tok/s，实时采样）")
        speed_layout = QVBoxLayout(speed_box)
        speed_layout.setContentsMargins(10, 10, 10, 10)
        self.speed_chart = SpeedChart()
        speed_layout.addWidget(self.speed_chart)
        root.addWidget(speed_box)

        heatmap_box = QGroupBox("Token 热力图（24 小时，每 10 秒平均速度）")
        heatmap_layout = QVBoxLayout(heatmap_box)
        heatmap_layout.setContentsMargins(10, 10, 10, 10)
        self.token_heatmap = TokenHeatmap()
        heatmap_layout.addWidget(self.token_heatmap)
        root.addWidget(heatmap_box)

        controls = QGroupBox("服务与模型")
        controls_layout = QGridLayout(controls)
        controls_layout.setHorizontalSpacing(10)
        controls_layout.setVerticalSpacing(10)
        self.start_btn = QPushButton("启动网关")
        self.start_btn.setObjectName("primary")
        self.stop_btn = QPushButton("停止网关")
        self.restart_btn = QPushButton("重启网关")
        self.sync_btn = QPushButton("立即同步 Copilot 模型")
        self.setup_btn = QPushButton("一键配置 Bridge 与 Codex")
        self.login_btn = QPushButton("GitHub Copilot 登录")
        buttons = (
            (self.start_btn, 0, 0),
            (self.stop_btn, 0, 1),
            (self.restart_btn, 0, 2),
            (self.sync_btn, 1, 0),
            (self.login_btn, 1, 1),
            (self.setup_btn, 1, 2),
        )
        for button, row, col in buttons:
            controls_layout.addWidget(button, row, col)
        for col in range(3):
            controls_layout.setColumnStretch(col, 1)
        root.addWidget(controls)

        model_box = QGroupBox("默认模型")
        model_layout = QVBoxLayout(model_box)
        model_row = QHBoxLayout()
        model_row.addWidget(QLabel("Codex 默认使用："))
        self.model_combo = QComboBox()
        self.model_combo.setMinimumWidth(360)
        model_row.addWidget(self.model_combo, 1)
        self.set_default_btn = QPushButton("设为默认")
        model_row.addWidget(self.set_default_btn)
        model_layout.addLayout(model_row)
        model_hint = QLabel("切换后请完全退出并重新打开 ChatGPT/Codex 以生效。")
        model_hint.setObjectName("hint")
        model_layout.addWidget(model_hint)
        root.addWidget(model_box)

        key_box = QGroupBox("DeepSeek API Key")
        key_layout = QVBoxLayout(key_box)
        key_row = QHBoxLayout()
        self.key_input = QLineEdit()
        self.key_input.setEchoMode(QLineEdit.Password)
        self.key_input.setPlaceholderText("输入 DeepSeek API key（sk-...）")
        key_row.addWidget(self.key_input, 1)
        self.save_key_btn = QPushButton("保存并重启网关")
        self.save_key_btn.setObjectName("primary")
        key_row.addWidget(self.save_key_btn)
        key_layout.addLayout(key_row)
        key_hint = QLabel("Key 仅保存在仅当前用户可读的 ~/.config/copilot-chatgpt/deepseek.env 中；保存后会自动重启网关。")
        key_hint.setObjectName("hint")
        key_hint.setWordWrap(True)
        key_layout.addWidget(key_hint)
        root.addWidget(key_box)

        token_plan_box = QGroupBox("阿里云百炼 Token Plan（个人版）")
        token_plan_layout = QVBoxLayout(token_plan_box)
        token_plan_row = QHBoxLayout()
        self.token_plan_key_input = QLineEdit()
        self.token_plan_key_input.setEchoMode(QLineEdit.Password)
        self.token_plan_key_input.setPlaceholderText("输入 Token Plan 个人版 API key（sk-sp-...）")
        token_plan_row.addWidget(self.token_plan_key_input, 1)
        self.save_token_plan_key_btn = QPushButton("保存 API Key")
        self.save_token_plan_key_btn.setObjectName("primary")
        token_plan_row.addWidget(self.save_token_plan_key_btn)
        token_plan_layout.addLayout(token_plan_row)
        access_key_row = QHBoxLayout()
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
        root.addWidget(token_plan_box)

        log_header = QHBoxLayout()
        log_title = QLabel("运行日志")
        log_title.setObjectName("sectionTitle")
        log_header.addWidget(log_title)
        log_header.addStretch(1)
        self.open_usage_btn = QPushButton("打开用量面板")
        self.open_config_btn = QPushButton("打开配置目录")
        self.open_logs_btn = QPushButton("打开日志目录")
        self.open_codex_btn = QPushButton("打开 Codex 目录")
        for button in (self.open_usage_btn, self.open_config_btn, self.open_logs_btn, self.open_codex_btn):
            button.setObjectName("small")
            log_header.addWidget(button)
        root.addLayout(log_header)

        self.log_view = QPlainTextEdit()
        self.log_view.setReadOnly(True)
        self.log_view.setPlaceholderText("操作记录会显示在这里。")
        self.log_view.setMinimumHeight(110)
        root.addWidget(self.log_view, 1)

        self.start_btn.clicked.connect(self.start_gateway)
        self.stop_btn.clicked.connect(self.stop_gateway)
        self.restart_btn.clicked.connect(self.restart_gateway)
        self.sync_btn.clicked.connect(self.sync_models)
        self.login_btn.clicked.connect(self.login_copilot)
        self.setup_btn.clicked.connect(self.run_setup)
        self.save_key_btn.clicked.connect(self.save_key)
        self.save_token_plan_key_btn.clicked.connect(self.save_token_plan_key)
        self.save_aliyun_key_btn.clicked.connect(self.save_aliyun_credentials)
        self.set_default_btn.clicked.connect(self.set_default_model)
        self.model_combo.currentIndexChanged.connect(self.update_model_button)
        self.open_usage_btn.clicked.connect(self.open_usage_dashboard)
        self.open_config_btn.clicked.connect(lambda: self.open_path(bridge.CONFIG))
        self.open_logs_btn.clicked.connect(self.open_logs)
        self.open_codex_btn.clicked.connect(lambda: self.open_path(bridge.CODEX))

    def _apply_style(self) -> None:
        self.setStyleSheet(
            """
            QMainWindow, QWidget { background: #f4f6fb; color: #1e293b; font-size: 13px; }
            QScrollArea#scroll { background: #f4f6fb; border: none; }
            QWidget#speedChart { background: #ffffff; border: 1px solid #e2e8f0; border-radius: 10px; }
            QLabel { background: transparent; }
            QLabel#title { font-size: 24px; font-weight: 700; color: #0f172a; }
            QLabel#subtitle { color: #64748b; }
            QLabel#sectionTitle { font-size: 14px; font-weight: 600; }
            QLabel#hint { color: #64748b; }
            QFrame#card { background: #ffffff; border: 1px solid #e2e8f0; border-radius: 12px; }
            QLabel#cardTitle { color: #64748b; font-size: 12px; font-weight: 600; }
            QLabel#cardValue { font-size: 18px; font-weight: 700; color: #64748b; }
            QLabel#cardDetail { color: #64748b; font-size: 12px; }
            QGroupBox { background: #ffffff; border: 1px solid #e2e8f0; border-radius: 12px; margin-top: 8px; padding: 14px 12px 12px 12px; font-weight: 600; }
            QGroupBox::title { subcontrol-origin: margin; left: 14px; padding: 0 6px; color: #334155; }
            QPushButton { background: #ffffff; border: 1px solid #cbd5e1; border-radius: 8px; padding: 8px 14px; color: #1e293b; }
            QPushButton:hover { background: #f1f5f9; }
            QPushButton:pressed { background: #e2e8f0; }
            QPushButton:disabled { color: #94a3b8; background: #f8fafc; border-color: #e2e8f0; }
            QPushButton#primary { background: #2563eb; border-color: #2563eb; color: #ffffff; font-weight: 600; }
            QPushButton#primary:hover { background: #1d4ed8; }
            QPushButton#primary:disabled { background: #93c5fd; border-color: #93c5fd; color: #ffffff; }
            QPushButton#small { padding: 5px 10px; font-size: 12px; }
            QLineEdit, QComboBox { background: #ffffff; border: 1px solid #cbd5e1; border-radius: 8px; padding: 8px 10px; selection-background-color: #bfdbfe; }
            QLineEdit:focus, QComboBox:focus { border-color: #2563eb; }
            QPlainTextEdit { background: #0f172a; color: #e2e8f0; border: 1px solid #1e293b; border-radius: 10px; padding: 10px; font-family: Menlo, monospace; font-size: 12px; }
            QLabel#banner { background: #eff6ff; border: 1px solid #93c5fd; border-radius: 10px; padding: 10px 12px; color: #1e3a8a; }
            QStatusBar { color: #475569; }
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
        elif not installed:
            self.card_gateway.set_state("未安装", "点击“一键配置 Bridge 与 Codex”", "warn")
        else:
            self.card_gateway.set_state("已停止", f"127.0.0.1:{bridge.PORT} · 点击“启动网关”", "warn")

        self.card_copilot.set_state(
            "已授权" if status.token_ok else "未授权",
            "GitHub Copilot 可用" if status.token_ok else "点击“GitHub Copilot 登录”",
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
            token_plan = sum(
                1 for slug, _, _ in visible if slug.startswith(bridge.TOKEN_PLAN_MODEL_PREFIX)
            )
            deepseek = sum(
                1 for slug, _, _ in visible
                if not slug.startswith(bridge.TOKEN_PLAN_MODEL_PREFIX) and slug.startswith("deepseek")
            )
            copilot = len(visible) - deepseek - token_plan
            self.card_catalog.set_state(
                f"{len(visible)} 个模型",
                f"DeepSeek {deepseek} · Token Plan {token_plan} · Copilot {copilot}",
                "ok",
            )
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

        signature = tuple(status.catalog)
        if signature != self._catalog_signature:
            self._catalog_signature = signature
            self._populate_models(visible, status.default_model)
        self._default_model = status.default_model
        self.update_model_button()
        self._update_buttons()

    def _populate_models(self, visible: list[tuple[str, str, str]], default_model: str) -> None:
        current = self.model_combo.currentData()
        self.model_combo.blockSignals(True)
        self.model_combo.clear()
        for slug, display, _ in visible:
            label = display if display == slug else f"{display}  ·  {slug}"
            self.model_combo.addItem(label, slug)
        if default_model and self.model_combo.findData(default_model) < 0:
            self.model_combo.addItem(f"{default_model}（不在目录中）", default_model)
        target = default_model or current
        index = self.model_combo.findData(target)
        if index >= 0:
            self.model_combo.setCurrentIndex(index)
        self.model_combo.blockSignals(False)

    def update_model_button(self) -> None:
        slug = self.model_combo.currentData()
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
        self.model_combo.setEnabled(not self.busy)
        self.update_model_button()

    def set_busy(self, busy: bool) -> None:
        self.busy = busy
        self._update_buttons()
        if busy:
            self.statusBar().showMessage("操作进行中…")
        else:
            self.statusBar().showMessage("就绪")

    def run_action(self, args: list[str], description: str, on_success=None) -> None:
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
        worker.completed.connect(lambda rc, err: self.on_action_done(rc, err, description, on_success))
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

    def on_action_done(self, rc: int, error: str, description: str, on_success) -> None:
        self.set_busy(False)
        if rc == 0:
            self.append_log(f"✔ {description} 完成")
            self.statusBar().showMessage(f"{description}完成", 4000)
            if self._action_warning:
                QMessageBox.information(
                    self,
                    "同步已推迟",
                    "检测到 ChatGPT/Codex 客户端或网关连接正在使用，模型目录更新已推迟。\n\n"
                    "请完全退出 ChatGPT/Codex（macOS 按 ⌘Q）后再点击“立即同步 Copilot 模型”。",
                )
            if self.login_btn.text() == "登录中…":
                self.login_btn.setText("GitHub Copilot 登录")
            self.login_banner.hide()
            if on_success is not None:
                on_success()
        else:
            detail = f"\n{error}" if error else ""
            self.append_log(f"✘ {description} 失败（退出码 {rc}）{detail}")
            if self.login_btn.text() == "登录中…":
                self.login_btn.setText("GitHub Copilot 登录")
            self.login_banner.hide()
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
        QDesktopServices.openUrl(QUrl(url))

    def start_gateway(self) -> None:
        self.run_action(["start"], "启动网关")

    def stop_gateway(self) -> None:
        self.run_action(["stop"], "停止网关")

    def restart_gateway(self) -> None:
        self.run_action(["restart"], "重启网关")

    def sync_models(self) -> None:
        self.run_action(["sync"], "同步 Copilot 模型")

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
                "请先点击“GitHub Copilot 登录”完成授权，再一键配置 Bridge 与 Codex。",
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

    def set_default_model(self) -> None:
        slug = self.model_combo.currentData()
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
