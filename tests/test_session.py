"""Тесты логики партии: синхронизация распознанной позиции с историей ходов."""
from __future__ import annotations

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import chess

from chess_vision.session import (
    GameSession,
    InvalidPosition,
    START_PLACEMENT,
    _hamming,
    board_from_placement,
    infer_castling_rights,
    infer_turn as _infer_turn,
    placement_to_grid,
)


def placement_after(*moves: str) -> str:
    board = chess.Board()
    for uci in moves:
        board.push_uci(uci)
    return board.board_fen()


class TestSession(unittest.TestCase):
    def test_placement_to_grid(self) -> None:
        grid = placement_to_grid(START_PLACEMENT)
        self.assertEqual(len(grid), 8)
        self.assertEqual(grid[0][0], "r")
        self.assertEqual(grid[7][4], "K")
        with self.assertRaises(InvalidPosition):
            placement_to_grid("8/8/8/8/8/8/8")

    def test_castling_rights_inferred_from_placement(self) -> None:
        self.assertEqual(infer_castling_rights(START_PLACEMENT), "KQkq")
        # Убрали ладью h1 — теряется только K.
        self.assertEqual(infer_castling_rights("rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBN1"), "Qkq")
        # Король ушёл с e1 — нет прав у белых.
        self.assertEqual(infer_castling_rights("rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQ1BNR"), "kq")

    def test_board_from_placement_validates(self) -> None:
        board = board_from_placement(START_PLACEMENT, "w")
        self.assertEqual(board.fen(), chess.STARTING_FEN)
        with self.assertRaises(InvalidPosition):
            board_from_placement("8/8/8/8/8/8/8/8", "w")
        with self.assertRaises(InvalidPosition):
            board_from_placement(START_PLACEMENT, "x")

    def test_sync_single_moves(self) -> None:
        session = GameSession()
        session.reset()
        r = session.sync_placement(placement_after("e2e4"))
        self.assertEqual(r.status, "moves")
        self.assertEqual([m.san for m in r.moves], ["e4"])
        self.assertEqual(session.board.turn, chess.BLACK)
        r = session.sync_placement(placement_after("e2e4", "e7e5"))
        self.assertEqual([m.san for m in r.moves], ["e5"])
        # Та же позиция — unchanged.
        r = session.sync_placement(placement_after("e2e4", "e7e5"))
        self.assertEqual(r.status, "unchanged")

    def test_sync_two_plies_at_once(self) -> None:
        session = GameSession()
        session.reset()
        r = session.sync_placement(placement_after("e2e4", "e7e5"))
        self.assertEqual(r.status, "moves")
        self.assertEqual([m.san for m in r.moves], ["e4", "e5"])

    def test_castling_and_promotion_in_sequence(self) -> None:
        # Быстрая рокировка: e4 e5 Nf3 Nc6 Bc4 Bc5 O-O
        session = GameSession()
        session.reset()
        moves = ["e2e4", "e7e5", "g1f3", "b8c6", "f1c4", "f8c5", "e1g1"]
        for i in range(1, len(moves) + 1):
            session.sync_placement(placement_after(*moves[:i]))
        # Проверяем, что история собралась без ручных apply_uci.
        self.assertEqual([r.san for r in session.records], ["e4", "e5", "Nf3", "Nc6", "Bc4", "Bc5", "O-O"])

    def test_mid_drag_missing_piece_rejected(self) -> None:
        session = GameSession()
        session.reset()
        # «Перетаскивание» пешки e2: клетка e2 опустела, e4 ещё пуста.
        target = "rnbqkbnr/pppppppp/8/8/8/8/PPPP1PPP/RNBQKBNR"
        r = session.sync_placement(target)
        self.assertEqual(r.status, "mismatch")
        self.assertEqual(session.records, [])
        self.assertEqual(_hamming(START_PLACEMENT, target), 1)

    def test_fuzzy_correction_of_one_bad_square(self) -> None:
        session = GameSession()
        session.reset()
        # Сыграно 1.e4, но пешку на e4 распознали конём (одна ошибка в клетке).
        noisy = "rnbqkbnr/pppppppp/8/8/4N3/8/PPPP1PPP/RNBQKBNR"
        r = session.sync_placement(noisy)
        self.assertEqual(r.status, "moves")
        self.assertTrue(r.fuzzy)
        self.assertEqual(len(r.moves), 1)
        self.assertEqual(r.moves[0].move_uci, "e2e4")
        self.assertTrue(r.moves[0].fuzzy)
        self.assertEqual(session.board.board_fen(), placement_after("e2e4"))

    def test_new_game_detection(self) -> None:
        session = GameSession()
        session.reset()
        session.sync_placement(placement_after("e2e4", "e7e5"))
        r = session.sync_placement(START_PLACEMENT)
        self.assertEqual(r.status, "new_game")

    def test_mismatch(self) -> None:
        session = GameSession()
        session.reset()
        # Позиция после 1.e4 e5 2.Qh5 — три полухода, за один синк (max 2) не восстановить.
        r = session.sync_placement(placement_after("e2e4", "e7e5", "d1h5"), max_plies=2)
        self.assertEqual(r.status, "mismatch")
        self.assertEqual(session.records, [])

    def test_start_from_black_to_move(self) -> None:
        session = GameSession()
        session.reset_from_placement(START_PLACEMENT, "b")
        self.assertEqual(session.board.turn, chess.BLACK)
        after_black_e5 = "rnbqkbnr/pppp1ppp/8/4p3/8/8/PPPPPPPP/RNBQKBNR"
        r = session.sync_placement(after_black_e5)
        self.assertEqual(r.status, "moves")
        self.assertEqual([m.san for m in r.moves], ["e5"])
        self.assertEqual(r.moves[0].color, "b")
        self.assertEqual(r.moves[0].ply, 1)
        r = session.sync_placement(placement_after("e2e4", "e7e5"))
        self.assertEqual(r.status, "moves")
        self.assertEqual([m.san for m in r.moves], ["e4"])
        self.assertEqual(r.moves[0].color, "w")

    def test_reset_from_custom_fen(self) -> None:
        fen = "4k3/8/8/8/8/8/4P3/4K3 w - - 0 1"
        session = GameSession()
        session.reset(fen)
        self.assertEqual(session.board.fen(), fen)
        r = session.sync_placement(chess.Board(fen).board_fen())
        self.assertEqual(r.status, "unchanged")

    def test_infer_turn(self) -> None:
        start = START_PLACEMENT
        self.assertEqual(_infer_turn(start, placement_after("e2e4")), "b")
        self.assertEqual(_infer_turn(placement_after("e2e4"), placement_after("e2e4", "e7e5")), "w")
        self.assertEqual(_infer_turn(placement_after("e2e4", "e7e5", "g1f3"), placement_after("e2e4", "e7e5", "g1f3", "b8c6")), "w")
        # Два цвета двигались — очередь хода не определить.
        self.assertIsNone(_infer_turn(start, placement_after("e2e4", "e7e5")))
        self.assertIsNone(_infer_turn(None, start))


if __name__ == "__main__":
    unittest.main()
