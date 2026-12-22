"""Тесты распознавания: поиск доски и фигур на синтетических скриншотах."""
from __future__ import annotations

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import cv2
import numpy as np

from chess_vision.board_detect import detect_board
from chess_vision.piece_recognizer import PieceRecognizer, load_themes

SCREENS = ROOT / "data" / "test_screens"


def parse_truth(path: Path) -> dict:
    data: dict[str, str] = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        if "=" in line:
            k, v = line.split("=", 1)
            data[k.strip()] = v.strip()
    return {
        "name": path.stem,
        "x": int(data["x"]),
        "y": int(data["y"]),
        "size": int(data["size"]),
        "theme": data["theme"],
        "orientation": data["orientation"],
        "placement": data["fen"].split()[0],
    }


class TestVision(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.recognizer = PieceRecognizer()
        cls.truths = [parse_truth(p) for p in sorted(SCREENS.glob("*.txt"))]

    def test_themes_loaded(self) -> None:
        themes = load_themes()
        self.assertGreaterEqual(len(themes), 17)
        ids = {t.id for t in themes}
        self.assertIn("chesscom:neo", ids)
        self.assertIn("lichess:cburnett", ids)

    def test_board_detection_and_recognition_on_all_screens(self) -> None:
        self.assertTrue(self.truths, "нет тестовых скриншотов")
        for truth in self.truths:
            with self.subTest(screen=truth["name"]):
                img = cv2.imread(str(SCREENS / f"{truth['name']}.png"))
                self.assertIsNotNone(img)
                self.assertEqual(img.shape[:2], (1080, 1920))
                cand = detect_board(img)
                self.assertIsNotNone(cand, "доска не найдена")
                rect = cand.rect
                self.assertLessEqual(abs(rect.x - truth["x"]), 2, f"x: {rect.x} vs {truth['x']}")
                self.assertLessEqual(abs(rect.y - truth["y"]), 2, f"y: {rect.y} vs {truth['y']}")
                self.assertLessEqual(abs(rect.size - truth["size"]), 2, f"size: {rect.size} vs {truth['size']}")
                self.assertGreater(cand.purity, 0.6)
                x, y, s = truth["x"], truth["y"], truth["size"]
                crop = img[y : y + s, x : x + s]
                pos = self.recognizer.recognize(crop, truth["theme"], truth["orientation"], "w")
                self.assertEqual(pos.board_fen, truth["placement"])
                self.assertGreater(pos.confidence, 0.9)

    def test_auto_detect_theme_and_orientation(self) -> None:
        # Дорогой тест (перебор всех тем), поэтому проверяем несколько характерных экранов.
        names = {"neo_initial", "cburnett_mid_flipped", "wood_small_567"}
        for truth in self.truths:
            if truth["name"] not in names:
                continue
            with self.subTest(screen=truth["name"]):
                img = cv2.imread(str(SCREENS / f"{truth['name']}.png"))
                x, y, s = truth["x"], truth["y"], truth["size"]
                crop = img[y : y + s, x : x + s]
                pos, ranking = self.recognizer.auto_detect(crop)
                self.assertTrue(ranking)
                self.assertEqual(pos.theme_id, truth["theme"])
                self.assertEqual(pos.orientation, truth["orientation"])
                self.assertEqual(pos.board_fen, truth["placement"])
                self.assertGreater(pos.confidence, 0.9)

    def test_recognizer_rejects_blank_board(self) -> None:
        blank = np.full((400, 400, 3), (200, 200, 200), dtype=np.uint8)
        pos = self.recognizer.recognize(blank, "chesscom:neo", "white", "w")
        self.assertEqual(pos.piece_count, 0)


if __name__ == "__main__":
    unittest.main()
