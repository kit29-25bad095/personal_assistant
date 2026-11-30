"""Holographic Arc Reactor and Voice Waveform Widgets for JARVIS Companion."""

from __future__ import annotations

import math
from typing import Optional

from PySide6.QtCore import QPointF, QRectF, Qt, QTimer
from PySide6.QtGui import (
    QColor,
    QFont,
    QLinearGradient,
    QPainter,
    QPainterPath,
    QPen,
    QRadialGradient,
)
from PySide6.QtWidgets import QWidget

from jarvis.ui.companion_state import CompanionState

# Futuristic holographic color palette
COLOR_CYAN = "#00e5ff"
COLOR_CYAN_DIM = "#005577"
COLOR_GOLD = "#ffb300"
COLOR_ALERT = "#ff3d00"
COLOR_GREEN = "#00e676"
COLOR_CRIMSON = "#ff1744"
COLOR_BLUE = "#00b0ff"
COLOR_PURPLE = "#b388ff"


class ArcReactorWidget(QWidget):
    """Vector-drawn holographic Arc Reactor core widget reflecting companion states."""

    def __init__(self, parent: Optional[QWidget] = None, reduced_motion: bool = False) -> None:
        super().__init__(parent)
        self.setMinimumSize(120, 120)
        self._angle = 0.0
        self._pulse = 0.0
        self._pulse_dir = 1
        self._state: CompanionState = CompanionState.IDLE
        self._audio_level = 0.0
        self._reduced_motion = reduced_motion

        # 30 FPS update timer (active only when widget is visible)
        self._timer = QTimer(self)
        self._timer.timeout.connect(self._animate_step)
        if not self._reduced_motion and self.isVisible():
            self._timer.start(33)

    @property
    def state(self) -> CompanionState:
        return self._state

    def set_state(self, state: CompanionState | str) -> None:
        """Update reactor state supporting all 9 CompanionState values."""
        if isinstance(state, CompanionState):
            self._state = state
        else:
            s_str = str(state).upper()
            if s_str == "PROCESSING":  # Map legacy state name to THINKING
                s_str = "THINKING"
            try:
                self._state = CompanionState(s_str)
            except ValueError:
                self._state = CompanionState.IDLE
        self.update()

    def set_audio_level(self, level: float) -> None:
        """Update audio acoustic activity level (0.0 to 1.0)."""
        self._audio_level = max(0.0, min(1.0, float(level)))
        if self._state in (CompanionState.LISTENING, CompanionState.SPEAKING):
            self.update()

    def set_reduced_motion(self, enabled: bool) -> None:
        """Enable or disable active rotation for accessibility/low CPU."""
        self._reduced_motion = enabled
        if enabled:
            self._timer.stop()
        elif self.isVisible():
            self._timer.start(33)
        self.update()

    def showEvent(self, event) -> None:
        """Resume animation timer when widget becomes visible."""
        super().showEvent(event)
        if not self._reduced_motion and not self._timer.isActive():
            self._timer.start(33)

    def hideEvent(self, event) -> None:
        """Pause animation timer when widget is hidden to save CPU."""
        super().hideEvent(event)
        if self._timer.isActive():
            self._timer.stop()

    def _animate_step(self) -> None:
        # State-dependent rotational and pulsation speeds
        if self._state == CompanionState.THINKING:
            speed = 4.0
            pulse_step = 0.06
        elif self._state in (CompanionState.WORKING, CompanionState.SPEAKING):
            speed = 3.0
            pulse_step = 0.05
        elif self._state == CompanionState.ALERT:
            speed = 2.5
            pulse_step = 0.09
        elif self._state == CompanionState.WAITING_FOR_APPROVAL:
            speed = 0.6  # Paused / slow warning cadence
            pulse_step = 0.07
        elif self._state == CompanionState.ERROR:
            speed = 0.0  # Strobe jitter
            pulse_step = 0.08
        elif self._state == CompanionState.SLEEPING:
            speed = 0.3
            pulse_step = 0.01
        else:  # IDLE, LISTENING
            speed = 1.2
            pulse_step = 0.03

        self._angle = (self._angle + speed) % 360
        self._pulse += pulse_step * self._pulse_dir
        if self._pulse >= 1.0:
            self._pulse = 1.0
            self._pulse_dir = -1
        elif self._pulse <= 0.0:
            self._pulse = 0.0
            self._pulse_dir = 1
        self.update()

    def paintEvent(self, event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)

        w = self.width()
        h = self.height()
        center = QPointF(w / 2.0, h / 2.0)
        radius = min(w, h) / 2.0 - 10

        # Distinct visual palettes and styling per state
        if self._state == CompanionState.LISTENING:
            core_color = QColor(COLOR_GREEN)
            outer_color = QColor(0, 150, 70, 140)
        elif self._state == CompanionState.THINKING:
            core_color = QColor(COLOR_GOLD)
            outer_color = QColor(255, 179, 0, 160)
        elif self._state == CompanionState.WORKING:
            core_color = QColor(COLOR_BLUE)
            outer_color = QColor(0, 176, 255, 150)
        elif self._state == CompanionState.SPEAKING:
            core_color = QColor(0, 229, 255)
            outer_color = QColor(0, 229, 255, 180)
        elif self._state == CompanionState.ALERT:
            core_color = QColor("#ff6d00")
            outer_color = QColor(255, 109, 0, 180)
        elif self._state == CompanionState.WAITING_FOR_APPROVAL:
            core_color = QColor(COLOR_CRIMSON)
            outer_color = QColor(255, 23, 68, 200)
        elif self._state == CompanionState.ERROR:
            core_color = QColor(COLOR_ALERT)
            outer_color = QColor(255, 61, 0, 150)
        elif self._state == CompanionState.SLEEPING:
            core_color = QColor(0, 85, 119)
            outer_color = QColor(0, 40, 60, 80)
        else:  # IDLE
            core_color = QColor(0, 200, 240)
            outer_color = QColor(COLOR_CYAN_DIM)

        # 1. Background radial glow
        bg_grad = QRadialGradient(center, radius)
        if self._state == CompanionState.SLEEPING:
            alpha = 30
        elif self._state in (CompanionState.WAITING_FOR_APPROVAL, CompanionState.ALERT):
            alpha = 140 + int(self._pulse * 80)
        elif self._state != CompanionState.IDLE:
            alpha = 150 + int(self._pulse * 40)
        else:
            alpha = 60 + int(self._pulse * 30)

        bg_grad.setColorAt(0.0, QColor(core_color.red(), core_color.green(), core_color.blue(), alpha))
        bg_grad.setColorAt(0.5, QColor(core_color.red(), core_color.green(), core_color.blue(), int(alpha * 0.25)))
        bg_grad.setColorAt(1.0, QColor(6, 9, 14, 0))
        painter.fillRect(self.rect(), bg_grad)

        # 2. Outer Ring & Brackets
        pen = QPen(outer_color, 2)
        painter.setPen(pen)
        painter.setBrush(Qt.NoBrush)
        painter.drawEllipse(center, radius, radius)

        # Warning brackets for WAITING_FOR_APPROVAL & ALERT
        if self._state in (CompanionState.WAITING_FOR_APPROVAL, CompanionState.ALERT):
            hazard_pen = QPen(core_color, 3)
            painter.setPen(hazard_pen)
            bracket_span = 30.0
            for rot_deg in (45, 135, 225, 315):
                painter.save()
                painter.translate(center)
                painter.rotate(rot_deg)
                arc_rect = QRectF(-radius - 3, -radius - 3, (radius + 3) * 2, (radius + 3) * 2)
                painter.drawArc(arc_rect, int(-bracket_span * 8), int(bracket_span * 16))
                painter.restore()

        # Acoustic wave rings for LISTENING / SPEAKING
        if self._state == CompanionState.LISTENING and self._audio_level > 0.05:
            acoustic_r = radius * (0.8 + self._audio_level * 0.25)
            painter.setPen(QPen(QColor(0, 230, 118, int(150 * self._audio_level)), 1.5, Qt.DashLine))
            painter.drawEllipse(center, acoustic_r, acoustic_r)

        # 3. Rotating Segmented Ring
        painter.save()
        painter.translate(center)
        painter.rotate(self._angle)
        num_segments = 12
        segment_pen = QPen(core_color, 2.5)
        painter.setPen(segment_pen)
        for i in range(num_segments):
            rot = (360.0 / num_segments) * i
            painter.save()
            painter.rotate(rot)
            painter.drawLine(int(radius - 12), 0, int(radius - 4), 0)
            painter.restore()
        painter.restore()

        # 4. Counter-rotating inner ring
        painter.save()
        painter.translate(center)
        painter.rotate(-self._angle * 0.8)
        inner_radius = radius * 0.55
        inner_pen = QPen(QColor(core_color.red(), core_color.green(), core_color.blue(), 140), 1.5, Qt.DashLine)
        painter.setPen(inner_pen)
        painter.drawEllipse(QPointF(0, 0), inner_radius, inner_radius)
        painter.restore()

        # 5. Core Arc Ring
        core_radius = radius * 0.35
        core_grad = QRadialGradient(center, core_radius)
        core_grad.setColorAt(0.0, QColor(255, 255, 255, 240))
        core_grad.setColorAt(0.6, core_color)
        core_grad.setColorAt(1.0, QColor(0, 60, 100, 70))
        painter.setPen(QPen(core_color, 2))
        painter.setBrush(core_grad)
        painter.drawEllipse(center, core_radius, core_radius)

        # 6. Central Glow Core
        center_dot_rad = 5.0 + (self._pulse * 3.5)
        if self._state == CompanionState.SLEEPING:
            center_dot_rad = 3.5
        painter.setBrush(QColor(255, 255, 255, 245))
        painter.drawEllipse(center, center_dot_rad, center_dot_rad)


