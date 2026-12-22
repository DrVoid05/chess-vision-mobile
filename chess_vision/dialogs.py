"""Диалоги: калибровка доски, настройки, шкала оценок."""
from __future__ import annotations

import sys
import time
from pathlib import Path
from typing import Any

import cv2
import numpy as np
from PySide6.QtCore import QPointF, QRectF, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QFont, QImage, QPainter, QPen, QPixmap
from PySide6.QtWidgets import (
    QApplication, QButtonGroup, QCheckBox, QComboBox, QDialog, QFileDialog, QFrame, QGridLayout,
    QHBoxLayout, QLabel, QLineEdit, QMessageBox, QPushButton, QScrollArea, QSizePolicy, QSpinBox,
    QVBoxLayout, QWidget,
)

from . import ui_theme as T
from .board_detect import BoardRect, detect_board_candidates
from .engine import EngineNotFound, find_engine
from .piece_recognizer import PieceRecognizer
from .screen_capture import bgr_to_qimage, exclude_window_from_capture, norm_from_pixels, pixels_from_norm, screens_info
from .session import InvalidPosition, START_PLACEMENT, board_from_placement
from .widgets import ChessBoardWidget, LegendWidget


class _ExcludedDialog(QDialog):
    """Диалог, который не попадает в захват экрана (WDA_EXCLUDEFROMCAPTURE)."""

    def showEvent(self, event) -> None:  # type: ignore[override]
        super().showEvent(event)
        if sys.platform == "win32":
            try:
                hwnd = int(self.winId())
                if hwnd:
                    exclude_window_from_capture(hwnd)
            except Exception:
                pass


# ====================================================================== выбор области на скриншоте
class ScreenshotSelector(QWidget):
    selectionChanged = Signal(object)   # (x, y, size) в пикселях снимка или None
    dragFinished = Signal()

    def __init__(self, image_bgr: np.ndarray, parent: QWidget | None = None):
        super().__init__(parent)
        self.image_bgr = image_bgr
        self.image_h, self.image_w = image_bgr.shape[:2]
        self.qimage = bgr_to_qimage(image_bgr)
        self.sel: tuple[int, int, int] | None = None
        self._drag_start: tuple[int, int] | None = None
        self._updating = False
        self.setMinimumSize(680, 520)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        self.setCursor(Qt.CrossCursor)
        self.setMouseTracking(True)

    # ------------------------------------------------------------------ геометрия
    def _transform(self) -> tuple[float, float, float]:
        margin = 14.0
        scale = min((self.width() - 2 * margin) / self.image_w, (self.height() - 2 * margin) / self.image_h)
        scale = max(scale, 0.01)
        dw, dh = self.image_w * scale, self.image_h * scale
        ox, oy = (self.width() - dw) / 2.0, (self.height() - dh) / 2.0
        return scale, ox, oy

    def _widget_rect(self, sel: tuple[int, int, int]) -> QRectF:
        scale, ox, oy = self._transform()
        x, y, s = sel
        return QRectF(ox + x * scale, oy + y * scale, s * scale, s * scale)

    def _to_image(self, pos: QPointF) -> tuple[int, int] | None:
        scale, ox, oy = self._transform()
        x = int(round((pos.x() - ox) / scale))
        y = int(round((pos.y() - oy) / scale))
        if x < 0 or y < 0 or x >= self.image_w or y >= self.image_h:
            return None
        return x, y

    def set_selection(self, sel: tuple[int, int, int] | None, emit: bool = False) -> None:
        if sel is None:
            self.sel = None
        else:
            x, y, s = int(sel[0]), int(sel[1]), int(sel[2])
            s = max(32, min(s, self.image_w, self.image_h))
            x = max(0, min(x, self.image_w - s))
            y = max(0, min(y, self.image_h - s))
            self.sel = (x, y, s)
        self.update()
        if emit:
            self.selectionChanged.emit(self.sel)

    # ------------------------------------------------------------------ мышь
    def mousePressEvent(self, event) -> None:  # type: ignore[override]
        if event.button() != Qt.LeftButton:
            return
        pt = self._to_image(event.position())
        if pt is None:
            return
        self._drag_start = pt
        self.set_selection((pt[0], pt[1], 32), emit=True)

    def mouseMoveEvent(self, event) -> None:  # type: ignore[override]
        if self._drag_start is None:
            return
        pt = self._to_image(event.position())
        if pt is None:
            # Не выходим за пределы изображения — прижимаем координаты.
            scale, ox, oy = self._transform()
            px = int(round((event.position().x() - ox) / scale))
            py = int(round((event.position().y() - oy) / scale))
            pt = (max(0, min(self.image_w - 1, px)), max(0, min(self.image_h - 1, py)))
        sx, sy = self._drag_start
        dx, dy = pt[0] - sx, pt[1] - sy
        sign_x = 1 if dx >= 0 else -1
        sign_y = 1 if dy >= 0 else -1
        side = max(abs(dx), abs(dy), 32)
        max_x = (self.image_w - sx) if sign_x > 0 else sx
        max_y = (self.image_h - sy) if sign_y > 0 else sy
        side = min(side, max_x, max_y, self.image_w, self.image_h)
        x = sx if sign_x > 0 else sx - side
        y = sy if sign_y > 0 else sy - side
        self.set_selection((int(x), int(y), int(side)), emit=True)

    def mouseReleaseEvent(self, event) -> None:  # type: ignore[override]
        if event.button() == Qt.LeftButton and self._drag_start is not None:
            self._drag_start = None
            self.dragFinished.emit()

    # ------------------------------------------------------------------ отрисовка
    def paintEvent(self, event) -> None:  # type: ignore[override]
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, True)
        p.fillRect(self.rect(), QColor("#0b0d12"))
        scale, ox, oy = self._transform()
        img_rect = QRectF(ox, oy, self.image_w * scale, self.image_h * scale)
        p.setRenderHint(QPainter.SmoothPixmapTransform, True)
        p.drawImage(img_rect, self.qimage)

        if self.sel is not None:
            sr = self._widget_rect(self.sel)
            dim = QColor(7, 9, 13, 160)
            # Затемняем всё вне выделения (в пределах изображения).
            p.fillRect(QRectF(img_rect.left(), img_rect.top(), img_rect.width(), sr.top() - img_rect.top()), dim)
            p.fillRect(QRectF(img_rect.left(), sr.bottom(), img_rect.width(), img_rect.bottom() - sr.bottom()), dim)
            p.fillRect(QRectF(img_rect.left(), sr.top(), sr.left() - img_rect.left(), sr.height()), dim)
            p.fillRect(QRectF(sr.right(), sr.top(), img_rect.right() - sr.right(), sr.height()), dim)
            # Сетка 8x8
            cell = sr.width() / 8.0
            for k in range(1, 8):
                p.setPen(QPen(QColor(255, 255, 255, 105), 1.0))
                p.drawLine(QPointF(sr.left() + k * cell, sr.top()), QPointF(sr.left() + k * cell, sr.bottom()))
                p.setPen(QPen(QColor(10, 14, 10, 110), 1.0))
                p.drawLine(QPointF(sr.left(), sr.top() + k * cell), QPointF(sr.right(), sr.top() + k * cell))
            # Рамка и уголки
            p.setBrush(Qt.NoBrush)
            p.setPen(QPen(QColor(20, 22, 26, 180), 5.0))
            p.drawRect(sr)
            p.setPen(QPen(QColor(T.ACCENT), 2.4))
            p.drawRect(sr)
            hs = 7.0
            p.setBrush(QColor(T.ACCENT))
            p.setPen(Qt.NoPen)
            for cx, cy in ((sr.left(), sr.top()), (sr.right(), sr.top()), (sr.left(), sr.bottom()), (sr.right(), sr.bottom())):
                p.drawRect(QRectF(cx - hs / 2, cy - hs / 2, hs, hs))
            # Подпись размера
            label = f"{self.sel[2]} px"
            p.setFont(T.font(11.5, QFont.Bold))
            fm = p.fontMetrics()
            tw = fm.horizontalAdvance(label) + 14
            badge = QRectF(sr.left(), max(img_rect.top() + 4, sr.top() - 26), tw, 21)
            p.setPen(Qt.NoPen)
            p.setBrush(QColor(13, 15, 20, 220))
            p.drawRoundedRect(badge, 6, 6)
            p.setPen(QColor(T.TEXT))
            p.drawText(badge, Qt.AlignCenter, label)
        else:
            p.setPen(QColor(T.MUTED))
            p.setFont(T.font(16, QFont.DemiBold))
            p.drawText(self.rect(), Qt.AlignCenter, "Перетащите мышью квадрат вокруг шахматной доски")


