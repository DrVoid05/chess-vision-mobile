"""Smoke-тесты GUI (offscreen): главное окно, анализ экрана, тренировка, оверлей, калибровка."""
from __future__ import annotations

import os
import sys
import tempfile
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import chess
import cv2
from PySide6.QtCore import QRectF
from PySide6.QtWidgets import QApplication

from chess_vision import ui_theme as T
from chess_vision.dialogs import CalibrationDialog
from chess_vision.app import MainWindow
from chess_vision.screen_capture import norm_from_pixels

SCREENS = ROOT / "data" / "test_screens"


def pump(app: QApplication, predicate, timeout: float = 25.0) -> bool:
    t0 = time.time()
    while time.time() - t0 < timeout:
        app.processEvents()
        if predicate():
            return True
        time.sleep(0.02)
    app.processEvents()
    return bool(predicate())


class TestUISmoke(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication(sys.argv[:1])
        T.choose_fonts()
        cls.app.setStyleSheet(T.STYLESHEET)
        # Отдельный временный конфиг, чтобы тесты не портили пользовательский data/config.json.
        cls._tmpdir = tempfile.TemporaryDirectory(prefix="chessvision_test_")
        cls._cfg_path = Path(cls._tmpdir.name) / "config.json"
        cls.win = MainWindow(config_path=cls._cfg_path)
        cls.win.resize(1600, 980)
        cls.win.show()
        pump(cls.app, lambda: cls.win.engine_ready, timeout=25.0)
        cls.frame = cv2.imread(str(SCREENS / "neo_initial.png"))
        assert cls.frame is not None

    @classmethod
    def tearDownClass(cls) -> None:
        try:
            cls.win.close()
            cls.app.processEvents()
        except Exception:
            pass
        try:
            cls._tmpdir.cleanup()
        except Exception:
            pass

    def test_01_engine_ready(self) -> None:
        self.assertTrue(self.win.engine_ready, self.win.pill_label.text())
        self.assertIn("готов", self.win.pill_label.text())

    def test_02_screen_calibration_moves_and_hints(self) -> None:
        win = self.win
        data = {
            "board": norm_from_pixels(640, 220, 640, 1920, 1080),
            "theme_id": "chesscom:neo",
            "orientation": "white",
            "turn": "w",
            "placement": chess.STARTING_BOARD_FEN,
            "fen": chess.STARTING_FEN,
        }
        win._apply_calibration(data, self.frame)
        self.assertEqual(win.session.board.fen(), chess.STARTING_FEN)
        self.assertEqual(win.screen_preview.board_px, (640, 220, 640))
        self.assertEqual(win.screen_board.board.board_fen(), chess.STARTING_BOARD_FEN)

        # Подсказка для начальной позиции.
        win.tracking = True
        win._request_screen_hint()
        self.assertTrue(pump(self.app, lambda: win._screen_hint is not None, 20.0), "подсказка не пришла")
        hint = win._screen_hint
        self.assertIn(hint["best_uci"], {m.uci() for m in chess.Board().legal_moves})
        self.assertNotEqual(win.screen_hint_move.text(), "—")
        self.assertIsNotNone(win.screen_board.hint_arrow)
        self.assertEqual(win.overlay.hint_move, (chess.Move.from_uci(hint["best_uci"]).from_square, chess.Move.from_uci(hint["best_uci"]).to_square))

        # Ход 1.e4 на экране: оценка хода + новая подсказка.
        after_e4 = "rnbqkbnr/pppppppp/8/8/4P3/8/PPPP1PPP/RNBQKBNR"
        win._handle_screen_placement(after_e4, 0.99)
        self.assertEqual([r.san for r in win.session.records], ["e4"])
        self.assertTrue(win.tracking)
        self.assertTrue(
            pump(
                self.app,
                lambda: win.session.records[0].grade is not None
                and win._screen_hint is not None
                and win._screen_hint.get("fen") == win.session.board.fen(),
                25.0,
            ),
            f"нет оценки/подсказки: grade={win.session.records[0].grade}, hint={bool(win._screen_hint)}",
        )
        rec = win.session.records[0]
        self.assertEqual(rec.grade.key, "book")
        self.assertEqual(win.screen_card.grade.key, "book")
        self.assertEqual(win.overlay.grade.key, "book")
        self.assertIn("Белые", win.screen_acc_label.text())
        self.assertIn("King's Pawn Game", rec.grade.explanation)
        self.assertEqual(win.screen_move_list.count(), 1)
        self.assertNotEqual(win.screen_hint_meta.text(), "")

        # Ход чёрных 1...e5.
        after_e5 = "rnbqkbnr/pppp1ppp/8/4p3/4P3/8/PPPP1PPP/RNBQKBNR"
        win._handle_screen_placement(after_e5, 0.98)
        self.assertEqual([r.san for r in win.session.records], ["e4", "e5"])
        self.assertTrue(
            pump(
                self.app,
                lambda: win.session.records[1].grade is not None
                and win._screen_hint is not None
                and win._screen_hint.get("fen") == win.session.board.fen(),
                25.0,
            )
        )
        self.assertEqual(win.session.records[1].color, "b")
        self.assertEqual(win.session.records[1].grade.key, "book")
        self.assertIn("Чёрные", win.screen_acc_label.text())

        # Возврат к начальной позиции = новая партия.
        win._handle_screen_placement(chess.STARTING_BOARD_FEN, 0.99)
        self.assertEqual(win.session.records, [])
        self.assertEqual(win.session.board.fen(), chess.STARTING_FEN)
        self.assertEqual(win.screen_move_list.count(), 0)

        # Несовпадение: позиция через 3 полухода — после двух проверок ресинхронизация.
        jump = "rnbqkbnr/pppp1ppp/8/4p3/8/7Q/PPPP1PPP/RNB1KBNR"  # 1.e4 e5 2.Qh5? ферзь h5
        jump = "rnbqkbnr/pppp1ppp/8/4p3/4P3/7Q/PPPP1PPP/RNB1KBN1"
        win._handle_screen_placement(jump, 0.98)
        self.assertNotEqual(win.session.board.board_fen(), jump)  # первое несовпадение — ждём
        win._handle_screen_placement(jump, 0.98)
        self.assertEqual(win.session.board.board_fen(), jump)
        self.assertEqual(win.session.board.turn, chess.WHITE)  # ход белых (после Qh5 ход чёрных? см. infer_turn)
        win.tracking = False
        win.overlay.hide()

    def test_03_practice_flow(self) -> None:
        win = self.win
        win._switch_page(1)
        win._new_practice_game("w")
        self.assertTrue(win.practice_started)
        self.assertTrue(win.practice_board.interactive, win.practice_status.text())
        win._on_practice_move("e2e4")
        self.assertEqual([r.san for r in win.practice.records], ["e4"])
        self.assertTrue(
            pump(
                self.app,
                lambda: len(win.practice.records) >= 2
                and win.practice.records[0].grade is not None
                and not win.practice_busy,
                30.0,
            ),
            f"бот не ответил или нет оценки: {[(r.san, bool(r.grade)) for r in win.practice.records]} busy={win.practice_busy}",
        )
        self.assertEqual(win.practice.records[1].color, "b")
        self.assertTrue(win.practice_board.interactive)
        self.assertIn("Вы:", win.practice_acc_label.text())
        self.assertIsNotNone(win.practice_card.grade)

        # Подсказка по кнопке.
        self.assertTrue(
            pump(self.app, lambda: win.practice_hint is not None and win.practice_hint.get("fen") == win.practice.board.fen(), 15.0)
        )
        win._on_practice_hint_clicked()
        self.app.processEvents()
        self.assertEqual(win.practice_hint_show_for, win.practice.board.fen())
        self.assertNotEqual(win.practice_hint_move.text(), "—")
        self.assertIsNotNone(win.practice_board.hint_arrow)

        # Партия за чёрных: бот-белые ходит первым.
        win._new_practice_game("b")
        self.assertEqual(win.practice_board.orientation, "black")
        self.assertTrue(
            pump(self.app, lambda: len(win.practice.records) >= 1 and not win.practice_busy, 20.0),
            "бот не сделал первый ход за белых",
        )
        self.assertEqual(win.practice.records[0].color, "w")
        self.assertTrue(win.practice_board.interactive)
        self.assertEqual(win.practice_turn_label.text(), "Ход чёрных")
        self.assertEqual(win.practice_move_list.count(), 1)

    def test_04_overlay_renders(self) -> None:
        win = self.win
        overlay = win.overlay
        overlay.configure(QRectF(0, 74, 400, 400), "white")
        overlay.resize(400, 474)
        if win.practice_hint:
            overlay.set_hint(win.practice_hint, win.practice_hint.get("fen"))
        graded = [r for r in win.practice.records if r.grade is not None]
        if graded:
            overlay.set_grade(graded[-1], graded[-1].grade, seconds=10.0)
        pm = overlay.grab()
        self.assertFalse(pm.isNull())
        self.assertGreater(pm.width(), 0)
        overlay.clear_hint()
        overlay.clear_grade()
        self.assertIsNone(overlay.hint_move)
        self.assertIsNone(overlay.grade)

    def test_06_screen_poll_end_to_end(self) -> None:
        """Полный цикл опроса экрана: снимок → фоновое распознавание → ходы и оценки."""
        import chess_vision.app as app_mod
        from tools.make_test_screenshots import make_page, place_board, render_board

        win = self.win
        win.tracking = False
        win._poll_active_job = None
        state = {"frame": None}
        orig_grab = app_mod.grab_screen_bgr
        app_mod.grab_screen_bgr = lambda monitor=0: state["frame"].copy() if state["frame"] is not None else None
        try:
            start_fen = chess.STARTING_FEN
            b = chess.Board()
            b.push_uci("e2e4")
            e4_fen = b.fen()
            e4_placement = b.board_fen()
            b.push_uci("e7e5")
            e5_fen = b.fen()
            e5_placement = b.board_fen()
            self.assertTrue(e5_fen)

            def make_frame(fen: str):
                page = make_page(1920, 1080)
                board = render_board(fen, "chesscom:neo", p=80)
                place_board(page, board, 640, 220)
                return page

            state["frame"] = make_frame(start_fen)
            win._apply_calibration(
                {
                    "board": norm_from_pixels(640, 220, 640, 1920, 1080),
                    "theme_id": "chesscom:neo",
                    "orientation": "white",
                    "turn": "w",
                    "placement": chess.STARTING_BOARD_FEN,
                    "fen": start_fen,
                },
                state["frame"],
            )
            win.tracking = True

            def poll_once() -> None:
                win._poll_screen()
                self.assertTrue(
                    pump(self.app, lambda: win._poll_active_job is None, 8.0),
                    "фоновое распознавание не вернуло результат",
                )

            for _ in range(2):
                poll_once()
            self.assertIn("под контролем", win.screen_status.text())

            # Ход белых 1.e4.
            state["frame"] = make_frame(e4_fen)
            for _ in range(2):
                poll_once()
            self.assertEqual([r.san for r in win.session.records], ["e4"])
            self.assertEqual(win.session.board.board_fen(), e4_placement)
            self.assertTrue(
                pump(
                    self.app,
                    lambda: win.session.records[0].grade is not None
                    and win._screen_hint is not None
                    and win._screen_hint.get("fen") == win.session.board.fen(),
                    25.0,
                ),
                f"нет оценки/подсказки после e4: grade={win.session.records[0].grade}",
            )
            self.assertEqual(win.session.records[0].grade.key, "book")

            # Ход чёрных 1...e5.
            state["frame"] = make_frame(e5_fen)
            for _ in range(2):
                poll_once()
            self.assertEqual([r.san for r in win.session.records], ["e4", "e5"])
            self.assertEqual(win.session.board.board_fen(), e5_placement)
            self.assertEqual(win.session.records[1].color, "b")

            # Автоопределение темы в фоновом потоке.
            win.cfg.set("theme_id", "auto")
            win._screen_hint = None
            state["frame"] = make_frame(e5_fen)
            poll_once()
            self.assertEqual(win.cfg.get("theme_id"), "chesscom:neo")
            self.assertEqual(win.cfg.get("orientation"), "white")
        finally:
            app_mod.grab_screen_bgr = orig_grab
            win.tracking = False
            win._poll_active_job = None
            win.cfg.set("theme_id", "chesscom:neo")
            win.overlay.hide()

    def test_07_terminal_helpers(self) -> None:
        from chess_vision.app import _count_kings, _terminal_eval, _terminal_result_text

        mate = chess.Board("r1bqkbnr/pppp1ppp/2n5/4p3/2B1P3/5Q2/PPPP1PPP/RNB1K1NR w KQkq - 4 4")
        mate.push_uci("f3f7")
        self.assertTrue(mate.is_checkmate())
        self.assertIn("Мат", _terminal_result_text(mate))
        self.assertEqual(_terminal_eval(mate), (100.0, "#0"))
        ev = chess.Board("7k/5Q2/6K1/8/8/8/8/8 b - - 0 1")
        self.assertTrue(ev.is_stalemate())
        self.assertIn("Пат", _terminal_result_text(ev))
        self.assertEqual(_terminal_eval(ev), (50.0, "½–½"))
        self.assertEqual(_count_kings(chess.STARTING_BOARD_FEN), (1, 1))
        self.assertEqual(_count_kings("8/8/8/8/8/8/8/8"), (0, 0))

    def test_08_bullet_mode(self) -> None:
        """Режим пуля: кнопка в шапке, эффективные настройки движка, таймер опроса, индикация."""
        from chess_vision.dialogs import SettingsDialog

        win = self.win
        try:
            win.btn_bullet.setChecked(True)
            self.app.processEvents()
            self.assertTrue(win.cfg.get("bullet_mode"))
            s = win._analysis_settings()
            self.assertEqual((s.depth, s.movetime_ms, s.multipv), (8, 60, 2))
            self.assertEqual((s.bot_movetime_ms, s.bot_depth, s.skill_level), (40, 6, 10))
            self.assertEqual(win._effective_poll_interval(), 180)
            self.assertEqual(win.poll_timer.interval(), 180)
            self.assertIn("пуля", win.pill_label.text())
            self.assertIn("пуля", win.practice_skill_label.text())
            self.assertTrue(win.mini_panel.bullet)
            # Пользовательские настройки не портятся режимом пуля.
            self.assertEqual(int(win.cfg.get("analysis.depth")), 18)
            self.assertEqual(int(win.cfg.get("play.bot_movetime_ms")), 700)

            # Диалог настроек показывает и сохраняет флажок «пуля».
            dlg = SettingsDialog(win.cfg, parent=None)
            try:
                self.assertTrue(dlg.chk_bullet.isChecked())
                self.assertTrue(dlg.values()["bullet_mode"])
                dlg.chk_bullet.setChecked(False)
                self.assertFalse(dlg.values()["bullet_mode"])
            finally:
                dlg.reject()
                dlg.deleteLater()
                self.app.processEvents()
        finally:
            win.btn_bullet.setChecked(False)
            self.app.processEvents()
        s = win._analysis_settings()
        self.assertEqual((s.depth, s.movetime_ms, s.multipv), (18, 1000, 3))
        self.assertEqual((s.bot_movetime_ms, s.bot_depth), (700, None))
        self.assertEqual(win._effective_poll_interval(), 650)
        self.assertEqual(win.poll_timer.interval(), 650)
        self.assertIn("готов", win.pill_label.text())
        self.assertNotIn("пуля", win.pill_label.text())
        self.assertFalse(win.mini_panel.bullet)

    def test_09_watchdog_recovers_stalled_tasks(self) -> None:
        """Сторожевой таймер: зависший опрос сбрасывается, зависшая задача перезапускает движок."""
        win = self.win
        # 1) Зависший опрос экрана: по таймауту сбрасывается, следующие кадры снова обрабатываются.
        win.tracking = True
        win._poll_active_job = 424242
        win._poll_job_started = time.monotonic() - 30.0
        win._poll_timeouts = 0
        try:
            win._on_watchdog()
            self.assertIsNone(win._poll_active_job)
            self.assertEqual(win._poll_timeouts, 1)
            self.assertIn("затянулось", win.screen_status.text())
        finally:
            win.tracking = False
            win._poll_active_job = None
            win._poll_job_started = 0.0

        # 2) Зависшая задача движка: билет завершается ошибкой, движок перезапускается и снова готов.
        old_worker = win.worker
        self.assertIsNotNone(old_worker)
        tid = next(win._task_ids)
        win._hint_tickets[tid] = ("screen", chess.STARTING_FEN, False)
        win._ticket_times[tid] = time.monotonic() - 1000.0
        win._on_watchdog()
        self.assertNotIn(tid, win._hint_tickets)
        self.assertNotEqual(win.worker, old_worker, "движок должен быть перезапущен")
        self.assertTrue(pump(self.app, lambda: win.engine_ready, 25.0), "движок не восстановился после перезапуска")
        self.assertIn("готов", win.pill_label.text())
        self.assertTrue(win.worker is not None and win.worker.is_alive)

    def test_05_calibration_dialog_autodetect(self) -> None:
        frame = cv2.imread(str(SCREENS / "cburnett_mid_flipped.png"))
        self.assertIsNotNone(frame)
        dlg = CalibrationDialog(frame, self.win.recognizer, existing=None, parent=None)
        dlg.show()
        ok = pump(self.app, lambda: dlg._placement is not None and dlg.btn_save.isEnabled(), 25.0)
        try:
            self.assertTrue(ok, f"калибровка не распознала позицию: {dlg.status_label.text()}")
            self.assertEqual(dlg.theme_combo.currentData(), "lichess:cburnett")
            self.assertTrue(dlg.btn_black_bottom.isChecked(), "доска перевёрнута — чёрные должны быть снизу")
            self.assertIsNotNone(dlg._board)
            truth = {}
            for line in (SCREENS / "cburnett_mid_flipped.txt").read_text(encoding="utf-8").splitlines():
                if "=" in line:
                    k, v = line.split("=", 1)
                    truth[k.strip()] = v.strip()
            self.assertEqual(dlg._board.board_fen(), truth["fen"].split()[0])
            self.assertEqual(dlg.selector.sel[2], int(truth["size"]))
        finally:
            dlg.reject()
            dlg.deleteLater()
            self.app.processEvents()


if __name__ == "__main__":
    unittest.main()
