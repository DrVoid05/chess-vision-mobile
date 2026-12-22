"""Генератор синтетических скриншотов для тестирования зрения (без браузера)."""
from __future__ import annotations

import json
import sys
from pathlib import Path

import cv2
import numpy as np

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from chess_vision.piece_recognizer import ASSETS_DIR, CODE_TO_CHAR, PIECE_CODES, load_themes  # noqa: E402

OUT = ROOT / "data" / "test_screens"
OUT.mkdir(parents=True, exist_ok=True)
MANIFEST = {t.id: t for t in load_themes()}


def load_piece(theme_id: str, ch: str) -> np.ndarray:
    code = {"K": "wK", "Q": "wQ", "R": "wR", "B": "wB", "N": "wN", "P": "wP", "k": "bK", "q": "bQ", "r": "bR", "b": "bB", "n": "bN", "p": "bP"}[ch]
    t = MANIFEST[theme_id]
    img = cv2.imread(str(ASSETS_DIR / t.path / f"{code}.png"), cv2.IMREAD_UNCHANGED)
    return img


def visual_from_fen(fen: str) -> list[list[str | None]]:
    grid: list[list[str | None]] = []
    for row in fen.split()[0].split("/"):
        line: list[str | None] = []
        for ch in row:
            if ch.isdigit():
                line.extend([None] * int(ch))
            else:
                line.append(ch)
        grid.append(line)
    return grid


