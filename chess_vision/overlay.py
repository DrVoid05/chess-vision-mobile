"""Прозрачный оверлей поверх шахматной доски на экране.

Окно не принимает ввод мыши, всегда поверх остальных и исключено из захвата
экрана (WDA_EXCLUDEFROMCAPTURE), поэтому не мешает распознаванию.
"""
from __future__ import annotations

import ctypes
import math
import sys

import chess
from PySide6.QtCore import QPointF, QRectF, Qt, QTimer
from PySide6.QtGui import QColor, QFont, QFontMetrics, QPainter, QPainterPath, QPen, QPolygonF
from PySide6.QtWidgets import QWidget

from . import ui_theme as T
from .widgets import _contrast_text, square_visual_rc


class BoardOverlay(QWidget):
    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.setWindowFlags(
            Qt.FramelessWindowHint
            | Qt.WindowStaysOnTopHint
            | Qt.Tool
            | Qt.WindowTransparentForInput
            | Qt.NoDropShadowWindowHint
        )
        self.setAttribute(Qt.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WA_ShowWithoutActivating, True)
        self.setAttribute(Qt.WA_TransparentForMouseEvents, True)
        self.setFocusPolicy(Qt.NoFocus)

        self.orientation = "white"
        self.board_rect = QRectF(0, 0, 100, 100)
        self.hint_move: tuple[int, int] | None = None
        self.hint_fen: str | None = None
        self.hint_san: str | None = None
        self.grade = None
        self.record = None
        self.banner_seconds = 8.0
        self._banner_timer = QTimer(self)
        self._banner_timer.setSingleShot(True)
        self._banner_timer.timeout.connect(self._hide_banner)
        self._excluded: bool | None = None

    # ------------------------------------------------------------------ capture exclusion
    def apply_capture_exclusion(self) -> bool:
        """Прячет окно от функций захвата экрана (Windows 10 2004+)."""
        if sys.platform != "win32":
            self._excluded = False
            return False
        try:
            hwnd = int(self.winId())
            user32 = ctypes.windll.user32
            ok = bool(user32.SetWindowDisplayAffinity(hwnd, 0x11))  # WDA_EXCLUDEFROMCAPTURE
            self._excluded = ok
            return ok
        except Exception:
            self._excluded = False
            return False

    def is_capture_excluded(self) -> bool:
        if self._excluded is None:
            return self.apply_capture_exclusion()
        return bool(self._excluded)

    def showEvent(self, event) -> None:  # type: ignore[override]
        super().showEvent(event)
        self.apply_capture_exclusion()

    # ------------------------------------------------------------------ данные
    def configure(self, board_rect: QRectF, orientation: str) -> None:
        self.board_rect = QRectF(board_rect)
        self.orientation = "black" if orientation == "black" else "white"
        self.update()

    def set_hint(self, hint: dict | None, fen: str | None = None) -> None:
        self.hint_move = None
        self.hint_fen = None
        self.hint_san = None
        if hint and not hint.get("terminal"):
            uci = hint.get("best_uci")
            if uci:
                try:
                    m = chess.Move.from_uci(uci)
                    self.hint_move = (m.from_square, m.to_square)
                    self.hint_fen = fen or hint.get("fen")
                    self.hint_san = hint.get("best_san")
                except Exception:
                    pass
        self.update()

    def clear_hint(self) -> None:
        self.hint_move = None
        self.hint_fen = None
        self.hint_san = None
        self.update()

    def set_grade(self, record, grade, seconds: float | None = None) -> None:
        self.record = record
        self.grade = grade
        self._banner_timer.start(int(1000 * (seconds if seconds is not None else self.banner_seconds)))
        self.update()

    def clear_grade(self) -> None:
        self._banner_timer.stop()
        self.grade = None
        self.record = None
        self.update()

    def _hide_banner(self) -> None:
        self.grade = None
        self.record = None
        self.update()

    # ------------------------------------------------------------------ отрисовка
    def _point(self, square: int) -> QPointF:
        r, c = square_visual_rc(square, self.orientation)
        br = self.board_rect
        cw, ch = br.width() / 8.0, br.height() / 8.0
        return QPointF(br.left() + (c + 0.5) * cw, br.top() + (r + 0.5) * ch)

    def _draw_arrow(self, p: QPainter, frm: int, to: int, cell: float, color: QColor) -> None:
        start, end = self._point(frm), self._point(to)
        dx, dy = end.x() - start.x(), end.y() - start.y()
        length = math.hypot(dx, dy)
        if length < 1:
            return
        ux, uy = dx / length, dy / length
        px, py = -uy, ux
        s = QPointF(start.x() + ux * cell * 0.18, start.y() + uy * cell * 0.18)
        tip = QPointF(end.x() - ux * cell * 0.08, end.y() - uy * cell * 0.08)
        head_len = cell * 0.36
        head_half = cell * 0.23
        base = QPointF(tip.x() - ux * head_len, tip.y() - uy * head_len)
        head = QPolygonF([
            QPointF(tip.x(), tip.y()),
            QPointF(base.x() + px * head_half, base.y() + py * head_half),
            QPointF(base.x() - px * head_half, base.y() - py * head_half),
        ])
        shaft = max(5.0, cell * 0.165)
        under = QColor(8, 10, 14, 135)
        p.setPen(QPen(under, shaft + max(3.0, cell * 0.06), Qt.SolidLine, Qt.RoundCap))
        p.drawLine(s, base)
        p.setPen(Qt.NoPen)
        p.setBrush(under)
        p.drawPolygon(head)
        p.setPen(QPen(color, shaft, Qt.SolidLine, Qt.RoundCap))
        p.drawLine(s, base)
        p.setBrush(color)
        p.setPen(Qt.NoPen)
        p.drawPolygon(head)

    def _banner_rect(self) -> QRectF:
        br = self.board_rect
        gap = 8.0
        h = 66.0
        if br.top() >= h + gap:
            return QRectF(br.left(), br.top() - h - gap, br.width(), h)
        if self.height() - br.bottom() >= h + gap + 2:
            return QRectF(br.left(), br.bottom() + gap, br.width(), h)
        # Нет места снаружи — рисуем внутри доски вверху.
        w = min(br.width() - 16.0, 520.0)
        return QRectF(br.left() + (br.width() - w) / 2.0, br.top() + 8.0, w, h)

    def _draw_banner(self, p: QPainter) -> None:
        if self.grade is None:
            return
        g = self.grade
        rec = self.record
        br = self._banner_rect()
        gcol = T.qcolor(g.color)
        path = QPainterPath()
        path.addRoundedRect(br, 13, 13)
        p.fillPath(path, QColor(13, 15, 20, 232))
        p.setPen(QPen(T.qcolor(g.color, 200), 1.6))
        p.drawPath(path)
        # Цветная полоска слева
        p.save()
        p.setClipPath(path)
        p.fillRect(QRectF(br.left(), br.top(), 4.0, br.height()), gcol)
        p.restore()

        # Кружок с символом
        rad = 18.0
        cx = br.left() + 16.0 + rad
        cy = br.top() + br.height() / 2.0
        p.setPen(QPen(QColor(255, 255, 255, 40), 1.0))
        p.setBrush(T.qcolor(g.color, 230))
        p.drawEllipse(QPointF(cx, cy), rad, rad)
        p.setFont(T.font(16, QFont.Bold))
        p.setPen(_contrast_text(g.color))
        p.drawText(QRectF(cx - rad, cy - rad, rad * 2, rad * 2), Qt.AlignCenter, g.symbol)

        tx = cx + rad + 12.0
        tw = max(40.0, br.right() - tx - 12.0)
        san = getattr(rec, "san", g.played_san)
        title = f"{san}   ·   {g.label_ru}"
        p.setFont(T.font(15.5, QFont.Bold))
        p.setPen(QColor("#f4f6fb"))
        fm = QFontMetrics(p.font())
        p.drawText(QRectF(tx, br.top() + 9.0, tw, 24.0), Qt.AlignLeft | Qt.AlignVCenter, fm.elidedText(title, Qt.ElideRight, int(tw)))
        p.setFont(T.font(11.5, QFont.Medium))
        p.setPen(QColor("#c4ccda"))
        fm2 = QFontMetrics(p.font())
        sub = g.explanation or g.short
        p.drawText(QRectF(tx, br.top() + 35.0, tw, 20.0), Qt.AlignLeft | Qt.AlignVCenter, fm2.elidedText(sub, Qt.ElideRight, int(tw)))

    def paintEvent(self, event) -> None:  # type: ignore[override]
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, True)
        br = self.board_rect
        cell = min(br.width(), br.height()) / 8.0
        if self.hint_move:
            self._draw_arrow(p, self.hint_move[0], self.hint_move[1], cell, QColor(72, 209, 128, 218))
        self._draw_banner(p)
