"""Click-through score window on the same thread as the Maa task (Win32)."""
import ctypes as C
from ctypes import wintypes as W
import sys
from uuid import uuid4


def score_lines(slots):
    values = [s["ready"]["best_score"] for s in slots] if slots is not None else [None, None]
    return tuple(f"槽 {i}   " + ("—" if value is None else f"{value:.3f}")
                 for i, value in enumerate(values, 1))


def _api(lib, name, result, *args):
    f = getattr(lib, name)
    f.restype, f.argtypes = result, args
    return f


def _rgb(r, g, b):
    return r | (g << 8) | (b << 16)


class QteScoreOverlay:
    WIDTH, HEIGHT = 153, 54

    def __init__(self, game_hwnd):
        if sys.platform != "win32":
            raise OSError("分数悬浮框需要 Windows")
        self.game_hwnd = game_hwnd
        self.hwnd = None
        self._registered = False
        self._brushes = []
        self._last_pos = None
        self._lines = score_lines(None)
        self._class_name = "MaaQteScore_" + uuid4().hex
        self._bind()

    def _bind(self):
        u = C.WinDLL("user32", use_last_error=True)
        g = C.WinDLL("gdi32", use_last_error=True)
        k = C.WinDLL("kernel32", use_last_error=True)
        handle = W.HANDLE
        callback = C.WINFUNCTYPE(C.c_ssize_t, W.HWND, W.UINT, C.c_size_t, C.c_ssize_t)

        class WNDCLASS(C.Structure):
            _fields_ = [("style", W.UINT), ("wndproc", callback), ("cls_extra", C.c_int),
                        ("wnd_extra", C.c_int), ("instance", handle), ("icon", handle),
                        ("cursor", handle), ("background", handle), ("menu", W.LPCWSTR),
                        ("name", W.LPCWSTR)]

        class PAINTSTRUCT(C.Structure):
            _fields_ = [("dc", handle), ("erase", W.BOOL), ("rect", W.RECT),
                        ("restore", W.BOOL), ("inc_update", W.BOOL), ("reserved", W.BYTE * 32)]

        self.PAINTSTRUCT = PAINTSTRUCT
        self.WNDCLASS = WNDCLASS
        self._proc = callback(self._wndproc)
        self._module = _api(k, "GetModuleHandleW", handle, W.LPCWSTR)(None)
        self._register = _api(u, "RegisterClassW", W.WORD, C.POINTER(WNDCLASS))
        self._unregister = _api(u, "UnregisterClassW", W.BOOL, W.LPCWSTR, handle)
        self._create = _api(u, "CreateWindowExW", W.HWND, W.DWORD, W.LPCWSTR, W.LPCWSTR,
                            W.DWORD, C.c_int, C.c_int, C.c_int, C.c_int,
                            W.HWND, handle, handle, C.c_void_p)
        self._destroy = _api(u, "DestroyWindow", W.BOOL, W.HWND)
        self._default = _api(u, "DefWindowProcW", C.c_ssize_t, W.HWND, W.UINT, C.c_size_t, C.c_ssize_t)
        self._layered = _api(u, "SetLayeredWindowAttributes", W.BOOL, W.HWND, W.DWORD, W.BYTE, W.DWORD)
        self._affinity = (_api(u, "SetWindowDisplayAffinity", W.BOOL, W.HWND, W.DWORD)
                          if hasattr(u, "SetWindowDisplayAffinity") else None)
        self._position = _api(u, "SetWindowPos", W.BOOL, W.HWND, W.HWND, C.c_int, C.c_int,
                              C.c_int, C.c_int, W.UINT)
        self._show = _api(u, "ShowWindow", W.BOOL, W.HWND, C.c_int)
        self._visible = _api(u, "IsWindowVisible", W.BOOL, W.HWND)
        self._iconic = _api(u, "IsIconic", W.BOOL, W.HWND)
        self._foreground = _api(u, "GetForegroundWindow", W.HWND)
        self._client_screen = _api(u, "ClientToScreen", W.BOOL, W.HWND, C.POINTER(W.POINT))
        self._invalid = _api(u, "InvalidateRect", W.BOOL, W.HWND, C.POINTER(W.RECT), W.BOOL)
        self._update = _api(u, "UpdateWindow", W.BOOL, W.HWND)
        self._peek = _api(u, "PeekMessageW", W.BOOL, C.POINTER(W.MSG), W.HWND, W.UINT, W.UINT, W.UINT)
        self._translate = _api(u, "TranslateMessage", W.BOOL, C.POINTER(W.MSG))
        self._dispatch = _api(u, "DispatchMessageW", C.c_ssize_t, C.POINTER(W.MSG))
        self._begin = _api(u, "BeginPaint", handle, W.HWND, C.POINTER(PAINTSTRUCT))
        self._end = _api(u, "EndPaint", W.BOOL, W.HWND, C.POINTER(PAINTSTRUCT))
        self._fill = _api(u, "FillRect", C.c_int, handle, C.POINTER(W.RECT), handle)
        self._frame = _api(u, "FrameRect", C.c_int, handle, C.POINTER(W.RECT), handle)
        self._draw = _api(u, "DrawTextW", C.c_int, handle, W.LPCWSTR, C.c_int,
                          C.POINTER(W.RECT), W.UINT)
        self._brush = _api(g, "CreateSolidBrush", handle, W.DWORD)
        self._delete = _api(g, "DeleteObject", W.BOOL, handle)
        self._text_color = _api(g, "SetTextColor", W.DWORD, handle, W.DWORD)
        self._bk_mode = _api(g, "SetBkMode", C.c_int, handle, C.c_int)
        self._stock = _api(g, "GetStockObject", handle, C.c_int)
        self._select = _api(g, "SelectObject", handle, handle, handle)

    def __enter__(self):
        try:
            for color in (_rgb(24, 22, 7), _rgb(255, 220, 0)):
                brush = self._brush(color)
                if not brush:
                    raise C.WinError(C.get_last_error())
                self._brushes.append(brush)
            cls = self.WNDCLASS(0, self._proc, 0, 0, self._module,
                                None, None, None, None, self._class_name)
            if not self._register(C.byref(cls)):
                raise C.WinError(C.get_last_error())
            self._registered = True
            # layered | click-through | no activation | tool window | topmost
            styles = 0x00080000 | 0x00000020 | 0x08000000 | 0x00000080 | 0x00000008
            self.hwnd = self._create(styles, self._class_name, "QTE Scores", 0x80000000,
                                     0, 0, self.WIDTH, self.HEIGHT, None, None, self._module, None)
            if not self.hwnd or not self._layered(self.hwnd, 0, 205, 2):
                raise C.WinError(C.get_last_error())
            if self._affinity:
                self._affinity(self.hwnd, 0x11)  # optional, newer Windows only
        except Exception:
            self.close()
            raise
        return self

    def __exit__(self, *_):
        self.close()

    def close(self):
        if self.hwnd:
            self._destroy(self.hwnd)
            self.hwnd = None
        if self._registered:
            self._unregister(self._class_name, self._module)
            self._registered = False
        for brush in self._brushes:
            self._delete(brush)
        self._brushes.clear()

    def _wndproc(self, hwnd, msg, wparam, lparam):
        if msg == 0x0084:         # WM_NCHITTEST
            return -1
        if msg == 0x0021:         # WM_MOUSEACTIVATE
            return 3
        if msg == 0x0014:         # WM_ERASEBKGND
            return 1
        if msg == 0x000F:         # WM_PAINT
            ps = self.PAINTSTRUCT()
            dc = self._begin(hwnd, C.byref(ps))
            try:
                if dc and len(self._brushes) == 2:
                    rect = W.RECT(0, 0, self.WIDTH, self.HEIGHT)
                    self._fill(dc, C.byref(rect), self._brushes[0])
                    self._frame(dc, C.byref(rect), self._brushes[1])
                    self._select(dc, self._stock(17))
                    self._bk_mode(dc, 1)
                    self._text_color(dc, _rgb(255, 227, 25))
                    for i, line in enumerate(self._lines):
                        r = W.RECT(10, 4 + i*23, self.WIDTH - 10, 27 + i*23)
                        self._draw(dc, line, -1, C.byref(r), 0x20 | 0x04 | 0x800)
            finally:
                self._end(hwnd, C.byref(ps))
            return 0
        return self._default(hwnd, msg, wparam, lparam)

    def refresh(self, slots):
        new_lines = score_lines(slots)
        changed = new_lines != self._lines
        self._lines = new_lines
        p = W.POINT(12, 12)
        show = (self._foreground() == self.game_hwnd and not self._iconic(self.game_hwnd)
                and self._client_screen(self.game_hwnd, C.byref(p)))
        if show:
            pos = (p.x, p.y)
            if pos != self._last_pos or not self._visible(self.hwnd):
                self._position(self.hwnd, C.c_void_p(-1), *pos, 0, 0,
                               0x0001 | 0x0010 | 0x0040)  # no size, no focus, show
                self._last_pos = pos
            if changed:
                self._invalid(self.hwnd, None, False)
            self._update(self.hwnd)
        elif self._visible(self.hwnd):
            self._show(self.hwnd, 0)
        event = W.MSG()
        while self._peek(C.byref(event), self.hwnd, 0, 0, 1):
            self._translate(C.byref(event))
            self._dispatch(C.byref(event))

