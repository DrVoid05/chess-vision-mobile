"""Мини-панель с лучшими ходами.

Небольшое всегда-поверх-всех окно без рамки, которое можно перетаскивать мышью
за любую точку. Показывает оценку позиции, лучший ход и главную линию Stockfish,
следующие варианты (MultiPV) и оценку последнего хода. Окно исключено из захвата
экрана (WDA_EXCLUDEFROMCAPTURE) и не забирает фокус клавиатуры у игры
(WS_EX_NOACTIVATE), поэтому не мешает ни распознаванию доски, ни вводу в игре.
"""
from __future__ import annotations

import sys
from typing import Any

from PySide6.QtCore import QPoint, QPointF, QRectF, Qt, Signal
from PySide6.QtGui import QColor, QFont, QFontMetrics, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import QWidget

from . import ui_theme as T
from .screen_capture import exclude_window_from_capture
from .widgets import _contrast_text

PANEL_WIDTH = 304
_PAD_X = 14.0


class MiniPanel(QWidget):
    """Перетаскиваемая мини-панель: лучший ход, варианты и оценка последнего хода."""

    moved = Signal(int, int)

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.setWindowFlags(
            Qt.FramelessWindowHint
            | Qt.WindowStaysOnTopHint
            | Qt.Tool
            | Qt.WindowDoesNotAcceptFocus
            | Qt.NoDropShadowWindowHint
        )
        self.setAttribute(Qt.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WA_ShowWithoutActivating, True)
        self.setFocusPolicy(Qt.NoFocus)
        self.setCursor(Qt.OpenHandCursor)
        self.setToolTip("Потяните мышью, чтобы переместить панель")

        self._drag_offset = QPoint(0, 0)
        self._dragging = False
        self._excluded: bool | None = None

        self.mode = "idle"  # idle | hint | terminal
        self.status = "Ожидание хода…"
        self.eval_text = ""
        self.win_white: float | None = None
        self.best_san: str | None = None
        self.best_eval = ""
        self.pv_san: list[str] = []
        self.alt_lines: list[dict[str, str]] = []
        self.grade_info: dict[str, Any] | None = None
        self.terminal_text = ""
        self.bullet = False

        self.setFixedWidth(PANEL_WIDTH)
        self._relayout()

    def set_bullet(self, enabled: bool) -> None:
        """Показывает в шапке молнию, когда включён режим пуля."""
        enabled = bool(enabled)
        if self.bullet != enabled:
            self.bullet = enabled
            self.update()

    # ------------------------------------------------------------------ capture exclusion
    def apply_capture_exclusion(self) -> bool:
        if sys.platform != "win32":
            self._excluded = False
            return False
        try:
            self._excluded = bool(exclude_window_from_capture(int(self.winId())))
        except Exception:
            self._excluded = False
        return bool(self._excluded)

    def is_capture_excluded(self) -> bool:
        if self._excluded is None:
            return self.apply_capture_exclusion()
        return bool(self._excluded)

    def showEvent(self, event) -> None:  # type: ignore[override]
        super().showEvent(event)
        self.apply_capture_exclusion()

    # ------------------------------------------------------------------ данные
    def set_hint(self, payload: dict | None) -> None:
        if not payload:
            self.set_waiting()
            return
        if payload.get("terminal"):
            self.set_terminal(payload.get("terminal_reason") or "Партия завершена")
            return
        raw_lines = payload.get("lines") or []
        lines = [ln for ln in raw_lines if isinstance(ln, dict) and ln.get("san")]
        if not lines:
            self.set_waiting("Ходов нет")
            return
        top = lines[0]
        self.mode = "hint"
        self.status = ""
        self.terminal_text = ""
        self.best_san = str(payload.get("best_san") or top.get("san"))
        self.best_eval = str(top.get("eval_text") or "")
        self.eval_text = str(payload.get("eval_text") or self.best_eval or "")
        try:
            self.win_white = float(payload["win_white"]) if payload.get("win_white") is not None else None
        except Exception:
            self.win_white = None
        self.pv_san = [str(x) for x in (top.get("pv_san") or []) if x]
        self.alt_lines = [
            {"san": str(ln.get("san")), "eval_text": str(ln.get("eval_text") or "")}
            for ln in lines[1:3]
        ]
        self._relayout()

    def set_grade(self, rec: Any, grade: Any, actor: str | None = None) -> None:
        san = getattr(rec, "san", None) or getattr(grade, "played_san", "") or ""
        try:
            accuracy = float(getattr(grade, "accuracy", 0.0) or 0.0)
        except Exception:
            accuracy = 0.0
        self.grade_info = {
            "san": str(san),
            "label": str(getattr(grade, "label_ru", "") or getattr(grade, "key", "")),
            "symbol": str(getattr(grade, "symbol", "")),
            "color": str(getattr(grade, "color", T.ACCENT)),
            "accuracy": accuracy,
            "explanation": str(getattr(grade, "explanation", "") or getattr(grade, "short", "")),
            "key": str(getattr(grade, "key", "")),
            "actor": actor or "",
        }
        self._update_tooltip()
        self.update()

    def clear_grade(self) -> None:
        self.grade_info = None
        self._update_tooltip()
        self._relayout()

    def set_waiting(self, text: str = "Ожидание хода…") -> None:
        self.mode = "idle"
        self.status = text
        self.terminal_text = ""
        self.best_san = None
        self.best_eval = ""
        self.eval_text = ""
        self.win_white = None
        self.pv_san = []
        self.alt_lines = []
        self._relayout()

    def set_terminal(self, text: str) -> None:
        self.mode = "terminal"
        self.terminal_text = text
        self.status = text
        self.best_san = None
        self.best_eval = ""
        self.eval_text = ""
        self.win_white = None
        self.pv_san = []
        self.alt_lines = []
        self._relayout()

    def _update_tooltip(self) -> None:
        tip = "Потяните мышью, чтобы переместить панель."
        if self.grade_info and self.grade_info.get("explanation"):
            tip = f"{self.grade_info['explanation']}\n\n{tip}"
        self.setToolTip(tip)

    # ------------------------------------------------------------------ раскладка
    def _body_height(self) -> float:
        if self.mode == "hint":
            body = 13.0 + 2.0 + 34.0 + 3.0 + 18.0
            if self.alt_lines:
                body += 3.0 + 17.0 * len(self.alt_lines)
            return body
        return 34.0

    def _footer_height(self) -> float:
        return 26.0 if self.grade_info is not None else 22.0

    def _relayout(self) -> None:
        header = 20.0
        body = self._body_height()
        footer = self._footer_height()
        total = 11.0 + header + 6.0 + body + 10.0 + 1.0 + 8.0 + footer + 11.0
        self.setFixedHeight(int(round(total)))
        self.update()

    # ------------------------------------------------------------------ отрисовка
    @staticmethod
    def _spaced_font(size: int, weight: QFont.Weight, spacing: float = 1.0) -> QFont:
        f = T.font(size, weight)
        f.setLetterSpacing(QFont.AbsoluteSpacing, spacing)
        return f

    @staticmethod
    def _mono_font(size: int, weight: QFont.Weight = QFont.DemiBold) -> QFont:
        f = QFont(T.FONT_MONO, -1)
        f.setPixelSize(size)
        f.setWeight(QFont.Weight(weight))
        return f

    def _eval_color(self) -> QColor:
        w = self.win_white
        if w is None:
            return QColor("#c4ccda")
        if w >= 57.0:
            return QColor("#8be3b1")
        if w <= 43.0:
            return QColor("#f08a8a")
        return QColor("#e8ecf3")

    def paintEvent(self, event) -> None:  # type: ignore[override]
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, True)
        p.setRenderHint(QPainter.TextAntialiasing, True)
        w, h = float(self.width()), float(self.height())

        rect = QRectF(0.8, 0.8, w - 1.6, h - 1.6)
        path = QPainterPath()
        path.addRoundedRect(rect, 14.0, 14.0)
        p.fillPath(path, QColor(13, 15, 20, 238))
        p.setPen(QPen(QColor(255, 255, 255, 26), 1.0))
        p.setBrush(Qt.NoBrush)
        p.drawPath(path)

        # Декоративная полоска слева (акцент).
        p.save()
        p.setClipPath(path)
        p.fillRect(QRectF(0.0, 0.0, 3.0, h), T.qcolor(T.ACCENT, 220))
        p.restore()

        x0 = _PAD_X + 3.0
        x1 = w - _PAD_X
        tw = x1 - x0
        y = 11.0

        # ---- шапка: логотип + название, справа оценка позиции
        p.setFont(T.font(12, QFont.Bold))
        p.setPen(T.qcolor(T.ACCENT))
        p.drawText(QRectF(x0, y, 18.0, 20.0), Qt.AlignLeft | Qt.AlignVCenter, "♞")
        p.setFont(T.font(12.5, QFont.Bold))
        p.setPen(QColor("#f4f6fb"))
        title = "Chess Vision ⚡" if self.bullet else "Chess Vision"
        p.drawText(QRectF(x0 + 19.0, y, tw - 70.0, 20.0), Qt.AlignLeft | Qt.AlignVCenter, title)
        if self.eval_text and self.mode != "terminal":
            p.setFont(self._mono_font(13, QFont.Bold))
            p.setPen(self._eval_color())
            p.drawText(QRectF(x1 - 90.0, y, 90.0, 20.0), Qt.AlignRight | Qt.AlignVCenter, self.eval_text)
        y += 20.0 + 6.0

        # ---- тело
        if self.mode == "hint":
            y = self._paint_hint_body(p, x0, y, tw)
        else:
            color = QColor("#f0c97a") if self.mode == "terminal" else QColor(T.MUTED)
            p.setFont(T.font(13.5 if self.mode == "terminal" else 13, QFont.DemiBold))
            fm = QFontMetrics(p.font())
            p.setPen(color)
            text = fm.elidedText(self.status or "Ожидание хода…", Qt.ElideRight, int(tw))
            p.drawText(QRectF(x0, y, tw, 34.0), Qt.AlignLeft | Qt.AlignVCenter, text)
            y += 34.0

        # ---- разделитель
        y += 10.0
        p.setPen(QPen(QColor(255, 255, 255, 26), 1.0))
        p.drawLine(QPointF(x0, y), QPointF(x1, y))
        y += 1.0 + 8.0

        # ---- нижняя строка: оценка последнего хода
        self._paint_footer(p, x0, y, tw)
        p.end()

    def _paint_hint_body(self, p: QPainter, x0: float, y: float, tw: float) -> float:
        # Подпись
        p.setFont(self._spaced_font(10, QFont.DemiBold, 1.1))
        p.setPen(QColor(T.MUTED_2))
        p.drawText(QRectF(x0, y, tw, 13.0), Qt.AlignLeft | Qt.AlignVCenter, "ЛУЧШИЙ ХОД")
        y += 13.0 + 2.0

        # Лучший ход (крупно) + оценка линии справа
        best = self.best_san or "—"
        p.setFont(T.font(11, QFont.DemiBold))
        p.setPen(QColor(T.MUTED))
        fm_small = QFontMetrics(p.font())
        eval_w = 0.0
        if self.best_eval and self.best_eval != self.eval_text:
            eval_w = fm_small.horizontalAdvance(self.best_eval) + 8.0
        p.setFont(T.font(24, QFont.Bold))
        fm_big = QFontMetrics(p.font())
        best_text = fm_big.elidedText(best, Qt.ElideRight, int(tw - eval_w - 4.0))
        p.setPen(QColor("#ffffff"))
        p.drawText(QRectF(x0, y, tw - eval_w, 34.0), Qt.AlignLeft | Qt.AlignVCenter, best_text)
        if eval_w > 0.0:
            p.setFont(self._mono_font(12, QFont.DemiBold))
            p.setPen(QColor("#c4ccda"))
            p.drawText(QRectF(x0 + tw - eval_w, y, eval_w, 34.0), Qt.AlignRight | Qt.AlignVCenter, self.best_eval)
        y += 34.0 + 3.0

        # Главная линия
        p.setFont(T.font(11.5))
        fm = QFontMetrics(p.font())
        pv_text = " → ".join(self.pv_san[:10]) if self.pv_san else "Лучший ход по версии Stockfish."
        if len(self.pv_san) > 10:
            pv_text += " → …"
        pv_text = fm.elidedText(pv_text, Qt.ElideRight, int(tw))
        p.setPen(QColor("#c4ccda"))
        p.drawText(QRectF(x0, y, tw, 18.0), Qt.AlignLeft | Qt.AlignVCenter, pv_text)
        y += 18.0

        # Следующие варианты (MultiPV)
        if self.alt_lines:
            y += 3.0
            mono = self._mono_font(11, QFont.DemiBold)
            for i, alt in enumerate(self.alt_lines, start=2):
                p.setFont(T.font(11.5))
                p.setPen(QColor(T.MUTED))
                num = f"{i}."
                p.drawText(QRectF(x0, y, 18.0, 17.0), Qt.AlignLeft | Qt.AlignVCenter, num)
                ev = alt.get("eval_text") or ""
                ev_w = QFontMetrics(mono).horizontalAdvance(ev) + 6.0 if ev else 0.0
                p.setFont(T.font(12, QFont.DemiBold))
                san = QFontMetrics(p.font()).elidedText(alt.get("san", ""), Qt.ElideRight, int(max(20.0, tw - 24.0 - ev_w)))
                p.setPen(QColor("#dfe4ec"))
                p.drawText(QRectF(x0 + 18.0, y, tw - 18.0 - ev_w, 17.0), Qt.AlignLeft | Qt.AlignVCenter, san)
                if ev:
                    p.setFont(mono)
                    p.setPen(QColor(T.MUTED))
                    p.drawText(QRectF(x0 + tw - ev_w, y, ev_w, 17.0), Qt.AlignRight | Qt.AlignVCenter, ev)
                y += 17.0
        return y

    def _paint_footer(self, p: QPainter, x0: float, y: float, tw: float) -> None:
        info = self.grade_info
        if not info:
            p.setFont(T.font(11))
            p.setPen(QColor(T.MUTED_2))
            p.drawText(QRectF(x0, y, tw, 22.0), Qt.AlignLeft | Qt.AlignVCenter, "Оценка последнего хода появится здесь")
            return
        color = QColor(info.get("color") or T.ACCENT)
        r = 10.0
        cx, cy = x0 + r, y + 13.0
        p.setPen(Qt.NoPen)
        p.setBrush(color)
        p.drawEllipse(QPointF(cx, cy), r, r)
        p.setFont(T.font(11, QFont.Bold))
        p.setPen(_contrast_text(color))
        p.drawText(QRectF(cx - r, cy - r, r * 2.0, r * 2.0), Qt.AlignCenter, info.get("symbol") or "•")

        tx = cx + r + 8.0
        acc = info.get("accuracy") or 0.0
        acc_text = f"{acc:.0f}%" if acc > 0 else ""
        p.setFont(self._mono_font(11, QFont.DemiBold))
        acc_w = QFontMetrics(p.font()).horizontalAdvance(acc_text) + 4.0 if acc_text else 0.0
        title = f"{info.get('san', '')} · {info.get('label', '')}".strip(" ·")
        p.setFont(T.font(12, QFont.DemiBold))
        fm = QFontMetrics(p.font())
        title = fm.elidedText(title, Qt.ElideRight, int(max(20.0, tw - (tx - x0) - acc_w - 4.0)))
        p.setPen(QColor("#f4f6fb"))
        p.drawText(QRectF(tx, y, tw - (tx - x0) - acc_w, 26.0), Qt.AlignLeft | Qt.AlignVCenter, title)
        if acc_text:
            p.setFont(self._mono_font(11, QFont.DemiBold))
            p.setPen(color.lighter(130))
            p.drawText(QRectF(x0 + tw - acc_w, y, acc_w, 26.0), Qt.AlignRight | Qt.AlignVCenter, acc_text)

    # ------------------------------------------------------------------ перетаскивание
    def mousePressEvent(self, event) -> None:  # type: ignore[override]
        if event.button() == Qt.LeftButton:
            self._drag_offset = event.globalPosition().toPoint() - self.frameGeometry().topLeft()
            self._dragging = True
            self.setCursor(Qt.ClosedHandCursor)
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event) -> None:  # type: ignore[override]
        if self._dragging and (event.buttons() & Qt.LeftButton):
            self.move(event.globalPosition().toPoint() - self._drag_offset)
            event.accept()
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event) -> None:  # type: ignore[override]
        if event.button() == Qt.LeftButton and self._dragging:
            self._dragging = False
            self.setCursor(Qt.OpenHandCursor)
            pos = self.pos()
            self.moved.emit(int(pos.x()), int(pos.y()))
            event.accept()
            return
        super().mouseReleaseEvent(event)
