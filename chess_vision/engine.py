"""Обёртка над UCI-движком Stockfish.

Два независимых процесса:
  * analysis — полная сила (Skill Level 20), MultiPV; используется для оценки ходов;
  * player   — «Stockfish 10 уровень» (Skill Level = 10) для игры/подсказок
               в тренировочном режиме.

Все оценки линий хранятся в перспективе белых: cp_white / mate_white.
Чтение вывода движка идёт в отдельном потоке-читателе, поэтому любое ожидание
ответа Stockfish ограничено таймаутом: зависший процесс принудительно
завершается с EngineError, а не подвешивает приложение навсегда.
"""
from __future__ import annotations

import os
import queue
import re
import shutil
import subprocess
import sys
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path

import chess

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_ENGINE_PATH = ROOT / "engine" / "stockfish.exe"
MATE_CP = 10000

# Популярные имена переменных/файлов, которые ищем автоматически.
_ENGINE_CANDIDATES = [
    ROOT / "engine" / "stockfish.exe",
    ROOT / "engine" / "stockfish",
    ROOT / "engine" / "stockfish-windows-x86-64-avx2.exe",
    ROOT / "engine" / "stockfish-windows-x86-64-universal.exe",
    ROOT / "stockfish.exe",
    ROOT / "stockfish",
    Path("/usr/games/stockfish"),
    Path("/usr/local/bin/stockfish"),
    Path("/opt/homebrew/bin/stockfish"),
]


class EngineError(RuntimeError):
    pass


class EngineNotFound(EngineError):
    pass


def find_engine(path: str | Path | None = None) -> Path:
    if path:
        p = Path(path)
        if p.is_file():
            return p
        raise EngineNotFound(f"Движок не найден по пути: {p}")
    env = os.environ.get("STOCKFISH_PATH")
    if env and Path(env).is_file():
        return Path(env)
    for cand in _ENGINE_CANDIDATES:
        if cand.is_file():
            return cand
    # Stockfish из PATH (Linux/macOS, Docker-образы, пакетные менеджеры).
    for name in ("stockfish", "stockfish.exe"):
        found = shutil.which(name)
        if found and Path(found).is_file():
            return Path(found)
    # Рекурсивный поиск в папке engine (Windows .exe и Linux/macOS бинарники).
    eng_dir = ROOT / "engine"
    if eng_dir.is_dir():
        for pattern in ("stockfish*.exe", "stockfish"):
            for p in eng_dir.rglob(pattern):
                if p.is_file():
                    return p
    raise EngineNotFound(
        "Stockfish не найден. Установите Stockfish, укажите STOCKFISH_PATH или положите stockfish(.exe) в папку engine/."
    )


@dataclass
class EngineLine:
    multipv: int = 1
    depth: int = 0
    seldepth: int = 0
    cp_white: int | None = None      # оценка в сантипешках с точки зрения белых
    mate_white: int | None = None    # мат в N ходов (положительный — мат белым)
    pv: list[str] = field(default_factory=list)  # UCI-ходы
    nodes: int | None = None
    nps: int | None = None
    time_ms: int | None = None

    @property
    def is_mate(self) -> bool:
        return self.mate_white is not None

    def cp_or_mate_cp(self) -> int:
        """Оценка в сантипешках (мат переводится в большое число со знаком)."""
        if self.mate_white is not None:
            if self.mate_white > 0:
                return MATE_CP - (self.mate_white - 1) * 10
            return -MATE_CP - (self.mate_white + 1) * 10
        return int(self.cp_white or 0)

    def to_dict(self) -> dict:
        return {
            "multipv": self.multipv,
            "depth": self.depth,
            "seldepth": self.seldepth,
            "cp_white": self.cp_white,
            "mate_white": self.mate_white,
            "pv": list(self.pv),
            "nodes": self.nodes,
            "nps": self.nps,
            "time_ms": self.time_ms,
        }


@dataclass
class SearchResult:
    fen: str
    turn: str
    lines: list[EngineLine]
    best_move: str | None
    depth: int
    terminal: bool = False
    terminal_reason: str | None = None   # 'checkmate' | 'stalemate' | 'draw' | ...
    elapsed_ms: int = 0
    engine_name: str = ""

    @property
    def top(self) -> EngineLine | None:
        return self.lines[0] if self.lines else None

    def to_dict(self) -> dict:
        return {
            "fen": self.fen,
            "turn": self.turn,
            "best_move": self.best_move,
            "depth": self.depth,
            "terminal": self.terminal,
            "terminal_reason": self.terminal_reason,
            "elapsed_ms": self.elapsed_ms,
            "engine_name": self.engine_name,
        }


