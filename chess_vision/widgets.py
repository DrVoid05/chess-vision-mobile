"""Кастомные виджеты: доска, оценочный бар, карточка хода, список ходов."""
from __future__ import annotations

import json
import math
from pathlib import Path
from typing import Any

import chess
from PySide6.QtCore import QPointF, QRectF, QSize, Qt, Signal
from PySide6.QtGui import QBrush, QColor, QFont, QFontMetrics, QLinearGradient, QPainter, QPainterPath, QPen, QPixmap, QPolygonF
from PySide6.QtWidgets import QFrame, QHBoxLayout, QLabel, QListWidget, QListWidgetItem, QSizePolicy, QVBoxLayout, QWidget

from . import ui_theme as T
from .piece_recognizer import ASSETS_DIR

# ------------------------------------------------------------------ фигуры
CODE_BY_CHAR = {
    "K": "wK", "Q": "wQ", "R": "wR", "B": "wB", "N": "wN", "P": "wP",
    "k": "bK", "q": "bQ", "r": "bR", "b": "bB", "n": "bN", "p": "bP",
}
UNICODE_WHITE = {"K": "♔", "Q": "♕", "R": "♖", "B": "♗", "N": "♘", "P": "♙"}
UNICODE_BLACK = {"k": "♚", "q": "♛", "r": "♜", "b": "♝", "n": "♞", "p": "♟"}


class PieceLibrary:
    def __init__(self) -> None:
        self._manifest: dict[str, str] | None = None
        self._cache: dict[tuple[str, str, int], QPixmap] = {}

    def _load(self) -> dict[str, str]:
        if self._manifest is None:
            self._manifest = {}
            try:
                data = json.loads((ASSETS_DIR / "manifest.json").read_text(encoding="utf-8"))
                for t in data.get("themes", []):
                    self._manifest[t["id"]] = t["path"]
            except Exception:
                pass
        return self._manifest

    def has_theme(self, theme_id: str) -> bool:
        return theme_id in self._load()

    def pixmap(self, theme_id: str, ch: str, size: int, dpr: float = 1.0) -> QPixmap | None:
        code = CODE_BY_CHAR.get(ch)
        if code is None:
            return None
        real = max(8, int(round(size * dpr)))
        key = (theme_id, ch, real)
        if key in self._cache:
            return self._cache[key]
        themes = self._load()
        path = None
        if theme_id in themes:
            path = ASSETS_DIR / themes[theme_id] / f"{code}.png"
        elif themes:
            # Если тема не найдена — берём Neo.
            path = ASSETS_DIR / themes.get("chesscom:neo", next(iter(themes.values()))) / f"{code}.png"
        pm: QPixmap | None = None
        if path is not None and path.is_file():
            src = QPixmap(str(path))
            if not src.isNull():
                pm = src.scaled(real, real, Qt.KeepAspectRatio, Qt.SmoothTransformation)
                pm.setDevicePixelRatio(dpr)
        self._cache[key] = pm  # type: ignore[assignment]
        return pm


PIECES = PieceLibrary()


def _contrast_text(color: str | QColor) -> QColor:
    c = T.qcolor(color)
    lum = (0.2126 * c.redF() + 0.7152 * c.greenF() + 0.0722 * c.blueF())
    return QColor("#0d1117") if lum > 0.6 else QColor("#ffffff")


def _fmt_eval(cp: int | None, mate: int | None) -> str:
    from .classifier import format_eval_white
    return format_eval_white(cp, mate)


def _draw_arrow(p: QPainter, start: QPointF, end: QPointF, cell: float, color: QColor, width_factor: float = 0.15) -> None:
    dx, dy = end.x() - start.x(), end.y() - start.y()
    length = math.hypot(dx, dy)
    if length < 1e-3:
        return
    ux, uy = dx / length, dy / length
    px, py = -uy, ux
    # Укорачиваем стрелку, чтобы она не закрывала центры клеток.
    s = QPointF(start.x() + ux * cell * 0.16, start.y() + uy * cell * 0.16)
    tip = QPointF(end.x() - ux * cell * 0.06, end.y() - uy * cell * 0.06)
    head_len = cell * 0.34
    head_half = cell * 0.21
    shaft_w = max(2.0, cell * width_factor)
    base = QPointF(tip.x() - ux * head_len, tip.y() - uy * head_len)
    head = QPolygonF([
        QPointF(tip.x(), tip.y()),
        QPointF(base.x() + px * head_half, base.y() + py * head_half),
        QPointF(base.x() - px * head_half, base.y() - py * head_half),
    ])
    # Тёмная подложка для контраста.
    under = QColor(10, 12, 16, 120)
    p.setPen(QPen(under, shaft_w + max(2.0, cell * 0.055), Qt.SolidLine, Qt.RoundCap))
    p.drawLine(s, base)
    p.setPen(Qt.NoPen)
    p.setBrush(under)
    p.drawPolygon(head)
    # Основная стрелка.
    p.setPen(QPen(color, shaft_w, Qt.SolidLine, Qt.RoundCap))
    p.drawLine(s, base)
    p.setBrush(color)
    p.setPen(Qt.NoPen)
    p.drawPolygon(head)


