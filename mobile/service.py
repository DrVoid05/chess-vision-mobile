"""Сервис мобильной версии: Stockfish, оценка ходов, подсказки, ходы бота.

Модуль не зависит от Qt. Доступ к движку потокобезопасен: у аналитического
и игрового процессов Stockfish свои блокировки, а пул пересоздаётся при сбое.
"""
from __future__ import annotations

import os
import threading
from datetime import date
from pathlib import Path
from typing import Any

import chess
import chess.pgn

from chess_vision.classifier import classify_move, format_eval_white, win_percent_white
from chess_vision.config import Config
from chess_vision.engine import EngineError, EnginePool, SearchResult
from chess_vision.openings import OpeningBook

# Лимиты, защищающие сервер от случайных перегрузок.
LIMITS = {
    "depth": (4, 22, 14),
    "movetime_ms": (80, 5000, 800),
    "multipv": (1, 5, 3),
    "skill_level": (0, 20, 10),
    "bot_movetime_ms": (50, 3000, 650),
    "bot_depth": (1, 20, None),
}


class BadRequest(ValueError):
    """Ошибка входных данных (HTTP 400)."""


class EngineUnavailable(RuntimeError):
    """Stockfish не запущен или не отвечает (HTTP 503)."""


# ====================================================================== утилиты
def _invalid_reason(board: chess.Board) -> str:
    status = board.status()
    if status & (chess.STATUS_NO_WHITE_KING | chess.STATUS_NO_BLACK_KING | chess.STATUS_TOO_MANY_KINGS):
        return "В позиции должен быть ровно один белый и один чёрный король"
    if status & chess.STATUS_PAWNS_ON_BACKRANK:
        return "Пешки не могут стоять на 1-й или 8-й горизонтали"
    if status & (chess.STATUS_TOO_MANY_WHITE_PAWNS | chess.STATUS_TOO_MANY_BLACK_PAWNS):
        return "Слишком много пешек"
    if status & (chess.STATUS_TOO_MANY_WHITE_PIECES | chess.STATUS_TOO_MANY_BLACK_PIECES):
        return "Слишком много фигур одного цвета"
    if status & chess.STATUS_OPPOSITE_CHECK:
        return "Соперник, который не ходит, не может быть под шахом"
    if status & (chess.STATUS_TOO_MANY_CHECKERS | chess.STATUS_IMPOSSIBLE_CHECK):
        return "Невозможная позиция: слишком много шахов"
    if status & chess.STATUS_BAD_CASTLING_RIGHTS:
        return "Некорректные права на рокировку"
    if status & chess.STATUS_INVALID_EP_SQUARE:
        return "Некорректное поле для взятия на проходе"
    return "Некорректная шахматная позиция"


def parse_board(fen: Any) -> chess.Board:
    """Разбирает и проверяет FEN; при ошибке бросает BadRequest с понятным текстом."""
    if not isinstance(fen, str) or not fen.strip():
        raise BadRequest("Не указан FEN позиции")
    text = " ".join(fen.strip().split())
    if len(text) > 256:
        raise BadRequest("Слишком длинная строка FEN")
    try:
        board = chess.Board(text)
    except ValueError as exc:
        raise BadRequest(f"Некорректный FEN: {exc}") from exc
    if not board.is_valid():
        raise BadRequest(_invalid_reason(board))
    return board


def resolve_move(board: chess.Board, move_uci: Any) -> chess.Move:
    """Находит легальный ход по UCI. Для хода пешкой без буквы превращения берёт ферзя."""
    if not isinstance(move_uci, str) or not move_uci.strip():
        raise BadRequest("Не указан ход")
    raw = move_uci.strip().lower()
    if len(raw) not in (4, 5):
        raise BadRequest("Ход должен быть записан в формате UCI (например, e2e4)")
    try:
        candidate = chess.Move.from_uci(raw) if len(raw) == 5 else None
        if candidate is not None and candidate in board.legal_moves:
            return candidate
    except ValueError:
        pass
    matches = [m for m in board.legal_moves if m.uci()[:4] == raw[:4]]
    if not matches:
        raise BadRequest("Ход нелегален в текущей позиции")
    # Превращение без указания фигуры: по умолчанию ферзь.
    for promo in (chess.QUEEN, chess.ROOK, chess.BISHOP, chess.KNIGHT):
        for m in matches:
            if m.promotion == promo:
                return m
    return matches[0]


