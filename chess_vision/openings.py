"""Дебютная книга (сжатая база Lichess chess-openings)."""
from __future__ import annotations

import json
from pathlib import Path

import chess

ASSETS_DIR = Path(__file__).resolve().parent.parent / "assets"


class OpeningBook:
    def __init__(self, path: str | Path | None = None):
        self.path = Path(path) if path else ASSETS_DIR / "openings.json"
        self.positions: dict[str, dict] = {}
        if self.path.is_file():
            try:
                self.positions = json.loads(self.path.read_text(encoding="utf-8"))
            except Exception:
                self.positions = {}

    def __len__(self) -> int:
        return len(self.positions)

    def moves_for(self, board_or_fen: chess.Board | str) -> set[str]:
        board = chess.Board(board_or_fen) if isinstance(board_or_fen, str) else board_or_fen
        entry = self.positions.get(board.epd())
        if not entry:
            return set()
        return set(entry.get("moves", []))

    def name_for(self, board_or_fen: chess.Board | str, move_uci: str | None = None) -> str | None:
        board = chess.Board(board_or_fen) if isinstance(board_or_fen, str) else board_or_fen
        entry = self.positions.get(board.epd())
        if not entry:
            return None
        if move_uci is not None and move_uci not in entry.get("moves", []):
            return None
        return entry.get("name")

    def is_book(self, board_or_fen: chess.Board | str, move_uci: str) -> bool:
        return move_uci in self.moves_for(board_or_fen)

    def name_after_move(self, board_or_fen: chess.Board | str, move_uci: str) -> str | None:
        """Название дебюта после сделанного хода (для подписи «Теория · …»)."""
        board = chess.Board(board_or_fen) if isinstance(board_or_fen, str) else board_or_fen.copy(stack=False)
        try:
            move = chess.Move.from_uci(move_uci)
            if move not in board.legal_moves:
                return None
            board.push(move)
        except Exception:
            return None
        return self.name_for(board)