def square_visual_rc(square: int, orientation: str) -> tuple[int, int]:
    """Возвращает (визуальная строка сверху, визуальный столбец слева) для поля."""
    file = chess.square_file(square)
    rank = chess.square_rank(square)
    if orientation == "white":
        return 7 - rank, file
    return rank, 7 - file


def visual_rc_square(r: int, c: int, orientation: str) -> int:
    if orientation == "white":
        return chess.square(c, 7 - r)
    return chess.square(7 - c, r)


class ChessBoardWidget(QWidget):
    """Шахматная доска с фигурами, подсветкой, стрелками и оценками."""

    moveRequested = Signal(str)   # UCI-ход, когда interactive=True

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.board: chess.Board | None = chess.Board()
        self.orientation = "white"
        self.theme_id = "chesscom:neo"
        self.interactive = False
        self.last_move: tuple[int, int] | None = None
        self.hint_arrow: tuple[int, int] | None = None
        self.grade_badge: tuple[int, str, str] | None = None   # square, symbol, color
        self.second_arrow: tuple[int, int] | None = None
        self.selected: int | None = None
        self.hover_square: int | None = None
        self.placeholder_text: str | None = None
        self.setMouseTracking(True)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        self.setMinimumSize(340, 340)
        self.setCursor(Qt.ArrowCursor)

    # ------------------------------------------------------------------ API
    def set_board(self, board: chess.Board | None, *, last_move: tuple[int, int] | None = None, keep_arrows: bool = False) -> None:
        self.board = board.copy(stack=False) if board is not None else None
        self.last_move = last_move
        self.selected = None
        self.grade_badge = None if not keep_arrows else self.grade_badge
        if not keep_arrows:
            self.hint_arrow = None
            self.second_arrow = None
        self.update()

    def set_orientation(self, orientation: str) -> None:
        self.orientation = "black" if orientation == "black" else "white"
        self.update()

    def set_theme(self, theme_id: str) -> None:
        self.theme_id = theme_id
        self.update()

    def set_interactive(self, interactive: bool) -> None:
        self.interactive = interactive
        if not interactive:
            self.selected = None
        self.setCursor(Qt.ArrowCursor if not interactive else Qt.PointingHandCursor)
        self.update()

    def set_last_move(self, move_uci: str | None) -> None:
        if move_uci and len(move_uci) >= 4:
            try:
                m = chess.Move.from_uci(move_uci)
                self.last_move = (m.from_square, m.to_square)
            except Exception:
                self.last_move = None
        else:
            self.last_move = None
        self.update()

    def set_hint_arrow(self, uci: str | None, second_uci: str | None = None) -> None:
        self.hint_arrow = None
        self.second_arrow = None
        if uci:
            try:
                m = chess.Move.from_uci(uci)
                self.hint_arrow = (m.from_square, m.to_square)
            except Exception:
                pass
        if second_uci:
            try:
                m2 = chess.Move.from_uci(second_uci)
                self.second_arrow = (m2.from_square, m2.to_square)
            except Exception:
                pass
        self.update()

    def set_grade_badge(self, square: int | None, symbol: str = "", color: str = "#ffffff") -> None:
        if square is None:
            self.grade_badge = None
        else:
            self.grade_badge = (square, symbol, color)
        self.update()

    def set_placeholder(self, text: str | None) -> None:
        self.placeholder_text = text
        self.update()

    # ------------------------------------------------------------------ геометрия
    def _board_geometry(self) -> tuple[float, float, float, float]:
        w, h = self.width(), self.height()
        side = float(min(w, h))
        x0 = (w - side) / 2.0
        y0 = (h - side) / 2.0
        return x0, y0, side, side / 8.0

    def square_at(self, pos: QPointF) -> int | None:
        x0, y0, side, cell = self._board_geometry()
        if not (x0 <= pos.x() < x0 + side and y0 <= pos.y() < y0 + side):
            return None
        c = int((pos.x() - x0) / cell)
        r = int((pos.y() - y0) / cell)
        if r < 0 or r > 7 or c < 0 or c > 7:
            return None
        return visual_rc_square(r, c, self.orientation)

    def square_center(self, square: int) -> QPointF:
        x0, y0, side, cell = self._board_geometry()
        r, c = square_visual_rc(square, self.orientation)
        return QPointF(x0 + (c + 0.5) * cell, y0 + (r + 0.5) * cell)

    def square_rect(self, square: int) -> QRectF:
        x0, y0, side, cell = self._board_geometry()
        r, c = square_visual_rc(square, self.orientation)
        return QRectF(x0 + c * cell, y0 + r * cell, cell, cell)

    # ------------------------------------------------------------------ ввод
    def _legal_from_to(self, frm: int, to: int) -> chess.Move | None:
        if self.board is None:
            return None
        found: chess.Move | None = None
        for m in self.board.legal_moves:
            if m.from_square == frm and m.to_square == to:
                if found is None or m.promotion == chess.QUEEN:
                    found = m
        return found

    def mousePressEvent(self, event) -> None:  # type: ignore[override]
        if event.button() != Qt.LeftButton:
            return super().mousePressEvent(event)
        if not self.interactive or self.board is None or self.placeholder_text:
            return
        sq = self.square_at(event.position())
        if sq is None:
            self.selected = None
            self.update()
            return
        piece = self.board.piece_at(sq)
        turn = self.board.turn
        if self.selected is None:
            if piece is not None and piece.color == turn:
                self.selected = sq
                self.update()
            return
        if sq == self.selected:
            self.selected = None
            self.update()
            return
        if piece is not None and piece.color == turn:
            self.selected = sq
            self.update()
            return
        move = self._legal_from_to(self.selected, sq)
        if move is not None:
            self.selected = None
            self.update()
            self.moveRequested.emit(move.uci())
        else:
            self.selected = None
            self.update()

    def mouseMoveEvent(self, event) -> None:  # type: ignore[override]
        if not self.interactive or self.board is None:
            return
        sq = self.square_at(event.position())
        if sq != self.hover_square:
            self.hover_square = sq
        target = False
        if self.selected is not None and sq is not None:
            target = self._legal_from_to(self.selected, sq) is not None
        piece = self.board.piece_at(sq) if sq is not None else None
        can_select = piece is not None and piece.color == self.board.turn
        self.setCursor(Qt.PointingHandCursor if (target or can_select) else Qt.ArrowCursor)
        self.update()

    def leaveEvent(self, event) -> None:  # type: ignore[override]
        self.hover_square = None
        self.setCursor(Qt.PointingHandCursor if self.interactive else Qt.ArrowCursor)
        self.update()

    # ------------------------------------------------------------------ отрисовка
    def paintEvent(self, event) -> None:  # type: ignore[override]
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, True)
        p.setRenderHint(QPainter.SmoothPixmapTransform, True)
        x0, y0, side, cell = self._board_geometry()
        radius = max(8.0, cell * 0.18)

        clip = QPainterPath()
        clip.addRoundedRect(QRectF(x0, y0, side, side), radius, radius)
        p.save()
        p.setClipPath(clip)

        if self.board is None:
            p.fillRect(QRectF(x0, y0, side, side), T.qcolor(T.PANEL_2))
            p.restore()
            self._draw_placeholder(p, x0, y0, side, "Доска не распознана")
            return

        light = T.qcolor(T.BOARD_LIGHT)
        dark = T.qcolor(T.BOARD_DARK)
        # Клетки
        for r in range(8):
            for c in range(8):
                sq = visual_rc_square(r, c, self.orientation)
                is_light = (chess.square_file(sq) + chess.square_rank(sq)) % 2 == 1
                col = light if is_light else dark
                rect = QRectF(x0 + c * cell, y0 + r * cell, cell + 0.5, cell + 0.5)
                p.fillRect(rect, col)

        # Подсветка последнего хода / выбранной клетки
        if self.last_move:
            hl = QColor(255, 221, 87, 92)
            for sq in self.last_move:
                p.fillRect(self.square_rect(sq), hl)
        if self.selected is not None:
            p.fillRect(self.square_rect(self.selected), QColor(88, 197, 138, 105))
            # Легальные ходы: точки и кольца
            dot = QColor(18, 28, 20, 95)
            for m in self.board.legal_moves:
                if m.from_square != self.selected:
                    continue
                rect = self.square_rect(m.to_square)
                cx, cy = rect.center().x(), rect.center().y()
                if self.board.piece_at(m.to_square) is None:
                    p.setPen(Qt.NoPen)
                    p.setBrush(dot)
                    p.drawEllipse(QPointF(cx, cy), cell * 0.105, cell * 0.105)
                else:
                    p.setBrush(Qt.NoBrush)
                    p.setPen(QPen(dot, max(3.0, cell * 0.075)))
                    p.drawEllipse(QPointF(cx, cy), cell * 0.40, cell * 0.40)

        # Координаты
        coord_font = T.font(max(9.0, cell * 0.155), QFont.Bold)
        p.setFont(coord_font)
        for i in range(8):
            # Буквы снизу
            r_file = 7
            c_file = i
            sq = visual_rc_square(r_file, c_file, self.orientation)
            is_light_bottom = (chess.square_file(sq) + chess.square_rank(sq)) % 2 == 1
            col_txt = QColor(60, 82, 54, 220) if is_light_bottom else QColor(238, 243, 228, 220)
            file_ch = "abcdefgh"[chess.square_file(sq)]
            rect = QRectF(x0 + c_file * cell, y0 + r_file * cell, cell, cell)
            p.setPen(col_txt)
            p.drawText(rect.adjusted(0, 0, -cell * 0.08, -cell * 0.04), Qt.AlignRight | Qt.AlignBottom, file_ch)
            # Цифры слева
            r_rank = i
            c_rank = 0
            sq2 = visual_rc_square(r_rank, c_rank, self.orientation)
            is_light_left = (chess.square_file(sq2) + chess.square_rank(sq2)) % 2 == 1
            col_txt2 = QColor(60, 82, 54, 220) if is_light_left else QColor(238, 243, 228, 220)
            rank_ch = str(chess.square_rank(sq2) + 1)
            rect2 = QRectF(x0 + c_rank * cell, y0 + r_rank * cell, cell, cell)
            p.setPen(col_txt2)
            p.drawText(rect2.adjusted(cell * 0.07, cell * 0.03, 0, 0), Qt.AlignLeft | Qt.AlignTop, rank_ch)

        # Стрелки (под фигурами или над? Рисуем поверх клеток, но под фигурами — так читаемее)
        if self.second_arrow:
            a, b = self.second_arrow
            _draw_arrow(p, self.square_center(a), self.square_center(b), cell, QColor(80, 145, 230, 150), 0.10)
        if self.hint_arrow:
            a, b = self.hint_arrow
            _draw_arrow(p, self.square_center(a), self.square_center(b), cell, QColor(70, 205, 125, 210), 0.15)

        # Фигуры
        dpr = float(self.devicePixelRatioF())
        real_size = max(8, int(round(cell * dpr)))
        for r in range(8):
            for c in range(8):
                sq = visual_rc_square(r, c, self.orientation)
                piece = self.board.piece_at(sq)
                if piece is None:
                    continue
                ch = piece.symbol()
                target = QRectF(x0 + c * cell, y0 + r * cell, cell, cell)
                pm = PIECES.pixmap(self.theme_id, ch, real_size, dpr=1.0)
                if pm is not None and not pm.isNull():
                    p.drawPixmap(target.toRect(), pm)
                else:
                    glyph = UNICODE_WHITE.get(ch) or UNICODE_BLACK.get(ch, "?")
                    f = T.font(cell * 0.72)
                    p.setFont(f)
                    p.setPen(QColor(15, 20, 15, 180))
                    # лёгкая тень
                    p.drawText(target.translated(1.5, 2.0), Qt.AlignCenter, glyph)
                    p.setPen(QColor("#ffffff") if ch.isupper() else QColor("#1b1f27"))
                    p.drawText(target, Qt.AlignCenter, glyph)

        # Бейдж оценки на клетке
        if self.grade_badge is not None:
            sq, symbol, color = self.grade_badge
            rect = self.square_rect(sq)
            rad = cell * 0.215
            cx = rect.right() - rad - cell * 0.06
            cy = rect.bottom() - rad - cell * 0.06
            p.setPen(QPen(QColor(12, 14, 18, 200), max(2.0, cell * 0.035)))
            p.setBrush(T.qcolor(color))
            p.drawEllipse(QPointF(cx, cy), rad, rad)
            p.setFont(T.font(max(9.0, cell * 0.19), QFont.Bold))
            p.setPen(_contrast_text(color))
            p.drawText(QRectF(cx - rad, cy - rad, rad * 2, rad * 2), Qt.AlignCenter, symbol)

        p.restore()

        # Внешняя рамка
        p.setPen(QPen(QColor(255, 255, 255, 26), 1.2))
        p.setBrush(Qt.NoBrush)
        p.drawRoundedRect(QRectF(x0 + 0.6, y0 + 0.6, side - 1.2, side - 1.2), radius, radius)

        if self.placeholder_text:
            self._draw_placeholder(p, x0, y0, side, self.placeholder_text)

    def _draw_placeholder(self, p: QPainter, x0: float, y0: float, side: float, text: str) -> None:
        p.save()
        overlay = QColor(12, 14, 19, 150)
        path = QPainterPath()
        path.addRoundedRect(QRectF(x0, y0, side, side), max(8.0, side * 0.025), max(8.0, side * 0.025))
        p.fillPath(path, overlay)
        p.setPen(QColor(T.TEXT))
        p.setFont(T.font(max(13.0, min(22.0, side * 0.036)), QFont.DemiBold))
        p.drawText(QRectF(x0 + 24, y0, side - 48, side), Qt.AlignCenter | Qt.TextWordWrap, text)
        p.restore()