class WaveformWidget(QWidget):
    """Dynamic audio waveform visualizer."""

    def __init__(self, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.setFixedHeight(36)
        self._phase = 0.0
        self._amplitude = 0.2
        self._active = False

        self._timer = QTimer(self)
        self._timer.timeout.connect(self._animate_wave)
        if self.isVisible():
            self._timer.start(40)

    def set_active(self, active: bool, amplitude: float = 0.8) -> None:
        self._active = active
        self._amplitude = amplitude if active else 0.15
        self.update()

    def showEvent(self, event) -> None:
        super().showEvent(event)
        if not self._timer.isActive():
            self._timer.start(40)

    def hideEvent(self, event) -> None:
        super().hideEvent(event)
        if self._timer.isActive():
            self._timer.stop()

    def _animate_wave(self) -> None:
        self._phase = (self._phase + 0.15) % (2 * math.pi)
        self.update()

    def paintEvent(self, event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)

        w = self.width()
        h = self.height()
        mid_y = h / 2.0

        pen = QPen(QColor(COLOR_CYAN if self._active else COLOR_CYAN_DIM), 2)
        painter.setPen(pen)

        path = QPainterPath()
        path.moveTo(0, mid_y)

        num_points = 60
        for i in range(num_points + 1):
            x = (w / num_points) * i
            rel_x = (i / num_points) * 4 * math.pi
            y = mid_y + math.sin(rel_x + self._phase) * (mid_y * 0.7 * self._amplitude)
            path.lineTo(x, y)

        painter.drawPath(path)