def terminal_info(board: chess.Board) -> dict:
    """Результат партии для позиции (или over=False)."""
    over = board.is_game_over(claim_draw=False)
    if not over:
        return {"over": False, "reason": None, "winner": None, "text": "", "result": "*"}
    if board.is_checkmate():
        winner = "b" if board.turn == chess.WHITE else "w"
        who = "белые" if winner == "w" else "чёрные"
        return {
            "over": True,
            "reason": "checkmate",
            "winner": winner,
            "text": f"Мат — победили {who}",
            "result": "1-0" if winner == "w" else "0-1",
        }
    if board.is_stalemate():
        text, reason = "Пат — ничья", "stalemate"
    elif board.is_insufficient_material():
        text, reason = "Ничья — недостаточно материала", "insufficient"
    elif board.is_seventyfive_moves():
        text, reason = "Ничья по правилу 75 ходов", "seventyfive"
    elif board.is_fivefold_repetition():
        text, reason = "Ничья — пятикратное повторение", "fivefold"
    else:
        text, reason = "Ничья", "draw"
    return {"over": True, "reason": reason, "winner": None, "text": text, "result": "1/2-1/2"}


def pv_to_san(fen: str, pv: list[str], max_moves: int = 8) -> list[str]:
    board = chess.Board(fen)
    out: list[str] = []
    for uci in pv[:max_moves]:
        try:
            move = chess.Move.from_uci(uci)
            if move not in board.legal_moves:
                break
            out.append(board.san(move))
            board.push(move)
        except Exception:
            break
    return out


def search_to_hint(fen: str, res: SearchResult, opening: str | None = None) -> dict:
    """Превращает SearchResult в JSON для фронтенда (MultiPV + SAN-варианты)."""
    lines: list[dict] = []
    for i, line in enumerate(res.lines):
        pv_san = pv_to_san(fen, line.pv, 8)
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
        "fen": fen,
        "turn": res.turn,
        "best_uci": top["uci"] if top else None,
        "best_san": top["san"] if top else None,
        "lines": lines,
        "top_cp_white": top["cp_white"] if top else None,
        "top_mate_white": top["mate_white"] if top else None,
        "eval_text": top["eval_text"] if top else "—",
        "win_white": top["win_white"] if top else None,
        "depth": res.depth,
        "terminal": res.terminal,
        "terminal_reason": res.terminal_reason,
        "elapsed_ms": res.elapsed_ms,
        "engine_name": res.engine_name,
        "opening": opening,
    }


def _eval_after(board: chess.Board, res: SearchResult) -> dict:
    """Оценка позиции после хода для eval-бара (в перспективе белых)."""
    result = terminal_info(board)
    if result["over"]:
        if result["reason"] == "checkmate":
            white_wins = result["winner"] == "w"
            return {
                "eval_text": "#" if white_wins else "−#",
                "cp_white": 10000 if white_wins else -10000,
                "mate_white": 0 if white_wins else 0,
                "win_white": 100.0 if white_wins else 0.0,
            }
        return {"eval_text": "½–½", "cp_white": 0, "mate_white": None, "win_white": 50.0}
    top = res.lines[0] if res.lines else None
    if top is None:
        return {"eval_text": "0.00", "cp_white": 0, "mate_white": None, "win_white": 50.0}
    return {
        "eval_text": format_eval_white(top.cp_white, top.mate_white),
        "cp_white": top.cp_white,
        "mate_white": top.mate_white,
        "win_white": round(win_percent_white(top.cp_white, top.mate_white), 2),
    }


def clamp_int(data: dict, key: str, *, default: int | None = None) -> int | None:
    lo, hi, lim_default = LIMITS[key]
    raw = data.get(key)
    if raw is None:
        return lim_default if default is None else default
    try:
        value = int(round(float(raw)))
    except (TypeError, ValueError):
        raise BadRequest(f"Параметр {key} должен быть числом") from None
    return max(lo, min(hi, value))


