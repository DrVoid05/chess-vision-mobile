"""Распознавание шахматной доски по скриншоту/фото для мобильной версии."""
from __future__ import annotations

import io
import json
import threading
from pathlib import Path

import cv2
import numpy as np

from chess_vision.board_detect import BoardRect, detect_board
from chess_vision.piece_recognizer import ASSETS_DIR, PieceRecognizer
from chess_vision.session import infer_castling_rights
from .service import BadRequest


class BoardNotFound(BadRequest):
    """Доска не найдена на изображении."""


def load_theme_list(assets_dir: Path | None = None) -> list[dict]:
    root = assets_dir or ASSETS_DIR
    manifest = json.loads((root / "manifest.json").read_text(encoding="utf-8"))
    return [
        {
            "id": t["id"],
            "label": t["label"],
            "source": t["source"],
            "theme": t["theme"],
            "path": t["path"],
        }
        for t in manifest.get("themes", [])
    ]


def _decode_image(data: bytes) -> np.ndarray:
    """Декодирует изображение в BGR с учётом EXIF-ориентации (если есть Pillow)."""
    if not data:
        raise BadRequest("Файл изображения пуст")
    try:
        from PIL import Image, ImageOps

        with Image.open(io.BytesIO(data)) as im:
            im = ImageOps.exif_transpose(im)
            if im.mode in ("RGBA", "LA", "P"):
                rgba = im.convert("RGBA")
                background = Image.new("RGBA", rgba.size, (24, 26, 32, 255))
                im = Image.alpha_composite(background, rgba)
            im = im.convert("RGB")
            arr = np.asarray(im)
        bgr = arr[:, :, ::-1].copy()
        if bgr.size > 0:
            return bgr
    except BadRequest:
        raise
    except Exception:
        pass
    arr = np.frombuffer(data, dtype=np.uint8)
    img = cv2.imdecode(arr, cv2.IMREAD_COLOR)
    if img is None:
        raise BadRequest("Не удалось прочитать изображение. Загрузите PNG, JPG или WebP.")
    return img


def placement_issues(placement: str) -> list[str]:
    """Проверяет распознанную расстановку и возвращает список проблем."""
    rows = placement.split("/")
    issues: list[str] = []
    if len(rows) != 8:
        return ["Не удалось собрать расстановку 8×8"]
    flat = [ch for row in rows for ch in row if ch not in "12345678"]
    if flat.count("K") != 1 or flat.count("k") != 1:
        issues.append(
            "Нужен ровно один белый и один чёрный король — проверьте тему фигур, ориентацию или рамку доски."
        )
    if any(ch in "Pp" for ch in rows[0] + rows[7]):
        issues.append("Пешки стоят на 1-й или 8-й горизонтали — похоже, тема или ориентация выбраны неверно.")
    if sum(1 for ch in flat if ch.isupper()) > 16 or sum(1 for ch in flat if ch.islower()) > 16:
        issues.append("Слишком много фигур одного цвета — проверьте тему фигур.")
    if sum(1 for ch in flat if ch == "P") > 8 or sum(1 for ch in flat if ch == "p") > 8:
        issues.append("Слишком много пешек — проверьте тему фигур.")
    return issues


def _parse_crop(crop: Any, width: int, height: int) -> BoardRect | None:
    if crop in (None, ""):
        return None
    try:
        if isinstance(crop, str):
            parts = [int(round(float(p.strip()))) for p in crop.split(",")]
        elif isinstance(crop, dict):
            parts = [int(round(float(crop[k]))) for k in ("x", "y", "size")]
        else:
            raise ValueError
        if len(parts) != 3:
            raise ValueError
    except (TypeError, ValueError, KeyError):
        raise BadRequest("Неверный формат рамки: ожидается crop=x,y,size") from None
    x, y, size = parts
    size = max(32, min(size, width, height))
    x = max(0, min(x, width - size))
    y = max(0, min(y, height - size))
    return BoardRect(x, y, size)