class EvalBar(QWidget):
    """Горизонтальная шкала перевеса: белые — слева, чёрные — справа."""

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.win_white = 50.0
        self.mate = False
        self.setFixedHeight(18)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)

    def set_eval(self, win_white: float | None, *, mate: bool = False) -> None:
        self.win_white = 50.0 if win_white is None else max(0.0, min(100.0, float(win_white)))
        self.mate = mate
        self.update()

    def paintEvent(self, event) -> None:  # type: ignore[override]
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, True)
        r = QRectF(0.5, 0.5, self.width() - 1.0, self.height() - 1.0)
        rad = r.height() / 2.0
        clip = QPainterPath()
        clip.addRoundedRect(r, rad, rad)
        p.save()
        p.setClipPath(clip)
        # Чёрная половина
        p.fillRect(r, QColor("#101218"))
        # Белая часть
        w = r.width() * self.win_white / 100.0
        grad = QLinearGradient(r.left(), 0, r.right(), 0)
        grad.setColorAt(0.0, QColor("#ffffff"))
        grad.setColorAt(1.0, QColor("#d8dee8"))
        p.fillRect(QRectF(r.left(), r.top(), w, r.height()), QBrush(grad))
        p.restore()
        # Разделитель
        x = r.left() + w
        p.setPen(QPen(QColor("#58c58a") if not self.mate else QColor("#e6b85c"), 2.0))
        p.drawLine(QPointF(x, r.top()), QPointF(x, r.bottom()))
        # Центральная риска
        p.setPen(QPen(QColor(255, 255, 255, 70), 1.0))
        p.drawLine(QPointF(r.center().x(), r.top() + 3), QPointF(r.center().x(), r.bottom() - 3))
        # Рамка
        p.setPen(QPen(QColor(255, 255, 255, 32), 1.0))
        p.setBrush(Qt.NoBrush)
        p.drawRoundedRect(r, rad, rad)