_INFO_RE = {
    "depth": re.compile(r"\bdepth (\d+)"),
    "seldepth": re.compile(r"\bseldepth (\d+)"),
    "multipv": re.compile(r"\bmultipv (\d+)"),
    "cp": re.compile(r"\bscore cp (-?\d+)"),
    "mate": re.compile(r"\bscore mate (-?\d+)"),
    "nodes": re.compile(r"\bnodes (\d+)"),
    "nps": re.compile(r"\bnps (\d+)"),
    "time": re.compile(r"\btime (\d+)"),
    "pv": re.compile(r"\bpv (.+)$"),
}


class Stockfish:
    """Один процесс Stockfish с синхронным API (вызывать из одного потока).

    Любое чтение ответа ограничено таймаутом. Если движок завис или упал,
    процесс завершается, а вызывающий код получает EngineError — после этого
    экземпляр нельзя использовать повторно (EngineWorker создаёт новый).
    """

    def __init__(
        self,
        path: str | Path | None = None,
        *,
        threads: int = 1,
        hash_mb: int = 64,
        timeout: float = 10.0,
    ):
        self.path = find_engine(path)
        self.timeout = float(timeout)
        self._lock = threading.Lock()
        self._broken = False
        self._closed = False
        self.name = "Stockfish"
        creationflags = 0
        if sys.platform == "win32":
            creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        try:
            self._proc = subprocess.Popen(
                [str(self.path)],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                text=True,
                encoding="utf-8",
                errors="replace",
                bufsize=1,
                creationflags=creationflags,
                cwd=str(self.path.parent),
            )
        except OSError as exc:
            raise EngineError(f"Не удалось запустить Stockfish ({self.path}): {exc}") from exc
        self._lines: "queue.Queue[str | None]" = queue.Queue()
        self._reader = threading.Thread(target=self._read_loop, name="stockfish-reader", daemon=True)
        self._reader.start()
        try:
            handshake = max(5.0, min(self.timeout, 20.0))
            self._send("uci")
            self._read_until_token("uciok", timeout=handshake)
            self._send("setoption name Threads value {0}".format(max(1, int(threads))))
            self._send("setoption name Hash value {0}".format(max(1, int(hash_mb))))
            self._send("isready")
            self._read_until_token("readyok", timeout=handshake)
        except Exception:
            self._broken = True
            self._terminate()
            raise

    # ------------------------------------------------------------------ низкий уровень
    def _read_loop(self) -> None:
        try:
            stdout = self._proc.stdout
            if stdout is None:
                return
            while True:
                line = stdout.readline()
                if line == "":
                    break
                self._lines.put(line.rstrip("\r\n"))
        except Exception:
            pass
        finally:
            self._lines.put(None)

    @property
    def is_broken(self) -> bool:
        return bool(self._broken or self._closed or self._proc.poll() is not None)

    def _terminate(self) -> None:
        proc = self._proc
        try:
            if proc.poll() is None:
                proc.kill()
        except Exception:
            pass
        try:
            proc.wait(timeout=1.0)
        except Exception:
            pass

    def abort(self) -> None:
        """Аварийно остановить процесс (безопасно вызывать из другого потока)."""
        self._broken = True
        self._terminate()

    def _fail(self, message: str) -> EngineError:
        """Помечает движок сломанным, убивает процесс и возвращает ошибку."""
        self._broken = True
        self._terminate()
        return EngineError(message)

    def _send(self, cmd: str) -> None:
        if self._closed or self._broken:
            raise EngineError("Процесс Stockfish остановлен")
        if self._proc.poll() is not None:
            self._broken = True
            raise EngineError("Процесс Stockfish завершился")
        try:
            assert self._proc.stdin is not None
            self._proc.stdin.write(cmd + "\n")
            self._proc.stdin.flush()
        except Exception as exc:
            self._broken = True
            raise EngineError(f"Не удалось отправить команду Stockfish: {exc}") from exc

    def _readline(self, timeout: float | None = None) -> str:
        wait = self.timeout if timeout is None else timeout
        try:
            line = self._lines.get(timeout=max(0.02, float(wait)))
        except queue.Empty:
            raise self._fail("Stockfish не ответил вовремя — процесс перезапущен") from None
        if line is None:
            self._broken = True
            raise EngineError("Stockfish неожиданно закрыл вывод")
        return line

    def _read_until_token(self, token: str, timeout: float | None = None) -> str:
        """Читает строки до строки, начинающейся с token; возвращает её."""
        total = self.timeout if timeout is None else float(timeout)
        deadline = time.monotonic() + max(0.1, total)
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise self._fail("Stockfish не ответил вовремя — процесс перезапущен")
            line = self._readline(remaining)
            if line == token or line.startswith(token + " ") or line.startswith(token):
                return line
            if line.startswith("id name ") and token == "uciok":
                self.name = line[len("id name ") :].strip()

    def set_option(self, name: str, value) -> None:
        self._send(f"setoption name {name} value {value}")

    def new_game(self) -> None:
        self._send("ucinewgame")
        self._send("isready")
        self._read_until_token("readyok")

    @staticmethod
    def _parse_info(line: str, turn: str) -> EngineLine | None:
        if not line.startswith("info ") or " score " not in line or " pv " not in line:
            return None
        pv_m = _INFO_RE["pv"].search(line)
        if not pv_m:
            return None
        pv = pv_m.group(1).strip().split()
        if not pv:
            return None
        # Всё, что после pv, — ходы; режем возможные строки вроде "bmc".
        moves: list[str] = []
        for tok in pv:
            if not re.fullmatch(r"[a-h][1-8][a-h][1-8][qrbn]?", tok):
                break
            moves.append(tok)
        if not moves:
            return None

        def grab_i(name: str) -> int | None:
            m = _INFO_RE[name].search(line)
            return int(m.group(1)) if m else None

        cp = None
        mate = None
        m = _INFO_RE["cp"].search(line)
        if m:
            cp = int(m.group(1))
        m = _INFO_RE["mate"].search(line)
        if m:
            mate = int(m.group(1))
        if cp is None and mate is None:
            return None
        # Оценка UCI — от лица стороны, чей ход. Переводим в перспективу белых.
        sign = 1 if turn == "w" else -1
        cp_white = cp * sign if cp is not None else None
        mate_white = mate * sign if mate is not None else None
        return EngineLine(
            multipv=grab_i("multipv") or 1,
            depth=grab_i("depth") or 0,
            seldepth=grab_i("seldepth") or 0,
            cp_white=cp_white,
            mate_white=mate_white,
            pv=moves,
            nodes=grab_i("nodes"),
            nps=grab_i("nps"),
            time_ms=grab_i("time"),
        )

    def _search_timeout(self, movetime_ms: int | None, depth: int | None, mpv: int) -> float:
        """Сколько ждать ответа на go: с запасом, но без бесконечного ожидания."""
        if movetime_ms:
            return max(5.0, float(movetime_ms) / 1000.0 * 3.0 + 3.0) + 0.25 * max(1, mpv)
        if depth:
            return max(15.0, self.timeout * 2.0)
        return max(20.0, self.timeout * 2.0)

    # ------------------------------------------------------------------ поиск
    def analyse(
        self,
        fen: str,
        *,
        multipv: int = 3,
        depth: int | None = 18,
        movetime_ms: int | None = 1000,
        nodes: int | None = None,
        go_commands: str | None = None,
    ) -> SearchResult:
        """Анализ позиции. Ограничения: depth, movetime_ms, nodes (что раньше)."""
        with self._lock:
            if self.is_broken:
                raise EngineError("Процесс Stockfish недоступен")
            board = chess.Board(fen)
            t0 = time.perf_counter()
            # Терминальные позиции не требуют движка.
            if board.is_game_over(claim_draw=False):
                reason = "checkmate" if board.is_checkmate() else "stalemate" if board.is_stalemate() else "draw"
                return SearchResult(fen=fen, turn="w" if board.turn else "b", lines=[], best_move=None, depth=0, terminal=True, terminal_reason=reason, engine_name=self.name)
            mpv = max(1, int(multipv))
            self.set_option("MultiPV", mpv)
            self.set_option("Skill Level", 20)
            self.set_option("UCI_LimitStrength", "false")
            self._send(f"position fen {fen}")
            parts = ["go"]
            if go_commands:
                parts.append(go_commands)
            else:
                if depth:
                    parts += ["depth", str(int(depth))]
                if movetime_ms:
                    parts += ["movetime", str(int(movetime_ms))]
                if nodes:
                    parts += ["nodes", str(int(nodes))]
                if len(parts) == 1:
                    parts += ["movetime", "1000"]
            self._send(" ".join(parts))

            latest: dict[int, EngineLine] = {}
            bestmove: str | None = None
            limit = self._search_timeout(movetime_ms, depth, mpv)
            if go_commands:
                # Пользовательская команда go: даём хотя бы стандартный таймаут движка.
                m = re.search(r"\bmovetime (\d+)", go_commands)
                limit = self._search_timeout(int(m.group(1)) if m else None, depth, mpv)
            deadline = time.monotonic() + limit
            while True:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise self._fail("Stockfish не ответил вовремя — процесс перезапущен")
                line = self._readline(remaining)
                if line.startswith("bestmove"):
                    parts = line.split()
                    bestmove = parts[1] if len(parts) > 1 else None
                    if bestmove in ("(none)", "0000", "none"):
                        bestmove = None
                    break
                parsed = self._parse_info(line, "w" if board.turn else "b")
                if parsed is not None:
                    cur = latest.get(parsed.multipv)
                    # Не откатываемся на меньшую глубину.
                    if cur is None or parsed.depth >= cur.depth:
                        latest[parsed.multipv] = parsed
            lines = [latest[k] for k in sorted(latest)]
            # Если движок вернул bestmove, а pv почему-то нет — синтезируем строку без оценки.
            if not lines and bestmove:
                lines = [EngineLine(multipv=1, pv=[bestmove])]
            if bestmove is None and lines:
                bestmove = lines[0].pv[0] if lines[0].pv else None
            max_depth = max((l.depth for l in lines), default=0)
            return SearchResult(
                fen=fen,
                turn="w" if board.turn else "b",
                lines=lines,
                best_move=bestmove,
                depth=max_depth,
                elapsed_ms=int((time.perf_counter() - t0) * 1000),
                engine_name=self.name,
            )

    def choose_move(self, fen: str, *, skill_level: int = 10, movetime_ms: int = 600, depth: int | None = None) -> tuple[str | None, SearchResult]:
        """Ход «игрока»: ограниченный Skill Level (по умолчанию 10)."""
        with self._lock:
            if self.is_broken:
                raise EngineError("Процесс Stockfish недоступен")
            board = chess.Board(fen)
            if board.is_game_over(claim_draw=False):
                return None, SearchResult(fen=fen, turn="w" if board.turn else "b", lines=[], best_move=None, depth=0, terminal=True, engine_name=self.name)
            self.set_option("MultiPV", 1)
            self.set_option("Skill Level", int(max(0, min(20, skill_level))))
            self.set_option("UCI_LimitStrength", "false")
            self._send(f"position fen {fen}")
            cmd = ["go"]
            if depth:
                cmd += ["depth", str(int(depth))]
            if movetime_ms:
                cmd += ["movetime", str(int(movetime_ms))]
            if len(cmd) == 1:
                cmd += ["movetime", "600"]
            self._send(" ".join(cmd))
            latest: EngineLine | None = None
            bestmove: str | None = None
            deadline = time.monotonic() + self._search_timeout(movetime_ms, depth, 1)
            while True:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise self._fail("Stockfish не ответил вовремя — процесс перезапущен")
                line = self._readline(remaining)
                if line.startswith("bestmove"):
                    parts = line.split()
                    bestmove = parts[1] if len(parts) > 1 else None
                    if bestmove in ("(none)", "0000", "none"):
                        bestmove = None
                    break
                parsed = self._parse_info(line, "w" if board.turn else "b")
                if parsed is not None and (latest is None or parsed.depth >= latest.depth):
                    parsed.multipv = 1
                    latest = parsed
            lines = [latest] if latest else ([EngineLine(multipv=1, pv=[bestmove])] if bestmove else [])
            return bestmove, SearchResult(fen=fen, turn="w" if board.turn else "b", lines=lines, best_move=bestmove, depth=max((l.depth for l in lines), default=0), engine_name=self.name)

    def close(self) -> None:
        if self._closed:
            return
        try:
            if not self._broken and self._proc.poll() is None:
                try:
                    if self._proc.stdin is not None:
                        self._proc.stdin.write("quit\n")
                        self._proc.stdin.flush()
                except Exception:
                    pass
                try:
                    self._proc.wait(timeout=1.5)
                except Exception:
                    self._terminate()
        finally:
            self._closed = True
            self._broken = True
            try:
                self._reader.join(timeout=0.5)
            except Exception:
                pass
            try:
                if self._proc.stdin is not None:
                    self._proc.stdin.close()
            except Exception:
                pass
            try:
                if self._proc.stdout is not None:
                    self._proc.stdout.close()
            except Exception:
                pass

    def __enter__(self) -> "Stockfish":
        return self

    def __exit__(self, *exc) -> None:
        self.close()


class EnginePool:
    """Два движка: аналитический (полная сила) и игровой (Skill Level 10)."""

    def __init__(self, path: str | Path | None = None, *, analysis_threads: int = 2, analysis_hash: int = 128, player_hash: int = 32, timeout: float = 10.0):
        self.path = find_engine(path)
        self.analysis: Stockfish | None = None
        self.player: Stockfish | None = None
        try:
            self.analysis = Stockfish(self.path, threads=analysis_threads, hash_mb=analysis_hash, timeout=timeout)
            self.player = Stockfish(self.path, threads=1, hash_mb=player_hash, timeout=timeout)
        except Exception:
            for eng in (self.analysis, self.player):
                if eng is not None:
                    try:
                        eng.abort()
                        eng.close()
                    except Exception:
                        pass
            raise

    def abort(self) -> None:
        """Аварийно завершить оба процесса (без блокирующего ожидания)."""
        for eng in (self.analysis, self.player):
            if eng is not None:
                try:
                    eng.abort()
                except Exception:
                    pass

    def close(self) -> None:
        for eng in (self.analysis, self.player):
            if eng is not None:
                try:
                    eng.close()
                except Exception:
                    pass
