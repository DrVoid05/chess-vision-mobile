"""Классификация шахматных ходов в стиле Chess.com / Lichess.

Основа:
  * вин-проценты и пороги Lichess (inaccuracy 10%, mistake 20%, blunder 30%);
  * формула точности Lichess (AccuracyPercent);
  * эвристики Chess.com для Brilliant / Great / Miss / Book / Forced.

Все эвристики прозрачны и настраиваемы — см. константы ниже.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any

import chess

from .engine import EngineLine, SearchResult, MATE_CP

# ------------------------------------------------------------------ константы
INACCURACY_DROP = 10.0   # падение вин-процента, п.п.
MISTAKE_DROP = 20.0
BLUNDER_DROP = 30.0
GOOD_DROP = 5.0          # до 5 п.п. — Good, до 10 — Inaccuracy (у нас: Good/Inaccuracy)

BRILLIANT_MIN_WIN_AFTER = 55.0
BRILLIANT_MAX_WIN_BEFORE = 92.0
BRILLIANT_MIN_GAP_CP = 40.0
BRILLIANT_SACRIFICE_MIN = 1.5   # в пешках (150 cp)

GREAT_MIN_GAP_CP = 120.0
GREAT_MAX_WIN_BEFORE = 95.0

PIECE_VALUES = {chess.PAWN: 1.0, chess.KNIGHT: 3.0, chess.BISHOP: 3.0, chess.ROOK: 5.0, chess.QUEEN: 9.0, chess.KING: 0.0}


@dataclass(frozen=True)
class GradeInfo:
    key: str
    label_ru: str
    label_en: str
    symbol: str
    color: str
    short: str


GRADES: dict[str, GradeInfo] = {
    "brilliant": GradeInfo("brilliant", "Бриллиантовый ход", "Brilliant", "!!", "#1aa3b8", "Жертва, которая работает!"),
    "great": GradeInfo("great", "Отличный ход", "Great", "!", "#3d86c6", "Единственный сильный ход в позиции."),
    "best": GradeInfo("best", "Лучший ход", "Best", "★", "#3a9d5d", "Так играет движок."),
    "excellent": GradeInfo("excellent", "Превосходный ход", "Excellent", "✓", "#5aa469", "Почти лучший ход."),
    "good": GradeInfo("good", "Хороший ход", "Good", "✓", "#8aa85a", "Неплохой ход, но не оптимальный."),
    "book": GradeInfo("book", "Теория", "Book", "♟", "#b08d57", "Известный дебютный ход."),
    "forced": GradeInfo("forced", "Вынужденный ход", "Forced", "→", "#8c9199", "Другого легального хода не было."),
    "inaccuracy": GradeInfo("inaccuracy", "Неточность", "Inaccuracy", "?!", "#e2a53b", "Позиция стала хуже."),
    "mistake": GradeInfo("mistake", "Ошибка", "Mistake", "?", "#e27a3f", "Серьёзная уступка."),
    "miss": GradeInfo("miss", "Упущенная победа", "Miss", "×", "#d0655a", "Можно было выиграть или форсировать мат."),
    "blunder": GradeInfo("blunder", "Зевок", "Blunder", "??", "#d64545", "Крупная потеря темпа/материала/позиции."),
}

# Порядок для легенды в интерфейсе.
GRADE_ORDER = ["brilliant", "great", "best", "excellent", "good", "book", "forced", "inaccuracy", "mistake", "miss", "blunder"]


def win_percent_white(cp: int | None, mate: int | None) -> float:
    """Вин-процент белых (0..100). Формула Lichess."""
    if mate is not None:
        return 100.0 if mate > 0 else 0.0
    c = max(-1000, min(1000, int(cp or 0)))
    return 50.0 + 50.0 * (2.0 / (1.0 + math.exp(-0.00368208 * c)) - 1.0)


def win_percent_for_color(cp_white: int | None, mate_white: int | None, color: bool) -> float:
    """Вин-процент стороны color (True — белые, False — чёрные)."""
    w = win_percent_white(cp_white, mate_white)
    return w if color == chess.WHITE else 100.0 - w


def accuracy_from_drop(drop_pp: float) -> float:
    """Точность хода (0..100) по падению вин-процента. Формула Lichess."""
    drop = max(0.0, float(drop_pp))
    if drop <= 0:
        return 100.0
    raw = 103.1668100711649 * math.exp(-0.04354415386753951 * drop) - 3.166924740191411
    return float(max(0.0, min(100.0, raw + 1.0)))


def format_eval_white(cp_white: int | None, mate_white: int | None) -> str:
    """Текст оценки для UI: +1.20, −0.35, M3, −M2, 0.00."""
    if mate_white is not None:
        if mate_white == 0:
            return "M0"
        return f"{'M' if mate_white > 0 else '−M'}{abs(mate_white)}"
    cp = int(cp_white or 0)
    if cp == 0:
        return "0.00"
    sign = "+" if cp > 0 else "−"
    return f"{sign}{abs(cp) / 100.0:.2f}"


def format_eval_short(cp_white: int | None, mate_white: int | None) -> str:
    """Короткая оценка для бара: +1.2 / M3."""
    if mate_white is not None:
        return ("M" if mate_white > 0 else "−M") + str(abs(mate_white))
    v = (cp_white or 0) / 100.0
    return f"{v:+.1f}" if abs(v) >= 0.05 else "0.0"


def line_cp_for_mover(line: EngineLine, color: bool) -> float:
    """Оценка линии в сантипешках с точки зрения color. Мат → ±(MATE_CP)."""
    sign = 1 if color == chess.WHITE else -1
    cp = line.cp_or_mate_cp() * sign
    return float(max(-MATE_CP, min(MATE_CP, cp)))


def line_win_for_mover(line: EngineLine, color: bool) -> float:
    return win_percent_for_color(line.cp_white, line.mate_white, color)


# ------------------------------------------------------------------ SEE / жертва
def see_capture(board: chess.Board, move: chess.Move, depth: int = 8) -> float:
    """Статическая оценка размена при взятии move (в пешках, с точки зрения того, кто бьёт).

    Учитывает только цепочку взятий на одном поле. Для эвристики жертвы этого достаточно.
    """
    if depth <= 0 or not board.is_capture(move):
        return 0.0
    captured = board.piece_at(move.to_square)
    victim = PIECE_VALUES[captured.piece_type] if captured else 1.0  # взятие на проходе
    board.push(move)
    best_reply = 0.0
    target = move.to_square
    for reply in board.legal_moves:
        if reply.to_square == target and board.is_capture(reply):
            g = see_capture(board, reply, depth - 1)
            if g > best_reply:
                best_reply = g
    board.pop()
    return victim - best_reply


def opponent_capture_gain_on_square(board_after: chess.Board, square: chess.Square) -> float:
    """Максимальный материальный выигрыш соперника взятием на данном поле."""
    best = 0.0
    for move in board_after.legal_moves:
        if move.to_square == square and board_after.is_capture(move):
            g = see_capture(board_after, move)
            if g > best:
                best = g
    return best


def is_sacrifice(board_before: chess.Board, move: chess.Move) -> tuple[bool, float]:
    """Жертва ли это: соперник может взять фигуру/пешку на поле хода с выгодой ≥ 1.5 пешки."""
    board_after = board_before.copy(stack=False)
    try:
        board_after.push(move)
    except Exception:
        return False, 0.0
    gain = opponent_capture_gain_on_square(board_after, move.to_square)
    return gain >= BRILLIANT_SACRIFICE_MIN, float(gain)


# ------------------------------------------------------------------ результат
@dataclass
class MoveGrade:
    key: str
    label_ru: str
    label_en: str
    symbol: str
    color: str
    short: str
    accuracy: float
    drop_pp: float
    cp_loss: int
    win_before: float
    win_after: float
    eval_before_cp: int | None
    eval_before_mate: int | None
    eval_after_cp: int | None
    eval_after_mate: int | None
    played_uci: str
    played_san: str
    best_uci: str | None
    best_san: str | None
    best_pv_san: list[str] = field(default_factory=list)
    after_reply_pv_san: list[str] = field(default_factory=list)
    second_best_uci: str | None = None
    second_best_eval_cp: int | None = None
    gap_cp: float = 0.0
    is_sacrifice: bool = False
    sacrifice_gain: float = 0.0
    is_book: bool = False
    is_forced: bool = False
    missed_mate: bool = False
    explanation: str = ""
    details: dict[str, Any] = field(default_factory=dict)

    @property
    def info(self) -> GradeInfo:
        return GRADES[self.key]

    def to_dict(self) -> dict:
        return {
            "key": self.key,
            "label_ru": self.label_ru,
            "label_en": self.label_en,
            "symbol": self.symbol,
            "color": self.color,
            "accuracy": self.accuracy,
            "drop_pp": self.drop_pp,
            "cp_loss": self.cp_loss,
            "win_before": self.win_before,
            "win_after": self.win_after,
            "eval_before_cp": self.eval_before_cp,
            "eval_before_mate": self.eval_before_mate,
            "eval_after_cp": self.eval_after_cp,
            "eval_after_mate": self.eval_after_mate,
            "played_uci": self.played_uci,
            "played_san": self.played_san,
            "best_uci": self.best_uci,
            "best_san": self.best_san,
            "best_pv_san": self.best_pv_san,
            "after_reply_pv_san": self.after_reply_pv_san,
            "second_best_uci": self.second_best_uci,
            "second_best_eval_cp": self.second_best_eval_cp,
            "gap_cp": self.gap_cp,
            "is_sacrifice": self.is_sacrifice,
            "sacrifice_gain": self.sacrifice_gain,
            "is_book": self.is_book,
            "is_forced": self.is_forced,
            "missed_mate": self.missed_mate,
            "explanation": self.explanation,
        }


def _pv_to_san(fen: str, pv: list[str], max_moves: int = 6) -> list[str]:
    """Переводит UCI-вариант в SAN (для показа пользователю)."""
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


def _terminal_after_eval(after: SearchResult, mover_color: bool) -> tuple[int | None, int | None, float, int]:
    """Оценка после хода для терминальной позиции (checkmate/stalemate/draw).

    Возвращает (cp_white, mate_white, win_after_mover, eval_mover_cp).
    """
    sign_white = 1 if mover_color == chess.WHITE else -1
    if after.terminal_reason == "checkmate":
        cp_white = sign_white * MATE_CP
        # Мат: для стороны, поставившей мат, это мат в 0 (win=100).
        return cp_white, 0, 100.0, float(MATE_CP)
    # Пат / ничья.
    return 0, None, 50.0, 0.0


def classify_move(
    fen_before: str,
    move_uci: str,
    before: SearchResult,
    after: SearchResult,
    *,
    book_moves: set[str] | None = None,
    book_name: str | None = None,
) -> MoveGrade:
    """Главная функция: классифицирует сыгранный ход.

    before — результат анализа позиции до хода (MultiPV >= 2 желательно);
    after  — результат анализа позиции после хода (MultiPV >= 1).
    """
    board_before = chess.Board(fen_before)
    mover = board_before.turn
    mover_white = mover == chess.WHITE
    move = chess.Move.from_uci(move_uci)
    if move not in board_before.legal_moves:
        raise ValueError(f"Ход {move_uci} нелегален в позиции {fen_before}")
    played_san = board_before.san(move)
    fen_after = board_before.fen()
    b2 = board_before.copy(stack=False)
    b2.push(move)
    fen_after = b2.fen()

    if not before.lines:
        raise ValueError("Нет результатов анализа позиции до хода")
    top = before.lines[0]
    best_uci = before.best_move or (top.pv[0] if top.pv else None)
    if best_uci:
        try:
            best_san = board_before.san(chess.Move.from_uci(best_uci))
        except Exception:
            best_san = best_uci
    else:
        best_san = None
    best_pv_san = _pv_to_san(fen_before, top.pv if top.pv else ([best_uci] if best_uci else []))

    # Оценки до хода (в перспективе белых и в перспективе ходящего).
    sign = 1 if mover_white else -1
    eval_before_cp = top.cp_white
    eval_before_mate = top.mate_white
    win_before = line_win_for_mover(top, mover)
    top_mover_cp = line_cp_for_mover(top, mover)
    top_mover_mate = top.mate_white * sign if top.mate_white is not None else None

    # Оценка после хода.
    if after.terminal:
        eval_after_white_cp, eval_after_white_mate, win_after, eval_after_mover_cp = _terminal_after_eval(after, mover_white)
        after_mover_mate: int | None = 0 if after.terminal_reason == "checkmate" else None
    elif after.lines:
        atop = after.lines[0]
        eval_after_white_cp = atop.cp_white
        eval_after_white_mate = atop.mate_white
        win_after = win_percent_for_color(atop.cp_white, atop.mate_white, mover)
        eval_after_mover_cp = line_cp_for_mover(atop, mover)
        after_mover_mate = atop.mate_white * sign if atop.mate_white is not None else None
        eval_after_white_cp = atop.cp_white
        eval_after_white_mate = atop.mate_white
    else:
        # Нет оценки (не должно случаться для нетерминальной позиции).
        eval_after_white_cp, eval_after_white_mate = 0, None
        win_after, eval_after_mover_cp, after_mover_mate = 50.0, 0.0, None

    drop_pp = max(0.0, win_before - win_after)
    accuracy = accuracy_from_drop(drop_pp)
    cp_loss = int(round(max(0.0, min(1000.0, top_mover_cp - eval_after_mover_cp)))) if not after.terminal else (0 if win_after >= win_before else int(round(max(0.0, min(1000.0, top_mover_cp - eval_after_mover_cp)))))

    # Второй по силе ход и разрыв с лучшим (в сантипешках, перспектива ходящего).
    second_uci = None
    second_eval_cp = None
    gap_cp = 0.0
    if len(before.lines) >= 2:
        second = before.lines[1]
        second_uci = second.pv[0] if second.pv else None
        second_mover_cp = line_cp_for_mover(second, mover)
        second_eval_cp = int(round(max(-1000, min(1000, second_mover_cp))))
        gap_cp = max(0.0, min(2000.0, top_mover_cp - second_mover_cp))

    forced = board_before.legal_moves.count() == 1
    played_is_best = bool(best_uci and move.uci() == best_uci)
    is_book_move = bool(book_moves and move.uci() in book_moves)

    sacrifice, sac_gain = (False, 0.0)
    if played_is_best and not forced:
        sacrifice, sac_gain = is_sacrifice(board_before, move)

    missed_mate = False
    if not played_is_best and top_mover_mate is not None and top_mover_mate > 0:
        # Был форсированный мат за ходящего — остался ли он после хода?
        keeps_mate = (not after.terminal and after_mover_mate is not None and after_mover_mate > 0
                      and (after_mover_mate <= top_mover_mate or win_after >= 99.0))
        if not keeps_mate and win_after >= 55.0:
            missed_mate = True

    # ------------------------------------------------------------------ выбор ярлыка
    if forced:
        key = "forced"
    elif is_book_move and drop_pp < INACCURACY_DROP and not missed_mate:
        key = "book"
    elif played_is_best:
        # Форсированный мат — не «Great»: либо Brilliant (если есть жертва), либо Best.
        is_brilliant = (
            sacrifice
            and win_after >= BRILLIANT_MIN_WIN_AFTER
            and (win_before <= BRILLIANT_MAX_WIN_BEFORE or (top_mover_mate is not None and top_mover_mate > 0))
            and (gap_cp >= BRILLIANT_MIN_GAP_CP or len(before.lines) < 2)
            and not missed_mate
        )
        is_great = (
            not is_brilliant
            and gap_cp >= GREAT_MIN_GAP_CP
            and win_before <= GREAT_MAX_WIN_BEFORE
            and top_mover_mate is None
            and not is_book_move
        )
        key = "brilliant" if is_brilliant else "great" if is_great else "best"
    elif missed_mate or (win_before >= 78.0 and win_after >= 55.0 and drop_pp >= 12.0):
        key = "miss"
    elif drop_pp >= BLUNDER_DROP:
        key = "blunder"
    elif drop_pp >= MISTAKE_DROP:
        key = "mistake"
    elif drop_pp >= INACCURACY_DROP:
        key = "inaccuracy"
    elif drop_pp >= GOOD_DROP:
        key = "good"
    else:
        key = "excellent"

    gi = GRADES[key]

    # После хода — лучший ответ соперника (для подсказки «что дальше»).
    after_reply_pv_san = []
    if not after.terminal and after.lines:
        after_reply_pv_san = _pv_to_san(fen_after, after.lines[0].pv)

    # ------------------------------------------------------------------ объяснение
    def eval_word(win: float) -> str:
        if win >= 85:
            return "выигрышная"
        if win >= 65:
            return "с заметным перевесом"
        if win >= 55:
            return "чуть лучше"
        if win >= 45:
            return "примерно равная"
        if win >= 35:
            return "чуть хуже"
        if win >= 15:
            return "с перевесом соперника"
        return "проигрышная"

    best_hint = f" Лучше было {best_san}." if (best_san and not played_is_best and key not in ("book", "forced")) else ""
    if key == "brilliant":
        expl = f"Жертва на {sac_gain:.1f} пешки! После неё позиция {eval_word(win_after)}, а разрыв с лучшей альтернативой — {min(gap_cp, 2000) / 100:.1f} пешки."
        if best_pv_san:
            expl += f" Продолжение: {' '.join(best_pv_san[:4])}."
    elif key == "great":
        expl = f"Единственный сильный ход: отрыв от второго лучшего хода — {min(gap_cp, 2000) / 100:.1f} пешки."
        if best_pv_san:
            expl += f" Вариант: {' '.join(best_pv_san[:4])}."
    elif key == "best":
        expl = "Совпадает с лучшим ходом движка."
        if best_pv_san and len(best_pv_san) > 1:
            expl += f" Продолжение: {' '.join(best_pv_san[:4])}."
        if sacrifice:
            expl += " При этом — жертва, но позиция была уже настолько выигрышной, что это не бриллиантовый ход."
    elif key == "excellent":
        expl = f"Очень близко к лучшему ходу: потеря всего {drop_pp:.1f}% шансов на победу.{best_hint}"
    elif key == "good":
        expl = f"Неплохой ход, но точнее было {best_san}: потеря {drop_pp:.1f}% шансов.{'' if best_hint else ''}"
    elif key == "book":
        expl = f"Дебютная теория{(' · ' + book_name) if book_name else ''}."
    elif key == "forced":
        expl = "Единственный легальный ход в позиции."
    elif key == "miss":
        if missed_mate:
            expl = f"Упущен форсированный мат (был мат в {top_mover_mate}).{best_hint}"
        else:
            expl = f"Упущена победа: шансы упали с {win_before:.0f}% до {win_after:.0f}%, хотя позиция всё ещё {eval_word(win_after)}.{best_hint}"
    elif key == "inaccuracy":
        expl = f"Неточность: шансы на победу упали на {drop_pp:.1f}% (точность {accuracy:.0f}%).{best_hint}"
    elif key == "mistake":
        expl = f"Ошибка: потеря {drop_pp:.1f}% шансов на победу.{best_hint}"
    else:  # blunder
        expl = f"Зевок! Шансы на победу упали на {drop_pp:.1f}% (с {win_before:.0f}% до {win_after:.0f}%).{best_hint}"

    return MoveGrade(
        key=key,
        label_ru=gi.label_ru,
        label_en=gi.label_en,
        symbol=gi.symbol,
        color=gi.color,
        short=gi.short,
        accuracy=round(accuracy, 1),
        drop_pp=round(drop_pp, 2),
        cp_loss=cp_loss,
        win_before=round(win_before, 2),
        win_after=round(win_after, 2),
        eval_before_cp=eval_before_cp,
        eval_before_mate=eval_before_mate,
        eval_after_cp=eval_after_white_cp,
        eval_after_mate=eval_after_white_mate,
        played_uci=move.uci(),
        played_san=played_san,
        best_uci=best_uci,
        best_san=best_san,
        best_pv_san=best_pv_san,
        after_reply_pv_san=after_reply_pv_san,
        second_best_uci=second_uci,
        second_best_eval_cp=second_eval_cp,
        gap_cp=round(gap_cp, 1),
        is_sacrifice=sacrifice,
        sacrifice_gain=sac_gain,
        is_book=is_book_move,
        is_forced=forced,
        missed_mate=missed_mate,
        explanation=expl,
        details={
            "book_name": book_name,
            "mover": "white" if mover_white else "black",
        },
    )


def game_accuracy(grades: list[MoveGrade], color: str = "w") -> float:
    """Средняя точность ходов игрока (0..100)."""
    vals = []
    for g in grades:
        if g.details.get("mover") == ("white" if color == "w" else "black"):
            vals.append(g.accuracy)
    return round(sum(vals) / len(vals), 1) if vals else 0.0


def grade_counts(grades: list[MoveGrade], color: str | None = None) -> dict[str, int]:
    out = {k: 0 for k in GRADE_ORDER}
    for g in grades:
        if color and g.details.get("mover") != ("white" if color == "w" else "black"):
            continue
        out[g.key] = out.get(g.key, 0) + 1
    return out
