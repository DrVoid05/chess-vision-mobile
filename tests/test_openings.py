"""Тесты дебютной книги Lichess."""
from __future__ import annotations

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import chess

from chess_vision.openings import OpeningBook


class TestOpenings(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.book = OpeningBook()

    def test_book_loaded(self) -> None:
        self.assertGreater(len(self.book), 5000)

    def test_first_moves_are_book(self) -> None:
        start = chess.STARTING_FEN
        for uci in ("e2e4", "d2d4", "g1f3", "c2c4", "a2a3"):
            self.assertTrue(self.book.is_book(start, uci), uci)
        self.assertFalse(self.book.is_book("8/8/8/8/8/8/8/K6k w - - 0 1", "a1a2"))

    def test_names(self) -> None:
        start = chess.STARTING_FEN
        self.assertEqual(self.book.name_after_move(start, "e2e4"), "King's Pawn Game")
        self.assertEqual(self.book.name_after_move(start, "a2a3"), "Anderssen's Opening")
        # У самой начальной позиции названия нет (пустая строка).
        self.assertFalse(self.book.name_for(start))
        after_e4 = "rnbqkbnr/pppppppp/8/8/4P3/8/PPPP1PPP/RNBQKBNR b KQkq - 0 1"
        self.assertEqual(self.book.name_after_move(after_e4, "c7c5"), "Sicilian Defense")
        self.assertEqual(self.book.name_after_move(after_e4, "e7e5"), "King's Pawn Game")
        after_e4_e5 = "rnbqkbnr/pppp1ppp/8/4p3/4P3/8/PPPP1PPP/RNBQKBNR w KQkq - 0 2"
        self.assertEqual(self.book.name_after_move(after_e4_e5, "g1f3"), "King's Knight Opening")
        self.assertIsNone(self.book.name_after_move(start, "e2e5"))

    def test_moves_for_returns_set(self) -> None:
        moves = self.book.moves_for(chess.STARTING_FEN)
        self.assertIn("e2e4", moves)
        self.assertIsInstance(moves, set)
        self.assertEqual(self.book.moves_for("8/8/8/8/8/8/8/K6k w - - 0 1"), set())


if __name__ == "__main__":
    unittest.main()