# ====================================================================== калибровка
class CalibrationDialog(_ExcludedDialog):
    def __init__(self, screenshot_bgr: np.ndarray, recognizer: PieceRecognizer, existing: dict | None = None, parent: QWidget | None = None):
        super().__init__(parent)
        self.setWindowTitle("Калибровка доски — Chess Vision AI")
        self.setModal(True)
        self.resize(1480, 920)
        self.setMinimumSize(1180, 760)
        self.image_bgr = screenshot_bgr
        self.img_h, self.img_w = screenshot_bgr.shape[:2]
        self.recognizer = recognizer
        self.existing = existing or {}
        self.data: dict | None = None
        self._busy = False
        self._updating = False
        self._placement: str | None = None
        self._confidence = 0.0
        self._piece_count = 0
        self._board = None
        self._debounce = QTimer(self)
        self._debounce.setSingleShot(True)
        self._debounce.timeout.connect(self._recognize)
        self._build_ui()
        self._init_from_existing()
        QTimer.singleShot(80, self._initial_detect)

    # ------------------------------------------------------------------ UI
    def _build_ui(self) -> None:
        root = QHBoxLayout(self)
        root.setContentsMargins(16, 16, 16, 16)
        root.setSpacing(14)

        # Левая часть — снимок экрана
        left = QFrame()
        left.setObjectName("Panel")
        ll = QVBoxLayout(left)
        ll.setContentsMargins(12, 12, 12, 12)
        ll.setSpacing(8)
        self.selector = ScreenshotSelector(self.image_bgr)
        ll.addWidget(self.selector, 1)
        hint = QLabel("Потяните мышью, чтобы выделить доску 8×8 клеток. Точные координаты можно поправить справа.")
        hint.setObjectName("Muted")
        hint.setWordWrap(True)
        ll.addWidget(hint)
        root.addWidget(left, 1)

        # Правая часть — настройки и предпросмотр
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFixedWidth(400)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        scroll.setStyleSheet("QScrollArea{background:transparent;border:none;}")
        panel = QFrame()
        panel.setObjectName("Panel")
        panel.setStyleSheet(f"QFrame#Panel{{background:{T.PANEL};border:1px solid {T.BORDER};border-radius:16px;}}")
        rl = QVBoxLayout(panel)
        rl.setContentsMargins(18, 18, 18, 18)
        rl.setSpacing(9)

        title = QLabel("КАЛИБРОВКА ДОСКИ")
        title.setObjectName("SectionTitle")
        rl.addWidget(title)
        desc = QLabel("Бот видит экран как есть: находит доску, определяет фигуры и тему. Проверьте позицию на предпросмотре.")
        desc.setObjectName("Muted")
        desc.setWordWrap(True)
        rl.addWidget(desc)

        self.status_label = QLabel("")
        self.status_label.setWordWrap(True)
        self.status_label.setStyleSheet(f"color:{T.TEXT}; font-size:12.5px; background:{T.PANEL_2}; border:1px solid {T.BORDER}; border-radius:9px; padding:8px 10px;")
        rl.addWidget(self.status_label)

        # Координаты
        lbl = QLabel("ПОЛОЖЕНИЕ ДОСКИ НА СНИМКЕ")
        lbl.setObjectName("SectionTitle")
        rl.addWidget(lbl)
        grid = QGridLayout()
        grid.setHorizontalSpacing(6)
        grid.setVerticalSpacing(2)
        self.spin_x = QSpinBox()
        self.spin_y = QSpinBox()
        self.spin_s = QSpinBox()
        for spin, lo, hi, val in ((self.spin_x, 0, self.img_w - 32, 0), (self.spin_y, 0, self.img_h - 32, 0), (self.spin_s, 32, min(self.img_w, self.img_h), 32)):
            spin.setRange(lo, hi)
            spin.setValue(val)
            spin.setButtonSymbols(QSpinBox.NoButtons)
            spin.setAlignment(Qt.AlignCenter)
            spin.setFixedHeight(32)
        for i, (text, w) in enumerate((("X", self.spin_x), ("Y", self.spin_y), ("Размер", self.spin_s))):
            l = QLabel(text)
            l.setObjectName("Muted")
            l.setAlignment(Qt.AlignCenter)
            grid.addWidget(l, 0, i)
            grid.addWidget(w, 1, i)
        rl.addLayout(grid)
        self.btn_find = QPushButton("Найти доску автоматически")
        self.btn_find.setObjectName("GhostButton")
        self.btn_find.clicked.connect(self._on_find_clicked)
        rl.addWidget(self.btn_find)

        # Тема
        lbl2 = QLabel("НАБОР ФИГУР")
        lbl2.setObjectName("SectionTitle")
        rl.addWidget(lbl2)
        self.theme_combo = QComboBox()
        self.theme_combo.addItem("Определить автоматически", "auto")
        for t in self.recognizer.themes:
            self.theme_combo.addItem(t.label, t.id)
        self.theme_combo.currentIndexChanged.connect(self._on_theme_changed)
        rl.addWidget(self.theme_combo)
        self.btn_theme = QPushButton("Определить тему и ориентацию по снимку")
        self.btn_theme.setObjectName("GhostButton")
        self.btn_theme.clicked.connect(self._on_auto_theme_clicked)
        rl.addWidget(self.btn_theme)

        # Ориентация
        lbl3 = QLabel("ОРИЕНТАЦИЯ ДОСКИ")
        lbl3.setObjectName("SectionTitle")
        rl.addWidget(lbl3)
        orient_frame = QFrame()
        orient_frame.setObjectName("Segmented")
        ol = QHBoxLayout(orient_frame)
        ol.setContentsMargins(3, 3, 3, 3)
        ol.setSpacing(3)
        self.btn_white_bottom = QPushButton("Белые снизу")
        self.btn_black_bottom = QPushButton("Чёрные снизу")
        self.orient_group = QButtonGroup(self)
        for b in (self.btn_white_bottom, self.btn_black_bottom):
            b.setCheckable(True)
            b.setObjectName("SegButton")
            self.orient_group.addButton(b)
            ol.addWidget(b, 1)
        self.btn_white_bottom.setChecked(True)
        self.btn_white_bottom.clicked.connect(self._on_orientation_clicked)
        self.btn_black_bottom.clicked.connect(self._on_orientation_clicked)
        rl.addWidget(orient_frame)

        # Чей ход
        lbl4 = QLabel("ЧЕЙ ХОД СЕЙЧАС")
        lbl4.setObjectName("SectionTitle")
        rl.addWidget(lbl4)
        turn_frame = QFrame()
        turn_frame.setObjectName("Segmented")
        tl = QHBoxLayout(turn_frame)
        tl.setContentsMargins(3, 3, 3, 3)
        tl.setSpacing(3)
        self.btn_turn_w = QPushButton("Ход белых")
        self.btn_turn_b = QPushButton("Ход чёрных")
        self.turn_group = QButtonGroup(self)
        for b in (self.btn_turn_w, self.btn_turn_b):
            b.setCheckable(True)
            b.setObjectName("SegButton")
            self.turn_group.addButton(b)
            tl.addWidget(b, 1)
        self.btn_turn_w.setChecked(True)
        self.btn_turn_w.clicked.connect(self._on_turn_clicked)
        self.btn_turn_b.clicked.connect(self._on_turn_clicked)
        rl.addWidget(turn_frame)

        self.info_label = QLabel("Позиция ещё не распознана.")
        self.info_label.setWordWrap(True)
        self.info_label.setStyleSheet(f"color:{T.MUTED}; font-size:12px;")
        rl.addWidget(self.info_label)

        # Предпросмотр
        self.preview = ChessBoardWidget()
        self.preview.setFixedHeight(286)
        self.preview.setMinimumHeight(220)
        self.preview.set_interactive(False)
        rl.addWidget(self.preview)

        # FEN
        fen_lbl = QLabel("FEN (можно исправить вручную)")
        fen_lbl.setObjectName("SectionTitle")
        rl.addWidget(fen_lbl)
        fen_row = QHBoxLayout()
        fen_row.setSpacing(6)
        self.fen_edit = QLineEdit()
        self.fen_edit.setPlaceholderText("Расстановка или полный FEN")
        self.fen_edit.setStyleSheet(f"font-family:'{T.FONT_MONO}'; font-size:11px;")
        self.fen_edit.returnPressed.connect(self._on_apply_fen)
        self.btn_apply_fen = QPushButton("Применить FEN")
        self.btn_apply_fen.clicked.connect(self._on_apply_fen)
        fen_row.addWidget(self.fen_edit, 1)
        fen_row.addWidget(self.btn_apply_fen, 0)
        rl.addLayout(fen_row)

        rl.addStretch(1)
        btns = QHBoxLayout()
        btns.setSpacing(8)
        self.btn_cancel = QPushButton("Отмена")
        self.btn_cancel.setObjectName("GhostButton")
        self.btn_cancel.clicked.connect(self.reject)
        self.btn_save = QPushButton("Сохранить и анализировать")
        self.btn_save.setObjectName("PrimaryButton")
        self.btn_save.clicked.connect(self._on_save)
        self.btn_save.setEnabled(False)
        btns.addWidget(self.btn_cancel)
        btns.addWidget(self.btn_save, 1)
        rl.addLayout(btns)

        scroll.setWidget(panel)
        root.addWidget(scroll, 0)

        # Сигналы выбора области
        self.selector.selectionChanged.connect(self._on_selection_changed)
        self.selector.dragFinished.connect(self._on_drag_finished)
        for spin in (self.spin_x, self.spin_y, self.spin_s):
            spin.valueChanged.connect(self._on_spin_changed)

    # ------------------------------------------------------------------ инициализация
    def _init_from_existing(self) -> None:
        self._updating = True
        try:
            ex = self.existing
            if ex.get("board"):
                rect = pixels_from_norm(ex["board"], self.img_w, self.img_h)
                if rect:
                    self.selector.set_selection(rect)
                    self._sync_spins_from_selector()
            theme = ex.get("theme_id") or "auto"
            idx = self.theme_combo.findData(theme)
            self.theme_combo.setCurrentIndex(idx if idx >= 0 else 0)
            orient = ex.get("orientation") or "white"
            (self.btn_white_bottom if orient != "black" else self.btn_black_bottom).setChecked(True)
            turn = ex.get("turn") or "w"
            (self.btn_turn_w if turn != "b" else self.btn_turn_b).setChecked(True)
        finally:
            self._updating = False

    def _initial_detect(self) -> None:
        if self.selector.sel is not None and self.theme_combo.currentData() not in (None, "auto") and self.existing.get("board"):
            # Уже есть калибровка — просто перераспознаём с сохранёнными настройками.
            self._recognize()
        elif self.existing.get("board") and self.selector.sel is not None:
            self._on_auto_theme_clicked()
        else:
            self._find_board(auto_theme=True)

    # ------------------------------------------------------------------ вспомогательные
    def _orientation(self) -> str:
        return "white" if self.btn_white_bottom.isChecked() else "black"

    def _turn(self) -> str:
        return "w" if self.btn_turn_w.isChecked() else "b"

    def _set_status(self, text: str, kind: str = "info") -> None:
        color = {"info": T.TEXT, "ok": T.ACCENT, "error": "#ff8f8f", "warn": T.WARN}.get(kind, T.TEXT)
        border = {"info": T.BORDER, "ok": "#2f6b4c", "error": "#6b3036", "warn": "#6b5528"}.get(kind, T.BORDER)
        self.status_label.setStyleSheet(f"color:{color}; font-size:12.5px; background:{T.PANEL_2}; border:1px solid {border}; border-radius:9px; padding:8px 10px;")
        self.status_label.setText(text)

    def _set_busy_cursor(self) -> None:
        QApplication.setOverrideCursor(Qt.WaitCursor)
        QApplication.processEvents()

    def _clear_busy_cursor(self) -> None:
        QApplication.restoreOverrideCursor()

    def _crop(self) -> np.ndarray | None:
        sel = self.selector.sel
        if not sel:
            return None
        x, y, s = sel
        return self.image_bgr[y : y + s, x : x + s]

    def _sync_spins_from_selector(self, emit: bool = False) -> None:
        sel = self.selector.sel
        self._updating = True
        try:
            if sel is None:
                self.spin_s.setValue(32)
            else:
                self.spin_x.setValue(sel[0])
                self.spin_y.setValue(sel[1])
                self.spin_s.setValue(sel[2])
        finally:
            self._updating = False

    def _schedule_recognize(self, delay: int = 140) -> None:
        if self._busy:
            return
        self._debounce.start(delay)

    # ------------------------------------------------------------------ обработчики
    def _on_selection_changed(self, sel) -> None:
        if self._updating:
            return
        self._sync_spins_from_selector()
        if self.theme_combo.currentData() == "auto":
            # Тему ещё не выбрали — подождём окончания перетаскивания.
            return
        self._schedule_recognize()

    def _on_drag_finished(self) -> None:
        if self._busy:
            return
        if self.theme_combo.currentData() == "auto" or self._placement is None:
            if self.selector.sel is not None:
                self._on_auto_theme_clicked()
        else:
            self._schedule_recognize(30)

    def _on_spin_changed(self, *args) -> None:
        if self._updating or self._busy:
            return
        x, y, s = self.spin_x.value(), self.spin_y.value(), self.spin_s.value()
        self.selector.set_selection((x, y, s))
        if self.theme_combo.currentData() == "auto":
            return
        self._schedule_recognize()

    def _on_theme_changed(self, *args) -> None:
        if self._updating or self._busy:
            return
        if self.theme_combo.currentData() == "auto":
            return
        self._schedule_recognize(40)

    def _on_orientation_clicked(self, *args) -> None:
        if self._updating or self._busy:
            return
        if self._placement is not None:
            self._schedule_recognize(40)

    def _on_turn_clicked(self, *args) -> None:
        if self._updating or self._busy:
            return
        if self._placement is not None:
            self._refresh_board()

    def _on_find_clicked(self) -> None:
        self._find_board(auto_theme=False)

    def _on_auto_theme_clicked(self) -> None:
        crop = self._crop()
        if crop is None:
            self._set_status("Сначала выделите область доски.", "warn")
            return
        if crop.shape[0] < 64 or crop.shape[1] < 64:
            self._set_status("Область слишком маленькая — увеличьте размер.", "warn")
            return
        self._busy = True
        self._set_busy_cursor()
        try:
            self._set_status("Определяю набор фигур и ориентацию… Это может занять несколько секунд.")
            pos, ranking = self.recognizer.auto_detect(crop, hint_orientation=self._orientation())
            self._updating = True
            try:
                idx = self.theme_combo.findData(pos.theme_id)
                if idx >= 0:
                    self.theme_combo.setCurrentIndex(idx)
                (self.btn_white_bottom if pos.orientation == "white" else self.btn_black_bottom).setChecked(True)
            finally:
                self._updating = False
            self._apply_recognized(pos.board_fen, pos.confidence, pos.piece_count, source=f"auto:{pos.theme_id}")
            theme_label = self.theme_combo.currentText()
            self._set_status(f"Определено: {theme_label}, {'белые' if pos.orientation == 'white' else 'чёрные'} снизу (сходство {pos.confidence * 100:.0f}%).", "ok")
        except Exception as exc:
            self._set_status(f"Не удалось определить тему: {exc}", "error")
        finally:
            self._busy = False
            self._clear_busy_cursor()

    def _find_board(self, auto_theme: bool = True) -> None:
        if self._busy:
            return
        self._busy = True
        self._set_busy_cursor()
        try:
            self._set_status("Ищу шахматную доску на снимке экрана…")
            cands = detect_board_candidates(self.image_bgr, max_candidates=3)
            if not cands:
                self._set_status("Доска не найдена автоматически. Выделите её мышью на снимке.", "warn")
                self._busy = False
                self._clear_busy_cursor()
                return
            c = cands[0]
            sel = (c.rect.x, c.rect.y, c.rect.size)
            self._updating = True
            try:
                self.selector.set_selection(sel)
                self._sync_spins_from_selector()
            finally:
                self._updating = False
            self._set_status(f"Доска найдена: {c.rect.size}×{c.rect.size} px (шахматный узор {c.purity * 100:.0f}%). Проверяю фигуры…", "ok")
            # Если тема не задана — определяем; если задана — просто распознаём.
            theme = self.theme_combo.currentData()
            if auto_theme or theme == "auto":
                self._busy = False
                self._clear_busy_cursor()
                self._on_auto_theme_clicked()
                return
            self._busy = False
            self._clear_busy_cursor()
            self._recognize()
            return
        except Exception as exc:
            self._set_status(f"Ошибка поиска доски: {exc}", "error")
        finally:
            if self._busy:
                self._busy = False
                self._clear_busy_cursor()

    def _recognize(self) -> None:
        if self._busy:
            return
        crop = self._crop()
        theme = self.theme_combo.currentData()
        if crop is None:
            return
        if theme == "auto":
            return
        try:
            pos = self.recognizer.recognize(crop, theme, self._orientation(), self._turn())
        except Exception as exc:
            self._set_status(f"Ошибка распознавания: {exc}", "error")
            return
        self._apply_recognized(pos.board_fen, pos.confidence, pos.piece_count, source="recognize")

    def _apply_recognized(self, placement: str, confidence: float, piece_count: int, source: str) -> None:
        self._placement = placement
        self._confidence = float(confidence)
        self._piece_count = int(piece_count)
        self._refresh_board(source=source)

    def _refresh_board(self, source: str = "recognize") -> None:
        if self._placement is None:
            return
        turn = self._turn()
        try:
            board = board_from_placement(self._placement, turn)
        except InvalidPosition as exc:
            self._board = None
            self.preview.set_board(None)
            self.preview.set_placeholder("Позиция некорректна")
            self.btn_save.setEnabled(False)
            self.info_label.setText(f"Распознанная позиция некорректна: {exc}")
            self.info_label.setStyleSheet("color:#ff8f8f; font-size:12px;")
            if source != "manual":
                note = self._kings_note(self._placement)
                self._set_status(
                    "Не удалось собрать корректную позицию: " + str(exc) + note
                    + ". Проверьте набор фигур и ориентацию доски, при необходимости поправьте FEN вручную.",
                    "error",
                )
            self.fen_edit.setText(self._placement)
            return
        self._board = board
        theme = self.theme_combo.currentData()
        if theme in (None, "auto"):
            theme = "chesscom:neo"
        self.preview.set_theme(theme)
        self.preview.set_orientation(self._orientation())
        self.preview.set_board(board)
        self.preview.set_placeholder(None)
        self.preview.update()
        self.fen_edit.setText(board.fen())
        self.btn_save.setEnabled(True)
        if source == "manual":
            self.info_label.setStyleSheet(f"color:{T.ACCENT}; font-size:12px;")
            self.info_label.setText(f"FEN применён вручную · {piece_count_text(self._count_pieces(self._placement))} · ход {'белых' if turn == 'w' else 'чёрных'}")
        elif source.startswith("auto:"):
            self.info_label.setStyleSheet(f"color:{T.ACCENT}; font-size:12px;")
            self.info_label.setText(f"Распознано автоматически · {piece_count_text(self._count_pieces(self._placement))} · сходство {self._confidence * 100:.0f}%")
        else:
            self.info_label.setStyleSheet(f"color:{T.MUTED}; font-size:12px;")
            self.info_label.setText(f"Распознано · {piece_count_text(self._count_pieces(self._placement))} · сходство {self._confidence * 100:.0f}%")

    @staticmethod
    def _count_pieces(placement: str | None) -> int:
        if not placement:
            return 0
        return sum(1 for ch in placement.split()[0] if ch.isalpha())

    @staticmethod
    def _kings_note(placement: str) -> str:
        """Поясняет, сколько королей каждого цвета распознано (для понятной ошибки)."""
        rows = placement.split()[0] if placement else ""
        wk, bk = rows.count("K"), rows.count("k")
        if wk == 1 and bk == 1:
            return ""
        return f" (распознано королей: белых — {wk}, чёрных — {bk}; нужно ровно по одному)"

    def _on_apply_fen(self) -> None:
        if self._busy:
            return
        text = self.fen_edit.text().strip()
        if not text:
            self._set_status("Введите FEN позиции.", "warn")
            return
        parts = text.split()
        placement = parts[0]
        turn = self._turn()
        if len(parts) >= 2 and parts[1] in ("w", "b"):
            turn = parts[1]
            self._updating = True
            try:
                (self.btn_turn_w if turn == "w" else self.btn_turn_b).setChecked(True)
            finally:
                self._updating = False
        try:
            board = board_from_placement(placement, turn)
        except InvalidPosition as exc:
            self._set_status(
                f"Некорректный FEN: {exc}{self._kings_note(placement)}. Если расстановка получена автоматически, "
                "выберите другой набор фигур или ориентацию (либо поправьте FEN вручную).",
                "error",
            )
            return
        self._placement = placement
        self._confidence = 1.0
        self._piece_count = self._count_pieces(placement)
        self._refresh_board(source="manual")
        self._set_status("FEN применён вручную. Проверьте позицию на предпросмотре.", "ok")

    # ------------------------------------------------------------------ сохранение
    def _on_save(self) -> None:
        if self._busy:
            return
        sel = self.selector.sel
        if sel is None or self._board is None or self._placement is None:
            self._set_status("Сначала выделите доску и добейтесь корректной позиции.", "warn")
            return
        theme = self.theme_combo.currentData()
        if theme in (None, "auto"):
            self._set_status("Выберите набор фигур (нажмите «Определить тему»).", "warn")
            return
        self.data = {
            "board": norm_from_pixels(sel[0], sel[1], sel[2], self.img_w, self.img_h),
            "theme_id": theme,
            "orientation": self._orientation(),
            "turn": self._turn(),
            "placement": self._board.board_fen(),
            "fen": self._board.fen(),
            "confidence": self._confidence,
            "source": "manual" if not self.fen_edit.text().strip() else "recognized",
        }
        self.accept()


