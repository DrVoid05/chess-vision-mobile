"""Фоновый поток движка: оценка ходов, подсказки и ходы бота.

Поток устойчив к сбоям Stockfish: при зависании или падении движка задача
завершается ошибкой, пул движков пересоздаётся, а задача один раз
повторяется автоматически. Любое ожидание движка ограничено таймаутами.
"""
from __future__ import annotations

import queue
import threading
import time
from dataclasses import asdict, dataclass
from typing import Any

import chess
from PySide6.QtCore import QObject, Signal

from .classifier import MoveGrade, classify_move, format_eval_white, win_percent_white
from .engine import EngineError, EnginePool, SearchResult
from .openings import OpeningBook


@dataclass
class AnalysisSettings:
    depth: int = 18
    movetime_ms: int = 1000
    multipv: int = 3
    skill_level: int = 10
    bot_movetime_ms: int = 700
    bot_depth: int | None = None
    engine_path: str | None = None
    analysis_threads: int = 2
    analysis_hash: int = 128

    def to_dict(self) -> dict:
        return asdict(self)


def pv_to_san(fen: str, pv: list[str], max_moves: int = 8) -> list[str]:
    board = chess.Board(fen)
    out: list[str] = []
    for uci in pv[:max_moves]:
        try:
            m = chess.Move.from_uci(uci)
            if m not in board.legal_moves:
                break
            out.append(board.san(m))
            board.push(m)
        except Exception:
            break
    return out


def search_to_hint(task: dict, res: SearchResult) -> dict:
    """Превращает SearchResult в словарь для UI (с SAN-вариантами)."""
    lines = []
    for i, line in enumerate(res.lines):
        pv_san = pv_to_san(res.fen, line.pv, 8)
        lines.append(
            {
                "multipv": i + 1,
                "uci": line.pv[0] if line.pv else None,
                "san": pv_san[0] if pv_san else None,
                "cp_white": line.cp_white,
                "mate_white": line.mate_white,
                "eval_text": format_eval_white(line.cp_white, line.mate_white),
                "pv_san": pv_san,
                "depth": line.depth,
                "win_white": round(win_percent_white(line.cp_white, line.mate_white), 2),
            }
        )
    top = lines[0] if lines else None
    return {
        "id": task.get("id"),
        "gen": task.get("gen"),
        "fen": res.fen,
        "turn": res.turn,
        "best_uci": top["uci"] if top else None,
        "best_san": top["san"] if top else None,
        "lines": lines,
        "top_cp_white": top["cp_white"] if top else None,
        "top_mate_white": top["mate_white"] if top else None,
        "eval_text": top["eval_text"] if top else ("#—" if res.terminal else "0.00"),
        "win_white": top["win_white"] if top else None,
        "depth": res.depth,
        "terminal": res.terminal,
        "terminal_reason": res.terminal_reason,
        "elapsed_ms": res.elapsed_ms,
        "engine_name": res.engine_name,
        "tag": task.get("tag"),
    }


