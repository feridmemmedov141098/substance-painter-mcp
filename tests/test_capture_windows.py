"""Run the Windows capture code against a simulated Win32 API.

Qt image handling is real; user32/gdi32/dwmapi and Painter's window are fakes. The
fake window sits at (100, 50) with an 8 x 31 px frame, a 125% display scale, and
its 3D view at logical (40, 20), 200 x 160, so physical (58, 56), 250 x 200 in the
window bitmap. That checks the DPI and frame offsets the real capture has to get right.
"""

import base64
import ctypes
import sys
import types

import pytest

QtCore = pytest.importorskip("PySide6.QtCore")
QtGui = pytest.importorskip("PySide6.QtGui")
pytest.importorskip("PySide6.QtWidgets")
pytest.importorskip("ctypes.wintypes")

from substance_painter_mcp.operations import WINDOWS_CAPTURE_CODE  # noqa: E402

HWND, OTHER_HWND = 0x1000, 0x2000
FRAME = (100, 50, 500, 350)  # left, top, right, bottom in screen pixels
CLIENT = (8, 31)  # client origin inside the window bitmap
SCALE = 1.25
VIEW_LOGICAL = (40, 20, 200, 160)
VIEW = (58, 56, 250, 200)  # = CLIENT + VIEW_LOGICAL * SCALE
VISIBLE = (107, 50, 493, 343)  # DWM bounds: without invisible resize borders

GRAY, RED, GREEN, BLACK = (60, 60, 60), (200, 30, 30), (30, 200, 30), (0, 0, 0)


@pytest.fixture(scope="module")
def app():
    return QtCore.QCoreApplication.instance() or QtCore.QCoreApplication([])


class FakeWin32:
    def __init__(self, print_color=RED, screen_color=GREEN, on_top=True, print_ok=True):
        self.print_color, self.screen_color = print_color, screen_color
        self.on_top, self.print_ok = on_top, print_ok
        self.selected, self.contents, self.released = {}, {}, []
        self.next_handle = 0x9000
        self.calls = []

    def handle(self):
        self.next_handle += 1
        return self.next_handle

    def dll(self, name, use_last_error=False):
        return types.SimpleNamespace(**{
            "user32": self.user32, "gdi32": self.gdi32, "dwmapi": self.dwmapi,
        }[name]())

    # user32
    def user32(self):
        def GetWindowRect(hwnd, ref):
            assert hwnd == HWND
            rect = ref._obj
            rect.left, rect.top, rect.right, rect.bottom = FRAME
            return 1

        def ClientToScreen(hwnd, ref):
            ref._obj.x += FRAME[0] + CLIENT[0]
            ref._obj.y += FRAME[1] + CLIENT[1]
            return 1

        def PrintWindow(hwnd, dc, flags):
            assert (hwnd, flags) == (HWND, 2)
            self.calls.append("print")
            self.contents[self.selected[dc]] = self.print_color
            return int(self.print_ok)

        def WindowFromPoint(point):
            inside = FRAME[0] <= point.x < FRAME[2] and FRAME[1] <= point.y < FRAME[3]
            return HWND if inside and self.on_top else OTHER_HWND

        return {
            "GetDC": lambda hwnd: 0x77,
            "ReleaseDC": lambda hwnd, dc: self.released.append(dc) or 1,
            "GetWindowRect": GetWindowRect,
            "ClientToScreen": ClientToScreen,
            "PrintWindow": PrintWindow,
            "IsIconic": lambda hwnd: 0,
            "WindowFromPoint": WindowFromPoint,
            "GetAncestor": lambda found, flag: found,
        }

    # gdi32
    def gdi32(self):
        def SelectObject(dc, obj):
            previous = self.selected.get(dc, 0x55)
            self.selected[dc] = obj
            return previous

        def BitBlt(dst, x, y, w, h, src, sx, sy, rop):
            assert (x, y, w, h, sx, sy) == (0, 0, 400, 300, FRAME[0], FRAME[1])
            self.calls.append("screen")
            self.contents[self.selected[dst]] = self.screen_color
            return 1

        def GetDIBits(dc, bitmap, start, lines, buffer, info_ref, usage):
            header = info_ref._obj.bmiHeader
            width, height = header.biWidth, -header.biHeight
            assert (width, height, header.biBitCount) == (400, 300, 32)
            assert self.selected.get(dc) != bitmap, "bitmap still selected into the DC"
            color = self.contents.get(bitmap, BLACK)
            pixels = bytearray(width * height * 4)
            for y in range(height):
                for x in range(width):
                    inside = VIEW[0] <= x < VIEW[0] + VIEW[2] and VIEW[1] <= y < VIEW[1] + VIEW[3]
                    r, g, b = color if inside else GRAY
                    pixels[(y * width + x) * 4:(y * width + x) * 4 + 4] = bytes((b, g, r, 0))
            ctypes.memmove(buffer, bytes(pixels), len(pixels))
            return height

        return {
            "CreateCompatibleDC": lambda dc: self.handle(),
            "CreateCompatibleBitmap": lambda dc, w, h: self.handle(),
            "SelectObject": SelectObject,
            "BitBlt": BitBlt,
            "GetDIBits": GetDIBits,
            "DeleteObject": lambda obj: 1,
            "DeleteDC": lambda dc: 1,
        }

    def dwmapi(self):
        def DwmGetWindowAttribute(hwnd, attribute, ref, size):
            assert attribute == 9
            rect = ref._obj
            rect.left, rect.top, rect.right, rect.bottom = VISIBLE
            return 0

        return {"DwmGetWindowAttribute": DwmGetWindowAttribute}


