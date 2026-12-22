"""Тесты мобильной версии Chess Vision AI (Flask API + PWA-статика).

Запуск:
    python -m unittest mobile.tests.test_mobile -v
"""
from __future__ import annotations

import io
import json
import os
import sys
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import chess
from PIL import Image

from chess_vision.engine import EngineNotFound, find_engine
from mobile import __version__
from mobile.server import create_app
from mobile.service import BadRequest, MobileEngineService, parse_board
from mobile.vision import VisionService

SCREENS = ROOT / "data" / "test_screens"
NEO_SCREEN = SCREENS / "neo_initial.png"
START_FEN = chess.STARTING_FEN
MATE_FEN = "R5k1/5ppp/8/8/8/8/5PPP/6K1 b - - 0 1"
STALEMATE_FEN = "7k/5Q2/6K1/8/8/8/8/8 b - - 0 1"
# Белые могут забрать ферзя ходом d1d4?? (пешка c5 бьёт d4), но не обязаны.
BLUNDER_FEN = "rnbqkbnr/pp1ppppp/8/2p5/8/8/PPP1PPPP/RNBQKBNR w KQkq - 0 1"


def _png_bytes(size=(320, 240), color=(40, 44, 52)) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", size, color).save(buf, format="PNG")
    return buf.getvalue()


