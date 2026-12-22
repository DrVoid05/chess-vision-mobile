"""Главное окно Chess Vision AI: анализ экрана, оверлей, тренировка против Stockfish."""
from __future__ import annotations

import itertools
import math
import queue
import sys
import threading
import time
from pathlib import Path
from typing import Any

import chess
import numpy as np
from PySide6.QtCore import QObject, QPoint, QPointF, QRect, QRectF, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QFont, QFontMetrics, QGuiApplication, QIcon, QImage, QPainter, QPainterPath, QPen, QPixmap, QPolygonF
from PySide6.QtWidgets import (
    QApplication,
    QButtonGroup,
    QComboBox,
    QDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QMainWindow,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from . import ui_theme as T
from .classifier import MoveGrade, format_eval_white, game_accuracy, win_percent_white
from .config import Config
from .dialogs import CalibrationDialog, LegendDialog, SettingsDialog
from .mini_panel import MiniPanel
from .openings import OpeningBook
from .overlay import BoardOverlay
from .piece_recognizer import PieceRecognizer
from .screen_capture import (
    WindowInfo,
    bgr_to_qimage,
    crop_board,
    exclude_window_from_capture,
    find_window,
    grab_screen_bgr,
    grab_window_bgr,
    list_windows,
    norm_from_pixels,
    pixels_from_norm,
    screen_by_index,
    window_alive,
    window_exists,
    window_logical_rect,
)
from .session import (
    GameSession,
    InvalidPosition,
    MoveRecord,
    START_PLACEMENT,
    board_from_placement,
    infer_turn as _infer_turn,
    placement_to_grid,
)
from .widgets import ChessBoardWidget, EvalBar, MoveCardWidget, MoveListWidget
from .worker import AnalysisSettings, EngineWorker


# Режим пуля: эффективные параметры «моментального» мышления.
# Применяются поверх пользовательских настроек (берётся минимум по времени).
BULLET_PRESET: dict[str, int] = {
    "analysis.depth": 8,
    "analysis.movetime_ms": 60,
    "analysis.multipv": 2,
    "play.bot_movetime_ms": 40,
    "play.bot_depth": 6,
    "poll_interval_ms": 180,
}


# ====================================================================== вспомогательные функции
def _terminal_result_text(board: chess.Board) -> str:
    if board.is_checkmate():
        winner = "Белые" if board.turn == chess.BLACK else "Чёрные"
        return f"Мат! Победа: {winner}"
    if board.is_stalemate():
        return "Пат — ничья"
    if board.is_insufficient_material():
        return "Ничья: недостаточно материала"
    if board.is_seventyfive_moves():
        return "Ничья по правилу 75 ходов"
    if board.is_fivefold_repetition():
        return "Ничья: пятикратное повторение"
    return "Партия завершена"


def _terminal_eval(board: chess.Board) -> tuple[float, str]:
    """Возвращает (win% белых, текст оценки) для завершённой партии."""
    if board.is_checkmate():
        if board.turn == chess.BLACK:
            return 100.0, "#0"
        return 0.0, "#0"
    return 50.0, "½–½"


def _count_kings(placement: str) -> tuple[int, int]:
    try:
        grid = placement_to_grid(placement)
    except Exception:
        return 0, 0
    flat = [ch for row in grid for ch in row if ch]
    return flat.count("K"), flat.count("k")


def _actor_for_rec(rec: MoveRecord) -> str:
    return "Белые" if rec.color == "w" else "Чёрные"


def _make_section_title(text: str) -> QLabel:
    lbl = QLabel(text)
    lbl.setObjectName("SectionTitle")
    return lbl


# ====================================================================== превью экрана
class ScreenPreview(QWidget):
    """Снимок экрана с выделенной доской и стрелкой подсказки."""

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.image: QImage | None = None
        self.image_size: tuple[int, int] = (0, 0)
        self.board_px: tuple[int, int, int] | None = None
        self.orientation = "white"
        self.hint: tuple[int, int] | None = None
        self.caption = ""
        self.placeholder = "Нажмите «Калибровка», чтобы указать доску на экране"
        self.placeholder_sub = "Или «Анализировать экран» — если доска уже откалибрована."
        self.setMinimumSize(380, 240)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)

    def set_frame(self, image_bgr: np.ndarray | None) -> None:
        if image_bgr is None:
            return
        self.image = bgr_to_qimage(image_bgr)
        self.image_size = (self.image.width(), self.image.height())
        self.update()

    def clear_frame(self) -> None:
        self.image = None
        self.image_size = (0, 0)
        self.board_px = None
        self.hint = None
        self.caption = ""
        self.update()

    def set_board_rect(self, board_px: tuple[int, int, int] | None, orientation: str = "white") -> None:
        self.board_px = board_px
        self.orientation = "black" if orientation == "black" else "white"
        self.update()

    def set_hint(self, uci: str | None) -> None:
        old = self.hint
        self.hint = None
        if uci:
            try:
                m = chess.Move.from_uci(uci)
                self.hint = (m.from_square, m.to_square)
            except Exception:
                self.hint = None
        if old != self.hint:
            self.update()

    def set_image_size_hint(self, w: int, h: int) -> None:
        self.setMinimumSize(380, int(max(200, 380 * h / max(1, w))))

    # ------------------------------------------------------------------ отрисовка
    def _transform(self) -> tuple[float, float, float]:
        margin = 10.0
        iw, ih = max(1, self.image_size[0]), max(1, self.image_size[1])
        scale = min((self.width() - 2 * margin) / iw, (self.height() - 2 * margin) / ih)
        scale = max(scale, 0.001)
        dw, dh = iw * scale, ih * scale
        return scale, (self.width() - dw) / 2.0, (self.height() - dh) / 2.0

    def _square_center(self, sq: int, bx: float, by: float, side: float) -> QPointF:
        file = chess.square_file(sq)
        rank = chess.square_rank(sq)
        if self.orientation == "white":
            c, r = file, 7 - rank
        else:
            c, r = 7 - file, rank
        cell = side / 8.0
        return QPointF(bx + (c + 0.5) * cell, by + (r + 0.5) * cell)

    def paintEvent(self, event) -> None:  # type: ignore[override]
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, True)
        p.setRenderHint(QPainter.SmoothPixmapTransform, True)
        w, h = self.width(), self.height()
        clip = QPainterPath()
        clip.addRoundedRect(QRectF(0.5, 0.5, w - 1.0, h - 1.0), 12, 12)
        p.save()
        p.setClipPath(clip)
        p.fillRect(QRectF(0, 0, w, h), QColor("#0b0d12"))

        if self.image is None or self.image.isNull():
            p.setPen(T.qcolor(T.MUTED))
            p.setFont(T.font(14, QFont.DemiBold))
            p.drawText(QRectF(24, h / 2.0 - 34, w - 48, 28), Qt.AlignCenter | Qt.TextWordWrap, self.placeholder)
            p.setPen(T.qcolor(T.MUTED_2))
            p.setFont(T.font(11.5))
            p.drawText(QRectF(24, h / 2.0 + 2, w - 48, 48), Qt.AlignHCenter | Qt.AlignTop | Qt.TextWordWrap, self.placeholder_sub)
            p.restore()
            self._draw_border(p, w, h)
            return

        iw, ih = self.image_size
        scale, ox, oy = self._transform()
        dw, dh = iw * scale, ih * scale
        img_rect = QRectF(ox, oy, dw, dh)
        p.drawImage(img_rect, self.image)

        if self.board_px is not None:
            x, y, s = self.board_px
            bx, by = ox + x * scale, oy + y * scale
            bs = s * scale
            br = QRectF(bx, by, bs, bs)
            # Затемняем всё вне доски, чтобы взгляд цеплялся за позицию.
            dim = QColor(6, 8, 12, 120)
            p.fillRect(QRectF(ox, oy, dw, max(0.0, by - oy)), dim)
            p.fillRect(QRectF(ox, by + bs, dw, max(0.0, oy + dh - (by + bs))), dim)
            p.fillRect(QRectF(ox, by, max(0.0, bx - ox), bs), dim)
            p.fillRect(QRectF(bx + bs, by, max(0.0, ox + dw - (bx + bs)), bs), dim)
            # Сетка
            cell = bs / 8.0
            for k in range(1, 8):
                p.setPen(QPen(QColor(255, 255, 255, 46), 1.0))
                p.drawLine(QPointF(bx + k * cell, by), QPointF(bx + k * cell, by + bs))
                p.drawLine(QPointF(bx, by + k * cell), QPointF(bx + bs, by + k * cell))
            # Стрелка подсказки
            if self.hint is not None:
                start = self._square_center(self.hint[0], bx, by, bs)
                end = self._square_center(self.hint[1], bx, by, bs)
                self._draw_arrow(p, start, end, cell, QColor(70, 205, 125, 225))
            # Рамка
            p.setBrush(Qt.NoBrush)
            p.setPen(QPen(QColor(8, 10, 14, 200), 4.5))
            p.drawRect(br)
            p.setPen(QPen(T.qcolor(T.ACCENT), 2.2))
            p.drawRect(br)
            # Размер
            label = f"доска {s}×{s} px"
            p.setFont(T.font(10.5, QFont.Bold))
            fm = QFontMetrics(p.font())
            tw = fm.horizontalAdvance(label) + 16
            badge = QRectF(bx, max(oy + 4, by - 25), tw, 20)
            p.setPen(Qt.NoPen)
            p.setBrush(QColor(12, 14, 19, 220))
            p.drawRoundedRect(badge, 6, 6)
            p.setPen(T.qcolor(T.TEXT))
            p.drawText(badge, Qt.AlignCenter, label)

        if self.caption:
            p.setFont(T.font(10.5, QFont.Medium))
            fm = QFontMetrics(p.font())
            tw = fm.horizontalAdvance(self.caption) + 18
            cap = QRectF(ox + 8, oy + dh - 28, tw, 21)
            p.setPen(Qt.NoPen)
            p.setBrush(QColor(10, 12, 17, 190))
            p.drawRoundedRect(cap, 6, 6)
            p.setPen(T.qcolor("#cfd6e3"))
            p.drawText(cap, Qt.AlignCenter, self.caption)
        p.restore()
        self._draw_border(p, w, h)

    def _draw_border(self, p: QPainter, w: int, h: int) -> None:
        p.setBrush(Qt.NoBrush)
        p.setPen(QPen(QColor(T.BORDER), 1.2))
        p.drawRoundedRect(QRectF(0.6, 0.6, w - 1.2, h - 1.2), 12, 12)

    def _draw_arrow(self, p: QPainter, start: QPointF, end: QPointF, cell: float, color: QColor) -> None:
        dx, dy = end.x() - start.x(), end.y() - start.y()
        length = math.hypot(dx, dy)
        if length < 2:
            return
        ux, uy = dx / length, dy / length
        px, py = -uy, ux
        s = QPointF(start.x() + ux * cell * 0.2, start.y() + uy * cell * 0.2)
        tip = QPointF(end.x() - ux * cell * 0.1, end.y() - uy * cell * 0.1)
        head_len = cell * 0.36
        head_half = cell * 0.22
        base = QPointF(tip.x() - ux * head_len, tip.y() - uy * head_len)
        head = QPolygonF([
            QPointF(tip.x(), tip.y()),
            QPointF(base.x() + px * head_half, base.y() + py * head_half),
            QPointF(base.x() - px * head_half, base.y() - py * head_half),
        ])
        shaft = max(2.5, cell * 0.17)
        under = QColor(8, 10, 14, 140)
        p.setPen(QPen(under, shaft + max(2.0, cell * 0.06), Qt.SolidLine, Qt.RoundCap))
        p.drawLine(s, base)
        p.setPen(Qt.NoPen)
        p.setBrush(under)
        p.drawPolygon(head)
        p.setPen(QPen(color, shaft, Qt.SolidLine, Qt.RoundCap))
        p.drawLine(s, base)
        p.setBrush(color)
        p.setPen(Qt.NoPen)
        p.drawPolygon(head)


class ScreenRecognizer(QObject):
    """Фоновое распознавание позиции на вырезанной доске.

    Снимок экрана и вырезание доски делаются в UI-потоке (Qt требует GUI-поток
    для QScreen.grabWindow), а сравнение с шаблонами — в отдельном потоке,
    чтобы опрос экрана не подвешивал интерфейс.
    """

    recognized = Signal(int, object)   # job_id, RecognizedPosition
    failed = Signal(int, str)          # job_id, сообщение об ошибке

    def __init__(self, recognizer: PieceRecognizer, parent: QObject | None = None):
        super().__init__(parent)
        self._recognizer = recognizer
        self._queue: "queue.Queue[tuple[int, np.ndarray, str, str, str, bool] | None]" = queue.Queue()
        self._latest_lock = threading.Lock()
        self._latest_id = 0
        self._thread = threading.Thread(target=self._run, name="screen-recognizer", daemon=True)
        self._thread.start()

    def submit(self, job_id: int, crop: np.ndarray, theme: str, orientation: str, turn_hint: str, auto: bool) -> None:
        with self._latest_lock:
            self._latest_id = int(job_id)
        self._queue.put((job_id, crop, theme, orientation, turn_hint, auto))

    def stop(self) -> None:
        self._queue.put(None)
        if self._thread.is_alive():
            self._thread.join(timeout=1.0)

    def _run(self) -> None:
        while True:
            job = self._queue.get()
            if job is None:
                return
            job_id, crop, theme, orientation, turn_hint, auto = job
            with self._latest_lock:
                if job_id < self._latest_id:
                    continue  # уже прислана более свежая задача — старую не тратим время
            try:
                if auto:
                    pos, _ = self._recognizer.auto_detect(crop, turn=turn_hint, hint_orientation=orientation)
                else:
                    pos = self._recognizer.recognize(crop, theme, orientation, turn_hint)
                self.recognized.emit(job_id, pos)
            except Exception as exc:  # noqa: BLE001
                self.failed.emit(job_id, str(exc))


