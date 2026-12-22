"""Захват экрана, захват отдельного окна и преобразование координат доски."""
from __future__ import annotations

import ctypes
import math
import os
import sys
from dataclasses import dataclass

import cv2
import numpy as np
from PySide6.QtCore import Qt
from PySide6.QtGui import QGuiApplication, QImage


@dataclass
class WindowInfo:
    """Видимое окно верхнего уровня (Windows). Координаты — физические пиксели экрана."""

    hwnd: int
    title: str
    class_name: str = ""
    process: str = ""
    x: int = 0
    y: int = 0
    width: int = 0
    height: int = 0
    minimized: bool = False

    @property
    def rect(self) -> tuple[int, int, int, int]:
        return self.x, self.y, self.width, self.height

    def label(self) -> str:
        if self.process:
            return f"{self.title} — {self.process}"
        return self.title


# ------------------------------------------------------------------ Win32 (ctypes)
if sys.platform == "win32":
    from ctypes import wintypes

    _user32 = ctypes.windll.user32
    _gdi32 = ctypes.windll.gdi32
    _kernel32 = ctypes.windll.kernel32
    try:
        _dwmapi = ctypes.windll.dwmapi
    except Exception:  # pragma: no cover — старые Windows
        _dwmapi = None

    _WNDENUMPROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

    _user32.EnumWindows.argtypes = [_WNDENUMPROC, wintypes.LPARAM]
    _user32.EnumWindows.restype = wintypes.BOOL
    _user32.IsWindow.argtypes = [wintypes.HWND]
    _user32.IsWindow.restype = wintypes.BOOL
    _user32.IsWindowVisible.argtypes = [wintypes.HWND]
    _user32.IsWindowVisible.restype = wintypes.BOOL
    _user32.IsIconic.argtypes = [wintypes.HWND]
    _user32.IsIconic.restype = wintypes.BOOL
    _user32.GetWindowTextLengthW.argtypes = [wintypes.HWND]
    _user32.GetWindowTextLengthW.restype = ctypes.c_int
    _user32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
    _user32.GetWindowTextW.restype = ctypes.c_int
    _user32.GetClassNameW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
    _user32.GetClassNameW.restype = ctypes.c_int
    _user32.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
    _user32.GetWindowRect.restype = wintypes.BOOL
    _user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
    _user32.GetWindowThreadProcessId.restype = wintypes.DWORD
    _user32.GetWindowLongW.argtypes = [wintypes.HWND, ctypes.c_int]
    _user32.GetWindowLongW.restype = ctypes.c_long
    _user32.GetWindowDC.argtypes = [wintypes.HWND]
    _user32.GetWindowDC.restype = wintypes.HDC
    _user32.ReleaseDC.argtypes = [wintypes.HWND, wintypes.HDC]
    _user32.PrintWindow.argtypes = [wintypes.HWND, wintypes.HDC, wintypes.UINT]
    _user32.PrintWindow.restype = wintypes.BOOL
    _user32.SetWindowDisplayAffinity.argtypes = [wintypes.HWND, wintypes.DWORD]
    _user32.SetWindowDisplayAffinity.restype = wintypes.BOOL

    _gdi32.CreateCompatibleDC.argtypes = [wintypes.HDC]
    _gdi32.CreateCompatibleDC.restype = wintypes.HDC
    _gdi32.CreateCompatibleBitmap.argtypes = [wintypes.HDC, ctypes.c_int, ctypes.c_int]
    _gdi32.CreateCompatibleBitmap.restype = wintypes.HBITMAP
    _gdi32.SelectObject.argtypes = [wintypes.HDC, wintypes.HGDIOBJ]
    _gdi32.SelectObject.restype = wintypes.HGDIOBJ
    _gdi32.DeleteObject.argtypes = [wintypes.HGDIOBJ]
    _gdi32.DeleteObject.restype = wintypes.BOOL
    _gdi32.DeleteDC.argtypes = [wintypes.HDC]
    _gdi32.DeleteDC.restype = wintypes.BOOL
    _gdi32.BitBlt.argtypes = [wintypes.HDC, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, wintypes.HDC, ctypes.c_int, ctypes.c_int, wintypes.DWORD]
    _gdi32.BitBlt.restype = wintypes.BOOL
    _gdi32.GetDIBits.argtypes = [wintypes.HDC, wintypes.HBITMAP, wintypes.UINT, wintypes.UINT, ctypes.c_void_p, ctypes.c_void_p, wintypes.UINT]
    _gdi32.GetDIBits.restype = ctypes.c_int

    _kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    _kernel32.OpenProcess.restype = wintypes.HANDLE
    _kernel32.QueryFullProcessImageNameW.argtypes = [wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR, ctypes.POINTER(wintypes.DWORD)]
    _kernel32.QueryFullProcessImageNameW.restype = wintypes.BOOL
    _kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    _kernel32.CloseHandle.restype = wintypes.BOOL

    if _dwmapi is not None:
        _dwmapi.DwmGetWindowAttribute.argtypes = [wintypes.HWND, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD]
        _dwmapi.DwmGetWindowAttribute.restype = ctypes.c_long

    class _BITMAPINFOHEADER(ctypes.Structure):
        _fields_ = [
            ("biSize", wintypes.DWORD),
            ("biWidth", wintypes.LONG),
            ("biHeight", wintypes.LONG),
            ("biPlanes", wintypes.WORD),
            ("biBitCount", wintypes.WORD),
            ("biCompression", wintypes.DWORD),
            ("biSizeImage", wintypes.DWORD),
            ("biXPelsPerMeter", wintypes.LONG),
            ("biYPelsPerMeter", wintypes.LONG),
            ("biClrUsed", wintypes.DWORD),
            ("biClrImportant", wintypes.DWORD),
        ]

    _DWMWA_CLOAKED = 14
    _GWL_EXSTYLE = -20
    _WS_EX_TOOLWINDOW = 0x00000080
    _PW_RENDERFULLCONTENT = 2
    _SRCCOPY = 0x00CC0020
    _PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
    # Служебные окна оболочки Windows, которые не интересны как источник захвата.
    _SKIP_CLASSES = {
        "Progman",
        "WorkerW",
        "Shell_TrayWnd",
        "Shell_SecondaryTrayWnd",
        "Windows.UI.Core.CoreWindow",
        "ForegroundStaging",
        "MultitaskingViewFrame",
    }