class VisionService:
    """Потокобезопасное распознавание доски и фигур (шаблоны кешируются)."""

    def __init__(self, assets_dir: Path | None = None):
        self.assets_dir = Path(assets_dir) if assets_dir else ASSETS_DIR
        self.recognizer = PieceRecognizer(self.assets_dir)
        self.themes = load_theme_list(self.assets_dir)
        self.theme_by_id = {t["id"]: t for t in self.themes}
        self._lock = threading.Lock()

    def _recognize_board(self, board_bgr: np.ndarray, theme_id: str, orientation: str):
        """Возвращает (RecognizedPosition, ranking) с учётом фиксированных темы/ориентации."""
        rec = self.recognizer
        if theme_id != "auto" and orientation != "auto":
            pos = rec.recognize(board_bgr, theme_id, orientation)
            return pos, []
        if theme_id == "auto" and orientation == "auto":
            return rec.auto_detect(board_bgr)
        themes = [theme_id] if theme_id != "auto" else None
        pos, ranking = rec.auto_detect(board_bgr, themes=themes)
        if orientation == "auto":
            return pos, ranking
        candidates = [r for r in ranking if r["orientation"] == orientation]
        if not candidates:
            raise BadRequest("Не удалось определить позицию для выбранной ориентации")
        best = max(candidates, key=lambda r: r["score"])
        pos = rec.recognize(board_bgr, best["theme_id"], orientation)
        return pos, ranking

    def recognize(
        self,
        data: bytes,
        *,
        theme_id: str = "auto",
        orientation: str = "auto",
        turn: str | None = None,
        crop: Any = None,
    ) -> dict:
        theme_id = (theme_id or "auto").strip()
        orientation = (orientation or "auto").strip().lower()
        if theme_id != "auto" and theme_id not in self.theme_by_id:
            raise BadRequest("Неизвестный набор фигур")
        if orientation not in ("auto", "white", "black"):
            raise BadRequest("Ориентация должна быть auto, white или black")
        if turn not in (None, "", "w", "b"):
            raise BadRequest("Очередь хода должна быть w или b")

        img = _decode_image(data)
        height, width = img.shape[:2]
        manual_rect = _parse_crop(crop, width, height)
        if manual_rect is not None:
            rect = manual_rect
            detect_meta = None
        else:
            cand = detect_board(img)
            if cand is None:
                raise BoardNotFound(
                    "Доска не найдена на изображении. Поправьте рамку вручную или загрузите скриншот, где доска видна целиком."
                )
            rect = cand.rect
            detect_meta = {
                "purity": round(float(cand.purity), 3),
                "line_score": round(float(cand.line_score), 1),
                "score": round(float(cand.score), 2),
            }
            if rect.x + rect.size > width or rect.y + rect.size > height or rect.size < 32:
                raise BoardNotFound("Найденная область доски выходит за границы изображения. Поправьте рамку вручную.")

        board_bgr = np.ascontiguousarray(rect.crop(img))
        with self._lock:
            pos, ranking = self._recognize_board(board_bgr, theme_id, orientation)

        placement = pos.board_fen
        fen_turn = turn if turn in ("w", "b") else ("w" if pos.orientation == "white" else "b")
        castling = infer_castling_rights(placement) or "-"
        fen = f"{placement} {fen_turn} {castling} - 0 1"
        issues = placement_issues(placement)
        warnings: list[str] = []
        if issues:
            warnings.extend(issues)
        elif pos.confidence < 0.72:
            warnings.append(
                f"Низкая уверенность распознавания ({pos.confidence * 100:.0f}%). Проверьте расстановку и при необходимости поправьте её в редакторе."
            )
        if pos.piece_count == 0:
            warnings.append("На доске не найдено ни одной фигуры.")

        alternatives = []
        for item in ranking[:3]:
            label = self.theme_by_id.get(item["theme_id"], {}).get("label", item["theme_id"])
            alternatives.append(
                {
                    "theme_id": item["theme_id"],
                    "theme_label": label,
                    "orientation": item["orientation"],
                    "score": round(float(item["score"]), 3),
                    "mean_sim": round(float(item["mean_sim"]), 3),
                }
            )

        return {
            "ok": True,
            "fen": fen,
            "placement": placement,
            "turn": fen_turn,
            "theme_id": pos.theme_id,
            "theme_label": self.theme_by_id.get(pos.theme_id, {}).get("label", pos.theme_id),
            "orientation": pos.orientation,
            "confidence": round(float(pos.confidence), 3),
            "piece_count": int(pos.piece_count),
            "valid": not issues,
            "warnings": warnings,
            "rect": rect.as_dict(),
            "image": {"width": int(width), "height": int(height)},
            "detected": detect_meta is not None,
            "detect": detect_meta,
            "alternatives": alternatives,
        }