class SourceCombo(QComboBox):
    """Список источников кадра: перед раскрытием сообщает, что пора обновить список окон."""

    aboutToShowPopup = Signal()

    def showPopup(self) -> None:  # type: ignore[override]
        self.aboutToShowPopup.emit()
        super().showPopup()


# ====================================================================== главное окно
class MainWindow(QMainWindow):
    def __init__(self, config_path: str | Path | None = None):
        super().__init__()
        self.setWindowTitle("Chess Vision AI — шахматный бот-аналитик")
        self.resize(1600, 980)
        self.setMinimumSize(1320, 860)
        self.setWindowIcon(self._make_icon())

        self.cfg = Config(config_path) if config_path else Config()
        self._source_note: str | None = None
        self._resolve_source_on_startup()
        self.recognizer = PieceRecognizer()
        self.book = OpeningBook()
        self._task_ids = itertools.count(1)

        # --- билеты фоновых задач
        self._grade_tickets: dict[int, tuple[str, MoveRecord]] = {}
        self._hint_tickets: dict[int, tuple[str, str, bool]] = {}
        self._bot_tickets: dict[int, tuple[int, str]] = {}
        self._ticket_times: dict[int, float] = {}

        # --- движок
        self.worker: EngineWorker | None = None
        self.engine_ready = False
        self.engine_name = "Stockfish"
        self._retired_workers: list[EngineWorker] = []

        # --- экран
        self.session = GameSession(self.book)
        self._screen_session_gen = 0
        self._screen_hint_epoch = 0
        self._screen_card_ply: int | None = None
        self._screen_hint: dict | None = None
        self.tracking = False
        self._pending_placement: str | None = None
        self._stable_count = 0
        self._last_synced_placement = ""
        self._last_recognized_placement: str | None = None
        self._mismatch_count = 0
        self._last_frame: np.ndarray | None = None
        self._restore_screen_session()

        # --- тренировка
        self.practice = GameSession(self.book)
        self.practice.reset()
        self.practice_player = "w"
        self.practice_gen = 0
        self._practice_hint_epoch = 0
        self._bot_epoch = 0
        self._bot_retries = 0
        self._practice_card_ply: int | None = None
        self.practice_busy = False
        self.practice_over = False
        self.practice_started = False
        self.practice_hint: dict | None = None
        self.practice_hint_show_for: str | None = None

        # --- таймер опроса экрана и фоновое распознавание
        self.poll_timer = QTimer(self)
        self.poll_timer.timeout.connect(self._poll_screen)
        self._screen_recognizer = ScreenRecognizer(self.recognizer, self)
        self._screen_recognizer.recognized.connect(self._on_screen_recognized)
        self._screen_recognizer.failed.connect(self._on_screen_recognized_failed)
        self._poll_job_seq = 0
        self._poll_active_job: int | None = None
        self._poll_job_ctx: tuple[bool, tuple[int, int, int] | None] = (False, None)
        self._poll_job_started = 0.0
        self._poll_timeouts = 0
        self._retired_recognizers: list[ScreenRecognizer] = []

        self._build_ui()
        self.overlay = BoardOverlay()
        self.overlay.hide()

        # --- мини-панель с лучшими ходами (перетаскиваемая)
        self.mini_panel = MiniPanel()
        self.mini_panel.set_bullet(self._bullet_enabled())
        self.mini_panel.moved.connect(self._on_mini_panel_moved)
        self._restore_mini_panel_position()
        if self.cfg.get("mini_panel.enabled", True):
            self.mini_panel.show()

        # --- сторожевой таймер: не даёт статусам и задачам «зависнуть» навсегда
        self._watchdog = QTimer(self)
        self._watchdog.setInterval(1000)
        self._watchdog.timeout.connect(self._on_watchdog)
        self._watchdog.start()

        self._refresh_screen_board()
        self._refresh_practice_board()
        self._update_screen_controls_state()
        self._update_practice_skill_labels()
        self._start_engine()
        self._set_screen_eval(0, None, win=50.0)
        self._set_practice_eval(0, None, win=50.0)
        if self._source_note:
            self._set_screen_status(self._source_note, "warn")

    # ================================================================== иконка
    @staticmethod
    def _make_icon() -> QIcon:
        pm = QPixmap(64, 64)
        pm.fill(Qt.transparent)
        p = QPainter(pm)
        p.setRenderHint(QPainter.Antialiasing, True)
        p.setPen(Qt.NoPen)
        p.setBrush(QColor("#161b24"))
        p.drawRoundedRect(QRectF(1, 1, 62, 62), 15, 15)
        p.setBrush(QColor(T.ACCENT))
        p.drawRoundedRect(QRectF(5, 5, 54, 54), 12, 12)
        p.setPen(QColor("#0c1a12"))
        p.setFont(T.font(38, QFont.Bold))
        p.drawText(QRectF(0, -2, 64, 64), Qt.AlignCenter, "♞")
        p.end()
        return QIcon(pm)

    # ================================================================== построение интерфейса
    def _build_ui(self) -> None:
        root = QWidget()
        root.setObjectName("Root")
        self.setCentralWidget(root)
        outer = QVBoxLayout(root)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)
        outer.addWidget(self._build_header())

        self.stack = QStackedWidget()
        outer.addWidget(self.stack, 1)
        self.page_screen = self._build_screen_page()
        self.page_practice = self._build_practice_page()
        self.stack.addWidget(self.page_screen)
        self.stack.addWidget(self.page_practice)

    def _build_header(self) -> QWidget:
        header = QFrame()
        header.setObjectName("Header")
        header.setFixedHeight(66)
        h = QHBoxLayout(header)
        h.setContentsMargins(20, 0, 18, 0)
        h.setSpacing(14)

        logo = QLabel("♞")
        logo.setFixedSize(38, 38)
        logo.setAlignment(Qt.AlignCenter)
        logo.setStyleSheet(
            f"background:{T.ACCENT}; color:#0c1a12; border-radius:11px; font-size:25px; font-weight:800;"
        )
        h.addWidget(logo)

        titles = QVBoxLayout()
        titles.setContentsMargins(0, 0, 0, 0)
        titles.setSpacing(0)
        title = QLabel("Chess Vision AI")
        title.setObjectName("Title")
        title.setStyleSheet("font-size:18px; font-weight:700; background:transparent;")
        sub = QLabel("анализ экрана · Stockfish · оценки ходов")
        sub.setObjectName("Subtitle")
        titles.addWidget(title)
        titles.addWidget(sub)
        h.addLayout(titles)

        h.addSpacing(18)
        nav = QFrame()
        nav.setObjectName("Segmented")
        nl = QHBoxLayout(nav)
        nl.setContentsMargins(3, 3, 3, 3)
        nl.setSpacing(2)
        self.nav_group = QButtonGroup(self)
        self.nav_group.setExclusive(True)
        self.btn_nav_screen = QPushButton("Экран")
        self.btn_nav_practice = QPushButton("Тренировка")
        for i, b in enumerate((self.btn_nav_screen, self.btn_nav_practice)):
            b.setCheckable(True)
            b.setObjectName("SegButton")
            b.setMinimumWidth(118)
            self.nav_group.addButton(b, i)
            nl.addWidget(b)
        self.btn_nav_screen.setChecked(True)
        self.btn_nav_screen.clicked.connect(lambda: self._switch_page(0))
        self.btn_nav_practice.clicked.connect(lambda: self._switch_page(1))
        h.addWidget(nav)

        h.addStretch(1)

        # Быстрый режим «пуля»: Stockfish думает моментально.
        self.btn_bullet = QPushButton("⚡ Пуля")
        self.btn_bullet.setObjectName("BulletButton")
        self.btn_bullet.setCheckable(True)
        self.btn_bullet.setCursor(Qt.PointingHandCursor)
        self.btn_bullet.setToolTip(
            "Режим пуля: Stockfish оценивает ходы и играет моментально "
            "(минимальное время поиска, 2 варианта, частый опрос экрана)."
        )
        self.btn_bullet.setChecked(self._bullet_enabled())
        self.btn_bullet.toggled.connect(self._on_bullet_toggled)
        h.addWidget(self.btn_bullet)

        # Статус движка
        pill = QFrame()
        pill.setObjectName("HeaderPill")
        pl = QHBoxLayout(pill)
        pl.setContentsMargins(12, 7, 12, 7)
        pl.setSpacing(8)
        self.pill_dot = QLabel()
        self.pill_dot.setFixedSize(9, 9)
        self.pill_dot.setStyleSheet(f"background:{T.WARN}; border-radius:4px;")
        self.pill_label = QLabel("Запуск Stockfish…")
        self.pill_label.setStyleSheet("font-size:12px; color:#cfd6e3; background:transparent;")
        pl.addWidget(self.pill_dot)
        pl.addWidget(self.pill_label)
        h.addWidget(pill)

        self.btn_legend = QPushButton("Оценки ходов")
        self.btn_legend.setObjectName("GhostButton")
        self.btn_legend.clicked.connect(lambda: LegendDialog(self).exec())
        h.addWidget(self.btn_legend)

        self.btn_settings = QPushButton("Настройки")
        self.btn_settings.setObjectName("GhostButton")
        self.btn_settings.clicked.connect(self._open_settings)
        h.addWidget(self.btn_settings)
        return header

    # ------------------------------------------------------------------ общие блоки
    def _make_eval_block(self, attr_prefix: str) -> QWidget:
        box = QWidget()
        box.setStyleSheet("background:transparent;")
        v = QVBoxLayout(box)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(5)
        top = QHBoxLayout()
        top.setContentsMargins(0, 0, 0, 0)
        cap = QLabel("ОЦЕНКА ПОЗИЦИИ")
        cap.setObjectName("SectionTitle")
        cap.setStyleSheet(f"color:{T.MUTED_2}; font-size:10.5px; font-weight:700; background:transparent;")
        val = QLabel("0.00")
        val.setStyleSheet(f"color:{T.TEXT}; font-size:16px; font-weight:800; font-family:'{T.FONT_MONO}'; background:transparent;")
        top.addWidget(cap)
        top.addStretch(1)
        top.addWidget(val)
        bar = EvalBar()
        v.addLayout(top)
        v.addWidget(bar)
        setattr(self, f"{attr_prefix}_eval_text", val)
        setattr(self, f"{attr_prefix}_eval_bar", bar)
        return box

    def _make_hint_card(self, attr_prefix: str) -> QFrame:
        frame = QFrame()
        frame.setObjectName("PanelFlat")
        v = QVBoxLayout(frame)
        v.setContentsMargins(14, 10, 14, 11)
        v.setSpacing(3)
        top = QHBoxLayout()
        top.setContentsMargins(0, 0, 0, 0)
        cap = QLabel("ПОДСКАЗКА · ЛУЧШИЙ ХОД")
        cap.setStyleSheet(f"color:{T.MUTED_2}; font-size:10.5px; font-weight:700; letter-spacing:0.6px; background:transparent;")
        meta = QLabel("")
        meta.setStyleSheet(f"color:{T.MUTED_2}; font-size:10.5px; background:transparent;")
        meta.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        top.addWidget(cap)
        top.addStretch(1)
        top.addWidget(meta)
        mid = QHBoxLayout()
        mid.setContentsMargins(0, 0, 0, 0)
        mid.setSpacing(10)
        move = QLabel("—")
        move.setStyleSheet(f"color:{T.ACCENT}; font-size:21px; font-weight:800; background:transparent;")
        pv = QLabel("Ход ещё не рассчитан.")
        pv.setStyleSheet(f"color:{T.MUTED}; font-size:11.5px; background:transparent;")
        pv.setWordWrap(True)
        mid.addWidget(move, 0, Qt.AlignTop)
        mid.addWidget(pv, 1, Qt.AlignVCenter)
        v.addLayout(top)
        v.addLayout(mid)
        setattr(self, f"{attr_prefix}_hint_move", move)
        setattr(self, f"{attr_prefix}_hint_pv", pv)
        setattr(self, f"{attr_prefix}_hint_meta", meta)
        return frame

    def _make_stats_frame(self, attr_prefix: str) -> QFrame:
        frame = QFrame()
        frame.setObjectName("PanelFlat")
        v = QVBoxLayout(frame)
        v.setContentsMargins(14, 9, 14, 9)
        v.setSpacing(2)
        acc = QLabel("Точность появится после первых оценок")
        acc.setStyleSheet(f"color:{T.TEXT}; font-size:12.5px; font-weight:600; background:transparent;")
        bad = QLabel("Зевков: 0 · Ошибок: 0 · Упущено побед: 0")
        bad.setStyleSheet(f"color:{T.MUTED}; font-size:11.5px; background:transparent;")
        v.addWidget(acc)
        v.addWidget(bad)
        setattr(self, f"{attr_prefix}_acc_label", acc)
        setattr(self, f"{attr_prefix}_bad_label", bad)
        return frame

    def _make_moves_panel(self, attr_prefix: str) -> QFrame:
        panel = QFrame()
        panel.setObjectName("Panel")
        v = QVBoxLayout(panel)
        v.setContentsMargins(12, 12, 12, 10)
        v.setSpacing(6)
        head = QHBoxLayout()
        head.setContentsMargins(6, 0, 6, 0)
        cap = _make_section_title("ХОДЫ ПАРТИИ")
        hint = QLabel("клик по строке — показать ход в карточке")
        hint.setStyleSheet(f"color:{T.MUTED_2}; font-size:10.5px; background:transparent;")
        head.addWidget(cap)
        head.addStretch(1)
        head.addWidget(hint)
        v.addLayout(head)
        lst = MoveListWidget()
        lst.setMinimumHeight(150)
        v.addWidget(lst, 1)
        setattr(self, f"{attr_prefix}_move_list", lst)
        return panel

    # ------------------------------------------------------------------ страница «Экран»
    def _build_screen_page(self) -> QWidget:
        page = QWidget()
        page.setObjectName("Root")
        root = QHBoxLayout(page)
        root.setContentsMargins(16, 14, 16, 14)
        root.setSpacing(12)

        # ---------- левая колонка: экран и управление
        left = QFrame()
        left.setObjectName("Panel")
        left.setMinimumWidth(390)
        left.setMaximumWidth(470)
        lv = QVBoxLayout(left)
        lv.setContentsMargins(14, 12, 14, 14)
        lv.setSpacing(9)
        lhead = QHBoxLayout()
        lhead.addWidget(_make_section_title("ЭКРАН"))
        lhead.addStretch(1)
        self.screen_rect_label = QLabel("доска не задана")
        self.screen_rect_label.setStyleSheet(f"color:{T.MUTED_2}; font-size:11px; background:transparent;")
        lhead.addWidget(self.screen_rect_label)
        lv.addLayout(lhead)

        src_row = QHBoxLayout()
        src_row.setSpacing(6)
        src_lbl = QLabel("Источник")
        src_lbl.setStyleSheet(f"color:{T.MUTED}; font-size:11.5px; font-weight:600; background:transparent;")
        src_row.addWidget(src_lbl)
        self.source_combo = SourceCombo()
        self.source_combo.setObjectName("SourceCombo")
        self.source_combo.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
        self.source_combo.setMinimumContentsLength(10)
        self.source_combo.setToolTip(
            "Что видит бот: весь экран монитора или только выбранное окно приложения.\n"
            "В режиме окна другие окна (даже перекрывающие его) не захватываются."
        )
        try:
            self.source_combo.view().setTextElideMode(Qt.ElideMiddle)
        except Exception:
            pass
        self.source_combo.aboutToShowPopup.connect(self._refresh_source_combo)
        self.source_combo.currentIndexChanged.connect(self._on_source_combo_changed)
        src_row.addWidget(self.source_combo, 1)
        self.btn_refresh_windows = QPushButton("⟳")
        self.btn_refresh_windows.setToolTip("Обновить список открытых окон")
        self.btn_refresh_windows.setFixedWidth(36)
        self.btn_refresh_windows.setCursor(Qt.PointingHandCursor)
        self.btn_refresh_windows.clicked.connect(self._refresh_source_combo)
        src_row.addWidget(self.btn_refresh_windows)
        lv.addLayout(src_row)
        self._refresh_source_combo()

        self.screen_preview = ScreenPreview()
        lv.addWidget(self.screen_preview, 1)

        row1 = QHBoxLayout()
        row1.setSpacing(8)
        self.btn_analyze = QPushButton("Анализировать экран")
        self.btn_analyze.setObjectName("PrimaryButton")
        self.btn_analyze.setCursor(Qt.PointingHandCursor)
        self.btn_analyze.clicked.connect(self._toggle_tracking)
        self.btn_calibrate = QPushButton("Калибровка")
        self.btn_calibrate.clicked.connect(self._open_calibration)
        row1.addWidget(self.btn_analyze, 3)
        row1.addWidget(self.btn_calibrate, 2)
        lv.addLayout(row1)

        row2 = QHBoxLayout()
        row2.setSpacing(8)
        self.btn_reset = QPushButton("Сброс партии")
        self.btn_reset.setToolTip("Очистить историю и начать партию с текущей позиции на экране.")
        self.btn_reset.clicked.connect(self._on_reset_screen)
        self.btn_hint = QPushButton("Подсказка")
        self.btn_hint.setToolTip("Пересчитать лучший ход для текущей позиции на экране.")
        self.btn_hint.clicked.connect(self._on_manual_screen_hint)
        row2.addWidget(self.btn_reset, 1)
        row2.addWidget(self.btn_hint, 1)
        lv.addLayout(row2)

        self.screen_status = QLabel("Откалибруйте доску и нажмите «Анализировать экран».")
        self.screen_status.setObjectName("StatusText")
        self.screen_status.setWordWrap(True)
        self.screen_status.setMinimumHeight(34)
        lv.addWidget(self.screen_status)

        root.addWidget(left, 0)

        # ---------- средняя колонка: доска
        mid = QFrame()
        mid.setObjectName("Panel")
        mv = QVBoxLayout(mid)
        mv.setContentsMargins(14, 12, 14, 14)
        mv.setSpacing(10)
        mhead = QHBoxLayout()
        mhead.addWidget(_make_section_title("ДОСКА"))
        mhead.addStretch(1)
        self.screen_turn_label = QLabel("Ход белых")
        self.screen_turn_label.setStyleSheet(f"color:{T.MUTED}; font-size:12px; font-weight:600; background:transparent;")
        mhead.addWidget(self.screen_turn_label)
        mv.addLayout(mhead)

        self.screen_board = ChessBoardWidget()
        self.screen_board.setMinimumSize(420, 420)
        mv.addWidget(self.screen_board, 1)
        mv.addWidget(self._make_eval_block("screen"))
        mv.addWidget(self._make_hint_card("screen"))
        root.addWidget(mid, 1)

        # ---------- правая колонка: карточка, статистика, ходы
        right = QWidget()
        right.setObjectName("Root")
        right.setMinimumWidth(360)
        right.setMaximumWidth(450)
        rv = QVBoxLayout(right)
        rv.setContentsMargins(0, 0, 0, 0)
        rv.setSpacing(10)
        self.screen_card = MoveCardWidget()
        self.screen_card.setFixedHeight(258)
        rv.addWidget(self.screen_card)
        rv.addWidget(self._make_stats_frame("screen"))
        rv.addWidget(self._make_moves_panel("screen"), 1)
        root.addWidget(right, 0)

        self.screen_move_list.recordClicked.connect(self._on_screen_move_clicked)
        return page

    # ------------------------------------------------------------------ страница «Тренировка»
    def _build_practice_page(self) -> QWidget:
        page = QWidget()
        page.setObjectName("Root")
        root = QHBoxLayout(page)
        root.setContentsMargins(16, 14, 16, 14)
        root.setSpacing(12)

        # ---------- доска
        left = QFrame()
        left.setObjectName("Panel")
        lv = QVBoxLayout(left)
        lv.setContentsMargins(14, 12, 14, 14)
        lv.setSpacing(10)
        head = QHBoxLayout()
        head.addWidget(_make_section_title("ТРЕНИРОВКА"))
        head.addStretch(1)
        self.practice_turn_label = QLabel("Ход белых")
        self.practice_turn_label.setStyleSheet(f"color:{T.MUTED}; font-size:12px; font-weight:600; background:transparent;")
        head.addWidget(self.practice_turn_label)
        lv.addLayout(head)
        self.practice_board = ChessBoardWidget()
        self.practice_board.setMinimumSize(480, 480)
        self.practice_board.moveRequested.connect(self._on_practice_move)
        lv.addWidget(self.practice_board, 1)
        lv.addWidget(self._make_eval_block("practice"))
        lv.addWidget(self._make_hint_card("practice"))
        root.addWidget(left, 1)

        # ---------- правая колонка
        right = QWidget()
        right.setObjectName("Root")
        right.setMinimumWidth(380)
        right.setMaximumWidth(470)
        rv = QVBoxLayout(right)
        rv.setContentsMargins(0, 0, 0, 0)
        rv.setSpacing(10)

        ctrl = QFrame()
        ctrl.setObjectName("Panel")
        cv = QVBoxLayout(ctrl)
        cv.setContentsMargins(14, 12, 14, 13)
        cv.setSpacing(9)
        chead = QHBoxLayout()
        chead.addWidget(_make_section_title("ИГРА ПРОТИВ STOCKFISH"))
        chead.addStretch(1)
        self.practice_skill_label = QLabel("уровень 10")
        self.practice_skill_label.setStyleSheet(f"color:{T.GOLD}; font-size:12px; font-weight:700; background:transparent;")
        chead.addWidget(self.practice_skill_label)
        cv.addLayout(chead)

        side_row = QHBoxLayout()
        side_row.setSpacing(8)
        seg = QFrame()
        seg.setObjectName("Segmented")
        sl = QHBoxLayout(seg)
        sl.setContentsMargins(3, 3, 3, 3)
        sl.setSpacing(3)
        self.practice_side_group = QButtonGroup(self)
        self.practice_side_group.setExclusive(True)
        self.btn_side_white = QPushButton("Играю белыми")
        self.btn_side_black = QPushButton("Играю чёрными")
        for b in (self.btn_side_white, self.btn_side_black):
            b.setCheckable(True)
            b.setObjectName("SegButton")
            self.practice_side_group.addButton(b)
            sl.addWidget(b, 1)
        self.btn_side_white.setChecked(True)
        self.btn_side_white.clicked.connect(lambda: self._new_practice_game("w"))
        self.btn_side_black.clicked.connect(lambda: self._new_practice_game("b"))
        side_row.addWidget(seg, 1)
        cv.addLayout(side_row)

        btn_row = QHBoxLayout()
        btn_row.setSpacing(8)
        self.btn_new_game = QPushButton("Новая партия")
        self.btn_new_game.setObjectName("PrimaryButton")
        self.btn_new_game.setCursor(Qt.PointingHandCursor)
        self.btn_new_game.clicked.connect(lambda: self._new_practice_game(None))
        self.btn_practice_hint = QPushButton("Подсказка")
        self.btn_practice_hint.setToolTip("Показать лучший ход для вашей позиции.")
        self.btn_practice_hint.clicked.connect(self._on_practice_hint_clicked)
        btn_row.addWidget(self.btn_new_game, 3)
        btn_row.addWidget(self.btn_practice_hint, 2)
        cv.addLayout(btn_row)

        self.practice_status = QLabel("Нажмите «Новая партия», чтобы начать.")
        self.practice_status.setObjectName("StatusText")
        self.practice_status.setWordWrap(True)
        self.practice_status.setMinimumHeight(34)
        cv.addWidget(self.practice_status)
        rv.addWidget(ctrl)

        self.practice_card = MoveCardWidget()
        self.practice_card.setFixedHeight(258)
        self.practice_card.set_waiting("Тренировка", "Сыграйте партию против Stockfish уровня 10 — каждый ваш ход получит оценку, как на экране.")
        rv.addWidget(self.practice_card)
        rv.addWidget(self._make_stats_frame("practice"))
        rv.addWidget(self._make_moves_panel("practice"), 1)
        root.addWidget(right, 0)

        self.practice_move_list.recordClicked.connect(self._on_practice_move_clicked)
        return page

    # ================================================================== навигация
    def _switch_page(self, index: int) -> None:
        if index == 1 and self.tracking:
            self._stop_tracking()
        self.stack.setCurrentIndex(index)
        idx = 0 if index == 0 else 1
        (self.btn_nav_screen if idx == 0 else self.btn_nav_practice).setChecked(True)
        if index == 0:
            self._refresh_screen_board()
        else:
            self._refresh_practice_board()
        self._panel_restore_for_tab("practice" if index == 1 else "screen")

    # ================================================================== движок
    def _bullet_enabled(self) -> bool:
        return bool(self.cfg.get("bullet_mode", False))

    def _effective_poll_interval(self) -> int:
        base = int(self.cfg.get("poll_interval_ms", 650) or 650)
        if self._bullet_enabled():
            return max(120, min(base, int(BULLET_PRESET["poll_interval_ms"])))
        return max(250, base)

    def _analysis_settings(self) -> AnalysisSettings:
        a = self.cfg.get("analysis", {}) or {}
        p = self.cfg.get("play", {}) or {}
        depth = int(a.get("depth", 18))
        movetime = int(a.get("movetime_ms", 1000))
        multipv = int(a.get("multipv", 3))
        bot_movetime = int(p.get("bot_movetime_ms", 700))
        bot_depth = p.get("bot_depth")
        if self._bullet_enabled():
            # Режим пуля: минимальные лимиты, чтобы движок отвечал моментально.
            depth = min(depth, int(BULLET_PRESET["analysis.depth"]))
            movetime = min(movetime, int(BULLET_PRESET["analysis.movetime_ms"]))
            multipv = 2
            bot_movetime = min(bot_movetime, int(BULLET_PRESET["play.bot_movetime_ms"]))
            bot_depth = int(BULLET_PRESET["play.bot_depth"])
        return AnalysisSettings(
            depth=depth,
            movetime_ms=movetime,
            multipv=multipv,
            skill_level=int(p.get("skill_level", 10)),
            bot_movetime_ms=bot_movetime,
            bot_depth=(int(bot_depth) if bot_depth is not None else None),
            engine_path=self.cfg.get("engine_path"),
            analysis_threads=int(a.get("threads", 2)),
            analysis_hash=int(a.get("hash", 128)),
        )

    def _update_engine_pill(self) -> None:
        if not self.engine_ready:
            return
        suffix = " · ⚡ пуля" if self._bullet_enabled() else " · готов"
        self._set_pill(f"{self.engine_name}{suffix}", T.ACCENT)

    def _on_bullet_toggled(self, checked: bool) -> None:
        checked = bool(checked)
        if self._bullet_enabled() == checked:
            self._apply_speed_mode(announce=False)
            return
        self.cfg.set("bullet_mode", checked)
        self._apply_speed_mode(announce=True)

    def _apply_speed_mode(self, *, announce: bool = False) -> None:
        """Применяет текущий режим (обычный/пуля) к таймеру опроса, движку и интерфейсу."""
        bullet = self._bullet_enabled()
        if hasattr(self, "btn_bullet"):
            self.btn_bullet.blockSignals(True)
            self.btn_bullet.setChecked(bullet)
            self.btn_bullet.blockSignals(False)
        self.poll_timer.setInterval(self._effective_poll_interval())
        if hasattr(self, "mini_panel"):
            self.mini_panel.set_bullet(bullet)
        if self.worker is not None:
            self.worker.update_settings(self._analysis_settings())
        self._update_practice_skill_labels()
        if self.engine_ready:
            self._update_engine_pill()
            if bullet:
                s = self._analysis_settings()
                self.pill_label.setToolTip(
                    f"Режим пуля: оценка хода — до {s.movetime_ms} мс (глубина {s.depth}), "
                    f"ход бота — до {s.bot_movetime_ms} мс, опрос экрана — {self._effective_poll_interval()} мс."
                )
            else:
                self.pill_label.setToolTip("")
        if not announce:
            return
        if bullet:
            self._set_screen_status("⚡ Режим пуля включён: Stockfish думает моментально.", "ok")
            if self.tracking and self.engine_ready and self.session.board is not None and not self.session.board.is_game_over():
                self._request_screen_hint()
        else:
            self._set_screen_status("Режим пуля выключен: обычная глубина и время анализа.", "info")

    def _start_engine(self) -> None:
        self.engine_ready = False
        self._set_pill("Запуск Stockfish…", T.WARN)
        worker = EngineWorker(self._analysis_settings(), parent=self)
        worker.ready.connect(self._on_engine_ready)
        worker.failed.connect(self._on_engine_failed)
        worker.grade_ready.connect(self._on_grade_ready)
        worker.hint_ready.connect(self._on_hint_ready)
        worker.bot_ready.connect(self._on_bot_ready)
        self.worker = worker
        worker.start()

    def _restart_engine(self) -> None:
        self._abort_pending_tasks("Движок перезапускается…")
        self.engine_ready = False
        old = self.worker
        self.worker = None
        if old is not None:
            for sig in (old.ready, old.failed, old.grade_ready, old.hint_ready, old.bot_ready):
                try:
                    sig.disconnect()
                except Exception:
                    pass
            if old.stop(timeout=1.5):
                old.deleteLater()
            else:
                # Поток ещё завершается — держим ссылку, чтобы не удалить QObject под работающим потоком.
                self._retired_workers.append(old)
        self._start_engine()

    def _set_pill(self, text: str, color: str) -> None:
        self.pill_label.setText(text)
        self.pill_dot.setStyleSheet(f"background:{color}; border-radius:4px;")

    def _on_engine_ready(self, name: str) -> None:
        self.engine_ready = True
        self.engine_name = name or "Stockfish"
        self._update_engine_pill()
        if not self._bullet_enabled():
            self.pill_label.setToolTip("")
        self._update_screen_controls_state()
        self._refresh_practice_interactive()
        # Возобновляем тренировку, если движок перезапускался или запускался в фоне.
        if self.practice_started and not self.practice_over and self.practice.board is not None:
            board = self.practice.board
            if not board.is_game_over():
                player_is_white = self.practice_player == "w"
                player_turn = board.turn == (chess.WHITE if player_is_white else chess.BLACK)
                if not player_turn:
                    if not self.practice_busy and not self._bot_tickets:
                        self._request_bot_move()
                else:
                    if self.practice_busy and not self._bot_tickets:
                        self.practice_busy = False
                        self._refresh_practice_interactive()
                        if len(self.practice.records) == 0:
                            self._set_practice_status("Ваш ход. Кликните по фигуре и затем по целевому полю.", "ok")
                            self._request_practice_hint(show=False)
        if self.tracking and self.session.board is not None and not self.session.board.is_game_over():
            hint = self._screen_hint
            if hint is None or hint.get("fen") != self.session.board.fen():
                self._request_screen_hint()

    def _fail_ticket(self, kind: str, tid: Any, msg: str, tag: str | None = None) -> None:
        """Помечает фоновую задачу неудачной и приводит интерфейс в согласованное состояние."""
        if tid is not None:
            self._ticket_times.pop(tid, None)
        if kind == "grade":
            ticket = self._grade_tickets.pop(tid, None)
            if not ticket:
                return
            tab, rec = ticket
            rec.analyzed = True
            rec.analysis_error = msg
            session = self.session if tab == "screen" else self.practice
            if any(r is rec for r in session.records):
                rec.grade = None
                self._grade_failed(tab, rec, msg)
        elif kind == "hint":
            ticket = self._hint_tickets.pop(tid, None)
            tab = ticket[0] if ticket else tag
            text = f"Ошибка расчёта подсказки: {msg}"
            if tab == "practice":
                self._set_practice_status(text, "error")
                if ticket and ticket[2]:
                    self.practice_hint_move.setText("—")
                    self.practice_hint_pv.setText(text)
                    self.practice_hint_meta.setText("")
                    self.practice_hint_show_for = None
            elif tab == "screen":
                self._set_screen_status(text, "error")
        elif kind == "bot_move":
            self._bot_tickets.pop(tid, None)
            self._set_practice_status(f"Ошибка хода Stockfish: {msg}", "error")
            self._bot_move_failed(f"Ошибка хода Stockfish: {msg}")

    def _on_engine_failed(self, payload: dict) -> None:
        kind = payload.get("kind")
        msg = payload.get("message", "неизвестная ошибка")
        if kind == "init":
            self.engine_ready = False
            self._set_pill("Stockfish не запущен", T.DANGER)
            self.pill_label.setToolTip(msg)
            self._set_screen_status(f"Stockfish не запущен: {msg}", "error")
            self._set_practice_status("Stockfish не запущен — откройте «Настройки» и укажите путь к движку.", "error")
            if self.practice_busy and not self._bot_tickets:
                self.practice_busy = False
            self._refresh_practice_interactive()
            return
        self._fail_ticket(kind, payload.get("id"), msg, payload.get("tag"))

    def _abort_pending_tasks(self, note: str = "") -> None:
        self._grade_tickets.clear()
        self._hint_tickets.clear()
        self._bot_tickets.clear()
        self._ticket_times.clear()
        self.practice_busy = False

    # ------------------------------------------------------------------ сторожевой таймер
    def _ticket_timeout(self, kind: str) -> float:
        if self._bullet_enabled():
            return {"grade": 15.0, "hint": 10.0, "bot_move": 10.0}.get(kind, 10.0)
        return {"grade": 60.0, "hint": 40.0, "bot_move": 35.0}.get(kind, 40.0)

    def _reset_screen_recognizer(self) -> None:
        old = self._screen_recognizer
        for sig in (old.recognized, old.failed):
            try:
                sig.disconnect()
            except Exception:
                pass
        try:
            old.stop()
        except Exception:
            pass
        self._retired_recognizers.append(old)
        rec = ScreenRecognizer(self.recognizer, self)
        rec.recognized.connect(self._on_screen_recognized)
        rec.failed.connect(self._on_screen_recognized_failed)
        self._screen_recognizer = rec

    def _on_watchdog(self) -> None:
        """Следит, чтобы ни одна задача и ни один статус не «думали» бесконечно."""
        if self.worker is not None and not self.worker.is_alive:
            self._set_screen_status("Фоновый поток Stockfish завершился — перезапускаю движок…", "warn")
            self._restart_engine()
        now = time.monotonic()
        pending: list[tuple[str, int]] = []
        expired = False
        for tid, t0 in list(self._ticket_times.items()):
            if tid in self._grade_tickets:
                kind = "grade"
            elif tid in self._hint_tickets:
                kind = "hint"
            elif tid in self._bot_tickets:
                kind = "bot_move"
            else:
                self._ticket_times.pop(tid, None)
                continue
            if now - t0 > self._ticket_timeout(kind):
                expired = True
            pending.append((kind, tid))
        if expired and pending:
            # Движок перезапускается, поэтому все незавершённые задачи завершаем ошибкой.
            for kind, tid in pending:
                self._fail_ticket(kind, tid, "движок не ответил вовремя — перезапускаю Stockfish")
            self._restart_engine()
        if (
            self.tracking
            and self._poll_active_job is not None
            and self._poll_job_started > 0.0
            and now - self._poll_job_started > 4.0
        ):
            self._poll_active_job = None
            self._poll_job_started = 0.0
            self._poll_timeouts += 1
            if self._poll_timeouts >= 2:
                self._reset_screen_recognizer()
                self._poll_timeouts = 0
                self._set_screen_status("Распознавание кадра зависло — модуль распознавания перезапущен.", "warn")
            else:
                self._set_screen_status("Распознавание кадра затянулось — пробую следующий кадр…", "warn")

    # ================================================================== экран: состояние
    def _restore_screen_session(self) -> None:
        self.session = GameSession(self.book)
        fen = self.cfg.get("start_fen")
        if fen:
            try:
                self.session.reset(fen)
            except Exception:
                self.session.reset()
        else:
            self.session.reset()
        self._last_synced_placement = self.session.board.board_fen() if self.session.board else ""

    def _board_theme(self) -> str:
        tid = self.cfg.get("theme_id") or "chesscom:neo"
        if tid == "auto" or not self.recognizer.theme_by_id.get(tid):
            return "chesscom:neo"
        return tid

    def _screen_orientation(self) -> str:
        return "black" if self.cfg.get("orientation") == "black" else "white"

    def _update_screen_controls_state(self) -> None:
        if not hasattr(self, "btn_analyze"):
            return
        self.btn_analyze.setEnabled(True)
        self.btn_hint.setEnabled(self.engine_ready)
        self.btn_practice_hint.setEnabled(self.engine_ready)

    def _set_screen_status(self, text: str, kind: str = "info") -> None:
        color = {"info": T.MUTED, "ok": T.ACCENT, "warn": T.WARN, "error": "#ff8f8f"}.get(kind, T.MUTED)
        self.screen_status.setStyleSheet(f"color:{color}; font-size:12px; background:transparent;")
        self.screen_status.setText(text)

    def _set_practice_status(self, text: str, kind: str = "info") -> None:
        color = {"info": T.MUTED, "ok": T.ACCENT, "warn": T.WARN, "error": "#ff8f8f"}.get(kind, T.MUTED)
        self.practice_status.setStyleSheet(f"color:{color}; font-size:12px; background:transparent;")
        self.practice_status.setText(text)

    def _set_screen_eval(self, cp_white: int | None, mate_white: int | None, *, win: float | None = None) -> None:
        if win is None:
            win = win_percent_white(cp_white, mate_white)
        self.screen_eval_bar.set_eval(win, mate=mate_white is not None)
        self.screen_eval_text.setText(format_eval_white(cp_white, mate_white))

    def _set_practice_eval(self, cp_white: int | None, mate_white: int | None, *, win: float | None = None) -> None:
        if win is None:
            win = win_percent_white(cp_white, mate_white)
        self.practice_eval_bar.set_eval(win, mate=mate_white is not None)
        self.practice_eval_text.setText(format_eval_white(cp_white, mate_white))

    # ================================================================== экран: калибровка
    def _open_calibration(self) -> bool:
        was_tracking = self.tracking
        if was_tracking:
            self._stop_tracking()
        # При захвате всего экрана прячем собственные окна, чтобы они не перекрыли доску
        # на снимке (окна-источники захватываются через PrintWindow и от этого не зависят).
        restore_windows: list[QWidget] = []
        if not self._source_is_window():
            for w in (self.mini_panel, self.overlay, self):
                if w.isVisible():
                    w.hide()
                    restore_windows.append(w)
            if restore_windows:
                QApplication.processEvents()
                time.sleep(0.08)
                QApplication.processEvents()
        try:
            frame = self._grab_source_frame()
        finally:
            for w in restore_windows:
                w.show()
            if restore_windows:
                QApplication.processEvents()
        if frame is None:
            msg = (
                "Не удалось получить снимок выбранного окна. Разверните его и попробуйте снова."
                if self._source_is_window()
                else "Не удалось получить снимок экрана. Проверьте выбор монитора в настройках."
            )
            QMessageBox.warning(self, "Калибровка", msg)
            if was_tracking:
                self._start_tracking()
            return False
        existing = {
            "board": self.cfg.get("board"),
            "theme_id": self.cfg.get("theme_id") or "auto",
            "orientation": self.cfg.get("orientation") or "white",
            "turn": self.cfg.get("turn") or "w",
        }
        dlg = CalibrationDialog(frame, self.recognizer, existing=existing, parent=self)
        if dlg.exec() != QDialog.Accepted or not dlg.data:
            if was_tracking:
                self._start_tracking()
            return False
        data = dlg.data
        self._apply_calibration(data, frame)
        if was_tracking:
            self._start_tracking()
        return True

    def _apply_calibration(self, data: dict, frame: np.ndarray | None = None) -> None:
        board_norm = data.get("board")
        self.cfg.update(
            {
                "board": board_norm,
                "theme_id": data.get("theme_id") or "chesscom:neo",
                "orientation": data.get("orientation") or "white",
                "turn": data.get("turn") or "w",
            }
        )
        fen = data.get("fen")
        placement = data.get("placement")
        try:
            if placement:
                self.cfg.set("start_fen", board_from_placement(placement, data.get("turn") or "w").fen())
            elif fen:
                self.cfg.set("start_fen", fen)
            else:
                self.cfg.set("start_fen", None)
        except InvalidPosition:
            self.cfg.set("start_fen", None)
        self.cfg.set("start_placement", placement)
        if frame is not None:
            self._last_frame = frame
            self.screen_preview.set_frame(frame)
            img_h, img_w = frame.shape[:2]
            px = pixels_from_norm(board_norm, img_w, img_h)
            self.screen_preview.set_board_rect(px, self._screen_orientation())
            self.screen_preview.set_hint(None)
            if px:
                self.screen_rect_label.setText(f"{px[0]}, {px[1]} · {px[2]}×{px[2]} px")
            self.screen_preview.caption = f"снимок {img_w}×{img_h} · тема {self._board_theme()}"
        self._reset_screen_session(
            fen=self.cfg.get("start_fen"),
            placement=placement if placement else None,
            turn=data.get("turn") or "w",
            keep_status=True,
        )
        self._update_overlay_geometry()
        self._update_screen_controls_state()
        self._set_screen_status(
            "Доска откалибрована. Нажмите «Анализировать экран», чтобы бот следил за партией.", "ok"
        )

    # ================================================================== источник кадра: экран или окно
    def _resolve_source_on_startup(self) -> None:
        """Проверяет сохранённый источник-окно: окно могло закрыться или получить новый дескриптор."""
        if (self.cfg.get("source") or "screen") != "window":
            return
        hwnd = int(self.cfg.get("window_hwnd") or 0)
        if hwnd and window_exists(hwnd):
            return
        title = str(self.cfg.get("window_title") or "")
        process = str(self.cfg.get("window_process") or "")
        found = find_window(title, process or None) if title else None
        if found is not None:
            self.cfg.update(
                {"window_hwnd": int(found.hwnd), "window_title": found.title, "window_process": found.process},
                save=False,
            )
            return
        self.cfg.update(
            {"source": "screen", "window_hwnd": None, "window_title": "", "window_process": ""},
            save=False,
        )
        self._source_note = (
            f"Окно «{title}» не найдено — выбран захват всего экрана. Выберите окно заново в списке «Источник»."
            if title
            else "Сохранённое окно не найдено — выбран захват всего экрана."
        )

    def _source_is_window(self) -> bool:
        return (self.cfg.get("source") or "screen") == "window" and bool(self.cfg.get("window_hwnd"))

    def _grab_source_frame(self) -> np.ndarray | None:
        """Кадр выбранного источника: весь монитор или только выбранное окно (PrintWindow)."""
        try:
            if self._source_is_window():
                return grab_window_bgr(int(self.cfg.get("window_hwnd")))
            return grab_screen_bgr(int(self.cfg.get("monitor_index", 0)))
        except Exception:
            return None

    def _source_anchor(self) -> tuple[int, int, int, int] | None:
        """Логический прямоугольник (x, y, w, h) источника на экране — для позиционирования оверлея."""
        if self._source_is_window():
            hwnd = int(self.cfg.get("window_hwnd"))
            if not window_alive(hwnd):
                return None
            return window_logical_rect(hwnd)
        screen = screen_by_index(int(self.cfg.get("monitor_index", 0)))
        if screen is None:
            return None
        g = screen.geometry()
        return g.x(), g.y(), g.width(), g.height()

    @staticmethod
    def _window_item_label(info: WindowInfo) -> str:
        title = (info.title or "").strip()
        label = f"{title} — {info.process}" if info.process else title
        if len(label) > 72:
            label = label[:69].rstrip() + "…"
        return label

    def _refresh_source_combo(self, *_args) -> None:
        """Заполняет список источников: весь экран + открытые окна приложений."""
        combo = getattr(self, "source_combo", None)
        if combo is None:
            return
        current = ("window", int(self.cfg.get("window_hwnd"))) if self._source_is_window() else ("screen", None)
        combo.blockSignals(True)
        try:
            combo.clear()
            monitor = int(self.cfg.get("monitor_index", 0))
            combo.addItem(f"Весь экран (монитор {monitor + 1})", {"mode": "screen"})
            combo.setItemData(0, "Захват всего выбранного монитора (другой монитор выбирается в настройках).", Qt.ToolTipRole)
            selected = 0
            try:
                windows = list_windows()
            except Exception:
                windows = []
            seen_current = False
            for info in windows:
                data = {"mode": "window", "hwnd": int(info.hwnd), "title": info.title, "process": info.process}
                if current[0] == "window" and current[1] == int(info.hwnd):
                    seen_current = True
                    selected = combo.count()
                combo.addItem(self._window_item_label(info), data)
                combo.setItemData(
                    combo.count() - 1,
                    f"{info.title}\n{info.process} · {info.width}×{info.height}".strip(),
                    Qt.ToolTipRole,
                )
            if current[0] == "window" and not seen_current:
                # Окно свёрнуто или не попало в список — оставляем его выбранным.
                hwnd = int(current[1])
                title = str(self.cfg.get("window_title") or "Окно")
                process = str(self.cfg.get("window_process") or "")
                label = f"{title} — {process}" if process else title
                if len(label) > 60:
                    label = label[:57].rstrip() + "…"
                data = {"mode": "window", "hwnd": hwnd, "title": title, "process": process}
                selected = combo.count()
                suffix = " (свёрнуто)" if window_exists(hwnd) else " (окно закрыто)"
                combo.addItem(label + suffix, data)
            combo.setCurrentIndex(selected)
        finally:
            combo.blockSignals(False)

    def _on_source_combo_changed(self, index: int) -> None:
        data = self.source_combo.itemData(index)
        if isinstance(data, dict):
            self._set_source(data)

    def _set_source(self, data: dict) -> bool:
        """Переключает источник кадра («весь экран» / конкретное окно). True — если источник изменился."""
        if data.get("mode") == "window" and data.get("hwnd"):
            mode = "window"
            hwnd = int(data["hwnd"])
            title = str(data.get("title") or "")
            process = str(data.get("process") or "")
            if self._source_is_window() and int(self.cfg.get("window_hwnd")) == hwnd:
                return False
        else:
            mode = "screen"
            hwnd, title, process = None, "", ""
            if not self._source_is_window():
                return False

        if self.tracking:
            self._stop_tracking()
        if mode == "window":
            self.cfg.update(
                {"source": "window", "window_hwnd": hwnd, "window_title": title, "window_process": process}
            )
        else:
            self.cfg.update({"source": "screen", "window_hwnd": None, "window_title": "", "window_process": ""})
        # Координаты доски хранятся в долях от кадра источника — при смене источника нужна новая калибровка.
        self.cfg.set("board", None)
        self._last_frame = None
        self._poll_active_job = None
        self._pending_placement = None
        self._stable_count = 0
        self._mismatch_count = 0
        self.screen_rect_label.setText("доска не задана")
        self.screen_preview.clear_frame()
        self.screen_preview.set_hint(None)
        self.overlay.hide()
        self._update_overlay_geometry()
        self._refresh_source_combo()
        if mode == "window":
            self._set_screen_status(
                f"Источник: окно «{title or process or hwnd}». Нажмите «Калибровка», чтобы указать доску в этом окне.",
                "info",
            )
        else:
            self._set_screen_status("Источник: весь экран монитора. Нажмите «Калибровка», чтобы указать доску.", "info")
        return True

    # ================================================================== экран: управление
    def _reset_screen_session(
        self,
        *,
        fen: str | None = None,
        placement: str | None = None,
        turn: str = "w",
        keep_status: bool = False,
    ) -> None:
        self._screen_session_gen += 1
        self._screen_hint_epoch += 1
        self._drop_grade_tickets("screen")
        self._drop_hint_tickets("screen")
        self._screen_hint = None
        self._screen_card_ply = None
        self._pending_placement = None
        self._stable_count = 0
        self._mismatch_count = 0
        self._poll_active_job = None
        self._poll_job_started = 0.0
        self._poll_timeouts = 0
        session = GameSession(self.book)
        try:
            if placement:
                session.reset_from_placement(placement, turn or "w")
            elif fen:
                session.reset(fen)
            else:
                session.reset()
        except Exception:
            session.reset()
        self.session = session
        self._last_synced_placement = self.session.board.board_fen()
        self._last_recognized_placement = self.session.board.board_fen()
        self.screen_card.set_waiting("Ожидание хода", "Сделайте ход на доске — бот оценит его по шкале от бриллиантового до зевка.")
        self.screen_move_list.set_records([])
        self._update_stats("screen")
        self.screen_hint_move.setText("—")
        self.screen_hint_pv.setText("Ход ещё не рассчитан.")
        self.screen_hint_meta.setText("")
        self.overlay.clear_hint()
        self.overlay.clear_grade()
        self.screen_preview.set_hint(None)
        if self._panel_tab() == "screen":
            self.mini_panel.clear_grade()
            self.mini_panel.set_waiting("Ожидание хода…")
        self._refresh_screen_board()
        if self.session.board.is_game_over():
            self._apply_screen_terminal()
        else:
            self._set_screen_eval(0, None, win=50.0)
        if self.tracking and not self.session.board.is_game_over():
            self._request_screen_hint()
        if not keep_status:
            self._set_screen_status("Партия сброшена. Слежу за экраном…" if self.tracking else "Партия сброшена.", "info")

    def _drop_grade_tickets(self, tab: str) -> None:
        for k in [k for k, v in self._grade_tickets.items() if v[0] == tab]:
            self._grade_tickets.pop(k, None)
            self._ticket_times.pop(k, None)

    def _drop_hint_tickets(self, tab: str) -> None:
        for k in [k for k, v in self._hint_tickets.items() if v[0] == tab]:
            self._hint_tickets.pop(k, None)
            self._ticket_times.pop(k, None)

    def _on_reset_screen(self) -> None:
        placement = self._last_recognized_placement or self._pending_placement
        turn = self.cfg.get("turn") or "w"
        if placement and self._last_synced_placement and placement != self._last_synced_placement:
            inferred = _infer_turn(self._last_synced_placement, placement)
            if inferred:
                turn = inferred
        if placement:
            try:
                self._reset_screen_session(placement=placement, turn=turn)
                return
            except Exception:
                pass
        self._reset_screen_session(fen=self.cfg.get("start_fen"))

    def _toggle_tracking(self) -> None:
        if self.tracking:
            self._stop_tracking()
        else:
            self._start_tracking()

    def _start_tracking(self) -> None:
        if not self.cfg.get("board"):
            if not self._open_calibration():
                return
        self.tracking = True
        self._pending_placement = None
        self._stable_count = 0
        self._mismatch_count = 0
        self._poll_active_job = None
        self._poll_job_started = 0.0
        self._poll_timeouts = 0
        self.btn_analyze.setText("Пауза")
        self.poll_timer.start(self._effective_poll_interval())
        self._update_overlay_geometry()
        if self.cfg.get("overlay.enabled", True):
            self.overlay.show()
            self.overlay.raise_()
        if not self.session.board.is_game_over():
            self._request_screen_hint()
        self._set_screen_status("Слежу за экраном… Сделайте ход на доске.", "info")
        QTimer.singleShot(30, self._poll_screen)

    def _stop_tracking(self) -> None:
        self.tracking = False
        self._poll_active_job = None
        self._poll_job_started = 0.0
        self.poll_timer.stop()
        self.btn_analyze.setText("Анализировать экран")
        self.overlay.hide()
        self._set_screen_status("Пауза. Нажмите «Анализировать экран», чтобы продолжить.", "info")

    def _overlay_layout(self) -> tuple[QRect, QRectF] | None:
        cfg = self.cfg.get("board")
        if not cfg:
            return None
        anchor = self._source_anchor()
        if anchor is None:
            return None
        gx, gy, gw, gh = anchor
        try:
            fx, fy, fs = float(cfg["fx"]), float(cfg["fy"]), float(cfg["fsize"])
        except Exception:
            return None
        base = float(min(gw, gh))
        size = max(32, int(round(fs * base)))
        bx = gx + int(round(fx * gw))
        by = gy + int(round(fy * gh))
        banner = 74
        if by - gy >= banner:
            return QRect(bx, by - banner, size, size + banner), QRectF(0, banner, size, size)
        if (gy + gh) - (by + size) >= banner:
            return QRect(bx, by, size, size + banner), QRectF(0, 0, size, size)
        return QRect(bx, by, size, size), QRectF(0, 0, size, size)

    def _update_overlay_geometry(self) -> None:
        layout = self._overlay_layout()
        if layout is None:
            self.overlay.hide()
            return
        win_rect, board_rect = layout
        self.overlay.setGeometry(win_rect)
        self.overlay.configure(board_rect, self._screen_orientation())

    def _on_manual_screen_hint(self) -> None:
        if self.session.board.is_game_over():
            self._set_screen_status(_terminal_result_text(self.session.board), "warn")
            return
        if not self.engine_ready:
            self._set_screen_status("Stockfish ещё не готов.", "warn")
            return
        self._set_screen_status("Считаю лучший ход…", "info")
        self._request_screen_hint()

    # ------------------------------------------------------------------ экран: опрос и синхронизация
    def _cfg_board_px(self, frame: np.ndarray) -> tuple[int, int, int] | None:
        img_h, img_w = frame.shape[:2]
        return pixels_from_norm(self.cfg.get("board"), img_w, img_h)

    def _poll_screen(self) -> None:
        if not self.tracking:
            return
        if not self.cfg.get("board"):
            return
        frame = self._grab_source_frame()
        if frame is None:
            if self._source_is_window():
                self._set_screen_status(
                    "Выбранное окно недоступно (свёрнуто, закрыто или перекрыто системным окном). Разверните его.",
                    "warn",
                )
                self.overlay.hide()
            else:
                self._set_screen_status("Не удалось получить снимок экрана.", "error")
            return
        self._last_frame = frame
        img_h, img_w = frame.shape[:2]
        board_px = self._cfg_board_px(frame)
        crop, rect = crop_board(frame, self.cfg.get("board"))
        if crop is None or rect is None:
            self._set_screen_status("Доска выходит за пределы экрана — пройдите калибровку заново.", "warn")
            return
        x, y, size = rect
        self.screen_rect_label.setText(f"{x}, {y} · {size}×{size} px")
        self.screen_preview.set_frame(frame)
        self.screen_preview.set_board_rect(board_px, self._screen_orientation())
        if self._screen_hint and self._screen_hint.get("best_uci"):
            self.screen_preview.set_hint(self._screen_hint["best_uci"])

        # Предыдущий кадр ещё распознаётся — не копим очередь.
        if self._poll_active_job is not None:
            return
        orientation = self._screen_orientation()
        theme = self.cfg.get("theme_id") or "auto"
        turn_hint = self.cfg.get("turn") or "w"
        auto = theme == "auto" or theme not in self.recognizer.theme_by_id
        self._poll_job_seq += 1
        job_id = self._poll_job_seq
        self._poll_active_job = job_id
        self._poll_job_started = time.monotonic()
        self._poll_job_ctx = (auto, board_px)
        try:
            self._screen_recognizer.submit(job_id, crop, theme, orientation, turn_hint, auto)
        except Exception as exc:  # например, поток распознавания уже остановлен
            self._poll_active_job = None
            self._poll_job_started = 0.0
            self._set_screen_status(f"Ошибка запуска распознавания: {exc}", "error")

    def _on_screen_recognized(self, job_id: int, pos: Any) -> None:
        if job_id != self._poll_active_job:
            return
        self._poll_active_job = None
        self._poll_job_started = 0.0
        self._poll_timeouts = 0
        if not self.tracking or pos is None:
            return
        auto, board_px = self._poll_job_ctx
        if auto:
            # Автоопределение: фиксируем тему и ориентацию, чтобы дальше распознавать быстро.
            self.cfg.set("theme_id", pos.theme_id)
            if pos.orientation != self._screen_orientation():
                self.cfg.set("orientation", pos.orientation)
                self._update_overlay_geometry()
            if board_px is not None:
                self.screen_preview.set_board_rect(board_px, pos.orientation)

        placement = pos.board_fen
        wk, bk = _count_kings(placement)
        kings_ok = wk == 1 and bk == 1
        if pos.confidence < 0.66 or pos.piece_count < 2 or not kings_ok:
            self._pending_placement = None
            self._stable_count = 0
            if not kings_ok and pos.confidence >= 0.66:
                self._set_screen_status("Позиция на экране не похожа на корректную (короли не найдены). Жду стабильный кадр…", "warn")
            else:
                self._set_screen_status(f"Низкое сходство распознавания ({pos.confidence * 100:.0f}%). Жду стабильный кадр…", "warn")
            return

        if placement == self._pending_placement:
            self._stable_count += 1
        else:
            self._pending_placement = placement
            self._stable_count = 1
        if self._stable_count < 2:
            self._set_screen_status(
                f"Распознано ({pos.confidence * 100:.0f}%), проверяю стабильность кадра…", "info"
            )
            return
        if placement == self._last_synced_placement:
            if self.session.board.is_game_over():
                self._set_screen_status(_terminal_result_text(self.session.board), "warn")
            else:
                self._set_screen_status(
                    f"Позиция под контролем · {pos.confidence * 100:.0f}% · {self.book_label_for_current()}", "ok"
                )
            return
        self._handle_screen_placement(placement, pos.confidence)

    def _on_screen_recognized_failed(self, job_id: int, message: str) -> None:
        if job_id != self._poll_active_job:
            return
        self._poll_active_job = None
        self._poll_job_started = 0.0
        self._poll_timeouts = 0
        if self.tracking:
            self._set_screen_status(f"Ошибка распознавания: {message}", "error")

    def book_label_for_current(self) -> str:
        board = self.session.board
        if board is None:
            return ""
        name = self.book.name_for(board)
        return name or "вне теории"

    def _handle_screen_placement(self, placement: str, confidence: float) -> None:
        prev = self.session.board.board_fen() if self.session.board else START_PLACEMENT
        result = self.session.sync_placement(placement, max_plies=2)
        if result.status == "unchanged":
            self._last_synced_placement = placement
            return
        if result.status == "new_game":
            if prev == START_PLACEMENT:
                self._last_synced_placement = placement
                return
            # На экране начальная позиция — начинаем новую партию.
            # _reset_screen_session сам запросит подсказку, если идёт слежение.
            self._reset_screen_session()
            self._last_synced_placement = START_PLACEMENT
            self._last_recognized_placement = START_PLACEMENT
            self._set_screen_status("На экране начальная позиция — начата новая партия.", "ok")
            return
        if result.status == "moves":
            self._mismatch_count = 0
            self._last_synced_placement = placement
            self._last_recognized_placement = placement
            for rec in result.moves:
                self._submit_grade("screen", rec, epoch=self._screen_session_gen)
            self._refresh_screen_board()
            self.screen_move_list.set_records(self.session.records)
            self._update_stats("screen")
            last = result.moves[-1]
            actor = _actor_for_rec(last)
            self.screen_card.set_waiting(
                "Анализирую ход…",
                f"{last.san} ({actor.lower()}). Считаю оценку позиции до и после хода — обычно это 1–3 секунды.",
            )
            self._screen_hint = None
            self.screen_preview.set_hint(None)
            self.overlay.clear_hint()
            self.overlay.clear_grade()
            self.screen_hint_move.setText("…")
            self.screen_hint_pv.setText("Считаю лучший ход для новой позиции.")
            self.screen_hint_meta.setText("")
            self._set_screen_status(
                f"Ход: {last.san} ({actor.lower()})"
                + (" · исправлена одна клетка" if last.fuzzy else "")
                + f" · сходство {confidence * 100:.0f}%",
                "ok",
            )
            self._refresh_screen_turn_label()
            if self.session.board.is_game_over():
                self._apply_screen_terminal()
            else:
                self._request_screen_hint()
            return

        # mismatch
        self._mismatch_count += 1
        self._set_screen_status(
            "Позиция на экране не совпадает с партией. Проверяю ещё раз…", "warn"
        )
        if self._mismatch_count >= 2:
            inferred = _infer_turn(self._last_synced_placement, placement) or (self.cfg.get("turn") or "w")
            self._reset_screen_session(placement=placement, turn=inferred, keep_status=True)
            if self.session.board.is_game_over():
                self._apply_screen_terminal()
            self._set_screen_status(
                "Доска на экране изменилась вне отслеживаемой партии — синхронизировал позицию с экраном.", "warn"
            )

    def _apply_screen_terminal(self) -> None:
        board = self.session.board
        text = _terminal_result_text(board)
        win, eval_text = _terminal_eval(board)
        self.screen_eval_bar.set_eval(win, mate=True)
        self.screen_eval_text.setText(eval_text)
        self._screen_hint_epoch += 1
        self._screen_hint = None
        self.screen_board.set_hint_arrow(None)
        self.overlay.clear_hint()
        self.screen_hint_move.setText("—")
        self.screen_hint_pv.setText(text)
        self.screen_hint_meta.setText("партия завершена")
        self.screen_turn_label.setText(text)
        self.screen_preview.set_hint(None)
        self.screen_card.set_waiting("Партия завершена", text + ". Нажмите «Сброс партии» или начните новую на экране.")
        if self._panel_tab() == "screen":
            self.mini_panel.set_terminal(text)

    def _refresh_screen_turn_label(self) -> None:
        board = self.session.board
        if board is None:
            return
        if board.is_game_over():
            self.screen_turn_label.setText(_terminal_result_text(board))
        elif board.turn == chess.WHITE:
            self.screen_turn_label.setText("Ход белых")
        else:
            self.screen_turn_label.setText("Ход чёрных")

    def _refresh_screen_board(self) -> None:
        theme = self._board_theme()
        orientation = self._screen_orientation()
        self.screen_board.set_theme(theme)
        self.screen_board.set_orientation(orientation)
        board = self.session.board
        rec = self.session.last_record()
        last = None
        badge = None
        if rec is not None:
            try:
                m = chess.Move.from_uci(rec.move_uci)
                last = (m.from_square, m.to_square)
                if rec.grade is not None:
                    badge = (m.to_square, rec.grade.symbol, rec.grade.color)
            except Exception:
                pass
        self.screen_board.set_board(board, last_move=last)
        hint = self._screen_hint
        if hint and board is not None and hint.get("fen") == board.fen() and hint.get("best_uci"):
            lines = hint.get("lines") or []
            second = lines[1]["uci"] if len(lines) > 1 else None
            self.screen_board.set_hint_arrow(hint.get("best_uci"), second)
        else:
            self.screen_board.set_hint_arrow(None)
        if badge:
            self.screen_board.set_grade_badge(*badge)
        else:
            self.screen_board.set_grade_badge(None)
        self._refresh_screen_turn_label()

    def _request_screen_hint(self) -> None:
        if self.session.board is None or self.session.board.is_game_over():
            return
        self._screen_hint_epoch += 1
        self._screen_hint = None
        self.screen_board.set_hint_arrow(None)
        self.screen_preview.set_hint(None)
        self.overlay.clear_hint()
        if not self.engine_ready or self.worker is None:
            return
        fen = self.session.board.fen()
        tid = next(self._task_ids)
        self._hint_tickets[tid] = ("screen", fen, False)
        self._ticket_times[tid] = time.monotonic()
        self.worker.submit(
            {
                "kind": "hint",
                "id": tid,
                "gen": self._screen_hint_epoch,
                "scope": "hint:screen",
                "epoch": self._screen_hint_epoch,
                "fen": fen,
                "tag": "screen",
            }
        )

    # ================================================================== экран: события движка
    def _on_grade_ready(self, payload: dict) -> None:
        tid = payload.get("id")
        self._ticket_times.pop(tid, None)
        ticket = self._grade_tickets.pop(tid, None)
        if ticket is None:
            return
        tab, rec = ticket
        session = self.session if tab == "screen" else self.practice
        if not any(r is rec for r in session.records):
            return
        grade: MoveGrade = payload["grade"]
        rec.grade = grade
        rec.analyzed = True
        rec.analysis_error = None
        if tab == "screen":
            self._on_screen_grade(rec, grade)
        else:
            self._on_practice_grade(rec, grade)

    def _on_screen_grade(self, rec: MoveRecord, grade: MoveGrade) -> None:
        self.screen_move_list.update_latest()
        self._update_stats("screen")
        is_latest = self.session.records and rec is self.session.records[-1]
        show_card = self._screen_card_ply is None or rec.ply >= self._screen_card_ply
        if show_card:
            self._screen_card_ply = rec.ply
            actor = _actor_for_rec(rec)
            self.screen_card.set_grade(rec, grade, actor=f"{actor} · ход {rec.ply}")
            try:
                m = chess.Move.from_uci(rec.move_uci)
                self.screen_board.set_grade_badge(m.to_square, grade.symbol, grade.color)
            except Exception:
                pass
            if self._panel_tab() == "screen":
                self.mini_panel.set_grade(rec, grade, actor=actor)
            if self.cfg.get("overlay.enabled", True):
                self.overlay.set_grade(rec, grade, seconds=7.0)
        if is_latest and rec.fen_after == self.session.board.fen() and not self.session.board.is_game_over():
            self._set_screen_eval(grade.eval_after_cp, grade.eval_after_mate)
        if self.session.board.is_game_over():
            self._refresh_screen_turn_label()

    def _grade_failed(self, tab: str, rec: MoveRecord, msg: str) -> None:
        if tab == "screen":
            self.screen_move_list.update_latest()
            if self.session.records and any(r is rec for r in self.session.records):
                self.screen_card.set_waiting("Не удалось оценить ход", msg)
            self._set_screen_status(f"Не удалось оценить ход: {msg}", "error")
        else:
            self.practice_move_list.update_latest()
            self._set_practice_status(f"Не удалось оценить ход: {msg}", "error")

    def _on_screen_move_clicked(self, rec: MoveRecord) -> None:
        if rec.grade is not None:
            self._screen_card_ply = rec.ply
            self.screen_card.set_grade(rec, rec.grade, actor=f"{_actor_for_rec(rec)} · ход {rec.ply}")
        else:
            self.screen_card.set_waiting("Оценка ещё не готова", f"Ход {rec.san} ожидает анализа.")

    def _on_hint_ready(self, payload: dict) -> None:
        tid = payload.get("id")
        self._ticket_times.pop(tid, None)
        ticket = self._hint_tickets.pop(tid, None)
        if ticket is None:
            return
        tab, fen, show = ticket
        if tab == "screen":
            if self.session.board is None or fen != self.session.board.fen():
                return
            self._screen_hint = payload
            self._apply_screen_hint(payload)
        else:
            if self.practice.board is None or fen != self.practice.board.fen():
                return
            self.practice_hint = payload
            self._apply_practice_hint(payload, show=show)

    def _update_hint_labels(self, prefix: str, payload: dict, terminal_text: str | None = None) -> None:
        move_lbl: QLabel = getattr(self, f"{prefix}_hint_move")
        pv_lbl: QLabel = getattr(self, f"{prefix}_hint_pv")
        meta_lbl: QLabel = getattr(self, f"{prefix}_hint_meta")
        if payload.get("terminal"):
            move_lbl.setText("—")
            pv_lbl.setText(terminal_text or payload.get("terminal_reason") or "Партия завершена")
            meta_lbl.setText("партия завершена")
            return
        top = (payload.get("lines") or [None])[0]
        if not top or not top.get("uci"):
            move_lbl.setText("—")
            pv_lbl.setText("Ходов нет.")
            meta_lbl.setText("")
            return
        move_lbl.setText(payload.get("best_san") or top.get("uci") or "—")
        pv = top.get("pv_san") or []
        if len(pv) > 1:
            pv_lbl.setText(" → ".join(pv[:7]))
        else:
            pv_lbl.setText("Лучший ход по версии Stockfish.")
        meta_lbl.setText(f"{payload.get('eval_text', '')} · глубина {payload.get('depth', 0)}")

    def _apply_screen_hint(self, payload: dict) -> None:
        self._update_hint_labels("screen", payload)
        top = (payload.get("lines") or [None])[0]
        if top and top.get("uci"):
            lines = payload.get("lines") or []
            second = lines[1]["uci"] if len(lines) > 1 else None
            self.screen_board.set_hint_arrow(top.get("uci"), second)
            self.screen_preview.set_hint(top.get("uci"))
            self.overlay.set_hint(payload, payload.get("fen"))
        else:
            self.screen_board.set_hint_arrow(None)
            self.screen_preview.set_hint(None)
            self.overlay.clear_hint()
        if not payload.get("terminal"):
            self._set_screen_eval(payload.get("top_cp_white"), payload.get("top_mate_white"))
        if self.session.board is not None and not self.session.board.is_game_over():
            lines = payload.get("lines") or []
            if len(lines) > 1 and lines[1].get("san"):
                self.screen_hint_pv.setToolTip(f"Второй вариант: {lines[1]['san']} ({lines[1].get('eval_text', '')})")
        if self._panel_tab() == "screen":
            self.mini_panel.set_hint(payload)

    # ================================================================== мини-панель с лучшими ходами
    def _panel_tab(self) -> str:
        return "practice" if self.stack.currentIndex() == 1 else "screen"

    def _default_mini_panel_pos(self) -> tuple[int, int]:
        w, h = self.mini_panel.width(), self.mini_panel.height()
        screen = QGuiApplication.primaryScreen()
        if screen is None:
            return 40, 40
        g = screen.availableGeometry()
        return g.x() + max(0, g.width() - w - 20), g.y() + 20

    def _clamp_mini_panel_pos(self, x: int, y: int) -> tuple[int, int]:
        w, h = self.mini_panel.width(), self.mini_panel.height()
        screens = QGuiApplication.screens()
        if not screens:
            return x, y
        probe = QRect(x, y, w, h)
        target = None
        for s in screens:
            if s.availableGeometry().intersects(probe):
                target = s
                break
        if target is None:
            target = QGuiApplication.primaryScreen()
        if target is None:
            return x, y
        g = target.availableGeometry()
        nx = max(g.x(), min(x, g.x() + max(0, g.width() - w)))
        ny = max(g.y(), min(y, g.y() + max(0, g.height() - h)))
        return nx, ny

    def _restore_mini_panel_position(self) -> None:
        x = self.cfg.get("mini_panel.x")
        y = self.cfg.get("mini_panel.y")
        if x is None or y is None:
            x, y = self._default_mini_panel_pos()
        else:
            x, y = self._clamp_mini_panel_pos(int(x), int(y))
        self.mini_panel.move(int(x), int(y))

    def _on_mini_panel_moved(self, x: int, y: int) -> None:
        cx, cy = self._clamp_mini_panel_pos(int(x), int(y))
        if (cx, cy) != (int(x), int(y)):
            self.mini_panel.move(cx, cy)
        self.cfg.update({"mini_panel.x": int(cx), "mini_panel.y": int(cy)})

    def _update_mini_panel_visibility(self) -> None:
        if self.cfg.get("mini_panel.enabled", True):
            if not self.mini_panel.isVisible():
                self._restore_mini_panel_position()
                self.mini_panel.show()
            self.mini_panel.raise_()
        else:
            self.mini_panel.hide()

    def _panel_restore_for_tab(self, tab: str) -> None:
        """Показывает в мини-панели подсказку и оценку хода выбранной вкладки."""
        session = self.session if tab == "screen" else self.practice
        hint = self._screen_hint if tab == "screen" else self.practice_hint
        board = session.board
        if board is not None and board.is_game_over():
            self.mini_panel.set_terminal(_terminal_result_text(board))
        elif hint and board is not None and hint.get("fen") == board.fen():
            self.mini_panel.set_hint(hint)
        else:
            self.mini_panel.set_waiting("Ожидание хода…")
        rec = next((r for r in reversed(session.records) if r.grade is not None), None)
        if rec is not None and rec.grade is not None:
            self.mini_panel.set_grade(rec, rec.grade)
        else:
            self.mini_panel.clear_grade()

    # ================================================================== тренировка
    def _update_practice_skill_labels(self) -> None:
        skill = int(self.cfg.get("play.skill_level", 10))
        if hasattr(self, "practice_skill_label"):
            text = f"уровень {skill} · Skill Level"
            if self._bullet_enabled():
                text += " · ⚡ пуля"
            self.practice_skill_label.setText(text)

    def _new_practice_game(self, player_color: str | None = None) -> None:
        if player_color in ("w", "b"):
            self.practice_player = player_color
        self.practice_gen += 1
        self._bot_epoch += 1
        self._practice_hint_epoch += 1
        self._drop_grade_tickets("practice")
        self._drop_hint_tickets("practice")
        for k in list(self._bot_tickets):
            self._ticket_times.pop(k, None)
        self._bot_tickets.clear()
        self._bot_retries = 0
        self.practice.reset()
        self.practice_over = False
        self.practice_busy = False
        self.practice_started = True
        self.practice_hint = None
        self.practice_hint_show_for = None
        self._practice_card_ply = None
        self.practice_board.set_theme(self._board_theme())
        self.practice_board.set_orientation("white" if self.practice_player == "w" else "black")
        self.practice_board.set_hint_arrow(None)
        self.practice_board.set_grade_badge(None)
        (self.btn_side_white if self.practice_player == "w" else self.btn_side_black).setChecked(True)
        self.practice_move_list.set_records([])
        self._update_stats("practice")
        self.practice_hint_move.setText("—")
        self.practice_hint_pv.setText("Нажмите «Подсказка» в свой ход.")
        self.practice_hint_meta.setText("")
        self.practice_card.set_waiting("Новая партия", f"Вы играете {'белыми' if self.practice_player == 'w' else 'чёрными'} против Stockfish уровня {int(self.cfg.get('play.skill_level', 10))}.")
        self._set_practice_eval(0, None, win=50.0)
        if self._panel_tab() == "practice":
            self.mini_panel.clear_grade()
            self.mini_panel.set_waiting("Ожидание хода…")
        self._refresh_practice_board()
        self.practice_board.set_interactive(False)
        if not self.engine_ready:
            self.practice_busy = True
            self._set_practice_status("Stockfish ещё запускается… Партия начнётся, как только движок будет готов.", "warn")
            return
        self.practice_busy = False
        if self.practice_player == "b":
            self._request_bot_move()
        else:
            self._refresh_practice_interactive()
            self._set_practice_status("Ваш ход. Кликните по фигуре и затем по целевому полю.", "ok")
            self._request_practice_hint(show=False)

    def _refresh_practice_board(self) -> None:
        board = self.practice.board
        rec = self.practice.last_record()
        last = None
        badge = None
        if rec is not None:
            try:
                m = chess.Move.from_uci(rec.move_uci)
                last = (m.from_square, m.to_square)
                if rec.grade is not None:
                    badge = (m.to_square, rec.grade.symbol, rec.grade.color)
            except Exception:
                pass
        self.practice_board.set_board(board, last_move=last)
        if badge:
            self.practice_board.set_grade_badge(*badge)
        else:
            self.practice_board.set_grade_badge(None)
        if board is None:
            return
        if board.is_game_over():
            self.practice_turn_label.setText(_terminal_result_text(board))
        elif board.turn == chess.WHITE:
            self.practice_turn_label.setText("Ход белых")
        else:
            self.practice_turn_label.setText("Ход чёрных")

    def _refresh_practice_interactive(self) -> None:
        if not hasattr(self, "practice_board"):
            return
        board = self.practice.board
        player_is_white = self.practice_player == "w"
        my_turn = board is not None and board.turn == (chess.WHITE if player_is_white else chess.BLACK)
        can = bool(
            self.practice_started
            and self.engine_ready
            and not self.practice_busy
            and not self.practice_over
            and my_turn
        )
        self.practice_board.set_interactive(can)
        self.btn_practice_hint.setEnabled(bool(self.engine_ready and self.practice_started and not self.practice_over and my_turn and not self.practice_busy))

    def _on_practice_move(self, uci: str) -> None:
        if not self.practice_started or self.practice_busy or self.practice_over:
            return
        board = self.practice.board
        player_is_white = self.practice_player == "w"
        if board.turn != (chess.WHITE if player_is_white else chess.BLACK):
            return
        try:
            move = chess.Move.from_uci(uci)
        except Exception:
            return
        if move not in board.legal_moves:
            return
        rec = self.practice.make_move(move, source="practice")
        self._practice_hint_epoch += 1
        self.practice_hint = None
        self.practice_hint_show_for = None
        self.practice_board.set_hint_arrow(None)
        self.practice_hint_move.setText("—")
        self.practice_hint_pv.setText("Ход сделан — подсказка будет доступна в следующий ваш ход.")
        self.practice_hint_meta.setText("")
        self.practice_busy = True
        self._refresh_practice_interactive()
        self._submit_grade("practice", rec, epoch=self.practice_gen)
        self._refresh_practice_board()
        self.practice_move_list.set_records(self.practice.records)
        self._update_stats("practice")
        if self.practice.board.is_game_over():
            self._finish_practice()
            return
        self._request_bot_move()

    def _request_bot_move(self) -> None:
        if not self.practice_started or self.practice_over:
            return
        board = self.practice.board
        if board is None or board.is_game_over():
            self._finish_practice()
            return
        if not self.engine_ready or self.worker is None:
            self.practice_busy = True
            self._refresh_practice_interactive()
            self._set_practice_status("Stockfish ещё не готов — жду запуска движка…", "warn")
            return
        fen = board.fen()
        self.practice_busy = True
        self._refresh_practice_interactive()
        self._bot_epoch += 1
        tid = next(self._task_ids)
        self._bot_tickets[tid] = (self.practice_gen, fen)
        self._ticket_times[tid] = time.monotonic()
        s = self._analysis_settings()
        self._set_practice_status("Stockfish думает…", "info")
        self.practice_card.set_waiting("Stockfish думает…", "Ход соперника. Ваша оценка появится, как только движок закончит считать.")
        self.worker.submit(
            {
                "kind": "bot_move",
                "id": tid,
                "gen": self._bot_epoch,
                "scope": "bot:practice",
                "epoch": self._bot_epoch,
                "fen": fen,
                "skill_level": s.skill_level,
                "movetime_ms": s.bot_movetime_ms,
                "depth": s.bot_depth,
                "tag": "practice",
            }
        )

    def _on_bot_ready(self, payload: dict) -> None:
        tid = payload.get("id")
        self._ticket_times.pop(tid, None)
        ticket = self._bot_tickets.pop(tid, None)
        if ticket is None:
            return
        gen, fen = ticket
        if gen != self.practice_gen or not self.practice_started or self.practice_over:
            return
        if self.practice.board is None or self.practice.board.fen() != fen:
            return
        move_uci = payload.get("move_uci")
        if not move_uci:
            self._bot_move_failed("Stockfish не вернул ход.")
            return
        try:
            move = chess.Move.from_uci(move_uci)
        except Exception:
            self._bot_move_failed("Stockfish вернул некорректный ход.")
            return
        if move not in self.practice.board.legal_moves:
            self._bot_move_failed("Stockfish вернул нелегальный ход.")
            return
        rec = self.practice.make_move(move, source="practice")
        self.practice_busy = False
        self._bot_retries = 0
        self._submit_grade("practice", rec, epoch=self.practice_gen)
        self._refresh_practice_board()
        self.practice_move_list.set_records(self.practice.records)
        self._update_stats("practice")
        if self.practice.board.is_game_over():
            self._finish_practice()
            return
        self._set_practice_status("Ваш ход.", "ok")
        self._request_practice_hint(show=False)
        self._refresh_practice_interactive()

    def _bot_move_failed(self, msg: str) -> None:
        """Ход бота не получен: повторяем запрос, а в крайнем случае делаем запасной легальный ход."""
        board = self.practice.board
        bot_turn = bool(
            self.practice_started
            and not self.practice_over
            and board is not None
            and not board.is_game_over()
            and board.turn != (chess.WHITE if self.practice_player == "w" else chess.BLACK)
        )
        if bot_turn and self._bot_retries < 2 and self.engine_ready and self.worker is not None:
            self._bot_retries += 1
            self.practice_busy = False
            self._refresh_practice_interactive()
            self._set_practice_status(f"{msg} Пробую ещё раз…", "warn")
            self._request_bot_move()
            return
        if bot_turn and board is not None:
            legal = list(board.legal_moves)
            if legal:
                rec = self.practice.make_move(legal[0], source="practice")
                self.practice_busy = False
                self._bot_retries = 0
                self._submit_grade("practice", rec, epoch=self.practice_gen)
                self._refresh_practice_board()
                self.practice_move_list.set_records(self.practice.records)
                self._update_stats("practice")
                if self.practice.board.is_game_over():
                    self._finish_practice()
                    return
                self._set_practice_status(f"{msg} Сделан запасной ход {rec.san}.", "warn")
                self._request_practice_hint(show=False)
                self._refresh_practice_interactive()
                return
        self.practice_busy = False
        self._set_practice_status(f"{msg} Нажмите «Новая партия», чтобы продолжить.", "error")
        self._refresh_practice_interactive()

    def _finish_practice(self) -> None:
        self.practice_over = True
        self.practice_busy = False
        self.practice_board.set_interactive(False)
        self.btn_practice_hint.setEnabled(False)
        board = self.practice.board
        text = _terminal_result_text(board)
        win, eval_text = _terminal_eval(board)
        self._set_practice_eval(0, None, win=win)
        self.practice_eval_text.setText(eval_text)
        self.practice_turn_label.setText(text)
        self._practice_hint_epoch += 1
        self.practice_hint = None
        self.practice_board.set_hint_arrow(None)
        self.practice_hint_move.setText("—")
        self.practice_hint_pv.setText(text)
        self.practice_hint_meta.setText("партия завершена")
        if board.is_checkmate():
            winner_is_white = board.turn == chess.BLACK
            player_won = winner_is_white == (self.practice_player == "w")
            kind = "ok" if player_won else "warn"
            extra = "Вы победили! 🎉" if player_won else "В этот раз Stockfish оказался сильнее."
            self._set_practice_status(f"{text}. {extra}", kind)
        else:
            self._set_practice_status(f"{text}. Нажмите «Новая партия», чтобы сыграть ещё.", "warn")
        if self._panel_tab() == "practice":
            self.mini_panel.set_terminal(text)
        self._refresh_practice_board()

    def _on_practice_grade(self, rec: MoveRecord, grade: MoveGrade) -> None:
        self.practice_move_list.update_latest()
        self._update_stats("practice")
        show_card = self._practice_card_ply is None or rec.ply >= self._practice_card_ply
        if show_card:
            self._practice_card_ply = rec.ply
            if rec.color == self.practice_player:
                actor = f"Вы ({'белые' if rec.color == 'w' else 'чёрные'}) · ход {rec.ply}"
            else:
                actor = f"Stockfish · ход {rec.ply}"
            self.practice_card.set_grade(rec, grade, actor=actor)
            try:
                m = chess.Move.from_uci(rec.move_uci)
                self.practice_board.set_grade_badge(m.to_square, grade.symbol, grade.color)
            except Exception:
                pass
            if self._panel_tab() == "practice":
                self.mini_panel.set_grade(rec, grade, actor=actor)
        if self.session_is_current_practice(rec) and not self.practice.board.is_game_over():
            self._set_practice_eval(grade.eval_after_cp, grade.eval_after_mate)

    def session_is_current_practice(self, rec: MoveRecord) -> bool:
        return bool(self.practice.board is not None and rec.fen_after == self.practice.board.fen())

    def _on_practice_move_clicked(self, rec: MoveRecord) -> None:
        if rec.grade is not None:
            self._practice_card_ply = rec.ply
            actor = f"Вы ({'белые' if rec.color == 'w' else 'чёрные'})" if rec.color == self.practice_player else "Stockfish"
            self.practice_card.set_grade(rec, rec.grade, actor=f"{actor} · ход {rec.ply}")
        else:
            self.practice_card.set_waiting("Оценка ещё не готова", f"Ход {rec.san} ожидает анализа.")

    def _request_practice_hint(self, show: bool = False) -> None:
        board = self.practice.board
        if board is None or board.is_game_over() or not self.practice_started:
            return
        fen = board.fen()
        if show and self.practice_hint and self.practice_hint.get("fen") == fen:
            self.practice_hint_show_for = fen
            self._apply_practice_hint(self.practice_hint, show=True)
            return
        self._practice_hint_epoch += 1
        self.practice_hint = None
        self.practice_hint_show_for = fen if show else None
        if show:
            self.practice_board.set_hint_arrow(None)
            self.practice_hint_move.setText("…")
            self.practice_hint_pv.setText("Считаю лучший ход…")
            self.practice_hint_meta.setText("")
        if not self.engine_ready or self.worker is None:
            return
        tid = next(self._task_ids)
        self._hint_tickets[tid] = ("practice", fen, show)
        self._ticket_times[tid] = time.monotonic()
        self.worker.submit(
            {
                "kind": "hint",
                "id": tid,
                "gen": self._practice_hint_epoch,
                "scope": "hint:practice",
                "epoch": self._practice_hint_epoch,
                "fen": fen,
                "tag": "practice",
            }
        )

    def _apply_practice_hint(self, payload: dict, show: bool = False) -> None:
        if not payload.get("terminal"):
            self._set_practice_eval(payload.get("top_cp_white"), payload.get("top_mate_white"))
        board = self.practice.board
        fen = board.fen() if board is not None else None
        if show and self.practice_hint_show_for == fen:
            self._update_hint_labels("practice", payload)
            top = (payload.get("lines") or [None])[0]
            if top and top.get("uci"):
                lines = payload.get("lines") or []
                second = lines[1]["uci"] if len(lines) > 1 else None
                self.practice_board.set_hint_arrow(top.get("uci"), second)
            else:
                self.practice_board.set_hint_arrow(None)
        if self._panel_tab() == "practice":
            self.mini_panel.set_hint(payload)

    def _on_practice_hint_clicked(self) -> None:
        board = self.practice.board
        if not self.practice_started or board is None or self.practice_over:
            self._set_practice_status("Сначала начните партию кнопкой «Новая партия».", "warn")
            return
        player_is_white = self.practice_player == "w"
        if self.practice_busy or board.turn != (chess.WHITE if player_is_white else chess.BLACK):
            self._set_practice_status("Подсказка доступна, когда ход за вами.", "warn")
            return
        if not self.engine_ready:
            self._set_practice_status("Stockfish ещё не готов.", "warn")
            return
        self._request_practice_hint(show=True)

    # ================================================================== оценка ходов
    def _submit_grade(self, tab: str, rec: MoveRecord, *, epoch: int) -> None:
        if not self.engine_ready or self.worker is None:
            rec.analyzed = True
            rec.analysis_error = "Движок не готов"
            return
        tid = next(self._task_ids)
        self._grade_tickets[tid] = (tab, rec)
        self._ticket_times[tid] = time.monotonic()
        self.worker.submit(
            {
                "kind": "grade",
                "id": tid,
                "gen": epoch,
                "scope": f"grade:{tab}",
                "epoch": epoch,
                "source": rec.source,
                "fen_before": rec.fen_before,
                "move_uci": rec.move_uci,
                "tag": tab,
            }
        )

    def _update_stats(self, tab: str) -> None:
        session = self.session if tab == "screen" else self.practice
        acc_lbl: QLabel = getattr(self, f"{tab}_acc_label")
        bad_lbl: QLabel = getattr(self, f"{tab}_bad_label")
        grades = [r.grade for r in session.records if r.grade is not None]
        if not grades:
            acc_lbl.setText("Точность появится после первых оценок")
            acc_lbl.setStyleSheet(f"color:{T.MUTED}; font-size:12.5px; font-weight:600; background:transparent;")
            bad_lbl.setText("Зевков: 0 · Ошибок: 0 · Упущено побед: 0")
            bad_lbl.setStyleSheet(f"color:{T.MUTED}; font-size:11.5px; background:transparent;")
            return
        parts = []
        for c, name in (("w", "Белые"), ("b", "Чёрные")):
            gs = [g for g in grades if g.details.get("mover") == ("white" if c == "w" else "black")]
            if gs:
                if tab == "practice":
                    name = "Вы" if c == self.practice_player else "Stockfish"
                parts.append(f"{name}: {game_accuracy(grades, c):.1f}%")
        acc_lbl.setText("   ·   ".join(parts) if parts else "Точность появится после первых оценок")
        acc_lbl.setStyleSheet(f"color:{T.TEXT}; font-size:12.5px; font-weight:600; background:transparent;")
        blunders = sum(1 for g in grades if g.key == "blunder")
        mistakes = sum(1 for g in grades if g.key == "mistake")
        misses = sum(1 for g in grades if g.key == "miss")
        inacc = sum(1 for g in grades if g.key == "inaccuracy")
        bad_lbl.setText(f"Зевков: {blunders} · Ошибок: {mistakes} · Упущено побед: {misses} · Неточностей: {inacc}")
        bad_lbl.setStyleSheet(
            f"color:{'#f08a8a' if blunders else T.MUTED}; font-size:11.5px; background:transparent;"
        )

    # ================================================================== настройки
    def _open_settings(self) -> None:
        # Пока открыт модальный диалог, слежение приостанавливаем: опрос экрана
        # не должен видеть окно настроек и портить распознавание.
        was_tracking = self.tracking
        if was_tracking:
            self._stop_tracking()
        dlg = SettingsDialog(self.cfg, parent=self)
        if dlg.exec() != QDialog.Accepted:
            if was_tracking:
                self._start_tracking()
            return
        old_engine = self.cfg.get("engine_path")
        old_monitor = int(self.cfg.get("monitor_index", 0) or 0)
        vals = dlg.values()
        self.cfg.update(vals)
        self._apply_speed_mode(announce=False)
        self._update_practice_skill_labels()
        if vals.get("engine_path") != old_engine:
            self._restart_engine()
        elif self.worker is not None:
            self.worker.update_settings(self._analysis_settings())
        monitor_changed = False
        if int(vals.get("monitor_index", 0)) != old_monitor and not self._source_is_window():
            monitor_changed = True
            self._last_frame = None
            self._update_overlay_geometry()
            self._set_screen_status("Монитор изменён. Проверьте калибровку доски для нового экрана.", "warn")
        if not self.cfg.get("overlay.enabled", True):
            self.overlay.hide()
        else:
            self._update_overlay_geometry()
            if self.tracking:
                self.overlay.show()
        self._refresh_source_combo()
        self._update_mini_panel_visibility()
        self._refresh_practice_interactive()
        if was_tracking and not monitor_changed:
            self._start_tracking()

    # ================================================================== исключение из захвата экрана
    def showEvent(self, event) -> None:  # type: ignore[override]
        super().showEvent(event)
        # Исключаем главное окно из захвата экрана, чтобы оно не появлялось в снимках.
        # Это нужно для корректной работы калибровки и опроса экрана.
        if sys.platform == "win32":
            try:
                hwnd = int(self.winId())
                if hwnd:
                    ok = bool(exclude_window_from_capture(hwnd))
                    self._capture_excluded = ok
            except Exception:
                self._capture_excluded = False
        else:
            self._capture_excluded = False

    # ================================================================== закрытие
    def closeEvent(self, event) -> None:  # type: ignore[override]
        try:
            self._watchdog.stop()
            self.poll_timer.stop()
            self.tracking = False
            self._poll_active_job = None
            for rec in [self._screen_recognizer, *self._retired_recognizers]:
                try:
                    rec.stop()
                except Exception:
                    pass
            self.overlay.hide()
            self.overlay.close()
            self.mini_panel.hide()
            self.mini_panel.close()
            self.cfg.save()
            workers = [w for w in [self.worker, *self._retired_workers] if w is not None]
            self.worker = None
            self._retired_workers.clear()
            for w in workers:
                for sig in (w.ready, w.failed, w.grade_ready, w.hint_ready, w.bot_ready):
                    try:
                        sig.disconnect()
                    except Exception:
                        pass
            for w in workers:
                try:
                    w.stop(timeout=1.5)
                except Exception:
                    pass
        except Exception:
            pass
        super().closeEvent(event)


# ====================================================================== запуск
def main(argv: list[str] | None = None) -> int:
    app = QApplication(argv if argv is not None else sys.argv)
    app.setApplicationName("Chess Vision AI")
    app.setOrganizationName("ChessVisionAI")
    T.choose_fonts()
    app.setStyleSheet(T.STYLESHEET)
    win = MainWindow()
    win.show()
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