def exclude_window_from_capture(hwnd: int) -> bool:
    """Исключает окно из захвата экрана (WDA_EXCLUDEFROMCAPTURE, Windows 10 2004+)."""
    if sys.platform != "win32" or not hwnd:
        return False
    try:
        return bool(_user32.SetWindowDisplayAffinity(hwnd, 0x11))
    except Exception:
        return False


def window_process_name(hwnd: int) -> str:
    """Имя исполняемого файла процесса, которому принадлежит окно (например, chrome.exe)."""
    if sys.platform != "win32" or not hwnd:
        return ""
    try:
        pid = wintypes.DWORD(0)
        _user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        if not pid.value:
            return ""
        handle = _kernel32.OpenProcess(_PROCESS_QUERY_LIMITED_INFORMATION, False, pid.value)
        if not handle:
            return ""
        try:
            buf = ctypes.create_unicode_buffer(1024)
            size = wintypes.DWORD(1024)
            if _kernel32.QueryFullProcessImageNameW(handle, 0, buf, ctypes.byref(size)):
                return buf.value.replace("/", "\\").rsplit("\\", 1)[-1]
        finally:
            _kernel32.CloseHandle(handle)
    except Exception:
        pass
    return ""


def window_info(hwnd: int) -> WindowInfo | None:
    """Информация о конкретном окне по его дескриптору."""
    if sys.platform != "win32" or not hwnd:
        return None
    try:
        rect = wintypes.RECT()
        if not _user32.GetWindowRect(hwnd, ctypes.byref(rect)):
            return None
        n = _user32.GetWindowTextLengthW(hwnd)
        title_buf = ctypes.create_unicode_buffer(max(1, n + 1))
        _user32.GetWindowTextW(hwnd, title_buf, n + 1)
        cls_buf = ctypes.create_unicode_buffer(256)
        _user32.GetClassNameW(hwnd, cls_buf, 256)
        return WindowInfo(
            hwnd=int(hwnd),
            title=title_buf.value.strip(),
            class_name=cls_buf.value,
            process=window_process_name(hwnd),
            x=int(rect.left),
            y=int(rect.top),
            width=int(rect.right - rect.left),
            height=int(rect.bottom - rect.top),
            minimized=bool(_user32.IsIconic(hwnd)),
        )
    except Exception:
        return None