class EngineWorker(QObject):
    """Работает в отдельном Python-потоке; общается с UI через сигналы Qt."""

    ready = Signal(str)          # имя движка
    failed = Signal(object)      # {"kind","id","message"}
    grade_ready = Signal(object)
    hint_ready = Signal(object)
    bot_ready = Signal(object)

    def __init__(self, settings: AnalysisSettings, parent: QObject | None = None):
        super().__init__(parent)
        self._settings = settings
        self._settings_lock = threading.Lock()
        self._q: "queue.Queue[dict]" = queue.Queue()
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, name="chess-engine-worker", daemon=True)
        self._started = False
        self._book: OpeningBook | None = None
        self._scope_lock = threading.Lock()
        self._latest_epoch: dict[str, int] = {}
        self._pool: EnginePool | None = None
        self._pool_lock = threading.Lock()
        self._last_init_error: str | None = None

    # ------------------------------------------------------------------ API из UI-потока
    def start(self) -> None:
        if not self._started:
            self._started = True
            self._thread.start()

    @property
    def is_alive(self) -> bool:
        """True, пока рабочий поток жив и не получил команду остановки."""
        return bool(self._started and self._thread.is_alive() and not self._stop.is_set())

    def submit(self, task: dict) -> None:
        scope = task.get("scope")
        epoch = task.get("epoch")
        if scope is not None and epoch is not None:
            with self._scope_lock:
                cur = self._latest_epoch.get(scope)
                if cur is None or epoch > cur:
                    self._latest_epoch[scope] = int(epoch)
        self._q.put(task)

    def _is_stale(self, task: dict) -> bool:
        """Задача устарела, если для её области уже отправлена более новая (или сброс)."""
        scope = task.get("scope")
        epoch = task.get("epoch")
        if scope is None or epoch is None:
            return False
        with self._scope_lock:
            latest = self._latest_epoch.get(scope)
        return latest is not None and int(epoch) < latest

    def update_settings(self, settings: AnalysisSettings) -> None:
        with self._settings_lock:
            self._settings = settings

    def get_settings(self) -> AnalysisSettings:
        with self._settings_lock:
            return self._settings

    def stop(self, timeout: float = 3.0) -> bool:
        """Останавливает поток. Возвращает True, если он завершился вовремя."""
        self._stop.set()
        self._q.put({"kind": "stop"})
        if not self._started:
            return True
        self._thread.join(timeout=max(0.1, float(timeout)))
        if self._thread.is_alive():
            # Поток застрял в ожидании движка — аварийно завершаем процессы Stockfish.
            with self._pool_lock:
                pool = self._pool
            if pool is not None:
                pool.abort()
            self._thread.join(timeout=1.5)
        return not self._thread.is_alive()

    @property
    def book(self) -> OpeningBook | None:
        return self._book

    # ------------------------------------------------------------------ рабочий поток
    @staticmethod
    def _failure(task: dict, message: str) -> dict:
        return {
            "kind": task.get("kind"),
            "id": task.get("id"),
            "message": message,
            "gen": task.get("gen"),
            "tag": task.get("tag"),
        }

    def _create_pool(self, *, announce: bool = True) -> EnginePool | None:
        s = self.get_settings()
        try:
            pool = EnginePool(
                s.engine_path,
                analysis_threads=max(1, s.analysis_threads),
                analysis_hash=max(16, s.analysis_hash),
                player_hash=32,
            )
        except Exception as exc:  # движок не найден / не запустился / завис на handshake
            self._last_init_error = str(exc)
            if announce and not self._stop.is_set():
                self.failed.emit({"kind": "init", "id": None, "message": self._last_init_error})
            return None
        self._last_init_error = None
        if self._stop.is_set():
            try:
                pool.close()
            except Exception:
                pass
            return None
        with self._pool_lock:
            self._pool = pool
        if announce:
            name = pool.analysis.name if pool.analysis is not None else "Stockfish"
            self.ready.emit(name)
        return pool

    def _close_pool(self, pool: EnginePool, *, abort: bool = False) -> None:
        with self._pool_lock:
            if self._pool is pool:
                self._pool = None
        if abort:
            try:
                pool.abort()
            except Exception:
                pass
        try:
            pool.close()
        except Exception:
            pass

    def _dispatch(self, kind: str, task: dict, pool: EnginePool, settings: AnalysisSettings) -> None:
        if kind == "grade":
            self._handle_grade(task, pool, self._book)
        elif kind == "hint":
            self._handle_hint(task, pool, settings)
        elif kind == "bot_move":
            self._handle_bot(task, pool, settings)

    def _run(self) -> None:
        try:
            self._book = OpeningBook()
        except Exception:
            self._book = None
        pool: EnginePool | None = None
        try:
            # Запускаем движок сразу, не дожидаясь первой задачи.
            pool = self._create_pool(announce=True)
            while not self._stop.is_set():
                try:
                    task = self._q.get(timeout=0.2)
                except queue.Empty:
                    continue
                kind = task.get("kind")
                if kind == "stop":
                    break
                if kind in ("grade", "hint", "bot_move") and self._is_stale(task):
                    continue
                if kind == "ping":
                    if pool is None:
                        pool = self._create_pool(announce=False)
                    if pool is not None and pool.analysis is not None:
                        self.ready.emit(pool.analysis.name)
                    elif pool is None:
                        self.failed.emit({"kind": "init", "id": None, "message": self._last_init_error or "Stockfish не запущен"})
                    continue
                if kind not in ("grade", "hint", "bot_move"):
                    continue
                if pool is None:
                    pool = self._create_pool(announce=True)
                if pool is None:
                    self.failed.emit(self._failure(task, self._last_init_error or "Stockfish не запущен"))
                    continue
                try:
                    self._dispatch(kind, task, pool, self.get_settings())
                except EngineError as exc:
                    # Движок завис или упал: пересоздаём пул и один раз повторяем задачу.
                    self._close_pool(pool, abort=True)
                    pool = None
                    if self._stop.is_set():
                        break
                    if task.get("_retried") or self._is_stale(task):
                        self.failed.emit(self._failure(task, str(exc)))
                        continue
                    task["_retried"] = True
                    pool = self._create_pool(announce=True)
                    if pool is None:
                        self.failed.emit(self._failure(task, str(exc)))
                        continue
                    try:
                        self._dispatch(kind, task, pool, self.get_settings())
                    except EngineError as exc2:
                        self._close_pool(pool, abort=True)
                        pool = None
                        self.failed.emit(self._failure(task, str(exc2)))
                    except Exception as exc2:
                        self.failed.emit(self._failure(task, str(exc2)))
                except Exception as exc:
                    self.failed.emit(self._failure(task, str(exc)))
        finally:
            with self._pool_lock:
                current = self._pool
                self._pool = None
            target = pool if pool is not None else current
            if target is not None:
                try:
                    target.close()
                except Exception:
                    pass

    def _handle_grade(self, task: dict, pool: EnginePool, book: OpeningBook | None) -> None:
        s = self.get_settings()
        fen_before = task["fen_before"]
        move_uci = task["move_uci"]
        board = chess.Board(fen_before)
        move = chess.Move.from_uci(move_uci)
        if move not in board.legal_moves:
            raise ValueError(f"Ход {move_uci} нелегален в позиции {fen_before}")
        assert pool.analysis is not None
        before = pool.analysis.analyse(fen_before, multipv=max(2, s.multipv), depth=s.depth, movetime_ms=s.movetime_ms)
        board.push(move)
        fen_after = board.fen()
        after = pool.analysis.analyse(fen_after, multipv=1, depth=s.depth, movetime_ms=s.movetime_ms)
        book_moves = book.moves_for(fen_before) if book else set()
        book_name = book.name_after_move(fen_before, move_uci) if (book and move_uci in book_moves) else None
        grade: MoveGrade = classify_move(fen_before, move_uci, before, after, book_moves=book_moves, book_name=book_name)
        self.grade_ready.emit(
            {
                "id": task.get("id"),
                "gen": task.get("gen"),
                "source": task.get("source", "screen"),
                "fen_before": fen_before,
                "fen_after": fen_after,
                "move_uci": move_uci,
                "grade": grade,
                "before_depth": before.depth,
                "after_depth": after.depth,
                "elapsed_ms": before.elapsed_ms + after.elapsed_ms,
                "tag": task.get("tag"),
            }
        )

    def _handle_hint(self, task: dict, pool: EnginePool, settings: AnalysisSettings) -> None:
        assert pool.analysis is not None
        res = pool.analysis.analyse(
            task["fen"],
            multipv=max(1, int(task.get("multipv", settings.multipv))),
            depth=int(task.get("depth", settings.depth)),
            movetime_ms=int(task.get("movetime_ms", settings.movetime_ms)),
        )
        self.hint_ready.emit(search_to_hint(task, res))

    def _handle_bot(self, task: dict, pool: EnginePool, settings: AnalysisSettings) -> None:
        fen = task["fen"]
        skill = int(task.get("skill_level", settings.skill_level))
        movetime = int(task.get("movetime_ms", settings.bot_movetime_ms))
        depth = task.get("depth", settings.bot_depth)
        assert pool.player is not None
        move_uci, res = pool.player.choose_move(fen, skill_level=skill, movetime_ms=movetime, depth=depth)
        board = chess.Board(fen)
        san = None
        if move_uci:
            try:
                san = board.san(chess.Move.from_uci(move_uci))
            except Exception:
                san = None
        hint = search_to_hint(task, res)
        self.bot_ready.emit(
            {
                "id": task.get("id"),
                "gen": task.get("gen"),
                "fen": fen,
                "move_uci": move_uci,
                "move_san": san,
                "skill_level": skill,
                "hint": hint,
                "depth": res.depth,
                "tag": task.get("tag"),
            }
        )