class MoveCardWidget(QWidget):
    """Карточка последнего оценённого хода."""

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.record: Any = None
        self.grade: Any = None
        self.actor_label: str = ""
        self.waiting_title = "Ожидание хода"
        self.waiting_sub = "Сделайте ход на доске — бот оценит его по шкале от бриллиантового до зевка."
        self.setFixedHeight(258)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)

    def set_grade(self, record: Any, grade: Any, actor: str = "") -> None:
        self.record = record
        self.grade = grade
        self.actor_label = actor
        self.update()

    def set_waiting(self, title: str = "Ожидание хода", sub: str = "") -> None:
        self.record = None
        self.grade = None
        self.waiting_title = title
        if sub:
            self.waiting_sub = sub
        self.update()

    def paintEvent(self, event) -> None:  # type: ignore[override]
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, True)
        w, h = self.width(), self.height()
        rect = QRectF(0.5, 0.5, w - 1.0, h - 1.0)
        path = QPainterPath()
        path.addRoundedRect(rect, 16, 16)
        # Фон с лёгким оттенком цвета оценки
        grad = QLinearGradient(0, 0, w, h)
        grad.setColorAt(0.0, QColor(T.PANEL_2))
        grad.setColorAt(1.0, QColor(T.PANEL))
        p.fillPath(path, QBrush(grad))

        if self.grade is None:
            p.fillPath(path, QBrush(grad))
            p.setPen(QPen(QColor(T.BORDER), 1.0))
            p.drawPath(path)
            # Кружок с конём
            cx, cy, rad = 54.0, 58.0, 28.0
            p.setBrush(T.qcolor(T.PANEL_3))
            p.setPen(QPen(QColor(T.BORDER_LIGHT), 1.2))
            p.drawEllipse(QPointF(cx, cy), rad, rad)
            p.setFont(T.font(26, QFont.Bold))
            p.setPen(T.qcolor(T.ACCENT))
            p.drawText(QRectF(cx - rad, cy - rad, rad * 2, rad * 2), Qt.AlignCenter, "♞")
            p.setPen(T.qcolor(T.TEXT))
            p.setFont(T.font(19, QFont.Bold))
            p.drawText(QRectF(98, 34, w - 120, 28), Qt.AlignLeft | Qt.AlignVCenter, self.waiting_title)
            p.setFont(T.font(12, QFont.Medium))
            p.setPen(T.qcolor(T.MUTED))
            sub_rect = QRectF(98, 66, w - 126, 46)
            p.drawText(sub_rect, Qt.AlignLeft | Qt.TextWordWrap, "Оценка появится после первого хода.")
            p.setPen(QPen(QColor(T.BORDER), 1.0))
            p.drawLine(QPointF(22, h - 94), QPointF(w - 22, h - 94))
            p.setPen(T.qcolor(T.MUTED_2))
            p.setFont(T.font(11.5))
            p.drawText(QRectF(22, h - 82, w - 44, h - 100), Qt.AlignLeft | Qt.TextWordWrap, self.waiting_sub)
            return

        g = self.grade
        rec = self.record
        gcol = T.qcolor(g.color)
        # Мягкое цветное свечение слева
        glow = QLinearGradient(0, 0, 220, 0)
        glow.setColorAt(0.0, T.qcolor(g.color, 46))
        glow.setColorAt(1.0, T.qcolor(g.color, 0))
        p.fillPath(path, QBrush(glow))
        p.setPen(QPen(T.qcolor(g.color, 125), 1.2))
        p.drawPath(path)

        # Круг с символом оценки
        cx, cy, rad = 48.0, 48.0, 25.0
        p.setPen(QPen(T.qcolor(g.color, 255), 1.5))
        p.setBrush(T.qcolor(g.color, 225))
        p.drawEllipse(QPointF(cx, cy), rad, rad)
        p.setFont(T.font(19, QFont.Bold))
        p.setPen(_contrast_text(g.color))
        p.drawText(QRectF(cx - rad, cy - rad, rad * 2, rad * 2), Qt.AlignCenter, g.symbol)

        # Заголовок
        left = 86.0
        p.setFont(T.font(11.5, QFont.DemiBold))
        p.setPen(T.qcolor(T.MUTED))
        actor = self.actor_label or ("Белые" if getattr(rec, "color", "w") == "w" else "Чёрные")
        p.drawText(QRectF(left, 14, w - left - 100, 18), Qt.AlignLeft | Qt.AlignVCenter, actor.upper())
        p.setFont(T.font(25, QFont.Bold))
        p.setPen(T.qcolor(T.TEXT))
        san = getattr(rec, "san", g.played_san)
        p.drawText(QRectF(left, 30, w - left - 26, 34), Qt.AlignLeft | Qt.AlignVCenter, san)
        p.setFont(T.font(15.5, QFont.Bold))
        p.setPen(gcol)
        p.drawText(QRectF(left, 64, w - left - 26, 22), Qt.AlignLeft | Qt.AlignVCenter, g.label_ru)
        p.setFont(T.font(11))
        p.setPen(T.qcolor(T.MUTED_2))
        p.drawText(QRectF(left, 86, w - left - 26, 16), Qt.AlignLeft | Qt.AlignVCenter, g.label_en)

        # Чип точности
        acc_txt = f"Точность {g.accuracy:.0f}%"
        p.setFont(T.font(11.5, QFont.DemiBold))
        fm = QFontMetrics(p.font())
        tw = fm.horizontalAdvance(acc_txt) + 20
        chip = QRectF(w - 18 - tw, 16, tw, 24)
        p.setPen(QPen(QColor(T.BORDER_LIGHT), 1.0))
        p.setBrush(T.qcolor(T.PANEL_2))
        p.drawRoundedRect(chip, 12, 12)
        p.setPen(T.qcolor(T.TEXT))
        p.drawText(chip, Qt.AlignCenter, acc_txt)

        # Объяснение (до 3 строк)
        p.setFont(T.font(12.5))
        fm = QFontMetrics(p.font())
        text_rect_w = w - 40
        expl = g.explanation or g.short
        max_h = 58
        br = fm.boundingRect(0, 0, int(text_rect_w), int(max_h), int(Qt.TextWordWrap), expl)
        lines = br.height() / max(1, fm.lineSpacing())
        if lines > 3:
            br2 = fm.boundingRect(0, 0, int(text_rect_w), 2000, int(Qt.TextWordWrap), expl)
            # обрезаем по высоте 3 строк с многоточием
            line_h = fm.lineSpacing()
            cut = 3 * line_h
            # Qt сам нарисует с обрезкой, если задать прямоугольник и слово-перенос;
            # для многоточия используем elidedText по последней строке.
            words = expl.split(" ")
            out = ""
            for word in words:
                test = (out + " " + word).strip()
                if fm.boundingRect(0, 0, int(text_rect_w), 2000, int(Qt.TextWordWrap), test).height() <= cut:
                    out = test
                else:
                    out = out.rstrip(" .,;:") + "…"
                    break
            expl = out
        p.setPen(T.qcolor("#cfd6e3"))
        p.drawText(QRectF(20, 108, text_rect_w, 60), Qt.AlignLeft | Qt.AlignTop | Qt.TextWordWrap, expl)

        # Разделитель
        p.setPen(QPen(QColor(T.BORDER), 1.0))
        p.drawLine(QPointF(20, 174), QPointF(w - 20, 174))

        # Мини-статистика
        cols = [
            ("ПОТЕРЯ ШАНСОВ", f"−{g.drop_pp:.1f}%" if g.drop_pp >= 0.05 else "0.0%", T.DANGER if g.drop_pp >= 20 else (T.WARN if g.drop_pp >= 10 else T.TEXT)),
            ("ОЦЕНКА", f"{_fmt_eval(g.eval_before_cp, g.eval_before_mate)} → {_fmt_eval(g.eval_after_cp, g.eval_after_mate)}", T.TEXT),
            ("ЛУЧШЕ", g.best_san or "—", T.ACCENT if g.best_san and g.best_san != g.played_san else T.TEXT),
        ]
        col_w = (w - 40) / 3.0
        for i, (label, value, color) in enumerate(cols):
            x = 20 + i * col_w
            p.setFont(T.font(9.5, QFont.DemiBold))
            p.setPen(T.qcolor(T.MUTED_2))
            p.drawText(QRectF(x, 186, col_w - 8, 14), Qt.AlignLeft | Qt.AlignVCenter, label)
            p.setFont(T.font(15, QFont.Bold))
            p.setPen(T.qcolor(color))
            p.drawText(QRectF(x, 202, col_w - 8, 24), Qt.AlignLeft | Qt.AlignVCenter, value)
        # Нижняя строка: глубина/тип
        p.setFont(T.font(10.5))
        p.setPen(T.qcolor(T.MUTED_2))
        extra = ""
        if g.is_forced:
            extra = "Единственный легальный ход"
        elif g.is_book:
            extra = "Дебютная книга Lichess"
        elif g.is_sacrifice:
            extra = f"Жертва ≈ {g.sacrifice_gain:.1f} пешки"
        elif g.missed_mate:
            extra = "Был форсированный мат"
        else:
            extra = f"Точность хода {g.accuracy:.1f}%"
        p.drawText(QRectF(20, 230, w - 40, 16), Qt.AlignLeft | Qt.AlignVCenter, extra)


