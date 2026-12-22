"""Тесты классификатора ходов (без движка — на синтетических результатах поиска)."""
from __future__ import annotations

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import chess

from chess_vision.classifier import (
    GRADE_ORDER,
    GRADES,
    MoveGrade,
    accuracy_from_drop,
    classify_move,
    format_eval_white,
    game_accuracy,
    grade_counts,
    is_sacrifice,
    see_capture,
    win_percent_white,
)
from chess_vision.engine import EngineLine, SearchResult

START = chess.STARTING_FEN


def make_result(fen: str, lines, *, terminal: bool = False, reason: str | None = None) -> SearchResult:
    board = chess.Board(fen)
    eng_lines = [
        EngineLine(multipv=i + 1, depth=18, cp_white=cp, mate_white=mate, pv=list(pv))
        for i, (cp, mate, pv) in enumerate(lines)
    ]
    best = eng_lines[0].pv[0] if eng_lines and eng_lines[0].pv else None
    return SearchResult(
        fen=fen,
        turn="w" if board.turn == chess.WHITE else "b",
        lines=eng_lines,
        best_move=best,
        depth=18,
        terminal=terminal,
        terminal_reason=reason,
    )


def fen_after(*moves: str) -> str:
    board = chess.Board()
    for uci in moves:
        board.push_uci(uci)
    return board.fen()


def cp_for_drop(win_before: float, target_drop: float) -> int:
    """Подбирает оценку после хода (в перспективе белых), дающую нужное падение win%."""
    for cp in range(0, -1200, -5):
        if win_before - win_percent_white(cp, None) >= target_drop:
            return cp
    return -1200


class TestClassifierUnits(unittest.TestCase):
    def test_win_percent(self) -> None:
        self.assertAlmostEqual(win_percent_white(0, None), 50.0, places=3)
        self.assertGreater(win_percent_white(300, None), win_percent_white(100, None))
        self.assertLess(win_percent_white(-300, None), 50.0)
        self.assertEqual(win_percent_white(0, 3), 100.0)
        self.assertEqual(win_percent_white(0, -3), 0.0)

    def test_accuracy_from_drop(self) -> None:
        self.assertGreater(accuracy_from_drop(0.0), 99.0)
        self.assertLessEqual(accuracy_from_drop(0.0), 100.0)
        self.assertGreater(accuracy_from_drop(5.0), accuracy_from_drop(20.0))
        self.assertLess(accuracy_from_drop(50.0), 30.0)

    def test_format_eval(self) -> None:
        self.assertEqual(format_eval_white(0, None), "0.00")
        self.assertEqual(format_eval_white(120, None), "+1.20")
        self.assertEqual(format_eval_white(-35, None), "−0.35")
        self.assertEqual(format_eval_white(None, 3), "M3")
        self.assertEqual(format_eval_white(None, -2), "−M2")

    def test_grades_table_complete(self) -> None:
        self.assertEqual(set(GRADE_ORDER), set(GRADES))
        for key in ("brilliant", "great", "best", "excellent", "good", "book", "forced", "inaccuracy", "mistake", "miss", "blunder"):
            self.assertIn(key, GRADES)
            self.assertTrue(GRADES[key].label_ru)

    def test_game_accuracy_and_counts(self) -> None:
        grades = [
            MoveGrade(**{**base_grade("book", 100.0, "white"), "details": {"mover": "white"}}),
            MoveGrade(**{**base_grade("blunder", 20.0, "black"), "details": {"mover": "black"}}),
            MoveGrade(**{**base_grade("best", 98.0, "white"), "details": {"mover": "white"}}),
        ]
        self.assertAlmostEqual(game_accuracy(grades, "w"), 99.0, places=1)
        self.assertAlmostEqual(game_accuracy(grades, "b"), 20.0, places=1)
        counts = grade_counts(grades, "w")
        self.assertEqual(counts["book"], 1)
        self.assertEqual(counts["best"], 1)
        self.assertEqual(counts["blunder"], 0)


def base_grade(key: str, accuracy: float, mover: str) -> dict:
    gi = GRADES[key]
    return {
        "key": key,
        "label_ru": gi.label_ru,
        "label_en": gi.label_en,
        "symbol": gi.symbol,
        "color": gi.color,
        "short": gi.short,
        "accuracy": accuracy,
        "drop_pp": 0.0,
        "cp_loss": 0,
        "win_before": 50.0,
        "win_after": 50.0,
        "eval_before_cp": 0,
        "eval_before_mate": None,
        "eval_after_cp": 0,
        "eval_after_mate": None,
        "played_uci": "e2e4",
        "played_san": "e4",
        "best_uci": "e2e4",
        "best_san": "e4",
    }