# ====================================================================== сервис
class MobileEngineService:
    """Потокобезопасная обёртка над EnginePool для веб-API."""

    def __init__(
        self,
        engine_path: str | None = None,
        *,
        book: OpeningBook | None = None,
        analysis_threads: int | None = None,
        analysis_hash: int = 128,
    ):
        if engine_path is None:
            # Явный аргумент > переменная окружения STOCKFISH_PATH > путь из data/config.json.
            env_path = os.environ.get("STOCKFISH_PATH")
            if env_path and Path(env_path).is_file():
                engine_path = env_path
            else:
                try:
                    engine_path = Config().get("engine_path")
                except Exception:
                    engine_path = None
        self.engine_path = engine_path or os.environ.get("STOCKFISH_PATH") or None
        self.book = book or OpeningBook()
        env_threads = os.environ.get("MOBILE_THREADS")
        try:
            threads = int(env_threads) if env_threads else None
        except ValueError:
            threads = None
        self.analysis_threads = max(1, threads or analysis_threads or min(2, os.cpu_count() or 1))
        env_hash = os.environ.get("MOBILE_HASH")
        try:
            hash_mb = int(env_hash) if env_hash else None
        except ValueError:
            hash_mb = None
        self.analysis_hash = max(16, int(hash_mb or analysis_hash))
        self._lock = threading.RLock()
        self._pool: EnginePool | None = None
        self._name: str | None = None
        self._last_error: str | None = None

    # ------------------------------------------------------------------ пул движков
    def _pool_healthy(self, pool: EnginePool) -> bool:
        if pool.analysis is None or pool.player is None:
            return False
        return not pool.analysis.is_broken and not pool.player.is_broken

    def _get_pool_locked(self) -> EnginePool:
        if self._pool is not None:
            if self._pool_healthy(self._pool):
                return self._pool
            self._close_pool_locked(self._pool, abort=True)
        self._last_error = None
        try:
            pool = EnginePool(
                self.engine_path,
                analysis_threads=self.analysis_threads,
                analysis_hash=self.analysis_hash,
                player_hash=32,
                timeout=10.0,
            )
        except Exception as exc:
            self._last_error = str(exc)
            raise EngineUnavailable(str(exc)) from exc
        self._pool = pool
        name = pool.analysis.name if pool.analysis is not None else "Stockfish"
        self._name = name
        return pool

    def _close_pool_locked(self, pool: EnginePool, *, abort: bool = False) -> None:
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

    def _discard_pool(self, pool: EnginePool) -> None:
        with self._lock:
            self._close_pool_locked(pool, abort=True)

    def _run(self, fn):
        """Выполняет задачу на пуле; при сбое движка один раз пересоздаёт пул."""
        last_exc: Exception | None = None
        for attempt in range(2):
            with self._lock:
                pool = self._get_pool_locked()
            try:
                return fn(pool)
            except EngineError as exc:
                last_exc = exc
                self._discard_pool(pool)
                if attempt == 1:
                    break
        raise EngineUnavailable(f"Stockfish недоступен: {last_exc}")

    def status(self) -> dict:
        """Проверяет движок (при первом вызове запускает его) и возвращает статус."""
        with self._lock:
            try:
                pool = self._get_pool_locked()
            except EngineUnavailable as exc:
                return {"ready": False, "name": None, "error": str(exc)}
            return {"ready": True, "name": self._name or (pool.analysis.name if pool.analysis else "Stockfish"), "error": None}

    def warmup(self) -> None:
        try:
            self.status()
        except Exception:
            pass

    def close(self) -> None:
        with self._lock:
            pool = self._pool
            self._pool = None
            self._name = None
            if pool is not None:
                self._close_pool_locked(pool, abort=False)

    # ------------------------------------------------------------------ позиция
    def position(self, fen: Any) -> dict:
        board = parse_board(fen)
        return self.position_payload(board)

    def position_payload(self, board: chess.Board) -> dict:
        legal = []
        for move in board.legal_moves:
            legal.append(
                {
                    "uci": move.uci(),
                    "from": move.from_square,
                    "to": move.to_square,
                    "san": board.san(move),
                    "promotion": chess.piece_symbol(move.promotion) if move.promotion else None,
                }
            )
        return {
            "fen": board.fen(),
            "board_fen": board.board_fen(),
            "turn": "w" if board.turn == chess.WHITE else "b",
            "fullmove": board.fullmove_number,
            "check": board.is_check(),
            "king_square": board.king(board.turn),
            "legal": legal,
            "result": terminal_info(board),
            "opening": self.book.name_for(board),
        }

    def apply_move(self, fen: Any, move_uci: Any) -> dict:
        board = parse_board(fen)
        fen_before = board.fen()
        move = resolve_move(board, move_uci)
        san = board.san(move)
        board.push(move)
        return {
            "fen_before": fen_before,
            "move_uci": move.uci(),
            "move_san": san,
            "fen": board.fen(),
            "position": self.position_payload(board),
        }

    # ------------------------------------------------------------------ анализ
    def hint(self, fen: Any, *, multipv: int = 3, depth: int = 14, movetime_ms: int = 800) -> dict:
        board = parse_board(fen)
        canonical = board.fen()
        opening = self.book.name_for(board)

        def do(pool: EnginePool) -> SearchResult:
            assert pool.analysis is not None
            return pool.analysis.analyse(canonical, multipv=multipv, depth=depth, movetime_ms=movetime_ms)

        res = self._run(do)
        payload = search_to_hint(canonical, res, opening=opening)
        payload["result"] = terminal_info(board)
        payload["opening"] = opening
        return payload

    def grade_move(
        self,
        fen_before: Any,
        move_uci: Any,
        *,
        depth: int = 14,
        movetime_ms: int = 800,
        multipv: int = 3,
    ) -> dict:
        board = parse_board(fen_before)
        canonical_before = board.fen()
        move = resolve_move(board, move_uci)
        san = board.san(move)
        after_board = board.copy(stack=False)
        after_board.push(move)
        canonical_after = after_board.fen()
        book_moves = self.book.moves_for(board)
        book_name = self.book.name_after_move(board, move.uci()) if move.uci() in book_moves else None

        def do(pool: EnginePool) -> tuple[SearchResult, SearchResult]:
            assert pool.analysis is not None
            before = pool.analysis.analyse(
                canonical_before, multipv=max(2, multipv), depth=depth, movetime_ms=movetime_ms
            )
            after = pool.analysis.analyse(canonical_after, multipv=1, depth=depth, movetime_ms=movetime_ms)
            return before, after

        before_res, after_res = self._run(do)
        grade = classify_move(
            canonical_before,
            move.uci(),
            before_res,
            after_res,
            book_moves=book_moves,
            book_name=book_name,
        )
        eval_after = _eval_after(after_board, after_res)
        return {
            "fen_before": canonical_before,
            "fen_after": canonical_after,
            "move_uci": move.uci(),
            "move_san": san,
            "grade": grade.to_dict(),
            "best_uci": grade.best_uci,
            "best_san": grade.best_san,
            "eval_after": eval_after,
            "result": terminal_info(after_board),
            "opening": book_name or self.book.name_for(after_board),
            "before_depth": before_res.depth,
            "after_depth": after_res.depth,
            "elapsed_ms": before_res.elapsed_ms + after_res.elapsed_ms,
        }

    # ------------------------------------------------------------------ игра с ботом
    def bot_move(
        self,
        fen: Any,
        *,
        skill_level: int = 10,
        movetime_ms: int = 650,
        depth: int | None = None,
    ) -> dict:
        board = parse_board(fen)
        result_before = terminal_info(board)
        if result_before["over"]:
            raise BadRequest("Партия уже завершена")
        canonical = board.fen()
        skill = max(0, min(20, int(skill_level)))

        def do(pool: EnginePool):
            assert pool.player is not None
            return pool.player.choose_move(
                canonical, skill_level=skill, movetime_ms=movetime_ms, depth=depth
            )

        raw_uci, res = self._run(do)
        legal = list(board.legal_moves)
        move: chess.Move | None = None
        if raw_uci:
            try:
                candidate = chess.Move.from_uci(raw_uci)
                if candidate in legal:
                    move = candidate
            except ValueError:
                move = None
        if move is None and legal:
            # Аварийный запас: партия не должна вставать из-за пустого ответа движка.
            move = legal[0]
        if move is None:
            raise BadRequest("В позиции нет легальных ходов")
        san = board.san(move)
        after = board.copy(stack=False)
        after.push(move)
        eval_after = _eval_after(after, res)
        payload = self.position_payload(after)
        return {
            "fen_before": canonical,
            "fen_after": after.fen(),
            "move_uci": move.uci(),
            "move_san": san,
            "skill_level": skill,
            "depth": res.depth,
            "eval": eval_after,
            "result": payload["result"],
            "opening": payload["opening"],
            "position": payload,
        }

    # ------------------------------------------------------------------ PGN
    def build_pgn(self, start_fen: Any, moves: Any) -> str:
        start = parse_board(start_fen or chess.STARTING_FEN)
        if not isinstance(moves, list) or len(moves) > 1000:
            raise BadRequest("Список ходов должен быть массивом (не длиннее 1000 ходов)")
        game = chess.pgn.Game()
        game.headers["Event"] = "Chess Vision AI"
        game.headers["Site"] = "Mobile"
        game.headers["Date"] = date.today().strftime("%Y.%m.%d")
        game.headers["White"] = "Player"
        game.headers["Black"] = "Stockfish"
        if start.fen() != chess.STARTING_FEN:
            game.setup(start)
        node: chess.pgn.GameNode = game
        board = start.copy(stack=False)
        for raw in moves:
            move = resolve_move(board, raw)
            node = node.add_variation(move)
            board.push(move)
        game.headers["Result"] = terminal_info(board)["result"]
        return str(game)
