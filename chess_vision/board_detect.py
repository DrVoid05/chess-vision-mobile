"""Автоматический поиск шахматной доски на снимке экрана.

Идея: границы 64 клеток образуют квадратную сетку 9x9 с равномерным шагом.
Мы ищем квадрат с максимальной суммой градиентов на девяти вертикальных и
девяти горизонтальных линиях, а затем проверяем «шахматность» раскраски клеток.
Поиск идёт в два этапа: грубо на уменьшенном изображении и точно на полном.
"""
from __future__ import annotations

from dataclasses import dataclass

import cv2
import numpy as np


@dataclass
class BoardRect:
    x: int
    y: int
    size: int

    @property
    def width(self) -> int:
        return self.size

    @property
    def height(self) -> int:
        return self.size

    @property
    def cell(self) -> float:
        return self.size / 8.0

    def crop(self, image: np.ndarray) -> np.ndarray:
        return image[self.y : self.y + self.size, self.x : self.x + self.size]

    def as_dict(self) -> dict:
        return {"x": int(self.x), "y": int(self.y), "size": int(self.size)}

    @staticmethod
    def from_dict(d: dict) -> "BoardRect":
        return BoardRect(int(d["x"]), int(d["y"]), int(d["size"]))


@dataclass
class BoardCandidate:
    rect: BoardRect
    score: float
    line_score: float
    purity: float
    coarse_cell: int = 0


def _window_sum_axis0(a: np.ndarray, w: int) -> np.ndarray:
    """out[y, x] = sum a[y:y+w, x] для y = 0..H-w."""
    cs = np.cumsum(a, axis=0, dtype=np.float32)
    out = cs[w - 1 :].copy()
    out[1:] -= cs[:-w]
    return out


def _window_sum_axis1(a: np.ndarray, w: int) -> np.ndarray:
    """out[y, x] = sum a[y, x:x+w] для x = 0..W-w."""
    cs = np.cumsum(a, axis=1, dtype=np.float32)
    out = cs[:, w - 1 :].copy()
    out[:, 1:] -= cs[:, :-w]
    return out


def _gradients(gray: np.ndarray, sigma: float = 0.8) -> tuple[np.ndarray, np.ndarray]:
    g = gray.astype(np.float32)
    gx = np.abs(cv2.Sobel(g, cv2.CV_32F, 1, 0, ksize=3))
    gy = np.abs(cv2.Sobel(g, cv2.CV_32F, 0, 1, ksize=3))
    if sigma > 0:
        gx = cv2.GaussianBlur(gx, (0, 0), sigma)
        gy = cv2.GaussianBlur(gy, (0, 0), sigma)
    return gx, gy