class FakeWidget:
    def __init__(self, visible=True):
        self.visible = visible

    def isVisible(self):
        return self.visible

    def mapTo(self, window, point):
        return QtCore.QPoint(VIEW_LOGICAL[0] + point.x(), VIEW_LOGICAL[1] + point.y())

    def width(self):
        return VIEW_LOGICAL[2]

    def height(self):
        return VIEW_LOGICAL[3]


class FakeWindow:
    def __init__(self, minimized=False, viewer_visible=True):
        self.minimized, self.viewer = minimized, FakeWidget(viewer_visible)

    def isMinimized(self):
        return self.minimized

    def isVisible(self):
        return True

    def winId(self):
        return HWND

    def devicePixelRatioF(self):
        return SCALE

    def findChild(self, kind, name):
        return self.viewer if name == "Viewer3D" else None


@pytest.fixture
def capture(app, monkeypatch):
    log = []

    def run(win32, window=None, **params):
        package = types.ModuleType("substance_painter")
        ui = types.ModuleType("substance_painter.ui")
        ui.get_main_window = lambda: window or FakeWindow()
        logging = types.ModuleType("substance_painter.logging")
        logging.info = log.append
        package.ui, package.logging = ui, logging
        for name, module in {
            "substance_painter": package,
            "substance_painter.ui": ui,
            "substance_painter.logging": logging,
        }.items():
            monkeypatch.setitem(sys.modules, name, module)
        monkeypatch.setattr(ctypes, "WinDLL", win32.dll, raising=False)
        scope = {"params": {"view": "3d", "max_size": 1400, "quality": 95, **params}}
        exec(compile(WINDOWS_CAPTURE_CODE, "<windows-capture>", "exec"), scope)
        image = QtGui.QImage()
        assert image.loadFromData(base64.b64decode(scope["result"]), "JPG")
        return image

    run.log = log
    return run


def color_at(image, x, y):
    color = QtGui.QColor(image.pixel(x, y))
    return color.red(), color.green(), color.blue()


def close_to(actual, expected, tolerance=25):
    return all(abs(a - e) <= tolerance for a, e in zip(actual, expected))


def assert_filled_with(image, expected):
    w, h = image.width(), image.height()
    for x, y in ((2, 2), (w - 3, 2), (2, h - 3), (w - 3, h - 3), (w // 2, h // 2)):
        assert close_to(color_at(image, x, y), expected), (x, y, color_at(image, x, y))


def test_printwindow_capture_is_cropped_to_the_3d_view_in_physical_pixels(capture):
    win32 = FakeWin32()
    image = capture(win32)
    assert (image.width(), image.height()) == VIEW[2:]
    assert_filled_with(image, RED)  # no gray frame leaked in at any edge
    assert win32.calls == ["print"]
    assert win32.released == [0x77]


def test_black_printwindow_falls_back_to_the_screen_when_painter_is_in_front(capture):
    win32 = FakeWin32(print_color=BLACK)
    image = capture(win32)
    assert win32.calls == ["print", "screen"]
    assert_filled_with(image, GREEN)
    assert any("captured from the screen" in line for line in capture.log)


def test_failed_printwindow_falls_back_too(capture):
    win32 = FakeWin32(print_ok=False)
    assert_filled_with(capture(win32), GREEN)


def test_covered_painter_is_never_copied_from_the_screen(capture):
    win32 = FakeWin32(print_color=BLACK, on_top=False)
    with pytest.raises(RuntimeError, match="another window covers it"):
        capture(win32)
    assert "screen" not in win32.calls


def test_print_only_method_does_not_fall_back(capture):
    win32 = FakeWin32(print_color=BLACK)
    with pytest.raises(RuntimeError, match="PrintWindow returned a black image"):
        capture(win32, method="print")
    assert win32.calls == ["print"]


def test_screen_method_skips_printwindow(capture):
    win32 = FakeWin32()
    assert_filled_with(capture(win32, method="screen"), GREEN)
    assert win32.calls == ["screen"]


def test_black_from_both_sources_is_an_error(capture):
    with pytest.raises(RuntimeError, match="captured as black"):
        capture(FakeWin32(print_color=BLACK, screen_color=BLACK))


def test_window_view_uses_the_visible_frame(capture):
    image = capture(FakeWin32(), view="window")
    assert (image.width(), image.height()) == (VISIBLE[2] - VISIBLE[0], VISIBLE[3] - VISIBLE[1])


def test_max_size_scales_down_keeping_aspect(capture):
    image = capture(FakeWin32(), max_size=128)
    assert (image.width(), image.height()) == (128, 102)


def test_minimized_window_is_refused(capture):
    with pytest.raises(RuntimeError, match="minimized"):
        capture(FakeWin32(), FakeWindow(minimized=True))


def test_hidden_3d_view_is_refused(capture):
    with pytest.raises(RuntimeError, match="3D view isn't visible"):
        capture(FakeWin32(), FakeWindow(viewer_visible=False))


def test_unknown_method_is_refused(capture):
    with pytest.raises(RuntimeError, match="auto, print or screen"):
        capture(FakeWin32(), method="magic")
