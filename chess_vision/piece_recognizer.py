"""Распознавание фигур на вырезанной шахматной доске.

Метод: сравнение каждого поля с 12 шаблонами фигур (наборы Chess.com и Lichess)
по косинусному сходству на остатке «поле минус цвет клетки». Это устойчиво к
подсветке последнего хода, изменению цвета клеток и не требует обучающей выборки.
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterable

import cv2
import numpy as np

ASSETS_DIR = Path(__file__).resolve().parent.parent / "assets"

# Порядок классов в матрицах шаблонов.
PIECE_CODES = ["wK", "wQ", "wR", "wB", "wN", "wP", "bK", "bQ", "bR", "bB", "bN", "bP"]
CODE_TO_CHAR = dict(zip(PIECE_CODES, ["K", "Q", "R", "B", "N", "P", "k", "q", "r", "b", "n", "p"]))
CHAR_TO_CODE = {v: k for k, v in CODE_TO_CHAR.items()}
PIECE_VALUES = {"P": 1, "N": 3, "B": 3, "R": 5, "Q": 9, "K": 0, "p": 1, "n": 3, "b": 3, "r": 5, "q": 9, "k": 0}

DEFAULT_SIM_THRESHOLD = 0.62
DEFAULT_EMPTY_RMS = 7.0


@dataclass(frozen=True)
class ThemeInfo:
    id: str
    label: str
    source: str
    theme: str
    path: str


@dataclass
class TemplateSet:
    """Шаблоны одного набора фигур, приведённые к размеру клетки p."""

    p: int
    alpha: np.ndarray        # (12, N) float32
    premult: np.ndarray      # (12, 3, N) float32 (BGR, умноженный на alpha)
    bg_mask: np.ndarray      # (N,) bool — пиксели, свободные у всех фигур
    r2: np.ndarray           # (12,)
    ra: np.ndarray           # (12, 3)
    a2: np.ndarray           # (12,)
    premult_mat: np.ndarray | None = None  # (3*N, 12) — для быстрого matmul
    alpha_t: np.ndarray | None = None      # (N, 12)

    @property
    def n(self) -> int:
        return self.p * self.p


@dataclass
class VisualRecognition:
    """Результат распознавания в визуальной ориентации (сверху вниз, слева направо)."""

    visual: list[list[str | None]]             # 8x8 символов или None
    best_sim: np.ndarray                       # (8, 8)
    piece_mask: np.ndarray                     # (8, 8) bool
    mean_sim: float
    piece_count: int
    mean_rms_piece: float = 0.0
    # Сырые вероятности нужны для эвристик автовыбора темы.
    top2_codes: list[list[str | None]] = field(default_factory=list)
    top2_sim: list[list[float]] = field(default_factory=list)


@dataclass
class RecognizedPosition:
    board_fen: str            # только расстановка (без очереди хода)
    turn: str                 # 'w' | 'b' — как задано ориентацией
    visual: list[list[str | None]]
    confidence: float
    piece_count: int
    theme_id: str
    orientation: str          # 'white' | 'black' — кто снизу
    best_sim: np.ndarray | None = None
    piece_mask: np.ndarray | None = None

    def placement_rows(self) -> list[str]:
        return self.board_fen.split(" ")[0].split("/")


def load_themes(assets_dir: Path | None = None) -> list[ThemeInfo]:
    root = assets_dir or ASSETS_DIR
    manifest = json.loads((root / "manifest.json").read_text(encoding="utf-8"))
    return [ThemeInfo(**t) for t in manifest["themes"]]


def _imread_alpha(path: Path) -> np.ndarray:
    img = cv2.imread(str(path), cv2.IMREAD_UNCHANGED)
    if img is None:
        raise FileNotFoundError(f"Не найден шаблон фигуры: {path}")
    if img.ndim == 2:
        img = cv2.cvtColor(img, cv2.COLOR_GRAY2BGRA)
    if img.shape[2] == 3:
        img = cv2.cvtColor(img, cv2.COLOR_BGR2BGRA)
    return img


class PieceRecognizer:
    """Распознавание позиции по изображению доски (квадрат 8x8 клеток)."""

    def __init__(self, assets_dir: Path | None = None, sim_threshold: float = DEFAULT_SIM_THRESHOLD, empty_rms: float = DEFAULT_EMPTY_RMS):
        self.assets_dir = assets_dir or ASSETS_DIR
        self.themes = load_themes(self.assets_dir)
        self.theme_by_id = {t.id: t for t in self.themes}
        self.sim_threshold = sim_threshold
        self.empty_rms = empty_rms
        self._raw: dict[str, list[np.ndarray]] = {}
        self._cache: dict[tuple[str, int], TemplateSet] = {}
        self._load_raw()

    def _load_raw(self) -> None:
        for t in self.themes:
            root = self.assets_dir / t.path
            self._raw[t.id] = [_imread_alpha(root / f"{code}.png") for code in PIECE_CODES]

    # ------------------------------------------------------------------ templates
    def _templates(self, theme_id: str, p: int) -> TemplateSet:
        key = (theme_id, p)
        if key in self._cache:
            return self._cache[key]
        arrays = []
        for raw in self._raw[theme_id]:
            img = cv2.resize(raw, (p, p), interpolation=cv2.INTER_AREA).astype(np.float32)
            arrays.append(img)
        stack = np.stack(arrays, axis=0)  # (12, p, p, 4) BGRA
        alpha = (stack[..., 3] / 255.0).reshape(12, p * p)
        bgr = stack[..., :3].reshape(12, p * p, 3).transpose(0, 2, 1)  # (12, 3, N)
        premult = bgr * alpha[:, None, :]
        bg_mask = (alpha < 0.04).mean(axis=0) > 0.78
        if bg_mask.sum() < p * p * 0.08:
            # На всякий случай: углы клетки почти всегда фон.
            m = np.zeros((p, p), dtype=bool)
            k = max(2, p // 12)
            m[:k, :k] = m[:k, -k:] = m[-k:, :k] = m[-k:, -k:] = True
            bg_mask = m.reshape(-1)
        r2 = (premult ** 2).sum(axis=(1, 2))
        ra = (premult * alpha[:, None, :]).sum(axis=2)
        a2 = (alpha ** 2).sum(axis=1)
        # Матрицы для BLAS-умножения вместо einsum (ускорение в несколько раз).
        premult_mat = np.ascontiguousarray(premult.transpose(1, 2, 0)).reshape(3 * p * p, 12)
        alpha_t = np.ascontiguousarray(alpha.T)
        ts = TemplateSet(
            p=p, alpha=alpha, premult=premult, bg_mask=bg_mask, r2=r2, ra=ra, a2=a2,
            premult_mat=premult_mat, alpha_t=alpha_t,
        )
        self._cache[key] = ts
        return ts

    # ------------------------------------------------------------------ single theme
    def classify_theme(self, board_bgr: np.ndarray, theme_id: str, p: int | None = None) -> VisualRecognition:
        """Классифицирует все 64 поля для выбранной темы.

        board_bgr — изображение доски (квадрат), будет приведено к 8*p x 8*p.
        Возвращает визуальную сетку (верх изображения = первая строка).
        """
        if p is None:
            p = int(round(min(board_bgr.shape[0], board_bgr.shape[1]) / 8.0))
        p = int(np.clip(p, 28, 160))
        if board_bgr.shape[0] != 8 * p or board_bgr.shape[1] != 8 * p:
            interp = cv2.INTER_AREA if board_bgr.shape[0] > 8 * p else cv2.INTER_LINEAR
            board_bgr = cv2.resize(board_bgr, (8 * p, 8 * p), interpolation=interp)
        ts = self._templates(theme_id, p)
        n = ts.n
        cells = board_bgr.reshape(8, p, 8, p, 3).transpose(0, 2, 1, 3, 4).reshape(64, n, 3).astype(np.float32)

        # Цвет клетки = медиана пикселей, где ни одна фигура не рисуется.
        bg_pixels = cells[:, ts.bg_mask, :]                   # (64, M, 3)
        bg = np.median(bg_pixels, axis=1)                     # (64, 3)

        d = cells - bg[:, None, :]                            # (64, N, 3)
        dn2 = (d ** 2).sum(axis=(1, 2))                       # (64,)
        # dot = sum D*R - sum_c bg_c * sum_n D_c*A
        d_cn3 = d.transpose(0, 2, 1)                          # (64, 3, N)
        d_flat = np.ascontiguousarray(d_cn3).reshape(64, 3 * n)   # (64, 3N)
        if ts.premult_mat is None or ts.alpha_t is None:
            dot = np.einsum("kcn,icn->ki", d_cn3, ts.premult)       # (64, 12)
            da = np.einsum("kcn,in->kic", d_cn3, ts.alpha)          # (64, 12, 3)
        else:
            dot = d_flat @ ts.premult_mat                           # (64, 12)
            da = (d_flat.reshape(64 * 3, n) @ ts.alpha_t).reshape(64, 3, 12).transpose(0, 2, 1)  # (64, 12, 3)
        dot -= (da * bg[:, None, :]).sum(axis=2)
        t2 = ts.r2[None, :] - 2.0 * (bg @ ts.ra.T) + (bg ** 2).sum(axis=1)[:, None] * ts.a2[None, :]  # (64, 12)
        t2 = np.maximum(t2, 1e-6)
        sim = dot / (np.sqrt(np.maximum(dn2, 1e-6))[:, None] * np.sqrt(t2) + 1e-6)

        rms = np.sqrt(dn2 / (n * 3.0)).reshape(8, 8)
        sim3 = sim.reshape(8, 8, 12)
        order = np.argsort(-sim3, axis=2)
        best_idx = order[..., 0]
        top1 = np.take_along_axis(sim3, best_idx[..., None], axis=2)[..., 0]
        top2 = np.take_along_axis(sim3, order[..., 1:2], axis=2)[..., 0]
        top2_idx = order[..., 1]

        piece_mask = (top1 >= self.sim_threshold) & (rms >= self.empty_rms)
        visual: list[list[str | None]] = []
        top2_codes: list[list[str | None]] = []
        top2_sim_l: list[list[float]] = []
        for r in range(8):
            row: list[str | None] = []
            row2: list[str | None] = []
            row2s: list[float] = []
            for c in range(8):
                if piece_mask[r, c]:
                    row.append(CODE_TO_CHAR[PIECE_CODES[int(best_idx[r, c])]])
                else:
                    row.append(None)
                row2.append(CODE_TO_CHAR[PIECE_CODES[int(top2_idx[r, c])]] if top1[r, c] >= self.sim_threshold else None)
                row2s.append(float(top2[r, c]))
            visual.append(row)
            top2_codes.append(row2)
            top2_sim_l.append(row2s)

        pm = piece_mask
        mean_sim = float(top1[pm].mean()) if pm.any() else 0.0
        return VisualRecognition(
            visual=visual,
            best_sim=top1.astype(np.float32),
            piece_mask=pm,
            mean_sim=mean_sim,
            piece_count=int(pm.sum()),
            mean_rms_piece=float(rms[pm].mean()) if pm.any() else 0.0,
            top2_codes=top2_codes,
            top2_sim=top2_sim_l,
        )

    # ------------------------------------------------------------------ grids
    @staticmethod
    def rotate_visual(visual: list[list[str | None]]) -> list[list[str | None]]:
        return [list(reversed(row)) for row in reversed(visual)]

    @staticmethod
    def visual_to_placement(visual: list[list[str | None]]) -> str:
        """Визуальная сетка (белые снизу) -> поле Board FEN."""
        rows = []
        for r in range(8):
            empty = 0
            out = []
            for c in range(8):
                ch = visual[r][c]
                if ch is None:
                    empty += 1
                else:
                    if empty:
                        out.append(str(empty))
                        empty = 0
                    out.append(ch)
            if empty:
                out.append(str(empty))
            rows.append("".join(out))
        return "/".join(rows)

    @staticmethod
    def placement_to_visual(placement: str) -> list[list[str | None]]:
        """Поле Board FEN (белые снизу) -> визуальная сетка (сверху вниз)."""
        rows = placement.split(" ")[0].split("/")
        visual: list[list[str | None]] = []
        for row in rows:
            line: list[str | None] = []
            for ch in row:
                if ch.isdigit():
                    line.extend([None] * int(ch))
                else:
                    line.append(ch)
            visual.append(line)
        return visual

    def placement_for_orientation(self, visual: list[list[str | None]], orientation: str) -> str:
        """orientation: 'white' — белые снизу (как обычно), 'black' — доска перевёрнута."""
        grid = visual if orientation == "white" else self.rotate_visual(visual)
        return self.visual_to_placement(grid)

    def visual_for_orientation(self, visual: list[list[str | None]], orientation: str) -> list[list[str | None]]:
        return visual if orientation == "white" else self.rotate_visual(visual)

    # ------------------------------------------------------------------ quality / auto theme
    @staticmethod
    def position_validity(placement: str) -> float:
        """Эвристика «похоже ли это на шахматную позицию» (для выбора темы и ориентации)."""
        rows = placement.split("/")
        if len(rows) != 8:
            return -10.0
        board = [list(r) for r in rows]
        # Разворачиваем в 8x8
        grid: list[list[str | None]] = []
        for row in rows:
            line: list[str | None] = []
            for ch in row:
                if ch.isdigit():
                    line.extend([None] * int(ch))
                else:
                    line.append(ch)
            if len(line) != 8:
                return -10.0
            grid.append(line)
        # grid[0] — 8-я горизонталь (белые снизу).
        white = [ch for row in grid for ch in row if ch is not None and ch.isupper()]
        black = [ch for row in grid for ch in row if ch is not None and ch.islower()]
        score = 0.0
        wk, bk = white.count("K"), black.count("k")
        score += 1.2 if wk == 1 else -2.0 * (1 + abs(wk - 1))
        score += 1.2 if bk == 1 else -2.0 * (1 + abs(bk - 1))
        if len(white) > 16:
            score -= 0.8 * (len(white) - 16)
        if len(black) > 16:
            score -= 0.8 * (len(black) - 16)
        if white.count("P") > 8:
            score -= 0.8 * (white.count("P") - 8)
        if black.count("p") > 8:
            score -= 0.8 * (black.count("p") - 8)
        # Пешки не стоят на 1-й и 8-й горизонтали.
        back = sum(1 for row in (grid[0], grid[7]) for ch in row if ch in ("P", "p"))
        score -= 0.9 * back
        # Обе стороны присутствуют.
        if not white or not black:
            score -= 1.5
        # Хотя бы одна пешка/фигура помимо королей.
        if len(white) + len(black) < 2:
            score -= 1.0
        # Короли не стоят рядом.
        pos = {}
        for r in range(8):
            for c in range(8):
                if grid[r][c] in ("K", "k"):
                    pos[grid[r][c]] = (r, c)
        if "K" in pos and "k" in pos:
            if max(abs(pos["K"][0] - pos["k"][0]), abs(pos["K"][1] - pos["k"][1])) <= 1:
                score -= 2.0
        # Пешки не могут стоять на первой/последней горизонтали — уже учтено.
        return score

    @staticmethod
    def pawn_naturalness(placement: str) -> float:
        """Штраф за «перевёрнутую» позицию: пешки белых далеко на 7-8 горизонтали,
        а чёрных — на 1-2. В нормальной партии такое почти не встречается, зато
        возникает, если доску неправильно повернули. Чем меньше штраф, тем лучше.
        """
        rows = placement.split("/")
        if len(rows) != 8:
            return 99.0
        grid: list[list[str | None]] = []
        for row in rows:
            line: list[str | None] = []
            for ch in row:
                if ch.isdigit():
                    line.extend([None] * int(ch))
                else:
                    line.append(ch)
            if len(line) != 8:
                return 99.0
            grid.append(line)
        # grid[0] — 8-я горизонталь, grid[7] — 1-я.
        penalty = 0.0
        for r in range(8):
            rank = 8 - r  # номер горизонтали
            for ch in grid[r]:
                if ch == "P":
                    if rank >= 7:
                        penalty += 2.0
                    elif rank == 6:
                        penalty += 0.6
                elif ch == "p":
                    if rank <= 2:
                        penalty += 2.0
                    elif rank == 3:
                        penalty += 0.6
        return penalty

    def recognize(
        self,
        board_bgr: np.ndarray,
        theme_id: str,
        orientation: str = "white",
        turn: str | None = None,
    ) -> RecognizedPosition:
        """Распознаёт позицию для известной темы и ориентации.

        turn — чей ход; если не задан, берётся из orientation (белые снизу -> 'w').
        """
        p = int(round(min(board_bgr.shape[0], board_bgr.shape[1]) / 8.0))
        p = int(np.clip(p, 28, 160))
        rec = self.classify_theme(board_bgr, theme_id, p)
        placement = self.placement_for_orientation(rec.visual, orientation)
        if turn is None:
            turn = "w" if orientation == "white" else "b"
        return RecognizedPosition(
            board_fen=placement,
            turn=turn,
            visual=rec.visual,
            confidence=rec.mean_sim,
            piece_count=rec.piece_count,
            theme_id=theme_id,
            orientation=orientation,
            best_sim=rec.best_sim,
            piece_mask=rec.piece_mask,
        )

    def auto_detect(
        self,
        board_bgr: np.ndarray,
        themes: Iterable[str] | None = None,
        turn: str | None = None,
        hint_orientation: str | None = None,
    ) -> tuple[RecognizedPosition, list[dict]]:
        """Определяет набор фигур и ориентацию доски.

        Возвращает лучшую позицию и рейтинг тем (для отладки/UI).
        """
        p = int(round(min(board_bgr.shape[0], board_bgr.shape[1]) / 8.0))
        p = int(np.clip(p, 28, 160))
        ids = list(themes) if themes else [t.id for t in self.themes]
        ranking: list[dict] = []
        best: tuple[float, RecognizedPosition] | None = None
        for tid in ids:
            rec = self.classify_theme(board_bgr, tid, p)
            for orientation in ("white", "black"):
                placement = self.placement_for_orientation(rec.visual, orientation)
                validity = self.position_validity(placement)
                natural = self.pawn_naturalness(placement)
                # Сходство + валидность позиции. Сходство — главный сигнал.
                score = rec.mean_sim * 1.0 + 0.07 * validity - 0.045 * natural + 0.02 * min(rec.piece_count, 32) / 32.0
                # Позиция без ровно одного короля каждого цвета заведомо неверна —
                # штрафуем сильнее, чтобы выбрать другую тему/ориентацию, если она валидна.
                if placement.count("K") != 1 or placement.count("k") != 1:
                    score -= 2.5
                if rec.piece_count < 2:
                    score -= 0.4
                if hint_orientation and orientation != hint_orientation:
                    score -= 0.015  # лёгкий приоритет текущей ориентации
                ranking.append(
                    {
                        "theme_id": tid,
                        "orientation": orientation,
                        "score": float(score),
                        "mean_sim": float(rec.mean_sim),
                        "validity": float(validity),
                        "piece_count": rec.piece_count,
                        "placement": placement,
                    }
                )
                if best is None or score > best[0]:
                    orient_turn = turn if turn is not None else ("w" if orientation == "white" else "b")
                    pos = RecognizedPosition(
                        board_fen=placement,
                        turn=orient_turn,
                        visual=rec.visual,
                        confidence=rec.mean_sim,
                        piece_count=rec.piece_count,
                        theme_id=tid,
                        orientation=orientation,
                        best_sim=rec.best_sim,
                        piece_mask=rec.piece_mask,
                    )
                    best = (score, pos)
        ranking.sort(key=lambda x: -x["score"])
        if best is None:
            raise ValueError("Список тем пуст")
        return best[1], ranking

    def top_theme_candidates(self, board_bgr: np.ndarray, n: int = 5) -> list[dict]:
        """Быстрый рейтинг без полного auto_detect (возвращает лучшие комбинации тема+ориентация)."""
        _, ranking = self.auto_detect(board_bgr)
        return ranking[:n]


# ---------------------------------------------------------------------- helpers
def board_to_fen(placement: str, turn: str = "w", castling: str = "KQkq", ep: str = "-", halfmove: int = 0, fullmove: int = 1) -> str:
    return f"{placement} {turn} {castling} {ep} {halfmove} {fullmove}"


def piece_color(ch: str) -> str:
    return "w" if ch.isupper() else "b"


def material_balance(placement: str) -> int:
    """Материал белых минус материал чёрных в пешках."""
    bal = 0
    for ch in placement:
        if ch in PIECE_VALUES:
            v = PIECE_VALUES[ch]
            bal += v if ch.isupper() else -v
    return bal