def piece_count_text(n: int) -> str:
    if n % 10 == 1 and n % 100 != 11:
        word = "фигура"
    elif n % 10 in (2, 3, 4) and n % 100 not in (12, 13, 14):
        word = "фигуры"
    else:
        word = "фигур"
    return f"{n} {word}"


# ====================================================================== легенда
class LegendDialog(_ExcludedDialog):
    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.setWindowTitle("Шкала оценок ходов")
        self.setModal(True)
        self.setFixedWidth(520)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(22, 20, 22, 18)
        layout.setSpacing(12)
        title = QLabel("Шкала оценок ходов")
        title.setObjectName("Title")
        layout.addWidget(title)
        desc = QLabel(
            "Точность считается по падению вин-процента (формула Lichess): неточность — от 10 п.п., "
            "ошибка — от 20 п.п., зевок — от 30 п.п. Ярлыки «Бриллиантовый», «Отличный» и «Упущенная победа» — "
            "эвристики в духе Chess.com: жертва, единственный сильный ход, упущенный мат или победа."
        )
        desc.setObjectName("Muted")
        desc.setWordWrap(True)
        layout.addWidget(desc)
        legend = LegendWidget()
        layout.addWidget(legend)
        note = QLabel("Это учебный анализ, а не официальная разметка Chess.com или Lichess. Пороговые значения можно менять в chess_vision/classifier.py.")
        note.setObjectName("Muted")
        note.setWordWrap(True)
        layout.addWidget(note)
        btn = QPushButton("Понятно")
        btn.setObjectName("PrimaryButton")
        btn.clicked.connect(self.accept)
        layout.addWidget(btn, 0, Qt.AlignRight)