class MobileAppCase(unittest.TestCase):
    """Общая обвязка: приложение без запуска движка (для статики/валидации)."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.service = MobileEngineService()
        cls.vision = VisionService()
        cls.app = create_app(service=cls.service, vision=cls.vision)
        cls.app.config["TESTING"] = True
        cls.client = cls.app.test_client()

    @classmethod
    def tearDownClass(cls) -> None:
        cls.service.close()

    # ---------------------------------------------------------------- помощники
    def setUp(self) -> None:
        self._responses = []

    def tearDown(self) -> None:
        for resp in self._responses:
            try:
                resp.close()
            except Exception:
                pass

    def get(self, path: str, **kwargs):
        """GET, ответ которого закроется в tearDown (без ResourceWarning)."""
        resp = self.client.get(path, **kwargs)
        self._responses.append(resp)
        return resp

    def post_json(self, url: str, payload):
        return self.client.post(url, json=payload)

    def assert_error(self, resp, status: int, code: str | None = None):
        self.assertEqual(resp.status_code, status, resp.get_data(as_text=True)[:300])
        data = resp.get_json()
        self.assertIsInstance(data, dict)
        self.assertIn("error", data)
        if code is not None:
            self.assertEqual(data.get("code"), code)
        return data


# ====================================================================== статика и PWA
class TestMobileStatic(MobileAppCase):
    def test_index_served_without_cache(self) -> None:
        resp = self.get("/")
        self.assertEqual(resp.status_code, 200)
        self.assertIn("text/html", resp.content_type)
        self.assertIn("no-store", resp.headers.get("Cache-Control", ""))
        html = resp.get_data(as_text=True)
        for needle in (
            'id="gameBoard"',
            'id="analysisBoard"',
            'id="editorBoard"',
            'id="scannerDialog"',
            'id="newGameDialog"',
            'rel="manifest"',
            'type="module"',
            'static/js/app.js',
        ):
            self.assertIn(needle, html)

    def test_manifest_is_valid_pwa(self) -> None:
        resp = self.get("/manifest.webmanifest")
        self.assertEqual(resp.status_code, 200)
        self.assertIn("manifest", resp.content_type)
        data = json.loads(resp.get_data(as_text=True))
        self.assertEqual(data["display"], "standalone")
        self.assertEqual(data["start_url"], "/")
        self.assertTrue(data["name"])
        self.assertTrue(data["short_name"])
        sizes = set()
        for icon in data["icons"]:
            self.assertIn(icon["src"], (
                "/static/icons/icon-192.png",
                "/static/icons/icon-512.png",
                "/static/icons/icon-maskable-512.png",
            ))
            sizes.add(icon["sizes"])
            icon_resp = self.get(icon["src"])
            self.assertEqual(icon_resp.status_code, 200, icon["src"])
            self.assertTrue(icon_resp.content_type.startswith("image/png"))
            img = Image.open(io.BytesIO(icon_resp.data))
            expect = tuple(int(x) for x in icon["sizes"].split("x"))
            self.assertEqual(img.size, expect)
        self.assertIn("192x192", sizes)
        self.assertIn("512x512", sizes)
        # maskable-иконка должна быть в списке
        self.assertTrue(any(i.get("purpose") == "maskable" for i in data["icons"]))

    def test_service_worker_served_from_root(self) -> None:
        resp = self.get("/sw.js")
        self.assertEqual(resp.status_code, 200)
        self.assertIn("javascript", resp.content_type)
        self.assertEqual(resp.headers.get("Service-Worker-Allowed"), "/")
        self.assertIn("no-store", resp.headers.get("Cache-Control", ""))
        body = resp.get_data(as_text=True)
        self.assertIn("CORE_ASSETS", body)
        self.assertIn("caches.open", body)
        self.assertIn("'/api/'", body)
        for asset in (
            "/",
            "/static/css/app.css",
            "/static/js/app.js",
            "/static/js/core.js",
            "/static/js/game.js",
            "/static/js/analysis.js",
            "/static/js/editor.js",
            "/static/js/scanner.js",
            "/static/icons/icon-192.png",
            "/static/icons/icon-512.png",
        ):
            self.assertIn(asset, body, f"Нет в CORE_ASSETS: {asset}")

    def test_all_core_assets_exist(self) -> None:
        for path in (
            "/favicon.ico",
            "/static/icons/favicon.svg",
            "/static/icons/favicon.ico",
            "/static/icons/icon-192.png",
            "/static/icons/icon-512.png",
            "/static/icons/icon-maskable-512.png",
            "/static/icons/apple-touch-icon.png",
            "/static/css/app.css",
            "/static/js/app.js",
            "/static/js/core.js",
            "/static/js/game.js",
            "/static/js/analysis.js",
            "/static/js/editor.js",
            "/static/js/scanner.js",
        ):
            resp = self.get(path)
            self.assertEqual(resp.status_code, 200, path)
            self.assertGreater(len(resp.data), 0, path)

    def test_js_modules_use_only_existing_imports(self) -> None:
        """Каждый относительный импорт между модулями указывает на существующий файл."""
        js_dir = ROOT / "mobile" / "static" / "js"
        import re

        pattern = re.compile(r"""from\s+['"](\./[^'"]+)['"]""")
        for path in js_dir.glob("*.js"):
            text = path.read_text(encoding="utf-8")
            for target in pattern.findall(text):
                self.assertTrue((js_dir / target).resolve().exists(), f"{path.name} -> {target}")

    def test_piece_template_route(self) -> None:
        resp = self.get("/pieces/chesscom/neo/wK.png")
        self.assertEqual(resp.status_code, 200)
        self.assertTrue(resp.content_type.startswith("image/png"))
        self.assertEqual(self.get("/pieces/chesscom/neo/wK.svg").status_code, 404)
        self.assertEqual(self.get("/pieces/../manifest.json").status_code, 404)

    def test_healthz(self) -> None:
        resp = self.get("/healthz")
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.get_json(), {"ok": True})

    def test_unknown_routes_return_json(self) -> None:
        data = self.assert_error(self.client.get("/api/does-not-exist"), 404, "not_found")
        self.assertIn("не найден", data["error"].lower())
        self.assert_error(self.client.get("/api/hint"), 405, "method_not_allowed")


# ====================================================================== статус и валидация
class TestMobileValidation(MobileAppCase):
    def test_status_payload_shape(self) -> None:
        resp = self.client.get("/api/status")
        self.assertEqual(resp.status_code, 200)
        data = resp.get_json()
        self.assertTrue(data["ok"])
        self.assertEqual(data["version"], __version__)
        engine = data["engine"]
        self.assertIn("ready", engine)
        self.assertIn("name", engine)
        self.assertIn("error", engine)
        self.assertGreaterEqual(len(data["themes"]), 17)
        theme = data["themes"][0]
        for key in ("id", "label", "source", "theme", "piece_path"):
            self.assertIn(key, theme)
        self.assertEqual(theme["piece_path"], f"/pieces/{theme['source']}/{theme['theme']}")
        ids = {t["id"] for t in data["themes"]}
        self.assertIn("chesscom:neo", ids)
        self.assertIn("lichess:cburnett", ids)
        defaults = data["defaults"]
        self.assertEqual(defaults["multipv"], 3)
        self.assertGreaterEqual(defaults["depth"], 8)
        self.assertTrue(data["fair_play"])

    def test_engine_env_overrides(self) -> None:
        engine = str(ROOT / "engine" / "stockfish.exe")
        with mock.patch.dict(os.environ, {"MOBILE_HASH": "64", "MOBILE_THREADS": "3"}):
            svc = MobileEngineService(engine)
            self.assertEqual(svc.analysis_hash, 64)
            self.assertEqual(svc.analysis_threads, 3)
        with mock.patch.dict(os.environ, {"MOBILE_HASH": "4", "MOBILE_THREADS": "0"}):
            svc = MobileEngineService(engine)
            self.assertEqual(svc.analysis_hash, 16)  # минимальный хэш — 16 МБ
            self.assertGreaterEqual(svc.analysis_threads, 1)
        with mock.patch.dict(os.environ, {"MOBILE_HASH": "abc", "MOBILE_THREADS": "abc"}):
            svc = MobileEngineService(engine, analysis_hash=96)
            self.assertEqual(svc.analysis_hash, 96)

    def test_apply_move_requires_json(self) -> None:
        resp = self.client.post("/api/apply-move", data="not json", content_type="application/json")
        self.assert_error(resp, 400, "bad_request")
        resp = self.client.post("/api/apply-move", json=["e2e4"])
        self.assert_error(resp, 400, "bad_request")

    def test_position_errors(self) -> None:
        self.assert_error(self.client.get("/api/position?fen=bad"), 400, "bad_request")
        # Без параметра fen отдаётся начальная позиция.
        default = self.client.get("/api/position").get_json()
        self.assertEqual(default["fen"], START_FEN)
        no_kings = "8/8/8/8/8/8/8/8 w - - 0 1"
        data = self.assert_error(self.client.get(f"/api/position?fen={no_kings.replace(' ', '%20')}"), 400, "bad_request")
        self.assertIn("корол", data["error"].lower())
        # Слишком длинный FEN
        long_fen = START_FEN + " 1 2 3 " * 60
        resp = self.client.get("/api/position", query_string={"fen": long_fen})
        data = self.assert_error(resp, 400, "bad_request")
        self.assertIn("длинн", data["error"].lower())

    def test_apply_move_errors(self) -> None:
        self.assert_error(self.post_json("/api/apply-move", {"move_uci": "e2e4"}), 400, "bad_request")
        self.assert_error(self.post_json("/api/apply-move", {"fen": START_FEN}), 400, "bad_request")
        data = self.assert_error(self.post_json("/api/apply-move", {"fen": START_FEN, "move_uci": "e2e5"}), 400)
        self.assertIn("нелегален", data["error"].lower())
        self.assert_error(self.post_json("/api/apply-move", {"fen": START_FEN, "move_uci": "e2e4e5"}), 400)
        self.assert_error(self.post_json("/api/apply-move", {"fen": "oops", "move_uci": "e2e4"}), 400)

    def test_apply_move_works_without_engine(self) -> None:
        resp = self.post_json("/api/apply-move", {"fen": START_FEN, "move_uci": "e2e4"})
        self.assertEqual(resp.status_code, 200)
        data = resp.get_json()
        self.assertEqual(data["move_san"], "e4")
        self.assertEqual(data["fen"], "rnbqkbnr/pppppppp/8/8/4P3/8/PPPP1PPP/RNBQKBNR b KQkq - 0 1")
        self.assertEqual(data["position"]["turn"], "b")
        self.assertFalse(data["position"]["result"]["over"])
        self.assertEqual(len(data["position"]["legal"]), 20)
        legal = {m["uci"]: m for m in data["position"]["legal"]}
        self.assertEqual(legal["e7e5"]["san"], "e5")
        self.assertIn("from", legal["e7e5"])
        self.assertIn("to", legal["e7e5"])

    def test_promotion_defaults_to_queen_and_accepts_explicit_piece(self) -> None:
        fen = "8/P6k/8/8/8/8/8/7K w - - 0 1"
        resp = self.post_json("/api/apply-move", {"fen": fen, "move_uci": "a7a8"})
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.get_json()["move_san"], "a8=Q")
        resp = self.post_json("/api/apply-move", {"fen": fen, "move_uci": "a7a8n"})
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.get_json()["move_san"], "a8=N")

    def test_terminal_positions(self) -> None:
        resp = self.post_json("/api/apply-move", {"fen": "6k1/5ppp/8/8/8/8/5PPP/R5K1 w - - 0 1", "move_uci": "a1a8"})
        data = resp.get_json()
        self.assertTrue(data["position"]["result"]["over"])
        self.assertEqual(data["position"]["result"]["reason"], "checkmate")
        self.assertEqual(data["position"]["result"]["winner"], "w")
        self.assertEqual(data["position"]["result"]["result"], "1-0")
        self.assertIn("Мат", data["position"]["result"]["text"])

        for fen, reason in ((MATE_FEN, "checkmate"), (STALEMATE_FEN, "stalemate")):
            resp = self.client.get("/api/position", query_string={"fen": fen})
            result = resp.get_json()["result"]
            self.assertTrue(result["over"], fen)
            self.assertEqual(result["reason"], reason)

        resp = self.post_json("/api/apply-move", {"fen": MATE_FEN, "move_uci": "h8h7"})
        self.assert_error(resp, 400, "bad_request")

    def test_pgn_build(self) -> None:
        resp = self.post_json("/api/pgn", {"start_fen": START_FEN, "moves": ["e2e4", "e7e5", "g1f3", "b8c6", "f1b5"]})
        self.assertEqual(resp.status_code, 200)
        pgn = resp.get_json()["pgn"]
        self.assertIn("1. e4 e5 2. Nf3 Nc6 3. Bb5", pgn)
        self.assertIn('[Event "Chess Vision AI"]', pgn)
        self.assertIn('White "Player"', pgn)
        self.assertIn('Black "Stockfish"', pgn)
        self.assertIn("Result \"*\"", pgn)

        # Партия с нестандартной начальной позиции и мат в конце.
        fen = "6k1/5ppp/8/8/8/8/5PPP/R5K1 w - - 0 1"
        resp = self.post_json("/api/pgn", {"start_fen": fen, "moves": ["a1a8"]})
        pgn = resp.get_json()["pgn"]
        self.assertIn("[FEN ", pgn)
        self.assertIn("Ra8# 1-0", pgn)
        self.assertIn('Result "1-0"', pgn)

        self.assert_error(self.post_json("/api/pgn", {"start_fen": START_FEN, "moves": "e2e4"}), 400)
        self.assert_error(self.post_json("/api/pgn", {"start_fen": START_FEN, "moves": ["e2e5"]}), 400)

    def test_parse_board_helper(self) -> None:
        board = parse_board(f"  {START_FEN}  ")
        self.assertEqual(board.fen(), START_FEN)
        with self.assertRaises(BadRequest):
            parse_board("")
        with self.assertRaises(BadRequest):
            parse_board(123)  # type: ignore[arg-type]


# ====================================================================== распознавание
class TestMobileVision(MobileAppCase):
    @classmethod
    def setUpClass(cls) -> None:
        super().setUpClass()
        cls.needs_neo = NEO_SCREEN.exists()

    def _recognize(self, data: bytes, filename: str = "board.png", **form):
        payload = {"image": (io.BytesIO(data), filename)}
        payload.update({k: v for k, v in form.items()})
        return self.client.post("/api/recognize", data=payload, content_type="multipart/form-data")

    def test_recognize_neo_screenshot_auto(self) -> None:
        if not self.needs_neo:
            self.skipTest("нет data/test_screens/neo_initial.png")
        raw = NEO_SCREEN.read_bytes()
        resp = self._recognize(raw, "neo_initial.png")
        self.assertEqual(resp.status_code, 200, resp.get_data(as_text=True)[:400])
        data = resp.get_json()
        self.assertTrue(data["ok"])
        self.assertTrue(data["valid"])
        self.assertEqual(data["theme_id"], "chesscom:neo")
        self.assertEqual(data["orientation"], "white")
        self.assertEqual(data["turn"], "w")
        self.assertEqual(data["fen"], "rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq - 0 1")
        self.assertEqual(data["piece_count"], 32)
        self.assertGreaterEqual(data["confidence"], 0.9)
        self.assertEqual(data["warnings"], [])
        self.assertEqual(data["rect"], {"x": 640, "y": 220, "size": 640})
        self.assertEqual(data["image"], {"width": 1920, "height": 1080})
        self.assertTrue(data["detected"])
        self.assertEqual(len(data["alternatives"]), 3)
        self.assertEqual(data["alternatives"][0]["theme_id"], "chesscom:neo")
        self.assertEqual(data["alternatives"][0]["theme_label"], "Chess.com · Neo")

    def test_recognize_fixed_theme_and_orientation(self) -> None:
        if not self.needs_neo:
            self.skipTest("нет data/test_screens/neo_initial.png")
        raw = NEO_SCREEN.read_bytes()
        resp = self._recognize(raw, theme_id="chesscom:neo", orientation="white")
        self.assertEqual(resp.status_code, 200, resp.get_data(as_text=True)[:400])
        data = resp.get_json()
        self.assertEqual(data["fen"], "rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq - 0 1")
        self.assertTrue(data["valid"])
        self.assertEqual(data["alternatives"], [])

    def test_recognize_manual_crop_and_turn(self) -> None:
        if not self.needs_neo:
            self.skipTest("нет data/test_screens/neo_initial.png")
        raw = NEO_SCREEN.read_bytes()
        resp = self._recognize(
            raw, theme_id="chesscom:neo", orientation="black", turn="w", crop="640,220,640"
        )
        self.assertEqual(resp.status_code, 200, resp.get_data(as_text=True)[:400])
        data = resp.get_json()
        self.assertFalse(data["detected"])
        self.assertEqual(data["rect"], {"x": 640, "y": 220, "size": 640})
        self.assertEqual(data["orientation"], "black")
        self.assertEqual(data["turn"], "w")
        self.assertEqual(data["placement"], "RNBKQBNR/PPPPPPPP/8/8/8/8/pppppppp/rnbkqbnr")
        self.assertTrue(data["valid"])

    def test_recognize_board_not_found(self) -> None:
        resp = self._recognize(_png_bytes(), "empty.png")
        data = self.assert_error(resp, 422, "board_not_found")
        self.assertIn("рамк", data["error"].lower())

    def test_recognize_bad_requests(self) -> None:
        raw = _png_bytes()
        self.assert_error(self.client.post("/api/recognize", data={}, content_type="multipart/form-data"), 400, "bad_request")
        self.assert_error(self._recognize(b"", "empty.png"), 400, "bad_request")
        self.assert_error(self._recognize(b"not an image at all", "x.png"), 400, "bad_request")
        self.assert_error(self._recognize(raw, theme_id="no-such-theme"), 400, "bad_request")
        self.assert_error(self._recognize(raw, orientation="sideways"), 400, "bad_request")
        self.assert_error(self._recognize(raw, turn="x"), 400, "bad_request")
        self.assert_error(self._recognize(raw, crop="1,2"), 400, "bad_request")
        self.assert_error(self._recognize(raw, crop="a,b,c"), 400, "bad_request")

    def test_crop_is_clamped_to_image(self) -> None:
        if not self.needs_neo:
            self.skipTest("нет data/test_screens/neo_initial.png")
        raw = NEO_SCREEN.read_bytes()
        # Рамка выходит за границы — сервер прижимает её к изображению, не падая.
        resp = self._recognize(raw, theme_id="chesscom:neo", orientation="white", crop="9999,9999,640")
        self.assertEqual(resp.status_code, 200, resp.get_data(as_text=True)[:400])
        rect = resp.get_json()["rect"]
        self.assertEqual(rect, {"x": 1280, "y": 440, "size": 640})

    def test_exif_rotation_is_applied(self) -> None:
        """JPEG с EXIF-поворотом на 90° распознаётся так же, как исходник."""
        if not self.needs_neo:
            self.skipTest("нет data/test_screens/neo_initial.png")
        with Image.open(NEO_SCREEN) as im:
            rgb = im.convert("RGB")
            rotated = rgb.rotate(90, expand=True)  # 1080x1920, доска повёрнута
            exif = rotated.getexif()
            exif[0x0112] = 6  # Orientation: повернуть на 90° по часовой при отображении
            buf = io.BytesIO()
            rotated.save(buf, format="JPEG", quality=90, exif=exif)
        resp = self._recognize(buf.getvalue(), "photo.jpg", theme_id="chesscom:neo", orientation="white")
        self.assertEqual(resp.status_code, 200, resp.get_data(as_text=True)[:400])
        data = resp.get_json()
        self.assertEqual(data["image"], {"width": 1920, "height": 1080})
        self.assertEqual(data["placement"], "rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR")
        self.assertTrue(data["valid"])

    def test_placement_issues_helper(self) -> None:
        from mobile.vision import placement_issues

        self.assertEqual(placement_issues("rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR"), [])
        issues = placement_issues("8/8/8/8/8/8/8/8")
        self.assertTrue(any("король" in s.lower() for s in issues))
        issues = placement_issues("P7/8/8/8/8/8/8/Kk6")
        self.assertTrue(any("горизонтали" in s.lower() for s in issues))


# ====================================================================== движок (реальный Stockfish)
class TestMobileEngine(MobileAppCase):
    @classmethod
    def setUpClass(cls) -> None:
        try:
            cls.engine_path = find_engine()
        except EngineNotFound as exc:
            raise unittest.SkipTest(str(exc))
        cls.service = MobileEngineService(str(cls.engine_path), analysis_threads=1, analysis_hash=32)
        cls.vision = VisionService()
        cls.app = create_app(service=cls.service, vision=cls.vision)
        cls.app.config["TESTING"] = True
        cls.client = cls.app.test_client()
        status = cls.client.get("/api/status").get_json()
        if not status["engine"]["ready"]:
            cls.service.close()
            raise unittest.SkipTest(f"Stockfish не запустился: {status['engine'].get('error')}")

    def test_engine_status_ready(self) -> None:
        status = self.client.get("/api/status").get_json()
        self.assertTrue(status["engine"]["ready"])
        self.assertTrue(status["engine"]["name"])
        self.assertIsNone(status["engine"]["error"])

    def test_hint_initial_position(self) -> None:
        resp = self.post_json("/api/hint", {"fen": START_FEN, "multipv": 3, "depth": 8, "movetime_ms": 300})
        self.assertEqual(resp.status_code, 200, resp.get_data(as_text=True)[:300])
        data = resp.get_json()
        self.assertTrue(data["ok"])
        self.assertEqual(len(data["lines"]), 3)
        top = data["lines"][0]
        for key in ("uci", "san", "eval_text", "pv_san", "win_white", "cp_white", "mate_white", "depth"):
            self.assertIn(key, top)
        self.assertEqual(data["best_uci"], top["uci"])
        self.assertEqual(data["best_san"], top["san"])
        self.assertTrue(top["pv_san"])
        self.assertEqual(top["pv_san"][0], top["san"])
        self.assertRegex(data["eval_text"], r"^[+−]\d+\.\d{2}$")
        self.assertFalse(data["result"]["over"])
        self.assertEqual(len({line["uci"] for line in data["lines"]}), 3)

    def test_hint_mate_and_terminal(self) -> None:
        # Мат в 1: Qf7-... белые начинают? В MATE_FEN ход чёрных и мат уже стоит.
        mate_in_one = "6k1/5ppp/8/8/8/8/5PPP/R5K1 w - - 0 1"
        resp = self.post_json("/api/hint", {"fen": mate_in_one, "depth": 8, "movetime_ms": 300, "multipv": 1})
        self.assertEqual(resp.status_code, 200)
        data = resp.get_json()
        self.assertEqual(data["best_uci"], "a1a8")
        self.assertEqual(data["top_mate_white"], 1)
        self.assertEqual(data["eval_text"], "M1")
        self.assertIn("Ra8#", data["lines"][0]["pv_san"])

        resp = self.post_json("/api/hint", {"fen": MATE_FEN, "depth": 6, "movetime_ms": 200})
        self.assertEqual(resp.status_code, 200)
        data = resp.get_json()
        self.assertTrue(data["terminal"])
        self.assertTrue(data["result"]["over"])
        self.assertEqual(data["lines"], [])

    def test_hint_validation(self) -> None:
        self.assert_error(self.post_json("/api/hint", {"fen": "nope"}), 400)
        data = self.assert_error(self.post_json("/api/play/bot-move", {"fen": MATE_FEN}), 400)
        self.assertIn("завершена", data["error"].lower())

    def test_hint_clamps_limits(self) -> None:
        # Экстремальные значения не ломают запрос, а прижимаются к допустимым.
        resp = self.post_json("/api/hint", {"fen": START_FEN, "multipv": 99, "depth": 3, "movetime_ms": 1})
        self.assertEqual(resp.status_code, 200)
        data = resp.get_json()
        self.assertLessEqual(len(data["lines"]), 5)
        self.assertGreaterEqual(data["depth"], 1)
        self.assert_error(self.post_json("/api/hint", {"fen": START_FEN, "depth": "abc"}), 400)

    def test_grade_move_good_and_blunder(self) -> None:
        # 1. e4 — нормальный ход (теория/лучший), 1. f3 — сомнительный/плохой.
        resp = self.post_json(
            "/api/play/grade",
            {"fen_before": START_FEN, "move_uci": "e2e4", "depth": 8, "movetime_ms": 300, "multipv": 3},
        )
        self.assertEqual(resp.status_code, 200, resp.get_data(as_text=True)[:300])
        data = resp.get_json()
        grade = data["grade"]
        for key in ("key", "label_ru", "symbol", "color", "accuracy", "cp_loss", "explanation", "played_san"):
            self.assertIn(key, grade)
        self.assertEqual(data["move_san"], "e4")
        self.assertEqual(grade["played_san"], "e4")
        self.assertIn(grade["key"], ("book", "best", "great", "excellent", "good", "brilliant"))
        self.assertIn("eval_after", data)
        self.assertIn("eval_text", data["eval_after"])
        self.assertEqual(
            data["fen_after"], "rnbqkbnr/pppppppp/8/8/4P3/8/PPPP1PPP/RNBQKBNR b KQkq - 0 1"
        )
        self.assertFalse(data["result"]["over"])

        resp = self.post_json(
            "/api/play/grade",
            {"fen_before": BLUNDER_FEN, "move_uci": "d1d4", "depth": 8, "movetime_ms": 300, "multipv": 3},
        )
        self.assertEqual(resp.status_code, 200, resp.get_data(as_text=True)[:300])
        weak = resp.get_json()
        self.assertEqual(weak["grade"]["key"], "blunder")
        self.assertEqual(weak["grade"]["symbol"], "??")
        self.assertGreater(weak["grade"]["cp_loss"], 300)
        self.assertTrue(weak["best_san"])
        self.assertNotEqual(weak["best_uci"], "d1d4")
        self.assertTrue(weak["grade"]["explanation"])
        self.assertLess(weak["grade"]["accuracy"], 50)

        self.assert_error(self.post_json("/api/play/grade", {"fen_before": START_FEN, "move_uci": "e2e5"}), 400)
        self.assert_error(self.post_json("/api/play/grade", {"move_uci": "e2e4"}), 400)

    def test_grade_checkmate_has_no_cp_loss(self) -> None:
        fen = "6k1/5ppp/8/8/8/8/5PPP/R5K1 w - - 0 1"
        resp = self.post_json(
            "/api/play/grade",
            {"fen_before": fen, "move_uci": "a1a8", "depth": 6, "movetime_ms": 200},
        )
        self.assertEqual(resp.status_code, 200, resp.get_data(as_text=True)[:300])
        data = resp.get_json()
        self.assertTrue(data["result"]["over"])
        self.assertEqual(data["result"]["reason"], "checkmate")
        self.assertEqual(data["grade"]["key"], "best")
        self.assertEqual(data["eval_after"]["eval_text"], "#")

    def test_bot_move_replies_legally(self) -> None:
        resp = self.post_json(
            "/api/play/bot-move",
            {
                "fen": "rnbqkbnr/pppppppp/8/8/4P3/8/PPPP1PPP/RNBQKBNR b KQkq - 0 1",
                "skill_level": 8,
                "bot_movetime_ms": 200,
            },
        )
        self.assertEqual(resp.status_code, 200, resp.get_data(as_text=True)[:300])
        data = resp.get_json()
        board = chess.Board(data["fen_before"])
        move = chess.Move.from_uci(data["move_uci"])
        self.assertIn(move, board.legal_moves)
        self.assertEqual(board.san(move), data["move_san"])
        self.assertNotEqual(data["fen_after"], data["fen_before"])
        self.assertEqual(data["position"]["fen"], data["fen_after"])
        self.assertEqual(data["skill_level"], 8)
        self.assertFalse(data["result"]["over"])
        self.assertIn("eval_text", data["eval"])
        self.assertIn("legal", data["position"])

    def test_bot_move_respects_skill_zero(self) -> None:
        resp = self.post_json(
            "/api/play/bot-move",
            {"fen": "rnbqkbnr/pppppppp/8/8/4P3/8/PPPP1PPP/RNBQKBNR b KQkq - 0 1", "skill_level": 0, "bot_movetime_ms": 60},
        )
        self.assertEqual(resp.status_code, 200)
        data = resp.get_json()
        self.assertEqual(data["skill_level"], 0)
        self.assertIn(chess.Move.from_uci(data["move_uci"]), chess.Board(data["fen_before"]).legal_moves)

    def test_bot_depth_parameter(self) -> None:
        resp = self.post_json(
            "/api/play/bot-move",
            {"fen": "rnbqkbnr/pppppppp/8/8/4P3/8/PPPP1PPP/RNBQKBNR b KQkq - 0 1", "skill_level": 5, "bot_depth": 4, "bot_movetime_ms": 200},
        )
        self.assertEqual(resp.status_code, 200, resp.get_data(as_text=True)[:300])
        self.assertGreaterEqual(resp.get_json()["depth"], 1)

    def test_engine_unavailable_returns_503(self) -> None:
        bogus = MobileEngineService(str(ROOT / "engine" / "definitely-missing-stockfish.exe"))
        app = create_app(service=bogus, vision=self.vision)
        app.config["TESTING"] = True
        client = app.test_client()
        try:
            data = client.get("/api/status").get_json()
            self.assertFalse(data["engine"]["ready"])
            self.assertTrue(data["engine"]["error"])
            resp = client.post("/api/hint", json={"fen": START_FEN})
            self.assertEqual(resp.status_code, 503)
            self.assertEqual(resp.get_json()["code"], "engine_unavailable")
        finally:
            bogus.close()

    def test_full_mini_game_and_pgn(self) -> None:
        """Партия человека против бота: 4 полухода, затем PGN."""
        fen = START_FEN
        moves = []
        for human_uci in ("e2e4", "g1f3"):
            applied = self.post_json("/api/apply-move", {"fen": fen, "move_uci": human_uci}).get_json()
            moves.append(applied["move_uci"])
            fen = applied["fen"]
            graded = self.post_json(
                "/api/play/grade",
                {"fen_before": applied["fen_before"], "move_uci": applied["move_uci"], "depth": 6, "movetime_ms": 200},
            ).get_json()
            self.assertEqual(graded["fen_after"], fen)
            bot = self.post_json(
                "/api/play/bot-move", {"fen": fen, "skill_level": 5, "bot_movetime_ms": 150}
            ).get_json()
            moves.append(bot["move_uci"])
            fen = bot["fen_after"]
        self.assertEqual(len(moves), 4)
        pgn = self.post_json("/api/pgn", {"start_fen": START_FEN, "moves": moves}).get_json()["pgn"]
        self.assertIn("1. e4", pgn)
        self.assertIn("2. Nf3", pgn)
        self.assertEqual(chess.Board(fen).fullmove_number, 3)


if __name__ == "__main__":
    unittest.main(verbosity=2)
