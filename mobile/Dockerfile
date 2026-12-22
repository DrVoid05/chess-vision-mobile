# Chess Vision AI — мобильная версия (PWA) в контейнере.
#
# Сборка (из корня проекта, контекст должен включать chess_vision и assets):
#   docker build -f mobile/Dockerfile -t chessvision-mobile .
# Запуск:
#   docker run --rm -p 8000:8000 chessvision-mobile
# Откройте http://localhost:8000/ на компьютере или http://<IP-сервера>:8000/ на телефоне.
# Для установки как PWA (иконка на главном экране) опубликуйте контейнер по HTTPS
# (Railway, Render, Fly.io, VPS с reverse-proxy) — см. mobile/README.md.
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    STOCKFISH_PATH=/usr/games/stockfish \
    PORT=8000

# Stockfish ставится из репозитория Debian (пакет stockfish).
RUN apt-get update \
    && apt-get install -y --no-install-recommends stockfish \
    && rm -rf /var/lib/apt/lists/* \
    && ln -sf /usr/games/stockfish /usr/local/bin/stockfish

WORKDIR /app

COPY mobile/requirements.txt ./requirements-mobile.txt
RUN pip install --no-cache-dir -r requirements-mobile.txt

# Код мобильной версии, общие модули Chess Vision, шаблоны фигур и дебютная книга.
# PySide6-модули не импортируются.
COPY mobile ./mobile
COPY chess_vision ./chess_vision
COPY assets ./assets

# Непривилегированный пользователь.
RUN useradd --create-home --uid 10001 chess \
    && chown -R chess:chess /app
USER chess

EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --start-period=15s --retries=3 \
    CMD python -c "import os, urllib.request, sys; port = os.environ.get('PORT', '8000'); sys.exit(0 if urllib.request.urlopen(f'http://127.0.0.1:{port}/healthz', timeout=4).status == 200 else 1)"

# Один процесс с потоками: у каждого worker свой пул Stockfish, поэтому лишние
# процессы только дублируют движки и едят память. Потоки обслуживают
# параллельные запросы (оценка хода + ответ бота).
# Порт берётся из переменной PORT (облачные хостинги задают его сами), по умолчанию 8000.
CMD ["sh", "-c", "exec gunicorn mobile.wsgi:app --bind 0.0.0.0:${PORT:-8000} --workers 1 --threads 8 --timeout 90 --graceful-timeout 20 --access-logfile -"]