def list_windows(exclude_pid: int | None = None) -> list[WindowInfo]:
    """Список видимых окон верхнего уровня с заголовком (кроме окон текущего процесса)."""
    if sys.platform != "win32":
        return []
    if exclude_pid is None:
        exclude_pid = os.getpid()
    result: list[WindowInfo] = []

    def _callback(hwnd, _lparam):
        try:
            if not _user32.IsWindowVisible(hwnd) or _user32.IsIconic(hwnd):
                return True
            ex = _user32.GetWindowLongW(hwnd, _GWL_EXSTYLE)
            if ex & _WS_EX_TOOLWINDOW:
                return True
            if _user32.GetWindowTextLengthW(hwnd) <= 0:
                return True
            cloaked = wintypes.DWORD(0)
            if _dwmapi is not None:
                try:
                    if _dwmapi.DwmGetWindowAttribute(hwnd, _DWMWA_CLOAKED, ctypes.byref(cloaked), ctypes.sizeof(cloaked)) == 0 and cloaked.value:
                        return True
                except Exception:
                    pass
            pid = wintypes.DWORD(0)
            _user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
            if exclude_pid and pid.value == exclude_pid:
                return True
            info = window_info(int(hwnd))
            if info is None or not info.title or info.width < 120 or info.height < 80:
                return True
            if info.class_name in _SKIP_CLASSES:
                return True
            result.append(info)
        except Exception:
            pass
        return True

    try:
        _user32.EnumWindows(_WNDENUMPROC(_callback), 0)
    except Exception:
        return []
    result.sort(key=lambda w: w.title.lower())
    return result


def find_window(title: str | None, process: str | None = None, exclude_pid: int | None = None) -> WindowInfo | None:
    """Ищет окно по заголовку (точное совпадение, затем вхождение подстроки) и имени процесса."""
    if not title or not title.strip():
        return None
    title_l = title.strip().lower()
    proc_l = (process or "").strip().lower()
    windows = [w for w in list_windows(exclude_pid=exclude_pid) if not proc_l or w.process.lower() == proc_l]
    exact = [w for w in windows if w.title.lower() == title_l]
    if exact:
        return max(exact, key=lambda w: w.width * w.height)
    partial = [w for w in windows if title_l in w.title.lower()]
    if partial:
        return max(partial, key=lambda w: w.width * w.height)
    return None


def window_exists(hwnd: int) -> bool:
    """Окно (дескриптор) ещё существует — даже если свёрнуто или скрыто."""
    if sys.platform != "win32" or not hwnd:
        return False
    try:
        return bool(_user32.IsWindow(hwnd))
    except Exception:
        return False


def window_alive(hwnd: int) -> bool:
    """Окно ещё существует, видимо и не свёрнуто."""
    if sys.platform != "win32" or not hwnd:
        return False
    try:
        return bool(_user32.IsWindow(hwnd) and _user32.IsWindowVisible(hwnd) and not _user32.IsIconic(hwnd))
    except Exception:
        return False


_DWMWA_EXTENDED_FRAME_BOUNDS = 9


