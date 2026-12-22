"""Тесты устойчивости: таймауты движка, перезапуск пула, пропуск устаревших задач."""
from __future__ import annotations

import os
import sys
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import chess
from PySide6.QtWidgets import QApplication

from chess_vision import worker as worker_mod
from chess_vision.engine import EngineError, EngineLine, EngineNotFound, SearchResult, Stockfish, find_engine
from chess_vision.worker import AnalysisSettings, EngineWorker

START_FEN = chess.STARTING_FEN


def pump(app: QApplication, predicate, timeout: float = 6.0) -> bool:
    t0 = time.time()
    while time.time() - t0 < timeout:
        app.processEvents()
        if predicate():
            return True
        time.sleep(0.01)
    app.processEvents()
    return bool(predicate())


class _FakeEngine:
    def __init__(self, name: str, fail_times: int = 0):
        self.name = name
        self.fail_times = fail_times
        self.calls: list[tuple] = []

    def _maybe_fail(self) -> None:
        if self.fail_times > 0:
            self.fail_times -= 1
            raise EngineError("тестовый сбой движка")

    def analyse(self, fen: str, **kwargs) -> SearchResult:
        self._maybe_fail()
        self.calls.append(("analyse", fen, dict(kwargs)))
        line = EngineLine(multipv=1, depth=int(kwargs.get("depth") or 0), cp_white=20, pv=["e2e4", "e7e5"])
        return SearchResult(fen=fen, turn="w", lines=[line], best_move="e2e4", depth=line.depth, engine_name=self.name)

    def choose_move(self, fen: str, **kwargs):
        self._maybe_fail()
        self.calls.append(("choose", fen, dict(kwargs)))
        line = EngineLine(multipv=1, depth=int(kwargs.get("depth") or 0), cp_white=20, pv=["e2e4"])
        return "e2e4", SearchResult(fen=fen, turn="w", lines=[line], best_move="e2e4", depth=line.depth, engine_name=self.name)


class _FakePool:
    created = 0
    fail_init = 0
    fail_analysis = 0
    fail_bot = 0
    instances: list["_FakePool"] = []

    def __init__(self, *args, **kwargs):
        type(self).created += 1
        if type(self).fail_init > 0:
            type(self).fail_init -= 1
            raise EngineError("тестовый сбой запуска")
        hit_analysis = type(self).fail_analysis
        type(self).fail_analysis = 0
        hit_bot = type(self).fail_bot
        type(self).fail_bot = 0
        self.analysis = _FakeEngine("FakeFish", fail_times=hit_analysis)
        self.player = _FakeEngine("FakeFish Player", fail_times=hit_bot)
        self.aborted = False
        self.closed = False
        type(self).instances.append(self)

    def abort(self) -> None:
        self.aborted = True

    def close(self) -> None:
        self.closed = True


