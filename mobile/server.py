"""Flask-приложение мобильной версии Chess Vision AI.

Запуск для разработки:
    python -m mobile
WSGI (Docker/gunicorn):
    mobile.wsgi:app
"""
from __future__ import annotations

import threading
from pathlib import Path
from typing import Any

import chess
from flask import Flask, jsonify, request, send_from_directory
from werkzeug.exceptions import HTTPException

from . import __version__
from .service import (
    BadRequest,
    EngineUnavailable,
    MobileEngineService,
    clamp_int,
)
from .vision import ASSETS_DIR, BoardNotFound, VisionService, load_theme_list

STATIC_DIR = Path(__file__).resolve().parent / "static"
APP_NAME = "Chess Vision AI"


def _json_payload() -> dict:
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        raise BadRequest("Ожидается JSON-объект")
    return data


def _no_cache(response):
    response.headers["Cache-Control"] = "no-cache, no-store, must-revalidate"
    return response


def create_app(
    service: MobileEngineService | None = None,
    vision: VisionService | None = None,
    *,
    warmup: bool = False,
) -> Flask:
    app = Flask(__name__, static_folder=str(STATIC_DIR), static_url_path="/static")
    app.config["MAX_CONTENT_LENGTH"] = 20 * 1024 * 1024  # 20 МБ на изображение
    app.config["JSON_AS_ASCII"] = False
    try:
        app.json.ensure_ascii = False
    except Exception:
        pass

    engine = service or MobileEngineService()
    recognizer = vision or VisionService()
    app.extensions["chess_engine"] = engine
    app.extensions["chess_vision"] = recognizer

    if warmup:
        threading.Thread(target=engine.warmup, name="stockfish-warmup", daemon=True).start()

    # ------------------------------------------------------------------ статика и PWA
    @app.get("/")
    def index():
        return _no_cache(send_from_directory(STATIC_DIR, "index.html"))

    @app.get("/manifest.webmanifest")
    def manifest():
        response = send_from_directory(STATIC_DIR, "manifest.webmanifest", mimetype="application/manifest+json")
        response.headers["Cache-Control"] = "no-cache"
        return response

    @app.get("/sw.js")
    def service_worker():
        response = send_from_directory(STATIC_DIR, "sw.js", mimetype="application/javascript")
        response.headers["Cache-Control"] = "no-cache, no-store, must-revalidate"
        response.headers["Service-Worker-Allowed"] = "/"
        return response

    @app.get("/favicon.ico")
    def favicon():
        return send_from_directory(STATIC_DIR / "icons", "favicon.ico", max_age=86400)

    @app.get("/pieces/<path:filename>")
    def pieces(filename: str):
        # Раздаём только PNG-шаблоны фигур из assets/pieces.
        if not filename.lower().endswith(".png") or ".." in filename:
            return jsonify({"error": "Файл не найден"}), 404
        return send_from_directory(ASSETS_DIR / "pieces", filename, max_age=86400 * 30)

    # ------------------------------------------------------------------ API
    @app.get("/api/status")
    def api_status():
        engine_status = engine.status()
        themes = [
            {
                "id": t["id"],
                "label": t["label"],
                "source": t["source"],
                "theme": t["theme"],
                "piece_path": f"/pieces/{t['source']}/{t['theme']}",
            }
            for t in load_theme_list()
        ]
        return jsonify(
            {
                "ok": True,
                "app": APP_NAME,
                "version": __version__,
                "engine": engine_status,
                "themes": themes,
                "defaults": {
                    "depth": 14,
                    "movetime_ms": 800,
                    "multipv": 3,
                    "skill_level": 10,
                    "bot_movetime_ms": 650,
                },
                "fair_play": (
                    "Используйте анализ только для обучения, разбора партий и игры с компьютером. "
                    "Подсказки в рейтинговых партиях запрещены правилами шахматных площадок."
                ),
            }
        )

    @app.get("/api/position")
    def api_position():
        fen = request.args.get("fen") or chess.STARTING_FEN
        return jsonify(engine.position(fen))

    @app.post("/api/apply-move")
    def api_apply_move():
        data = _json_payload()
        return jsonify(engine.apply_move(data.get("fen"), data.get("move_uci")))

    @app.post("/api/hint")
    def api_hint():
        data = _json_payload()
        result = engine.hint(
            data.get("fen"),
            multipv=clamp_int(data, "multipv"),
            depth=clamp_int(data, "depth"),
            movetime_ms=clamp_int(data, "movetime_ms"),
        )
        result["ok"] = True
        return jsonify(result)

    @app.post("/api/play/grade")
    def api_grade():
        data = _json_payload()
        result = engine.grade_move(
            data.get("fen_before"),
            data.get("move_uci"),
            depth=clamp_int(data, "depth"),
            movetime_ms=clamp_int(data, "movetime_ms"),
            multipv=clamp_int(data, "multipv"),
        )
        result["ok"] = True
        return jsonify(result)

    @app.post("/api/play/bot-move")
    def api_bot_move():
        data = _json_payload()
        result = engine.bot_move(
            data.get("fen"),
            skill_level=clamp_int(data, "skill_level"),
            movetime_ms=clamp_int(data, "bot_movetime_ms"),
            depth=clamp_int(data, "bot_depth"),
        )
        result["ok"] = True
        return jsonify(result)

    @app.post("/api/pgn")
    def api_pgn():
        data = _json_payload()
        pgn = engine.build_pgn(data.get("start_fen") or chess.STARTING_FEN, data.get("moves") or [])
        return jsonify({"ok": True, "pgn": pgn})

    @app.post("/api/recognize")
    def api_recognize():
        upload = request.files.get("image")
        if upload is None:
            raise BadRequest("Загрузите изображение доски (поле image)")
        raw = upload.read()
        if not raw:
            raise BadRequest("Файл изображения пуст")
        if len(raw) > app.config["MAX_CONTENT_LENGTH"]:
            return jsonify({"error": "Файл слишком большой (максимум 20 МБ)"}), 413
        result = recognizer.recognize(
            raw,
            theme_id=request.form.get("theme_id", "auto"),
            orientation=request.form.get("orientation", "auto"),
            turn=request.form.get("turn") or None,
            crop=request.form.get("crop") or None,
        )
        return jsonify(result)

    # ------------------------------------------------------------------ ошибки
    @app.errorhandler(BoardNotFound)
    def handle_board_not_found(exc: BoardNotFound):
        return jsonify({"error": str(exc), "code": "board_not_found"}), 422

    @app.errorhandler(BadRequest)
    def handle_bad_request(exc: BadRequest):
        return jsonify({"error": str(exc), "code": "bad_request"}), 400

    @app.errorhandler(EngineUnavailable)
    def handle_engine_unavailable(exc: EngineUnavailable):
        return jsonify({"error": str(exc), "code": "engine_unavailable"}), 503

    @app.errorhandler(413)
    def handle_too_large(_exc):
        return jsonify({"error": "Файл слишком большой (максимум 20 МБ)", "code": "too_large"}), 413

    @app.errorhandler(404)
    def handle_not_found(_exc):
        if request.path.startswith("/api/"):
            return jsonify({"error": "Метод API не найден", "code": "not_found"}), 404
        return jsonify({"error": "Страница не найдена"}), 404

    @app.errorhandler(405)
    def handle_method_not_allowed(_exc):
        if request.path.startswith("/api/"):
            return jsonify({"error": "Метод не поддерживается", "code": "method_not_allowed"}), 405
        return jsonify({"error": "Метод не поддерживается"}), 405

    @app.errorhandler(Exception)
    def handle_unexpected(exc: Exception):
        if isinstance(exc, HTTPException):
            return exc
        app.logger.exception("Необработанная ошибка в мобильном API")
        return jsonify({"error": "Внутренняя ошибка сервера. Попробуйте ещё раз.", "code": "internal"}), 500

    # Небольшой health-check для Docker/облака (без запуска движка).
    @app.get("/healthz")
    def healthz():
        return jsonify({"ok": True})

    return app