# ====================================================================== настройки
class SettingsDialog(_ExcludedDialog):
    def __init__(self, config, parent: QWidget | None = None):
        super().__init__(parent)
        self.config = config
        self.setWindowTitle("Настройки — Chess Vision AI")
        self.setModal(True)
        self.setFixedWidth(600)
        self._build_ui()

    def _row(self, grid: QGridLayout, row: int, label: str, widget: QWidget, hint: str = "") -> None:
        l = QLabel(label)
        l.setStyleSheet(f"font-size:13px; color:{T.TEXT};")
        grid.addWidget(l, row, 0)
        grid.addWidget(widget, row, 1)
        if hint:
            h = QLabel(hint)
            h.setObjectName("Muted")
            h.setWordWrap(True)
            h.setStyleSheet(f"color:{T.MUTED_2}; font-size:11px;")
            grid.addWidget(h, row + 1, 1)

    def _section(self, layout: QVBoxLayout, title: str) -> QGridLayout:
        frame = QFrame()
        frame.setObjectName("PanelFlat")
        outer = QVBoxLayout(frame)
        outer.setContentsMargins(16, 12, 16, 14)
        outer.setSpacing(8)
        lbl = QLabel(title)
        lbl.setObjectName("SectionTitle")
        outer.addWidget(lbl)
        grid = QGridLayout()
        grid.setHorizontalSpacing(14)
        grid.setVerticalSpacing(7)
        grid.setColumnStretch(1, 1)
        outer.addLayout(grid)
        layout.addWidget(frame)
        return grid

    def _build_ui(self) -> None:
        cfg = self.config
        root = QVBoxLayout(self)
        root.setContentsMargins(20, 18, 20, 16)
        root.setSpacing(12)
        title = QLabel("Настройки")
        title.setObjectName("Title")
        root.addWidget(title)

        # Движок и анализ
        g = self._section(root, "ДВИЖОК STOCKFISH")
        self.spin_skill = QSpinBox()
        self.spin_skill.setRange(1, 20)
        self.spin_skill.setValue(int(cfg.get("play.skill_level", 10)))
        self.spin_skill.setToolTip("Skill Level ограничивает силу Stockfish. 10 — уровень бота по умолчанию.")
        self._row(g, 0, "Уровень бота (Skill Level)", self.spin_skill, "Stockfish уровня 10 играет в тренировке; анализ ходов всегда идёт на полной силе.")

        self.spin_bot_time = QSpinBox()
        self.spin_bot_time.setRange(100, 3000)
        self.spin_bot_time.setSingleStep(100)
        self.spin_bot_time.setSuffix(" мс")
        self.spin_bot_time.setValue(int(cfg.get("play.bot_movetime_ms", 700)))
        self._row(g, 2, "Время на ход бота", self.spin_bot_time)

        self.spin_depth = QSpinBox()
        self.spin_depth.setRange(8, 26)
        self.spin_depth.setValue(int(cfg.get("analysis.depth", 18)))
        self._row(g, 3, "Глубина анализа", self.spin_depth, "Поиск останавливается при достижении глубины или лимита времени — что раньше.")

        self.spin_time = QSpinBox()
        self.spin_time.setRange(200, 3000)
        self.spin_time.setSingleStep(100)
        self.spin_time.setSuffix(" мс")
        self.spin_time.setValue(int(cfg.get("analysis.movetime_ms", 1000)))
        self._row(g, 5, "Время анализа хода", self.spin_time)

        self.spin_mpv = QSpinBox()
        self.spin_mpv.setRange(2, 5)
        self.spin_mpv.setValue(int(cfg.get("analysis.multipv", 3)))
        self._row(g, 6, "Вариантов (MultiPV)", self.spin_mpv, "Нужно ≥ 2, чтобы отличать «Отличный» и «Бриллиантовый» ходы от просто лучшего.")

        self.engine_edit = QLineEdit()
        try:
            default_engine = str(find_engine(cfg.get("engine_path")))
        except EngineNotFound:
            default_engine = str(cfg.get("engine_path") or (Path(__file__).resolve().parent.parent / "engine" / "stockfish.exe"))
        self.engine_edit.setText(default_engine)
        btn_browse = QPushButton("Обзор…")
        btn_browse.clicked.connect(self._browse_engine)
        row_w = QWidget()
        rl = QHBoxLayout(row_w)
        rl.setContentsMargins(0, 0, 0, 0)
        rl.setSpacing(6)
        rl.addWidget(self.engine_edit, 1)
        rl.addWidget(btn_browse, 0)
        self._row(g, 7, "Путь к Stockfish", row_w, "Используется Stockfish 18+ (в комплекте — Stockfish 19). После смены пути движок перезапустится.")

        self.chk_bullet = QCheckBox("⚡ Режим пуля — Stockfish думает моментально")
        self.chk_bullet.setChecked(bool(cfg.get("bullet_mode", False)))
        self.chk_bullet.setToolTip(
            "При включении анализ ходов и ходы бота выполняются с минимальными лимитами времени "
            "(глубина 8, 2 варианта, до 60 мс на оценку и до 40 мс на ход бота), а экран опрашивается чаще. "
            "Уровень бота (Skill Level) остаётся прежним."
        )
        g.addWidget(self.chk_bullet, 9, 0, 1, 2)

        # Экран
        g2 = self._section(root, "ЭКРАН И ОВЕРЛЕЙ")
        self.monitor_combo = QComboBox()
        for s in screens_info():
            self.monitor_combo.addItem(f"{s['name']} · {s['width']}×{s['height']}", s["index"])
        idx = self.monitor_combo.findData(int(cfg.get("monitor_index", 0)))
        self.monitor_combo.setCurrentIndex(idx if idx >= 0 else 0)
        self._row(g2, 0, "Монитор", self.monitor_combo, "При смене монитора калибровку доски нужно будет пройти заново.")

        self.spin_poll = QSpinBox()
        self.spin_poll.setRange(250, 2000)
        self.spin_poll.setSingleStep(50)
        self.spin_poll.setSuffix(" мс")
        self.spin_poll.setValue(int(cfg.get("poll_interval_ms", 650)))
        self._row(g2, 2, "Частота проверки экрана", self.spin_poll, "Ход засчитывается после двух одинаковых кадров подряд.")

        self.chk_overlay = QCheckBox("Показывать оверлей поверх доски (оценка хода и стрелка)")
        self.chk_overlay.setChecked(bool(cfg.get("overlay.enabled", True)))
        self.chk_arrows = QCheckBox("Показывать стрелку лучшего хода в оверлее")
        self.chk_arrows.setChecked(bool(cfg.get("overlay.arrows", True)))
        g2.addWidget(self.chk_overlay, 4, 0, 1, 2)
        g2.addWidget(self.chk_arrows, 5, 0, 1, 2)

        self.chk_mini = QCheckBox("Показывать мини-панель с лучшими ходами (перетаскивается мышью)")
        self.chk_mini.setChecked(bool(cfg.get("mini_panel.enabled", True)))
        self.chk_mini.setToolTip(
            "Небольшое плавающее окно с лучшим ходом, линией Stockfish и оценкой последнего хода. "
            "Его можно перетащить в любое место экрана; в захват экрана оно не попадает."
        )
        g2.addWidget(self.chk_mini, 6, 0, 1, 2)

        # Кнопки
        bottom = QHBoxLayout()
        btn_legend = QPushButton("Шкала оценок ходов")
        btn_legend.setObjectName("GhostButton")
        btn_legend.clicked.connect(lambda: LegendDialog(self).exec())
        bottom.addWidget(btn_legend)
        bottom.addStretch(1)
        btn_cancel = QPushButton("Отмена")
        btn_cancel.setObjectName("GhostButton")
        btn_cancel.clicked.connect(self.reject)
        btn_save = QPushButton("Сохранить")
        btn_save.setObjectName("PrimaryButton")
        btn_save.clicked.connect(self._on_save)
        bottom.addWidget(btn_cancel)
        bottom.addWidget(btn_save)
        root.addLayout(bottom)

    def _browse_engine(self) -> None:
        path, _ = QFileDialog.getOpenFileName(self, "Выберите Stockfish", self.engine_edit.text(), "Исполняемые файлы (*.exe);;Все файлы (*.*)")
        if path:
            self.engine_edit.setText(path)

    def _on_save(self) -> None:
        path = self.engine_edit.text().strip()
        if not path:
            QMessageBox.warning(self, "Настройки", "Укажите путь к Stockfish.")
            return
        if not Path(path).is_file():
            QMessageBox.warning(self, "Настройки", f"Файл движка не найден:\n{path}")
            return
        self.accept()

    def values(self) -> dict[str, Any]:
        return {
            "play.skill_level": int(self.spin_skill.value()),
            "play.bot_movetime_ms": int(self.spin_bot_time.value()),
            "analysis.depth": int(self.spin_depth.value()),
            "analysis.movetime_ms": int(self.spin_time.value()),
            "analysis.multipv": int(self.spin_mpv.value()),
            "bullet_mode": bool(self.chk_bullet.isChecked()),
            "engine_path": self.engine_edit.text().strip(),
            "monitor_index": int(self.monitor_combo.currentData()),
            "poll_interval_ms": int(self.spin_poll.value()),
            "overlay.enabled": bool(self.chk_overlay.isChecked()),
            "overlay.arrows": bool(self.chk_arrows.isChecked()),
            "mini_panel.enabled": bool(self.chk_mini.isChecked()),
        }
