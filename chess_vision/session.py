"""Логика партии: синхронизация распознанной позиции с историей ходов."""
from __future__ import annotations

import time
from dataclasses import dataclass, field

import chess

START_FEN = chess.STARTING_FEN
START_PLACEMENT = chess.STARTING_BOARD_FEN


class InvalidPosition(ValueError):
    pass


def placement_to_grid(placement: str) -> list[list[str | None]]:
    rows = placement.split()[0].split("/")
    if len(rows) != 8:
        raise InvalidPosition("В расстановке должно быть 8 горизонталей")
    grid: list[list[str | None]] = []
    for row in rows:
        line: list[str | None] = []
        for ch in row:
            if ch.isdigit():
                n = int(ch)
                if n < 1 or n > 8:
                    raise InvalidPosition("Некорректная цифра в расстановке")
                line.extend([None] * n)
            elif ch in "KQRBNPkqrbnp":
                line.append(ch)
            else:
                raise InvalidPosition(f"Неизвестный символ: {ch!r}")
        if len(line) != 8:
            raise InvalidPosition("В горизонтали должно быть 8 полей")
        grid.append(line)
    return grid


def infer_castling_rights(placement: str) -> str:
    """Права на рокировку по расположению королей и ладей на начальных полях."""
    try:
        grid = placement_to_grid(placement)
    except InvalidPosition:
        return ""
    # grid[0] — 8-я горизонталь, grid[7] — 1-я.
    rights = ""
    if grid[7][4] == "K":
        if grid[7][7] == "R":
            rights += "K"
        if grid[7][0] == "R":
            rights += "Q"
    if grid[0][4] == "k":
        if grid[0][7] == "r":
            rights += "k"
        if grid[0][0] == "r":
            rights += "q"
    return rights


def board_from_placement(placement: str, turn: str = "w", *, validate: bool = True) -> chess.Board:
    """Собирает Board из одной расстановки. turn: 'w' | 'b'."""
    if turn not in ("w", "b"):
        raise InvalidPosition("Очередь хода должна быть 'w' или 'b'")
    rights = infer_castling_rights(placement) or "-"
    fen = f"{placement} {turn} {rights} - 0 1"
    try:
        board = chess.Board(fen)
    except ValueError as exc:
        raise InvalidPosition(str(exc)) from exc
    if validate:
        # Проверяем только базовые вещи, не зависящие от истории партии.
        grid = placement_to_grid(placement)
        flat = [ch for row in grid for ch in row if ch]
        if flat.count("K") != 1 or flat.count("k") != 1:
            raise InvalidPosition("На доске должен быть ровно один белый и один чёрный король")
        if any(ch in "Pp" for ch in grid[0] + grid[7] if ch):
            raise InvalidPosition("Пешки не могут стоять на 1-й или 8-й горизонтали")
        if sum(1 for ch in flat if ch.isupper()) > 16 or sum(1 for ch in flat if ch.islower()) > 16:
            raise InvalidPosition("Слишком много фигур одного цвета")
        if sum(1 for ch in flat if ch == "P") > 8 or sum(1 for ch in flat if ch == "p") > 8:
            raise InvalidPosition("Слишком много пешек")
    return board


def full_fen(placement: str, turn: str = "w") -> str:
    return board_from_placement(placement, turn).fen()


def infer_turn(prev_placement: str | None, new_placement: str) -> str | None:
    """Очередь хода по разнице расстановок: кто только что переместил фигуру.

    Возвращает 'w' | 'b' | None. Работает, если в разнице виден ход только одного цвета
    (обычный ход, взятие, рокировка, превращение); иначе None.
    """
    if not prev_placement:
        return None
    try:
        a = placement_to_grid(prev_placement)
        b = placement_to_grid(new_placement)
    except InvalidPosition:
        return None
    moved_colors: set[bool] = set()
    for r in range(8):
        for c in range(8):
            pa, pb = a[r][c], b[r][c]
            if pa == pb or pb is None:
                continue
            if pa is None or pa.swapcase() == pb or pa.lower() == pb.lower():
                # Клетка была пустой, занята соперником (взятие) или пешка превратилась.
                moved_colors.add(pb.isupper())
    if len(moved_colors) == 1:
        white_moved = next(iter(moved_colors))
        return "b" if white_moved else "w"
    return None


@dataclass
class MoveRecord:
    ply: int
    move_uci: str
    san: str
    color: str                    # 'w' | 'b' — кто сделал ход
    fen_before: str
    fen_after: str
    timestamp: float = field(default_factory=time.time)
    grade: object | None = None   # MoveGrade после анализа
    analyzed: bool = False
    analysis_error: str | None = None
    fuzzy: bool = False
    source: str = "screen"        # 'screen' | 'practice' | 'manual'

    def to_dict(self) -> dict:
        return {
            "ply": self.ply,
            "move_uci": self.move_uci,
            "san": self.san,
            "color": self.color,
            "fen_before": self.fen_before,
            "fen_after": self.fen_after,
            "grade": self.grade.to_dict() if hasattr(self.grade, "to_dict") else None,
            "analyzed": self.analyzed,
            "fuzzy": self.fuzzy,
            "source": self.source,
        }


@dataclass
class SyncResult:
    status: str                   # unchanged | moves | new_game | mismatch | resync
    moves: list[MoveRecord] = field(default_factory=list)
    message: str = ""
    fuzzy: bool = False


def _hamming(a: str, b: str) -> int:
    """Расстояние по числу различающихся полей между двумя расстановками."""
    ga, gb = placement_to_grid(a), placement_to_grid(b)
    return sum(1 for r in range(8) for c in range(8) if ga[r][c] != gb[r][c])


