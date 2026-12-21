"""Keep system F9 notifications off the screenshot/recognition worker."""
import ctypes
from ctypes import wintypes
from datetime import datetime, timedelta
from queue import Empty, SimpleQueue
import sys
from threading import Event, Thread


VK_F9 = 0x78
HOTKEY_ID = 0x469
MOD_NOREPEAT = 0x4000
WM_HOTKEY = 0x0312
PM_REMOVE = 1


class Message(ctypes.Structure):
    _fields_ = [
        ("hwnd", wintypes.HWND), ("message", wintypes.UINT), ("wParam", wintypes.WPARAM),
        ("lParam", wintypes.LPARAM), ("time", wintypes.DWORD), ("pt", wintypes.POINT),
        ("lPrivate", wintypes.DWORD),
    ]


def _apis():
    if sys.platform != "win32":
        raise OSError("F9 采样快捷键仅支持 Windows")
    user = ctypes.WinDLL("user32", use_last_error=True)
    clock = ctypes.WinDLL("kernel32", use_last_error=True)
    user.RegisterHotKey.argtypes = (wintypes.HWND, ctypes.c_int, wintypes.UINT, wintypes.UINT)
    user.RegisterHotKey.restype = wintypes.BOOL
    user.UnregisterHotKey.argtypes = (wintypes.HWND, ctypes.c_int)
    user.UnregisterHotKey.restype = wintypes.BOOL
    user.PeekMessageW.argtypes = (ctypes.POINTER(Message), wintypes.HWND, wintypes.UINT,
                                 wintypes.UINT, wintypes.UINT)
    user.PeekMessageW.restype = wintypes.BOOL
    clock.GetTickCount.argtypes = ()
    clock.GetTickCount.restype = wintypes.DWORD
    return user, clock


class F9Queue:
    def __init__(self):
        self._queue = SimpleQueue()
        self._ready, self._stop = Event(), Event()
        self._thread = Thread(target=self._listen, name="CucumberF9", daemon=True)
        self.error = None

    def start(self):
        self._thread.start()
        if not self._ready.wait(2):
            self.close()
            raise OSError("注册 F9 超时")
        if self.error is not None:
            self.close()
            raise OSError(self.error)

    def close(self):
        self._stop.set()
        self._thread.join()

    def pop(self):
        try:
            return self._queue.get_nowait()
        except Empty:
            return None

    def _drain(self, user, clock):
        message = Message()
        stamps = []
        while user.PeekMessageW(ctypes.byref(message), None, WM_HOTKEY, WM_HOTKEY, PM_REMOVE):
            if message.message == WM_HOTKEY and message.wParam == HOTKEY_ID:
                # Tick counts wrap at 32 bits. WM_HOTKEY can be placed at
                # the top of the queue, so sort each batch by press time.
                age = (clock.GetTickCount() - message.time) & 0xFFFFFFFF
                stamps.append(datetime.now().astimezone() - timedelta(milliseconds=age))
        for stamp in sorted(stamps):
            self._queue.put(stamp)

    def _listen(self):
        registered = False
        try:
            user, clock = _apis()
            if not user.RegisterHotKey(None, HOTKEY_ID, MOD_NOREPEAT, VK_F9):
                raise OSError("无法注册 F9，可能被其他程序占用")
            registered = True
            self._ready.set()
            while not self._stop.is_set():
                self._drain(user, clock)
                self._stop.wait(0.005)
        except (OSError, AttributeError, RuntimeError, ValueError) as exc:
            self.error = str(exc)
        finally:
            if registered:
                user.UnregisterHotKey(None, HOTKEY_ID)
                self._drain(user, clock)
            self._ready.set()
