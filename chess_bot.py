"""Chess Vision AI — шахматный бот-аналитик.

Видит экран монитора, распознаёт позицию на шахматной доске и оценивает ходы
по шкале Chess.com/Lichess (бриллиантовый, лучший, зевок и т.д.) с помощью Stockfish.

Запуск:
    python chess_bot.py
"""
from __future__ import annotations

import sys

from chess_vision.app import main

if __name__ == "__main__":
    sys.exit(main())