def _visible_rect_physical(hwnd: int) -> tuple[int, int, int, int] | None:
    """Физический прямоугольник видимой части окна: (x, y, w, h).

    На Windows 10/11 GetWindowRect включает невидимую рамку изменения размера
    (~8 px слева/справа/снизу). Видимая часть берётся из DWM (extended frame bounds),
    чтобы снимок окна и координаты оверлея совпадали с тем, что видит пользователь.
    """
    if sys.platform != "win32" or not hwnd:
        return None
    try:
        rect = wintypes.RECT()
        if not _user32.GetWindowRect(hwnd, ctypes.byref(rect)):
            return None
        left, top, right, bottom = int(rect.left), int(rect.top), int(rect.right), int(rect.bottom)
        if _dwmapi is not None:
            try:
                ext = wintypes.RECT()
                if _dwmapi.DwmGetWindowAttribute(hwnd, _DWMWA_EXTENDED_FRAME_BOUNDS, ctypes.byref(ext), ctypes.sizeof(ext)) == 0:
                    el, et, er, eb = int(ext.left), int(ext.top), int(ext.right), int(ext.bottom)
                    if er > el and eb > et:
                        left, top, right, bottom = el, et, er, eb
            except Exception:
                pass
        if right <= left or bottom <= top:
            return None
        return left, top, right - left, bottom - top
    except Exception:
        return None


def is_window_minimized(hwnd: int) -> bool:
    if sys.platform != "win32" or not hwnd:
        return False
    try:
        return bool(_user32.IsIconic(hwnd))
    except Exception:
        return False


def physical_to_logical_rect(x: int, y: int, w: int, h: int) -> tuple[int, int, int, int]:
    """Физические пиксели экрана -> логические координаты Qt (с учётом масштаба DPI)."""
    screens = QGuiApplication.screens()
    primary = QGuiApplication.primaryScreen()
    if not screens or primary is None:
        return int(x), int(y), int(w), int(h)
    pdpr = float(primary.devicePixelRatio() or 1.0)
    cx, cy = x + w / 2.0, y + h / 2.0
    for s in screens:
        geo = s.geometry()
        dpr = float(s.devicePixelRatio() or 1.0)
        px0, py0 = geo.x() * pdpr, geo.y() * pdpr
        if px0 <= cx < px0 + geo.width() * dpr and py0 <= cy < py0 + geo.height() * dpr:
            lx = geo.x() + (x - px0) / dpr
            ly = geo.y() + (y - py0) / dpr
            return int(round(lx)), int(round(ly)), int(round(w / dpr)), int(round(h / dpr))
    return int(round(x / pdpr)), int(round(y / pdpr)), int(round(w / pdpr)), int(round(h / pdpr))


def window_logical_rect(hwnd: int) -> tuple[int, int, int, int] | None:
    """Логический прямоугольник видимой части окна на экране (x, y, ширина, высота) или None."""
    if sys.platform != "win32" or not hwnd:
        return None
    try:
        vis = _visible_rect_physical(hwnd)
        if vis is None:
            return None
        return physical_to_logical_rect(*vis)
    except Exception:
        return None


def _bitmap_region_to_bgr(hdc_mem, hbmp, w: int, h: int) -> np.ndarray | None:
    """Читает пиксели HBITMAP (32 бита, BGRA) в BGR-массив. Bitmap не должен быть выбран в DC."""
    bmi = _BITMAPINFOHEADER()
    bmi.biSize = ctypes.sizeof(_BITMAPINFOHEADER)
    bmi.biWidth = int(w)
    bmi.biHeight = -int(h)  # top-down
    bmi.biPlanes = 1
    bmi.biBitCount = 32
    bmi.biCompression = 0  # BI_RGB
    buf = (ctypes.c_ubyte * (w * h * 4))()
    lines = _gdi32.GetDIBits(hdc_mem, hbmp, 0, h, buf, ctypes.byref(bmi), 0)
    if lines == 0:
        return None
    arr = np.frombuffer(buf, dtype=np.uint8).reshape(h, w, 4)
    return cv2.cvtColor(arr, cv2.COLOR_BGRA2BGR)