def _coarse_peaks(image_bgr: np.ndarray, max_peaks: int = 14) -> tuple[list[tuple[float, int, int, int]], float]:
    """Грубый поиск: (нормированная оценка, left, top, cell) в полуразрешении."""
    h, w = image_bgr.shape[:2]
    # Полуразрешение (или чуть меньше для очень больших экранов).
    factor = 0.5 if max(h, w) <= 2600 else 0.35
    sw, sh = int(round(w * factor)), int(round(h * factor))
    gray = cv2.cvtColor(cv2.resize(image_bgr, (sw, sh), interpolation=cv2.INTER_AREA), cv2.COLOR_BGR2GRAY)
    gx, gy = _gradients(gray, sigma=0.9)
    hh, ww = gray.shape
    c_min = max(12, int(min(hh, ww) * 0.028))
    c_max = max(c_min + 1, int(min(hh, ww) * 0.125))
    raw: list[tuple[float, int, int, int]] = []
    for c in range(c_min, c_max + 1):
        side = 8 * c
        if side > 0.95 * min(hh, ww):
            break
        sv = _window_sum_axis0(gx, side)      # (hh-side+1, ww)
        sh_ = _window_sum_axis1(gy, side)     # (hh, ww-side+1)
        ny, nx = hh - side, ww - side           # допустимые y, x
        if ny <= 0 or nx <= 0:
            continue
        vscore = np.zeros((ny, nx), dtype=np.float32)
        hscore = np.zeros((ny, nx), dtype=np.float32)
        for k in range(9):
            off = k * c
            vscore += sv[:ny, off : off + nx]
            hscore += sh_[off : off + ny, :nx]
        total = vscore + hscore
        # Нормируем на длину линий: средний градиент вдоль 18 линий.
        avg = total / float(18 * side)
        # Лучшие 2 пика для каждого размера клетки (с подавлением соседей).
        flat = avg.reshape(-1)
        for _ in range(2):
            idx = int(np.argmax(flat))
            val = float(flat[idx])
            if val <= 0:
                break
            yy, xx = divmod(idx, nx)
            raw.append((val, xx, yy, c))
            y0, y1 = max(0, yy - c // 2), min(ny, yy + c // 2 + 1)
            x0, x1 = max(0, xx - c // 2), min(nx, xx + c // 2 + 1)
            avg[y0:y1, x0:x1] = 0.0
            flat = avg.reshape(-1)
    raw.sort(key=lambda t: -t[0])
    # Подавляем почти одинаковые кандидаты и добираем до max_peaks.
    peaks: list[tuple[float, int, int, int]] = []
    for val, x, y, c in raw:
        fx, fy, fc = x / factor, y / factor, c / factor
        dup = False
        for _, px, py, pc in peaks:
            if abs(px - fx) < 0.35 * fc and abs(py - fy) < 0.35 * fc and abs(pc - fc) < 0.25 * fc:
                dup = True
                break
        if not dup:
            peaks.append((val, x, y, c))
            if len(peaks) >= max_peaks:
                break
    return peaks, factor


def _line_score_at(gx_int: np.ndarray, gy_int: np.ndarray, x: int, y: int, side: int, w: int, h: int) -> float:
    """Сумма градиентов на 9 вертикальных и 9 горизонтальных линиях квадрата."""
    cw = side / 8.0
    total = 0.0
    for k in range(9):
        px = int(round(k * cw))
        xl = min(max(x + px, 0), w - 1)
        # Интеграл по y: I[y2]-I[y1] = sum gx[y1:y2, xl]
        total += float(gx_int[min(y + side, h), xl] - gx_int[clamp(y, 0, h), xl])
        py = int(round(k * cw))
        yt = min(max(y + py, 0), h - 1)
        total += float(gy_int[yt, min(x + side, w)] - gy_int[yt, clamp(x, 0, w)])
    return total / float(18 * side)


def _checker_purity(image_bgr: np.ndarray, x: int, y: int, side: int) -> float:
    """Насколько клетки внутри квадрата образуют шахматный узор из двух цветов."""
    h, w = image_bgr.shape[:2]
    x0, y0 = max(0, x), max(0, y)
    x1, y1 = min(w, x + side), min(h, y + side)
    if x1 - x0 < 32 or y1 - y0 < 32:
        return 0.0
    crop = image_bgr[y0:y1, x0:x1]
    p = 32  # 32 px на клетку => 256x256
    small = cv2.resize(crop, (8 * p, 8 * p), interpolation=cv2.INTER_AREA).astype(np.float32)
    # Образцы в четырёх углах клетки (там меньше всего фигур).
    k = max(3, p // 8)
    d = max(1, p // 16)
    samples = []
    for r in range(8):
        for c in range(8):
            cy, cx = r * p, c * p
            patches = [
                small[cy + d : cy + d + k, cx + d : cx + d + k],
                small[cy + d : cy + d + k, cx + p - d - k : cx + p - d],
                small[cy + p - d - k : cy + p - d, cx + d : cx + d + k],
                small[cy + p - d - k : cy + p - d, cx + p - d - k : cx + p - d],
            ]
            samples.append(np.median(np.concatenate([q.reshape(-1, 3) for q in patches], axis=0), axis=0))
    colors = np.stack(samples, axis=0).reshape(8, 8, 3)
    parity = np.indices((8, 8)).sum(axis=0) % 2
    a = colors[parity == 0]
    b = colors[parity == 1]
    ma, mb = a.mean(axis=0), b.mean(axis=0)
    # Внутриклассовая и межклассовая дисперсии.
    within = ((a - ma) ** 2).sum(axis=1).mean() + ((b - mb) ** 2).sum(axis=1).mean()
    between = ((ma - mb) ** 2).sum()
    purity = float(between / (between + within + 1e-3))
    return float(np.clip(purity, 0.0, 1.0))


def clamp(v: int, lo: int, hi: int) -> int:
    return lo if v < lo else hi if v > hi else v


def refine_candidate(gx: np.ndarray, gy: np.ndarray, peak: tuple[float, int, int, int], factor: float) -> tuple[float, BoardRect]:
    """Точное уточнение положения и размера доски на полном разрешении."""
    h, w = gx.shape
    _, px, py, pc = peak
    cx0, cy0, cfull = px / factor, py / factor, pc / factor
    side0 = 8.0 * cfull
    # Интегральные изображения для быстрых сумм по строкам/столбцам.
    gx_int = np.zeros((h + 1, w), dtype=np.float64)
    gx_int[1:] = np.cumsum(gx, axis=0, dtype=np.float64)
    gy_int = np.zeros((h, w + 1), dtype=np.float64)
    gy_int[:, 1:] = np.cumsum(gy, axis=1, dtype=np.float64)
    best_score = -1.0
    best_rect = BoardRect(int(round(cx0)), int(round(cy0)), int(round(side0)))
    rad_pos = max(4, int(round(cfull * 0.08)))
    rad_side = max(4, int(round(cfull * 0.08)))
    for side in range(int(round(side0)) - rad_side, int(round(side0)) + rad_side + 1):
        if side < 40 or side > min(w, h):
            continue
        for yy in range(int(round(cy0)) - rad_pos, int(round(cy0)) + rad_pos + 1):
            if yy < 0 or yy + side > h:
                continue
            for xx in range(int(round(cx0)) - rad_pos, int(round(cx0)) + rad_pos + 1):
                if xx < 0 or xx + side > w:
                    continue
                s = _line_score_at(gx_int, gy_int, xx, yy, side, w, h)
                if s > best_score:
                    best_score = s
                    best_rect = BoardRect(xx, yy, side)
    return best_score, best_rect


def detect_board_candidates(image_bgr: np.ndarray, max_candidates: int = 5) -> list[BoardCandidate]:
    """Возвращает доску-кандидатов, отсортированных по убыванию правдоподобности."""
    h, w = image_bgr.shape[:2]
    peaks, factor = _coarse_peaks(image_bgr)
    if not peaks:
        return []
    gray = cv2.cvtColor(image_bgr, cv2.COLOR_BGR2GRAY)
    gx, gy = _gradients(gray, sigma=0.7)

    candidates: list[BoardCandidate] = []
    tested: list[BoardRect] = []
    for peak in peaks:
        line_score, rect = refine_candidate(gx, gy, peak, factor)
        # Пропускаем почти совпавшие прямоугольники.
        if any(abs(rect.x - r.x) <= 3 and abs(rect.y - r.y) <= 3 and abs(rect.size - r.size) <= 3 for r in tested):
            continue
        tested.append(rect)
        purity = _checker_purity(image_bgr, rect.x, rect.y, rect.size)
        if rect.size + 1 <= min(w - rect.x, h - rect.y):
            # Градиент правой/нижней границы приходится на первый пиксель снаружи,
            # поэтому размер, найденный по линиям, на 1 px меньше самой доски.
            rect = BoardRect(rect.x, rect.y, rect.size + 1)
        # Итоговая оценка: сила сетки + шахматная раскраска.
        # line_score — средний градиент вдоль линий (обычно 5..40), purity 0..1.
        score = line_score * (0.45 + 0.55 * min(1.0, purity * 1.6))
        candidates.append(BoardCandidate(rect=rect, score=float(score), line_score=float(line_score), purity=purity, coarse_cell=int(peak[3])))
    candidates.sort(key=lambda c: -c.score)
    return candidates[:max_candidates]


def detect_board(image_bgr: np.ndarray) -> BoardCandidate | None:
    """Возвращает лучшего кандидата или None, если доска не найдена."""
    cands = detect_board_candidates(image_bgr, max_candidates=1)
    if not cands:
        return None
    c = cands[0]
    # Порог очень мягкий: даже слабая сетка может быть настоящей доской.
    if c.purity < 0.22 or c.line_score < 3.0:
        return None
    return c