class TestWorkerResilience(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication(sys.argv[:1])

    def setUp(self) -> None:
        _FakePool.created = 0
        _FakePool.fail_init = 0
        _FakePool.fail_analysis = 0
        _FakePool.fail_bot = 0
        _FakePool.instances = []
        self._orig_pool = worker_mod.EnginePool
        worker_mod.EnginePool = _FakePool

    def tearDown(self) -> None:
        worker_mod.EnginePool = self._orig_pool

    def _make_worker(self):
        w = EngineWorker(AnalysisSettings(depth=8, movetime_ms=60, multipv=2))
        events = {"ready": [], "failed": [], "hints": [], "bots": [], "grades": []}
        w.ready.connect(lambda name: events["ready"].append(name))
        w.failed.connect(lambda payload: events["failed"].append(payload))
        w.hint_ready.connect(lambda payload: events["hints"].append(payload))
        w.bot_ready.connect(lambda payload: events["bots"].append(payload))
        w.grade_ready.connect(lambda payload: events["grades"].append(payload))
        w.start()
        return w, events

    def test_worker_recovers_after_engine_error(self) -> None:
        _FakePool.fail_bot = 1  # первый ход бота «зависает», пул пересоздаётся
        w, ev = self._make_worker()
        try:
            self.assertTrue(pump(self.app, lambda: len(ev["ready"]) >= 1), "движок не стартовал")
            w.submit({"kind": "bot_move", "id": 1, "fen": START_FEN, "skill_level": 10, "movetime_ms": 40, "tag": "practice"})
            self.assertTrue(pump(self.app, lambda: len(ev["bots"]) >= 1 or ev["failed"]), "нет ответа бота")
            self.assertEqual(len(ev["failed"]), 0, ev["failed"])
            self.assertEqual(ev["bots"][0]["move_uci"], "e2e4")
            self.assertEqual(ev["bots"][0]["id"], 1)
            self.assertEqual(_FakePool.created, 2, "пул движков должен быть пересоздан")
            self.assertGreaterEqual(len(ev["ready"]), 2, "после перезапуска движок должен снова сообщить о готовности")
            self.assertTrue(_FakePool.instances[0].aborted and _FakePool.instances[0].closed)
        finally:
            w.stop()

    def test_worker_recovers_after_init_failure(self) -> None:
        _FakePool.fail_init = 1
        w, ev = self._make_worker()
        try:
            self.assertTrue(pump(self.app, lambda: any(p.get("kind") == "init" for p in ev["failed"])), "нет сообщения о сбое запуска")
            w.submit({"kind": "hint", "id": 7, "gen": 1, "scope": "hint:screen", "epoch": 1, "fen": START_FEN, "tag": "screen"})
            self.assertTrue(pump(self.app, lambda: len(ev["hints"]) >= 1), "задача не выполнена после восстановления движка")
            self.assertEqual(ev["hints"][0]["id"], 7)
            self.assertEqual(ev["hints"][0]["best_uci"], "e2e4")
            self.assertEqual(_FakePool.created, 2)
            self.assertGreaterEqual(len(ev["ready"]), 1)
        finally:
            w.stop()

    def test_worker_skips_stale_tasks(self) -> None:
        w, ev = self._make_worker()
        try:
            self.assertTrue(pump(self.app, lambda: len(ev["ready"]) >= 1))
            fresh = {"kind": "hint", "id": 2, "gen": 2, "scope": "hint:screen", "epoch": 2, "fen": START_FEN, "tag": "screen"}
            stale = {"kind": "hint", "id": 1, "gen": 1, "scope": "hint:screen", "epoch": 1, "fen": START_FEN, "tag": "screen"}
            w.submit(fresh)
            w.submit(stale)
            self.assertTrue(pump(self.app, lambda: len(ev["hints"]) >= 1))
            self.assertEqual([h["id"] for h in ev["hints"]], [2], "устаревшая задача не должна выполняться")
        finally:
            w.stop()


class TestStockfishTimeouts(unittest.TestCase):
    def test_readline_timeout_kills_process(self) -> None:
        try:
            path = find_engine()
        except EngineNotFound as exc:
            self.skipTest(str(exc))
        sf = Stockfish(path, threads=1, hash_mb=16, timeout=2.0)
        try:
            # Опустошаем очередь вывода и ждём ответ, которого не будет.
            while not sf._lines.empty():
                sf._lines.get_nowait()
            t0 = time.monotonic()
            with self.assertRaises(EngineError):
                sf._readline(timeout=0.1)
            elapsed = time.monotonic() - t0
            self.assertLess(elapsed, 2.0, "таймаут не сработал вовремя")
            self.assertTrue(sf.is_broken)
            self.assertIsNotNone(sf._proc.poll(), "зависший процесс Stockfish должен быть завершён")
            with self.assertRaises(EngineError):
                sf.analyse(START_FEN, depth=8, movetime_ms=50)
        finally:
            sf.close()

    def test_init_failure_is_reported_quickly(self) -> None:
        with self.assertRaises(EngineError):
            Stockfish(ROOT / "engine" / "no-such-stockfish.exe")


if __name__ == "__main__":
    unittest.main()