class _MoveCell(QWidget):
    def __init__(self, rec, parent: QWidget | None = None):
        super().__init__(parent)
        self.rec = rec
        layout = QHBoxLayout(self)
        layout.setContentsMargins(4, 0, 4, 0)
        layout.setSpacing(6)
        self.san = QLabel("—")
        self.san.setStyleSheet(f"color:{T.TEXT if rec is not None else T.MUTED_2}; font-size:13px; font-weight:600; background:transparent;")
        self.san.setMinimumWidth(56)
        self.badge = QLabel("")
        self.badge.setFixedSize(26, 22)
        self.badge.setAlignment(Qt.AlignCenter)
        layout.addWidget(self.san, 1)
        layout.addWidget(self.badge, 0)
        self.set_rec(rec)

    def set_rec(self, rec) -> None:
        self.rec = rec
        if rec is None:
            self.san.setText("—")
            self.san.setStyleSheet(f"color:{T.MUTED_2}; font-size:13px; font-weight:500; background:transparent;")
            self.badge.setText("")
            self.badge.setStyleSheet("background:transparent; border:none;")
            self.setToolTip("")
            return
        self.san.setText(rec.san)
        self.san.setStyleSheet(f"color:{T.TEXT}; font-size:13px; font-weight:600; background:transparent;")
        g = rec.grade
        if g is None:
            self.badge.setText("…" if not rec.analyzed else "")
            self.badge.setStyleSheet(f"color:{T.MUTED_2}; background:transparent; font-size:12px;")
            self.setToolTip("Оценка ещё не готова" if not rec.analyzed else "")
        else:
            c = T.qcolor(g.color, 42).name(QColor.HexArgb)
            self.badge.setText(g.symbol)
            self.badge.setStyleSheet(
                f"color:{g.color}; background:rgba({T.qcolor(g.color).red()},{T.qcolor(g.color).green()},{T.qcolor(g.color).blue()},42);"
                f" border:1px solid rgba({T.qcolor(g.color).red()},{T.qcolor(g.color).green()},{T.qcolor(g.color).blue()},120);"
                " border-radius:6px; font-size:12px; font-weight:800;"
            )
            self.setToolTip(f"{rec.san} — {g.label_ru} ({g.label_en})\n{g.explanation}")