class TestClassifySynthetic(unittest.TestCase):
    def test_best_move(self) -> None:
        before = make_result(START, [(20, None, ["e2e4", "e7e5"]), (15, None, ["d2d4", "d7d5"])])
        after = make_result(fen_after("e2e4"), [(25, None, ["e7e5", "g1f3"])])
        g = classify_move(START, "e2e4", before, after)
        self.assertEqual(g.key, "best")
        self.assertEqual(g.played_san, "e4")
        self.assertEqual(g.best_san, "e4")
        self.assertGreater(g.accuracy, 95.0)
        self.assertFalse(g.is_book)
        self.assertTrue(g.explanation)

    def test_book_move(self) -> None:
        before = make_result(START, [(20, None, ["e2e4", "e7e5"]), (15, None, ["d2d4", "d7d5"])])
        after = make_result(fen_after("e2e4"), [(25, None, ["e7e5", "g1f3"])])
        g = classify_move(START, "e2e4", before, after, book_moves={"e2e4", "d2d4"}, book_name="King's Pawn Game")
        self.assertEqual(g.key, "book")
        self.assertTrue(g.is_book)
        self.assertIn("King's Pawn Game", g.explanation)

    def test_great_move(self) -> None:
        before = make_result(START, [(350, None, ["e2e4", "e7e5"]), (180, None, ["d2d4", "d7d5"])])
        after = make_result(fen_after("e2e4"), [(340, None, ["e7e5", "g1f3"])])
        g = classify_move(START, "e2e4", before, after)
        self.assertEqual(g.key, "great")
        self.assertGreaterEqual(g.gap_cp, 120.0)

    def test_drop_based_grades(self) -> None:
        win_before = win_percent_white(20, None)
        before = make_result(START, [(20, None, ["d2d4", "d7d5"]), (15, None, ["e2e4", "e7e5"])])
        cases = [(3.0, "excellent"), (7.0, "good"), (14.0, "inaccuracy"), (24.0, "mistake"), (36.0, "blunder")]
        for target_drop, expected in cases:
            with self.subTest(target=expected):
                cp = cp_for_drop(win_before, target_drop)
                after = make_result(fen_after("e2e4"), [(cp, None, ["e7e5", "g1f3"])])
                g = classify_move(START, "e2e4", before, after)
                self.assertEqual(g.key, expected, f"drop={g.drop_pp} win_after={g.win_after} cp={cp}")

    def test_miss(self) -> None:
        before = make_result(START, [(500, None, ["d2d4", "d7d5"]), (490, None, ["e2e4", "e7e5"])])
        after = make_result(fen_after("e2e4"), [(100, None, ["e7e5", "g1f3"])])
        g = classify_move(START, "e2e4", before, after)
        self.assertEqual(g.key, "miss")
        self.assertGreaterEqual(g.win_before, 78.0)
        self.assertGreaterEqual(g.win_after, 55.0)

    def test_missed_mate(self) -> None:
        before = make_result(START, [(None, 2, ["d2d4", "d7d5"]), (0, None, ["e2e4", "e7e5"])])
        after = make_result(fen_after("e2e4"), [(100, None, ["e7e5", "g1f3"])])
        g = classify_move(START, "e2e4", before, after)
        self.assertTrue(g.missed_mate)
        self.assertEqual(g.key, "miss")

    def test_forced_move(self) -> None:
        fen = "k7/8/8/8/8/8/1q6/K7 w - - 0 1"
        board = chess.Board(fen)
        self.assertEqual(board.legal_moves.count(), 1)
        uci = next(iter(board.legal_moves)).uci()
        before = make_result(fen, [(900, None, [uci])])
        after = make_result("k7/8/8/8/8/8/8/KQ6 b - - 0 1", [], terminal=True, reason="insufficient_material")
        g = classify_move(fen, uci, before, after)
        self.assertEqual(g.key, "forced")
        self.assertTrue(g.is_forced)

    def test_see_and_sacrifice(self) -> None:
        # Белый ферзь бьёт пешку b7, но её защищает ладья a8? Нет — смотрим простой размен.
        board = chess.Board("4k3/8/8/8/8/8/4r3/4Q2K w - - 0 1")
        # Ферзь e1 бьёт ладью e2, ладья защищена королём? нет. SEE >= 0.
        gain = see_capture(board, chess.Move.from_uci("e1e2"))
        self.assertGreater(gain, 0)
        # Жертва ферзя: Qe1-e8+ с королём на e7? Проверим на позиции из партии.
        board2 = chess.Board("4kb1r/p2n1ppp/4q3/4p1B1/4P3/1Q6/PPP2PPP/2KR4 w k - 0 16")
        sac, gain2 = is_sacrifice(board2, chess.Move.from_uci("b3b8"))
        self.assertTrue(sac)
        self.assertGreaterEqual(gain2, 1.5)


if __name__ == "__main__":
    unittest.main()