def _looks_blank(img: np.ndarray) -> bool:
    """Почти полностью чёрный/однотонный кадр — типичный признак неудачного PrintWindow."""
    return bool(img.size == 0 or (float(img.max()) < 4.0) or (float(img.std()) < 1.0 and float(img.mean()) < 4.0))


def grab_window_bgr(hwnd: int) -> np.ndarray | None:
    """Снимок окна в виде BGR-массива OpenCV (PrintWindow с запасным BitBlt).

    PrintWindow с флагом PW_RENDERFULLCONTENT захватывает и перекрытые (occluded)
    окна современных приложений с аппаратным рендерингом. Если окно вернуло пустой
    кадр, пробуем скопировать видимую область с оконного DC.
    """
    if sys.platform != "win32" or not hwnd:
        return None
    try:
        if _user32.IsIconic(hwnd):
            return None
        rect = wintypes.RECT()
        if not _user32.GetWindowRect(hwnd, ctypes.byref(rect)):
            return None
        rl, rt = int(rect.left), int(rect.top)
        w, h = int(rect.right - rect.left), int(rect.bottom - rect.top)
        if w < 16 or h < 16 or w > 16000 or h > 16000:
            return None
        hdc_win = _user32.GetWindowDC(hwnd)
        if not hdc_win:
            return None
        hdc_mem = _gdi32.CreateCompatibleDC(hdc_win)
        hbmp = _gdi32.CreateCompatibleBitmap(hdc_win, w, h)
        if not hdc_mem or not hbmp:
            if hdc_mem:
                _gdi32.DeleteDC(hdc_mem)
            if hbmp:
                _gdi32.DeleteObject(hbmp)
            _user32.ReleaseDC(hwnd, hdc_win)
            return None
        img: np.ndarray | None = None
        try:
            old = _gdi32.SelectObject(hdc_mem, hbmp)
            try:
                ok = bool(_user32.PrintWindow(hwnd, hdc_mem, _PW_RENDERFULLCONTENT))
                if not ok:
                    ok = bool(_user32.PrintWindow(hwnd, hdc_mem, 0))
            finally:
                _gdi32.SelectObject(hdc_mem, old)
            if ok:
                img = _bitmap_region_to_bgr(hdc_mem, hbmp, w, h)
            if img is None or _looks_blank(img):
                old = _gdi32.SelectObject(hdc_mem, hbmp)
                try:
                    _gdi32.BitBlt(hdc_mem, 0, 0, w, h, hdc_win, 0, 0, _SRCCOPY)
                finally:
                    _gdi32.SelectObject(hdc_mem, old)
                img2 = _bitmap_region_to_bgr(hdc_mem, hbmp, w, h)
                if img2 is not None and not _looks_blank(img2):
                    img = img2
        finally:
            _gdi32.DeleteObject(hbmp)
            _gdi32.DeleteDC(hdc_mem)
            _user32.ReleaseDC(hwnd, hdc_win)
        if img is None or img.size == 0:
            return None
        # Обрезаем невидимую рамку изменения размера, чтобы кадр совпадал
        # с видимой частью окна (и с координатами оверлея).
        vis = _visible_rect_physical(hwnd)
        if vis is not None:
            vx, vy, vw, vh = vis
            x0, y0 = vx - rl, vy - rt
            ih, iw = img.shape[:2]
            if 0 <= x0 < iw and 0 <= y0 < ih and x0 + vw <= iw and y0 + vh <= ih and vw >= 16 and vh >= 16:
                img = np.ascontiguousarray(img[y0 : y0 + vh, x0 : x0 + vw])
        return img
    except Exception:
        return None


def screens_info() -> list[dict]:
    out = []
    for i, s in enumerate(QGuiApplication.screens()):
        g = s.geometry()
        out.append({"index": i, "name": s.name(), "x": g.x(), "y": g.y(), "width": g.width(), "height": g.height(), "dpr": s.devicePixelRatio()})
    return out


def screen_by_index(index: int):
    screens = QGuiApplication.screens()
    if not screens:
        return None
    return screens[max(0, min(int(index), len(screens) - 1))]