class _MoveRow(QWidget):
    def __init__(self, number: int, white_rec, black_rec, parent: QWidget | None = None):
        super().__init__(parent)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(8, 2, 8, 2)
        layout.setSpacing(4)
        num = QLabel(str(number))
        num.setFixedWidth(28)
        num.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        num.setStyleSheet(f"color:{T.MUTED_2}; font-size:12px; font-family:'{T.FONT_MONO}'; background:transparent;")
        layout.addWidget(num)
        self.white_cell = _MoveCell(white_rec)
        self.black_cell = _MoveCell(black_rec)
        layout.addWidget(self.white_cell, 1)
        layout.addWidget(self.black_cell, 1)


class MoveListWidget(QListWidget):
    """Список ходов с цветными значками оценок."""

    recordClicked = Signal(object)

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self._records: list[Any] = []
        self._rows: list[tuple[Any, Any]] = []
        self.setSelectionMode(QListWidget.NoSelection)
        self.setFocusPolicy(Qt.NoFocus)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.setVerticalScrollMode(QListWidget.ScrollPerPixel)
        self.setSpacing(0)
        self.setStyleSheet("QListWidget{background:transparent;border:none;} QListWidget::item{border:none;padding:0;margin:0;}")

    def set_records(self, records: list[Any]) -> None:
        self._records = list(records)
        self.clear()
        self._rows = []
        i = 0
        row_no = 1
        # Если партия начата с хода чёрных, первая строка — «1… ход».
        if records and records[0].color == "b":
            self._append_row(1, None, records[0])
            i = 1
            row_no = 2
        while i < len(records):
            if records[i].color != "w":
                i += 1
                continue
            white = records[i]
            black = records[i + 1] if i + 1 < len(records) and records[i + 1].color == "b" else None
            self._append_row(row_no, white, black)
            row_no += 1
            i += 2 if black is not None else 1
        self.scrollToBottom()

    def _append_row(self, number: int, row_white, row_black) -> None:
        self._rows.append((row_white, row_black))
        item = QListWidgetItem()
        item.setSizeHint(QSize(10, 38))
        self.addItem(item)
        self.setItemWidget(item, _MoveRow(number, row_white, row_black))

    def update_latest(self) -> None:
        """Перерисовать строки после получения оценок (проще пересобрать)."""
        sb = self.verticalScrollBar()
        pos = sb.value()
        self.set_records(self._records)
        sb.setValue(min(pos, sb.maximum())) if sb.maximum() > 0 else None

    def mousePressEvent(self, event) -> None:  # type: ignore[override]
        idx = self.indexAt(event.position().toPoint()).row()
        if 0 <= idx < len(self._rows):
            w, b = self._rows[idx]
            rec = b or w
            if rec is not None:
                self.recordClicked.emit(rec)
        super().mousePressEvent(event)


class LegendWidget(QWidget):
    """Компактная легенда всех оценок (для диалога «Оценки ходов»)."""

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        from .classifier import GRADE_ORDER, GRADES
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(6)
        for key in GRADE_ORDER:
            g = GRADES[key]
            row = QHBoxLayout()
            row.setSpacing(10)
            badge = QLabel(g.symbol)
            badge.setFixedSize(34, 30)
            badge.setAlignment(Qt.AlignCenter)
            c = T.qcolor(g.color)
            badge.setStyleSheet(
                f"color:{g.color}; background:rgba({c.red()},{c.green()},{c.blue()},40); border:1px solid rgba({c.red()},{c.green()},{c.blue()},130);"
                " border-radius:8px; font-size:14px; font-weight:800;"
            )
            txt = QLabel(f"<b>{g.label_ru}</b> <span style='color:{T.MUTED}; font-weight:500;'>{g.label_en}</span><br><span style='color:{T.MUTED}; font-size:12px;'>{g.short}</span>")
            txt.setTextFormat(Qt.RichText)
            txt.setStyleSheet("background:transparent; font-size:13px;")
            row.addWidget(badge, 0, Qt.AlignTop)
            row.addWidget(txt, 1)
            layout.addLayout(row)
