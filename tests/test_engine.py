"""Интеграционные тесты Stockfish и классификации реальных ходов."""
from __future__ import annotations

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import chess

from chess_vision.classifier import classify_move
from chess_vision.engine import EngineNotFound, Stockfish, find_engine

OPERA_FEN = "4kb1r/p2n1ppp/4q3/4p1B1/4P3/1Q6/PPP2PPP/2KR4 w k - 0 16"
SCHOLAR_FEN = "r1bqkbnr/pppp1ppp/2n5/4p3/2B1P3/5Q2/PPPP1PPP/RNB1K1NR w KQkq - 4 4"


class TestEngine(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        try:
            cls.engine_path = find_engine()
        except EngineNotFound as exc:
            raise unittest.SkipTest(str(exc))
        cls.engine = Stockfish(cls.engine_path, threads=2, hash_mb=128)

    @classmethod
    def tearDownClass(cls) -> None:
        cls.engine.close()

    def test_analyse_start_position(self) -> None:
        res = self.engine.analyse(chess.STARTING_FEN, multipv=3, depth=12, movetime_ms=600)
        self.assertFalse(res.terminal)
        self.assertGreaterEqual(len(res.lines), 2)
        self.assertGreaterEqual(res.depth, 8)
        top = res.lines[0]
        self.assertTrue(top.pv)
        self.assertIsNotNone(res.best_move)
        self.assertIn(res.best_move, {m.uci() for m in chess.Board().legal_moves})
        self.assertIsNotNone(top.cp_white)

    def test_choose_move_skill_level_10(self) -> None:
        move_uci, res = self.engine.choose_move(chess.STARTING_FEN, skill_level=10, movetime_ms=500)
        self.assertIsNotNone(move_uci)
        self.assertIn(chess.Move.from_uci(move_uci), list(chess.Board().legal_moves))
        self.assertFalse(res.terminal)

    def test_terminal_checkmate(self) -> None:
        board = chess.Board(SCHOLAR_FEN)
        board.push_uci("f3f7")
        res = self.engine.analyse(board.fen(), multipv=1, depth=8, movetime_ms=300)
        self.assertTrue(res.terminal)
        self.assertEqual(res.terminal_reason, "checkmate")
        self.assertEqual(res.lines, [])

    def test_classify_opera_brilliant(self) -> None:
        before = self.engine.analyse(OPERA_FEN, multipv=3, depth=16, movetime_ms=1000)
        board = chess.Board(OPERA_FEN)
        board.push_uci("b3b8")
        after = self.engine.analyse(board.fen(), multipv=1, depth=16, movetime_ms=1000)
        g = classify_move(OPERA_FEN, "b3b8", before, after)
        self.assertEqual(g.played_san, "Qb8+")
        self.assertEqual(g.key, "brilliant")
        self.assertTrue(g.is_sacrifice)
        self.assertGreaterEqual(g.sacrifice_gain, 1.5)
        self.assertGreaterEqual(g.accuracy, 90.0)

    def test_classify_scholars_mate(self) -> None:
        before = self.engine.analyse(SCHOLAR_FEN, multipv=3, depth=16, movetime_ms=1000)
        board = chess.Board(SCHOLAR_FEN)
        board.push_uci("f3f7")
        after = self.engine.analyse(board.fen(), multipv=1, depth=16, movetime_ms=600)
        self.assertTrue(after.terminal)
        self.assertEqual(after.terminal_reason, "checkmate")
        g = classify_move(SCHOLAR_FEN, "f3f7", before, after)
        self.assertEqual(g.played_san, "Qxf7#")
        self.assertIn(g.key, ("best", "great", "brilliant"))
        self.assertGreaterEqual(g.accuracy, 95.0)

    def test_classify_blunder(self) -> None:
        # 1.e4 e5 2.Qh5 Nc6 3.Qxe5+?? (ферзь просто теряется) — на самом деле это шах,
        # поэтому берём 2...Nc6?? нет; используем 1.f3 e5 2.g4?? — чёрные уже лучше.
        fen = "rnbqkbnr/pppp1ppp/8/4p3/8/5P2/PPPPP1PP/RNBQKBNR w KQkq - 0 2"
        before = self.engine.analyse(fen, multipv=3, depth=14, movetime_ms=700)
        board = chess.Board(fen)
        board.push_uci("g2g4")
        after = self.engine.analyse(board.fen(), multipv=1, depth=14, movetime_ms=700)
        g = classify_move(fen, "g2g4", before, after)
        self.assertEqual(g.played_san, "g4")
        self.assertIn(g.key, ("blunder", "mistake"), f"drop={g.drop_pp}")
        self.assertGreater(g.drop_pp, 15.0)
        self.assertIsNotNone(g.best_san)


if __name__ == "__main__":
    unittest.main()