def grab_screen_bgr(index: int = 0) -> np.ndarray | None:
    """Снимок выбранного монитора в виде BGR-массива OpenCV (или None)."""
    screen = screen_by_index(index)
    if screen is None:
        return None
    pix = screen.grabWindow(0)
    if pix.isNull():
        return None
    img = pix.toImage().convertToFormat(QImage.Format_BGR888)
    w, h = img.width(), img.height()
    if w <= 0 or h <= 0:
        return None
    bpl = img.bytesPerLine()
    buf = np.frombuffer(img.constBits(), dtype=np.uint8, count=bpl * h)
    arr = buf.reshape(h, bpl)[:, : w * 3].reshape(h, w, 3).copy()
    return arr


def bgr_to_qimage(img_bgr: np.ndarray) -> QImage:
    """Копия QImage в формате RGB888 (безопасно хранить после возврата)."""
    if img_bgr is None or img_bgr.size == 0:
        return QImage()
    rgb = cv2.cvtColor(img_bgr, cv2.COLOR_BGR2RGB)
    rgb = np.ascontiguousarray(rgb)
    h, w = rgb.shape[:2]
    return QImage(rgb.data, w, h, 3 * w, QImage.Format_RGB888).copy()


def norm_from_pixels(x: int, y: int, size: int, img_w: int, img_h: int) -> dict:
    """Нормированные координаты доски: fx, fy (доли ширины/высоты), fsize (доля меньшей стороны)."""
    base = float(min(img_w, img_h))
    return {
        "fx": float(x) / float(img_w),
        "fy": float(y) / float(img_h),
        "fsize": float(size) / base,
    }


def pixels_from_norm(cfg: dict | None, img_w: int, img_h: int) -> tuple[int, int, int] | None:
    """Обратное преобразование: (x, y, size) в пикселях снимка."""
    if not cfg:
        return None
    try:
        fx, fy, fs = float(cfg["fx"]), float(cfg["fy"]), float(cfg["fsize"])
    except Exception:
        return None
    if fs <= 0 or fs > 1.2:
        return None
    base = min(img_w, img_h)
    size = int(round(fs * base))
    x = int(round(fx * img_w))
    y = int(round(fy * img_h))
    # Небольшая поправка, если рамка вылезает за пределы снимка.
    size = max(32, min(size, img_w, img_h))
    x = max(0, min(x, img_w - size))
    y = max(0, min(y, img_h - size))
    if x + size > img_w or y + size > img_h:
        return None
    return x, y, size


def crop_board(img_bgr: np.ndarray, cfg: dict | None) -> tuple[np.ndarray | None, tuple[int, int, int] | None]:
    h, w = img_bgr.shape[:2]
    rect = pixels_from_norm(cfg, w, h)
    if rect is None:
        return None, None
    x, y, size = rect
    return img_bgr[y : y + size, x : x + size], rect


def overlay_geometry(cfg: dict, screen_geometry, banner_px: int = 0) -> tuple[int, int, int, int, int]:
    """Геометрия окна-оверлея в глобальных логических координатах.

    Возвращает (x, y, width, height, board_offset_y). Если banner_px > 0,
    окно расширяется вверх (или вниз) на banner_px, чтобы плашка не закрывала доску.
    """
    gx, gy, gw, gh = screen_geometry.x(), screen_geometry.y(), screen_geometry.width(), screen_geometry.height()
    fx, fy, fs = float(cfg["fx"]), float(cfg["fy"]), float(cfg["fsize"])
    base = float(min(gw, gh))
    size = int(round(fs * base))
    bx = gx + int(round(fx * gw))
    by = gy + int(round(fy * gh))
    if banner_px <= 0:
        return bx, by, size, size, 0
    # Сверху есть место?
    if by - gy >= banner_px:
        return bx, by - banner_px, size, size + banner_px, banner_px
    # Снизу есть место?
    if (gy + gh) - (by + size) >= banner_px:
        return bx, by, size, size + banner_px, 0
    # Места нет — баннер рисуется внутри доски.
    return bx, by, size, size, 0