def render_board(fen: str, theme_id: str, light_rgb=(235, 236, 208), dark_rgb=(115, 149, 82), p: int = 80, orientation: str = "white", highlight=(), arrows=()) -> np.ndarray:
    visual = visual_from_fen(fen)
    if orientation == "black":
        visual = [list(reversed(row)) for row in reversed(visual)]
    light = np.array(light_rgb[::-1], dtype=np.float32)  # BGR
    dark = np.array(dark_rgb[::-1], dtype=np.float32)
    board = np.zeros((8 * p, 8 * p, 3), dtype=np.uint8)
    cache = {}
    for r in range(8):
        for c in range(8):
            # r=0 — верх (8-я горизонталь при белых снизу); светлая клетка a8? a8 светлая.
            is_light = (r + c) % 2 == 0
            bg = light if is_light else dark
            if (r, c) in highlight:
                bg = bg * np.array([0.82, 0.9, 0.62], dtype=np.float32) + np.array([10, 15, 25], dtype=np.float32)
            cell = np.full((p, p, 3), np.clip(bg, 0, 255), dtype=np.uint8)
            ch = visual[r][c]
            if ch is not None:
                if ch not in cache:
                    cache[ch] = cv2.resize(load_piece(theme_id, ch), (p, p), interpolation=cv2.INTER_AREA)
                piece = cache[ch]
                a = piece[:, :, 3:4].astype(np.float32) / 255.0
                cell = (piece[:, :, :3].astype(np.float32) * a + cell.astype(np.float32) * (1 - a)).astype(np.uint8)
            board[r * p : (r + 1) * p, c * p : (c + 1) * p] = cell
    for (fr, fc), (tr, tc), col in arrows:
        # координаты в визуальной сетке 0..7
        p1 = (int((fc + 0.5) * p), int((fr + 0.5) * p))
        p2 = (int((tc + 0.5) * p), int((tr + 0.5) * p))
        cv2.arrowedLine(board, p1, p2, col, max(3, p // 12), cv2.LINE_AA, tipLength=0.25)
    return board


def make_page(width: int, height: int, bg=(43, 42, 38), accent=(118, 185, 80)) -> np.ndarray:
    rng = np.random.default_rng(42)
    img = np.full((height, width, 3), bg, dtype=np.uint8)
    # Верхняя панель браузера
    cv2.rectangle(img, (0, 0), (width, 38), (52, 51, 48), -1)
    cv2.rectangle(img, (14, 9), (300, 29), (72, 71, 68), -1)
    for i in range(3):
        cv2.circle(img, (width - 24 - i * 22, 19), 6, (90, 90, 90), -1)
    # Заголовок и «текст» слева
    cv2.putText(img, "Play Chess", (50, 100), cv2.FONT_HERSHEY_SIMPLEX, 1.3, (235, 235, 235), 2, cv2.LINE_AA)
    for i in range(12):
        y = 150 + i * 34
        wline = int(rng.integers(140, 360))
        cv2.rectangle(img, (50, y), (50 + wline, y + 12), (76, 75, 71), -1)
    # «Карточки» справа
    for i in range(4):
        y = 120 + i * 130
        cv2.rectangle(img, (width - 380, y), (width - 60, y + 100), (56, 55, 51), -1)
        cv2.rectangle(img, (width - 360, y + 18), (width - 200, y + 32), (95, 94, 90), -1)
        cv2.rectangle(img, (width - 360, y + 48), (width - 100, y + 60), (74, 73, 69), -1)
    return img


def place_board(page: np.ndarray, board: np.ndarray, x: int, y: int, frame: int = 0) -> None:
    h, w = board.shape[:2]
    if frame:
        cv2.rectangle(page, (x - frame, y - frame), (x + w + frame, y + h + frame), (30, 30, 30), -1)
    page[y : y + h, x : x + w] = board


def add_coords(page: np.ndarray, x: int, y: int, size: int) -> None:
    cell = size / 8
    for i in range(8):
        cv2.putText(page, "abcdefgh"[i], (int(x + i * cell + cell * 0.4), y + size + 20), cv2.FONT_HERSHEY_SIMPLEX, 0.5, (200, 200, 200), 1, cv2.LINE_AA)
        cv2.putText(page, str(8 - i), (x - 20, int(y + i * cell + cell * 0.6)), cv2.FONT_HERSHEY_SIMPLEX, 0.5, (200, 200, 200), 1, cv2.LINE_AA)


def save(name: str, img: np.ndarray, truth: dict) -> None:
    cv2.imwrite(str(OUT / f"{name}.png"), img)
    lines = [f"name={name}"] + [f"{k}={v}" for k, v in truth.items()]
    (OUT / f"{name}.txt").write_text("\n".join(lines), encoding="utf-8")
    print("saved", name, img.shape, truth)


def build() -> None:
    start_fen = "rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq - 0 1"

    # 1. Chess.com Neo, стартовая позиция, 640px
    page = make_page(1920, 1080)
    board = render_board(start_fen, "chesscom:neo")
    x, y, s = 640, 220, 640
    place_board(page, board, x, y)
    add_coords(page, x, y, s)
    save("neo_initial", page, dict(x=x, y=y, size=s, theme="chesscom:neo", orientation="white", fen=start_fen))

    # 2. Lichess cburnett, миттельшпиль, перевёрнутая доска, 720px, подсветка и стрелка
    fen2 = "r1bq1rk1/pp2bppp/2n1pn2/2pp4/3P4/2PBPN2/PP1N1PPP/R1BQ1RK1 w - - 4 9"
    page = make_page(1920, 1080, bg=(49, 46, 43), accent=(190, 160, 90))
    board = render_board(
        fen2, "lichess:cburnett", light_rgb=(240, 217, 181), dark_rgb=(181, 136, 99), p=90, orientation="black",
        highlight=((1, 2), (2, 2)), arrows=(((1, 2), (3, 4), (60, 130, 220)),),
    )
    x, y, s = 430, 150, 720
    place_board(page, board, x, y, frame=6)
    save("cburnett_mid_flipped", page, dict(x=x, y=y, size=s, theme="lichess:cburnett", orientation="black", fen=fen2))

    # 3. Chess.com Wood, маленькая доска неквадратного целого размера 567, другая позиция
    fen3 = "2r3k1/pp3ppp/4p3/3pP3/3P4/2P2N2/P4PPP/2R3K1 b - - 0 24"
    page = make_page(1920, 1080, bg=(238, 238, 238), accent=(80, 120, 180))
    board = render_board(fen3, "chesscom:wood", light_rgb=(222, 184, 135), dark_rgb=(139, 90, 43), p=90)
    x, y, s = 1080, 320, 567
    board = cv2.resize(board, (s, s), interpolation=cv2.INTER_AREA)
    place_board(page, board, x, y)
    add_coords(page, x, y, s)
    save("wood_small_567", page, dict(x=x, y=y, size=s, theme="chesscom:wood", orientation="white", fen=fen3))

    # 4. Lichess Staunty, синяя доска, 512px, с двумя стрелками и «последним ходом»
    fen4 = "rnb1kbnr/pppp1ppp/8/4p3/6Pq/5P2/PPPPP2P/RNBQKBNR w KQkq - 1 3"
    page = make_page(1920, 1080, bg=(28, 28, 30), accent=(120, 120, 200))
    board = render_board(
        fen4, "lichess:staunty", light_rgb=(222, 227, 230), dark_rgb=(140, 162, 173), p=64,
        highlight=((2, 5), (2, 7)), arrows=(((2, 5), (0, 3), (50, 200, 90)), ((1, 4), (2, 4), (60, 60, 230))),
    )
    x, y, s = 250, 260, 512
    place_board(page, board, x, y)
    save("staunty_blue_512", page, dict(x=x, y=y, size=s, theme="lichess:staunty", orientation="white", fen=fen4))

    # 5. Chess.com Glass, 800px, стартовая позиция, справа панель
    page = make_page(1920, 1080, bg=(24, 26, 31), accent=(90, 160, 220))
    board = render_board("r1bqk2r/pppp1ppp/2n2n2/2b1p3/2B1P3/5N2/PPPP1PPP/RNBQK2R w KQkq - 4 4", "chesscom:glass", light_rgb=(222, 227, 230), dark_rgb=(120, 150, 170), p=100)
    x, y, s = 560, 140, 800
    place_board(page, board, x, y)
    save("glass_800", page, dict(x=x, y=y, size=s, theme="chesscom:glass", orientation="white", fen="r1bqk2r/pppp1ppp/2n2n2/2b1p3/2B1P3/5N2/PPPP1PPP/RNBQK2R w KQkq - 4 4"))


if __name__ == "__main__":
    build()