def _find_exact_sequence(board: chess.Board, target: str, max_plies: int = 3, max_nodes: int = 60000) -> list[chess.Move] | None:
    """Ищет кратчайшую последовательность легальных ходов (до max_plies), ведущую к target.

    Итеративное углубление: сначала проверяются все последовательности длины 1,
    затем 2 и т.д. — чтобы не выбрать более длинный путь-транспозицию.
    """
    if board.board_fen() == target:
        return []
    visited = 0

    def dfs(b: chess.Board, depth_left: int, path: list[chess.Move]) -> list[chess.Move] | None:
        nonlocal visited
        moves = list(b.legal_moves)
        # Сначала проверяем ходы, которые сразу дают нужную расстановку.
        for move in moves:
            b.push(move)
            if b.board_fen() == target:
                b.pop()
                return path + [move]
            b.pop()
        if depth_left <= 1:
            return None
        for move in moves:
            if visited > max_nodes:
                return None
            visited += 1
            b.push(move)
            res = dfs(b, depth_left - 1, path + [move])
            b.pop()
            if res is not None:
                return res
        return None

    for depth in range(1, max_plies + 1):
        res = dfs(board, depth, [])
        if res is not None:
            return res
    return None


def _best_fuzzy_move(board: chess.Board, target: str) -> tuple[chess.Move | None, int]:
    """Лучший одиночный ход по числу совпадающих полей (исправляет 1 ошибку распознавания)."""
    best_move, best_dist = None, 99
    for move in board.legal_moves:
        board.push(move)
        dist = _hamming(board.board_fen(), target)
        board.pop()
        if dist < best_dist:
            best_dist, best_move = dist, move
    return best_move, best_dist


class GameSession:
    """Состояние отслеживаемой партии."""

    def __init__(self, book=None):
        self.book = book
        self.board: chess.Board | None = None
        self.start_fen: str | None = None
        self.records: list[MoveRecord] = []
        self.theme_id: str | None = None
        self.orientation: str | None = None
        self.last_sync_message: str = ""

    # ------------------------------------------------------------------ базовое
    @property
    def current_fen(self) -> str:
        assert self.board is not None
        return self.board.fen()

    def reset(self, fen: str | None = None) -> None:
        """Начать новую партию с указанной позиции (по умолчанию — начальная)."""
        self.board = chess.Board(fen or START_FEN)
        self.start_fen = self.board.fen()
        self.records = []

    def reset_from_placement(self, placement: str, turn: str = "w") -> None:
        self.board = board_from_placement(placement, turn)
        self.start_fen = self.board.fen()
        self.records = []

    def make_move(self, move: chess.Move, *, source: str = "screen", fuzzy: bool = False) -> MoveRecord:
        assert self.board is not None
        if move not in self.board.legal_moves:
            raise ValueError(f"Нелегальный ход {move.uci()} в позиции {self.board.fen()}")
        fen_before = self.board.fen()
        san = self.board.san(move)
        color = "w" if self.board.turn == chess.WHITE else "b"
        self.board.push(move)
        rec = MoveRecord(
            ply=len(self.records) + 1,
            move_uci=move.uci(),
            san=san,
            color=color,
            fen_before=fen_before,
            fen_after=self.board.fen(),
            fuzzy=fuzzy,
            source=source,
        )
        self.records.append(rec)
        return rec

    def apply_uci(self, uci: str, *, source: str = "manual") -> MoveRecord:
        return self.make_move(chess.Move.from_uci(uci), source=source)

    # ------------------------------------------------------------------ синхронизация с экраном
    def sync_placement(self, placement: str, *, max_plies: int = 2, allow_fuzzy: bool = True) -> SyncResult:
        """Обновляет партию по распознанной расстановке (без очереди хода)."""
        if self.board is None:
            raise RuntimeError("Партия не инициализирована")
        current = self.board.board_fen()
        target = placement.split()[0]
        if target == current:
            self.last_sync_message = ""
            return SyncResult("unchanged")

        # Новая партия / сброс на начальную позицию.
        if target == START_PLACEMENT:
            return SyncResult("new_game", message="На экране начальная позиция — похоже, началась новая партия.")

        board = self.board.copy(stack=False)
        seq = _find_exact_sequence(board, target, max_plies=max_plies)
        if seq:
            recs = [self.make_move(m, source="screen") for m in seq]
            return SyncResult("moves", moves=recs, message=f"Распознано ходов: {len(recs)}")

        diff = _hamming(current, target)
        if allow_fuzzy and diff >= 2:
            move, dist = _best_fuzzy_move(board, target)
            if move is not None and dist <= 1:
                rec = self.make_move(move, source="screen", fuzzy=True)
                return SyncResult("moves", moves=[rec], fuzzy=True, message="Ход распознан с исправлением одной клетки.")

        return SyncResult("mismatch", message="Позиция на экране не совпадает с партией.")

    # ------------------------------------------------------------------ статистика
    def grades_for(self, color: str) -> list:
        want = "white" if color == "w" else "black"
        return [r.grade for r in self.records if r.grade is not None and getattr(r.grade, "details", {}).get("mover") == want]

    def accuracy_for(self, color: str) -> float:
        from .classifier import game_accuracy
        grades = [r.grade for r in self.records if r.grade is not None]
        return game_accuracy(grades, color)

    def last_record(self) -> MoveRecord | None:
        return self.records[-1] if self.records else None

    def pgn(self) -> str:
        if self.board is None:
            return ""
        game = chess.pgn.Game()
        if self.start_fen:
            try:
                game.setup(chess.Board(self.start_fen))
            except Exception:
                pass
        node = game
        for rec in self.records:
            try:
                node = node.add_variation(chess.Move.from_uci(rec.move_uci))
            except Exception:
                break
        return str(game)
