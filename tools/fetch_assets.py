"""Скачивает наборы фигур и дебютную книгу для Chess Vision AI.

Запуск:  python tools/fetch_assets.py
Скрипт идемпотентен: уже скачанные файлы пропускаются.
"""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path

import chess
import chess.pgn
import requests

ROOT = Path(__file__).resolve().parent.parent
ASSETS = ROOT / "assets"
PIECES = ASSETS / "pieces"

CHESSCOM_THEMES = {
    "neo": "Chess.com · Neo",
    "classic": "Chess.com · Classic",
    "wood": "Chess.com · Wood",
    "glass": "Chess.com · Glass",
    "alpha": "Chess.com · Alpha",
}
LICHESS_THEMES = {
    "cburnett": "Lichess · Cburnett",
    "staunty": "Lichess · Staunty",
    "merida": "Lichess · Merida",
    "chessnut": "Lichess · Chessnut",
    "maestro": "Lichess · Maestro",
    "california": "Lichess · California",
    "cardinal": "Lichess · Cardinal",
    "fresca": "Lichess · Fresca",
    "gioco": "Lichess · Gioco",
    "spatial": "Lichess · Spatial",
    "kosal": "Lichess · Kosal",
    "leipzig": "Lichess · Leipzig",
}
CODES = ["wK", "wQ", "wR", "wB", "wN", "wP", "bK", "bQ", "bR", "bB", "bN", "bP"]
TIMEOUT = 30


def fetch(url: str) -> bytes:
    r = requests.get(url, timeout=TIMEOUT, headers={"User-Agent": "ChessVisionAI/1.0"})
    r.raise_for_status()
    return r.content


def fetch_chesscom() -> None:
    for theme in CHESSCOM_THEMES:
        out = PIECES / "chesscom" / theme
        out.mkdir(parents=True, exist_ok=True)
        for code in CODES:
            dst = out / f"{code}.png"
            if dst.exists() and dst.stat().st_size > 200:
                continue
            url = f"https://images.chesscomfiles.com/chess-themes/pieces/{theme}/150/{code.lower()}.png"
            dst.write_bytes(fetch(url))
            print("  chess.com", theme, code)


def fetch_lichess() -> None:
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtCore import Qt
    from PySide6.QtGui import QGuiApplication, QImage, QPainter
    from PySide6.QtSvg import QSvgRenderer

    app = QGuiApplication.instance() or QGuiApplication([])  # noqa: F841
    for theme in LICHESS_THEMES:
        out = PIECES / "lichess" / theme
        out.mkdir(parents=True, exist_ok=True)
        for code in CODES:
            dst = out / f"{code}.png"
            if dst.exists() and dst.stat().st_size > 200:
                continue
            url = f"https://raw.githubusercontent.com/lichess-org/lila/master/public/piece/{theme}/{code}.svg"
            svg = fetch(url)
            renderer = QSvgRenderer(svg)
            img = QImage(150, 150, QImage.Format_ARGB32)
            img.fill(Qt.transparent)
            painter = QPainter(img)
            painter.setRenderHint(QPainter.Antialiasing, True)
            renderer.render(painter)
            painter.end()
            if not img.save(str(dst), "PNG"):
                raise RuntimeError(f"Не удалось сохранить {dst}")
            print("  lichess", theme, code)


def fetch_openings() -> None:
    dst = ASSETS / "openings.json"
    if dst.exists() and dst.stat().st_size > 10000:
        return
    positions: dict[str, dict] = {}
    for letter in "abcde":
        url = f"https://raw.githubusercontent.com/lichess-org/chess-openings/master/{letter}.tsv"
        text = fetch(url).decode("utf-8")
        for line in text.splitlines()[1:]:
            parts = line.split("\t")
            if len(parts) < 3:
                continue
            eco, name, pgn = parts[0], parts[1], parts[2]
            game = chess.pgn.read_game(__import__("io").StringIO(pgn))
            if game is None:
                continue
            board = game.board()
            moves = list(game.mainline_moves())
            total = len(moves)
            # Позиция после каждого хода; имя дебюта — то, чья линия заканчивается
            # в этой позиции (минимальная «дистанция до конца линии»).
            depth = 0
            for move in moves:
                epd_before = board.epd()
                entry = positions.setdefault(epd_before, {"moves": [], "name": None, "eco": eco, "_rank": 10**9})
                uci = move.uci()
                if uci not in entry["moves"]:
                    entry["moves"].append(uci)
                board.push(move)
                depth += 1
                epd_after = board.epd()
                rank = (total - depth) * 1000 + depth
                e2 = positions.setdefault(epd_after, {"moves": [], "name": None, "eco": eco, "_rank": 10**9})
                if rank < e2["_rank"]:
                    e2["_rank"] = rank
                    e2["name"] = name
        print("  openings", letter, len(positions))
    for entry in positions.values():
        entry.pop("_rank", None)
        if entry["name"] is None:
            entry["name"] = ""
    dst.write_text(json.dumps(positions, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")


def write_manifest() -> None:
    themes = []
    for source, mapping in (("chesscom", CHESSCOM_THEMES), ("lichess", LICHESS_THEMES)):
        for theme, label in mapping.items():
            folder = PIECES / source / theme
            if all((folder / f"{c}.png").exists() for c in CODES):
                themes.append({"id": f"{source}:{theme}", "label": label, "source": source, "theme": theme, "path": f"pieces/{source}/{theme}"})
    (ASSETS / "manifest.json").write_text(json.dumps({"themes": themes}, ensure_ascii=False, indent=2), encoding="utf-8")
    print("Тем:", len(themes))


def main() -> int:
    PIECES.mkdir(parents=True, exist_ok=True)
    print("Скачиваю фигуры Chess.com…")
    fetch_chesscom()
    print("Скачиваю и рендерю фигуры Lichess…")
    fetch_lichess()
    print("Скачиваю дебютную книгу…")
    fetch_openings()
    write_manifest()
    return 0


if __name__ == "__main__":
    sys.exit(main())
