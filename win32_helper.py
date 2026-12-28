"""基于 Python 标准库 ctypes 的 Windows 原生 API 封装。

严格声明所有 64 位 Win32 API 的 argtypes / restype，防止 HWND/HANDLE 截断。
仅调用标准窗口管理、输入法切换、全局热键、轻量按键状态轮询与低级键盘钩子接口，
绝不读取或修改任何游戏进程内存。
"""

from __future__ import annotations

import ctypes
import ctypes.wintypes as wintypes
import logging
import os
import re
import subprocess
import sys
import threading
import time
from dataclasses import dataclass
from typing import Callable

import psutil

logger = logging.getLogger(__name__)

IS_WINDOWS = sys.platform == "win32"

# Win32 常量
SPI_GETSTICKYKEYS = 0x003A
SPI_SETSTICKYKEYS = 0x003B
SKF_STICKYKEYSON = 0x00000001
SKF_HOTKEYACTIVE = 0x00000004
SKF_CONFIRMHOTKEY = 0x00000008

HIGH_PERF_POWER_GUID = "8c5e7fda-e8bf-4a96-9a85-a6e23a8c635c"
_GUID_RE = re.compile(
    r"([0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12})"
)


def parse_power_scheme_guid(text: str) -> str:
    """从 powercfg 输出文本中解析电源计划 GUID。"""
    if not text:
        return ""
    match = _GUID_RE.search(text)
    return match.group(1).lower() if match else ""


# Win32 窗口常量
SW_HIDE = 0
SW_SHOWNORMAL = 1
SW_SHOW = 5
SW_MINIMIZE = 6
SW_RESTORE = 9

WM_QUIT = 0x0012
WM_INPUTLANGCHANGEREQUEST = 0x0050
WM_HOTKEY = 0x0312
WM_KEYDOWN = 0x0100
WM_SYSKEYDOWN = 0x0104

WH_KEYBOARD_LL = 13
VK_LBUTTON = 0x01
VK_RBUTTON = 0x02
VK_LWIN = 0x5B
VK_RWIN = 0x5C
VK_RETURN = 0x0D
VK_MENU = 0x12
VK_ESCAPE = 0x1B
LANG_CHINESE_PRIMARY = 0x04

MOD_ALT = 0x0001
MOD_CONTROL = 0x0002
MOD_SHIFT = 0x0004
MOD_WIN = 0x0008
MOD_NOREPEAT = 0x4000

KLF_ACTIVATE = 0x00000001
GWL_EXSTYLE = -20
WS_EX_TOOLWINDOW = 0x00000080
PROCESS_QUERY_LIMITED_INFORMATION = 0x1000

EN_US_HKL_STR = "00000409"

# 常用功能键与按键映射
_SPECIAL_VK_MAP: dict[str, int] = {
    "ESC": 0x1B,
    "ESCAPE": 0x1B,
    "SPACE": 0x20,
    "TAB": 0x09,
    "ENTER": 0x0D,
    "RETURN": 0x0D,
    "BACKSPACE": 0x08,
    "INSERT": 0x2D,
    "DELETE": 0x2E,
    "HOME": 0x24,
    "END": 0x23,
    "PGUP": 0x21,
    "PAGEUP": 0x21,
    "PRIOR": 0x21,
    "PGDN": 0x22,
    "PAGEDOWN": 0x22,
    "NEXT": 0x22,
    "UP": 0x26,
    "DOWN": 0x28,
    "LEFT": 0x25,
    "RIGHT": 0x27,
    "PAUSE": 0x13,
    "SCROLLLOCK": 0x91,
    "GRAVE": 0xC0,
    "`": 0xC0,
    "~": 0xC0,
    "MINUS": 0xBD,
    "-": 0xBD,
    "EQUAL": 0xBB,
    "=": 0xBB,
    "BRACKETLEFT": 0xDB,
    "[": 0xDB,
    "BRACKETRIGHT": 0xDD,
    "]": 0xDD,
    "BACKSLASH": 0xDC,
    "\\": 0xDC,
    "SEMICOLON": 0xBA,
    ";": 0xBA,
    "APOSTROPHE": 0xDE,
    "'": 0xDE,
    "COMMA": 0xBC,
    ",": 0xBC,
    "PERIOD": 0xBE,
    ".": 0xBE,
    "SLASH": 0xBF,
    "/": 0xBF,
}
for _i in range(1, 13):
    _SPECIAL_VK_MAP[f"F{_i}"] = 0x6F + _i


@dataclass
class WindowInfo:
    hwnd: int
    pid: int
    process_name: str
    title: str
def is_chinese_hkl(hkl: int) -> bool:
    """判断键盘布局句柄是否属于中文主语言区。"""
    return (int(hkl) & 0x3FF) == LANG_CHINESE_PRIMARY


class ChatImeStateMachine:
    """纯逻辑聊天打字输入法状态机（combat <-> chat）。"""

    def __init__(self, en_hkl: int = 0) -> None:
        self.en_hkl: int = int(en_hkl) if en_hkl else 0
        self.in_game: bool = False
        self.current_hwnd: int = 0
        self.saved_hkl: int = 0
        self.switched_hwnd: int = 0
        self.chat_mode: bool = False

    def set_en_hkl(self, en_hkl: int) -> None:
        self.en_hkl = int(en_hkl) if en_hkl else 0

    def mark_switched(self, hwnd: int) -> None:
        self.switched_hwnd = int(hwnd) if hwnd else 0

    def enter_game(self, hwnd: int, current_hkl: int, fallback_zh_hkl: int = 0) -> int:
        """刚切入游戏窗口时记录原 HKL 并返回需要切换的英文 HKL（0 表示无需切换）。"""
        self.in_game = True
        self.current_hwnd = int(hwnd) if hwnd else 0
        self.chat_mode = False
        cur = int(current_hkl) if current_hkl else 0
        if cur:
            self.saved_hkl = cur
        elif fallback_zh_hkl and not self.saved_hkl:
            self.saved_hkl = int(fallback_zh_hkl)
        return self.en_hkl

    def preferred_chinese_hkl(self, fallback_zh_hkl: int = 0) -> int:
        """优先返回进入游戏前记录的中文 HKL，否则回退到系统已安装的中文 HKL。"""
        if self.saved_hkl and is_chinese_hkl(self.saved_hkl):
            return self.saved_hkl
        fb = int(fallback_zh_hkl) if fallback_zh_hkl else 0
        if fb and is_chinese_hkl(fb):
            return fb
        return self.saved_hkl or fb

    def on_enter(self, alt_down: bool = False, fallback_zh_hkl: int = 0) -> int:
        """处理 Enter 按键：Alt+Enter 忽略；战斗态->聊天态切中文，聊天态->战斗态切英文。"""
        if not self.in_game or alt_down:
            return 0
        if not self.chat_mode:
            self.chat_mode = True
            return self.preferred_chinese_hkl(fallback_zh_hkl)
        self.chat_mode = False
        return self.en_hkl

    def on_escape(self) -> int:
        """仅聊天态时退回战斗态并切英文。"""
        if not self.in_game or not self.chat_mode:
            return 0
        self.chat_mode = False
        return self.en_hkl

    def reset_to_combat(self) -> int:
        """手动复位为战斗态（英文）。"""
        self.chat_mode = False
        return self.en_hkl if self.in_game else 0

    def exit_game(self) -> int:
        """离开游戏焦点，返回需要还原的进入前 HKL（0 表示无需还原）。"""
        restore = self.saved_hkl if self.switched_hwnd else 0
        self.switched_hwnd = 0
        self.in_game = False
        self.current_hwnd = 0
        self.saved_hkl = 0
        self.chat_mode = False
        return restore


def normalize_proc_name(name: str) -> str:
    """统一进程名对比键：去空白、小写、兼容带或不带 .exe。"""
    s = (name or "").strip().lower()
    if s.endswith(".exe"):
        s = s[:-4]
    return s


def parse_hotkey(hotkey_str: str) -> tuple[int, int]:
    """将 'Ctrl+Alt+H' 或 'F10' 解析为 (modifiers, vk_code)。"""
    text = (hotkey_str or "").strip()
    if not text:
        raise ValueError("快捷键不能为空")

    parts = [p.strip().upper() for p in text.replace(" ", "").split("+") if p.strip()]
    if not parts:
        raise ValueError(f"无效快捷键: {hotkey_str}")

    modifiers = 0
    key_part: str | None = None

    for part in parts:
        if part in ("CTRL", "CONTROL"):
            modifiers |= MOD_CONTROL
        elif part == "ALT":
            modifiers |= MOD_ALT
        elif part == "SHIFT":
            modifiers |= MOD_SHIFT
        elif part in ("WIN", "SUPER", "META"):
            modifiers |= MOD_WIN
        else:
            if key_part is not None:
                raise ValueError(f"只能包含一个主键: {hotkey_str}")
            key_part = part

    if key_part is None:
        raise ValueError(f"缺少主键（如 H 或 F10）: {hotkey_str}")

    if key_part in _SPECIAL_VK_MAP:
        vk = _SPECIAL_VK_MAP[key_part]
    elif len(key_part) == 1 and key_part.isalnum():
        vk = ord(key_part.upper())
    else:
        raise ValueError(f"不支持的按键名称: {key_part}")

    return modifiers | MOD_NOREPEAT, vk


def format_hotkey_display(hotkey_str: str) -> str:
    """标准化快捷键展示格式，例如 'ctrl+alt+h' -> 'Ctrl+Alt+H'。"""
    parts = [p.strip() for p in (hotkey_str or "").split("+") if p.strip()]
    normalized = []
    for p in parts:
        up = p.upper()
        if up in ("CTRL", "CONTROL"):
            normalized.append("Ctrl")
        elif up == "ALT":
            normalized.append("Alt")
        elif up == "SHIFT":
            normalized.append("Shift")
        elif up in ("WIN", "SUPER", "META"):
            normalized.append("Win")
        elif up in ("GRAVE", "~"):
            normalized.append("`")
        elif up == "PRIOR":
            normalized.append("PageUp")
        elif up == "NEXT":
            normalized.append("PageDown")
        elif up == "RETURN":
            normalized.append("Enter")
        else:
            normalized.append(up)
    return "+".join(normalized)


if IS_WINDOWS:
    user32 = ctypes.windll.user32
    kernel32 = ctypes.windll.kernel32
    shell32 = ctypes.windll.shell32
    ULONG_PTR = ctypes.c_uint64 if ctypes.sizeof(ctypes.c_void_p) == 8 else ctypes.c_uint32

    class STICKYKEYS(ctypes.Structure):
        _fields_ = [
            ("cbSize", wintypes.DWORD),
            ("dwFlags", wintypes.DWORD),
        ]

    user32.SystemParametersInfoW.argtypes = [
        wintypes.UINT,
        wintypes.UINT,
        wintypes.LPVOID,
        wintypes.UINT,
    ]
    user32.SystemParametersInfoW.restype = wintypes.BOOL

    class KBDLLHOOKSTRUCT(ctypes.Structure):
        _fields_ = [
            ("vkCode", wintypes.DWORD),
            ("scanCode", wintypes.DWORD),
            ("flags", wintypes.DWORD),
            ("time", wintypes.DWORD),
            ("dwExtraInfo", ULONG_PTR),
        ]

    LowLevelKeyboardProc = ctypes.WINFUNCTYPE(
        ctypes.c_ssize_t, ctypes.c_int, wintypes.WPARAM, wintypes.LPARAM
    )
    EnumWindowsProc = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

    # --- 严格声明 64 位安全的 Win32 API 签名，防止 HWND/HANDLE 被截断 ---
    user32.EnumWindows.argtypes = [EnumWindowsProc, wintypes.LPARAM]
    user32.EnumWindows.restype = wintypes.BOOL

    user32.IsWindow.argtypes = [wintypes.HWND]
    user32.IsWindow.restype = wintypes.BOOL

    user32.IsWindowVisible.argtypes = [wintypes.HWND]
    user32.IsWindowVisible.restype = wintypes.BOOL

    user32.IsIconic.argtypes = [wintypes.HWND]
    user32.IsIconic.restype = wintypes.BOOL

    user32.GetWindowLongW.argtypes = [wintypes.HWND, ctypes.c_int]
    user32.GetWindowLongW.restype = wintypes.LONG

    user32.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
    user32.GetWindowRect.restype = wintypes.BOOL

    user32.GetSystemMetrics.argtypes = [ctypes.c_int]
    user32.GetSystemMetrics.restype = ctypes.c_int

    user32.GetWindowTextLengthW.argtypes = [wintypes.HWND]
    user32.GetWindowTextLengthW.restype = ctypes.c_int

    user32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
    user32.GetWindowTextW.restype = ctypes.c_int

    user32.GetWindowThreadProcessId.argtypes = [
        wintypes.HWND,
        ctypes.POINTER(wintypes.DWORD),
    ]
    user32.GetWindowThreadProcessId.restype = wintypes.DWORD

    user32.GetForegroundWindow.argtypes = []
    user32.GetForegroundWindow.restype = wintypes.HWND

    user32.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
    user32.ShowWindow.restype = wintypes.BOOL

    user32.ShowWindowAsync.argtypes = [wintypes.HWND, ctypes.c_int]
    user32.ShowWindowAsync.restype = wintypes.BOOL

    user32.BringWindowToTop.argtypes = [wintypes.HWND]
    user32.BringWindowToTop.restype = wintypes.BOOL

    user32.SetForegroundWindow.argtypes = [wintypes.HWND]
    user32.SetForegroundWindow.restype = wintypes.BOOL

    user32.FindWindowW.argtypes = [wintypes.LPCWSTR, wintypes.LPCWSTR]
    user32.FindWindowW.restype = wintypes.HWND

    user32.RegisterHotKey.argtypes = [
        wintypes.HWND,
        ctypes.c_int,
        wintypes.UINT,
        wintypes.UINT,
    ]
    user32.RegisterHotKey.restype = wintypes.BOOL

    user32.UnregisterHotKey.argtypes = [wintypes.HWND, ctypes.c_int]
    user32.UnregisterHotKey.restype = wintypes.BOOL

    user32.PeekMessageW.argtypes = [
        ctypes.POINTER(wintypes.MSG),
        wintypes.HWND,
        wintypes.UINT,
        wintypes.UINT,
        wintypes.UINT,
    ]
    user32.PeekMessageW.restype = wintypes.BOOL

    user32.GetMessageW.argtypes = [
        ctypes.POINTER(wintypes.MSG),
        wintypes.HWND,
        wintypes.UINT,
        wintypes.UINT,
    ]
    user32.GetMessageW.restype = wintypes.BOOL

    user32.TranslateMessage.argtypes = [ctypes.POINTER(wintypes.MSG)]
    user32.TranslateMessage.restype = wintypes.BOOL

    user32.DispatchMessageW.argtypes = [ctypes.POINTER(wintypes.MSG)]
    user32.DispatchMessageW.restype = ctypes.c_ssize_t

    user32.PostThreadMessageW.argtypes = [
        wintypes.DWORD,
        wintypes.UINT,
        wintypes.WPARAM,
        wintypes.LPARAM,
    ]
    user32.PostThreadMessageW.restype = wintypes.BOOL

    user32.CallNextHookEx.argtypes = [
        wintypes.HHOOK,
        ctypes.c_int,
        wintypes.WPARAM,
        wintypes.LPARAM,
    ]
    user32.CallNextHookEx.restype = ctypes.c_ssize_t

    user32.SetWindowsHookExW.argtypes = [
        ctypes.c_int,
        LowLevelKeyboardProc,
        wintypes.HINSTANCE,
        wintypes.DWORD,
    ]
    user32.SetWindowsHookExW.restype = wintypes.HHOOK

    user32.UnhookWindowsHookEx.argtypes = [wintypes.HHOOK]
    user32.UnhookWindowsHookEx.restype = wintypes.BOOL

    user32.GetKeyboardLayout.argtypes = [wintypes.DWORD]
    user32.GetKeyboardLayout.restype = wintypes.HKL
    user32.GetKeyboardLayoutList.argtypes = [ctypes.c_int, ctypes.POINTER(wintypes.HKL)]
    user32.GetKeyboardLayoutList.restype = ctypes.c_int
    user32.LoadKeyboardLayoutW.argtypes = [wintypes.LPCWSTR, wintypes.UINT]
    user32.LoadKeyboardLayoutW.restype = wintypes.HKL

    user32.PostMessageW.argtypes = [
        wintypes.HWND,
        wintypes.UINT,
        wintypes.WPARAM,
        wintypes.LPARAM,
    ]
    user32.PostMessageW.restype = wintypes.BOOL

    user32.GetAsyncKeyState.argtypes = [ctypes.c_int]
    user32.GetAsyncKeyState.restype = ctypes.c_short

    kernel32.GetCurrentThreadId.argtypes = []
    kernel32.GetCurrentThreadId.restype = wintypes.DWORD

    kernel32.GetModuleHandleW.argtypes = [wintypes.LPCWSTR]
    kernel32.GetModuleHandleW.restype = wintypes.HMODULE

    kernel32.GetLastError.argtypes = []
    kernel32.GetLastError.restype = wintypes.DWORD

    kernel32.SetLastError.argtypes = [wintypes.DWORD]
    kernel32.SetLastError.restype = None

    kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel32.OpenProcess.restype = wintypes.HANDLE

    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel32.CloseHandle.restype = wintypes.BOOL

    kernel32.QueryFullProcessImageNameW.argtypes = [
        wintypes.HANDLE,
        wintypes.DWORD,
        wintypes.LPWSTR,
        ctypes.POINTER(wintypes.DWORD),
    ]
    kernel32.QueryFullProcessImageNameW.restype = wintypes.BOOL

    shell32.IsUserAnAdmin.argtypes = []
    shell32.IsUserAnAdmin.restype = wintypes.BOOL
else:
    user32 = None
    kernel32 = None
    shell32 = None


def is_admin() -> bool:
    """检查当前进程是否以管理员权限运行。"""
    if not IS_WINDOWS:
        return False
    try:
        return bool(shell32.IsUserAnAdmin())
    except Exception:
        return False


_PROC_NAME_CACHE: dict[int, tuple[str, float]] = {}
_PROC_NAME_CACHE_TTL = 10.0
_PROC_NAME_CACHE_MAX = 256


def get_process_name(pid: int) -> str:
    """安全获取 PID 对应的进程可执行文件名（10s TTL 缓存，严格仅使用 PROCESS_QUERY_LIMITED_INFORMATION）。"""
    if not pid:
        return ""
    now = time.monotonic()
    cached = _PROC_NAME_CACHE.get(pid)
    if cached and (now - cached[1]) < _PROC_NAME_CACHE_TTL:
        return cached[0]
    name = ""
    if IS_WINDOWS:
        h_proc = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
        if h_proc:
            try:
                buf_len = wintypes.DWORD(1024)
                buf = ctypes.create_unicode_buffer(1024)
                if kernel32.QueryFullProcessImageNameW(
                    h_proc, 0, buf, ctypes.byref(buf_len)
                ):
                    name = os.path.basename(buf.value)
            finally:
                kernel32.CloseHandle(h_proc)
    else:
        try:
            name = psutil.Process(pid).name() or ""
        except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess):
            pass

    if len(_PROC_NAME_CACHE) >= _PROC_NAME_CACHE_MAX:
        expired = [k for k, (_, ts) in _PROC_NAME_CACHE.items() if (now - ts) >= _PROC_NAME_CACHE_TTL]
        for k in expired:
            _PROC_NAME_CACHE.pop(k, None)
        if len(_PROC_NAME_CACHE) >= _PROC_NAME_CACHE_MAX:
            _PROC_NAME_CACHE.clear()
    _PROC_NAME_CACHE[pid] = (name, now)
    return name


def get_window_title(hwnd: int) -> str:
    if not IS_WINDOWS or not hwnd:
        return ""
    length = user32.GetWindowTextLengthW(hwnd)
    if length <= 0:
        return ""
    buf = ctypes.create_unicode_buffer(length + 1)
    user32.GetWindowTextW(hwnd, buf, length + 1)
    return buf.value.strip()


def get_window_pid(hwnd: int) -> int:
    if not IS_WINDOWS or not hwnd:
        return 0
    pid = wintypes.DWORD(0)
    user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    return int(pid.value)


def is_window_valid(hwnd: int) -> bool:
    if not IS_WINDOWS or not hwnd:
        return False
    return bool(user32.IsWindow(hwnd))


def is_window_visible(hwnd: int) -> bool:
    if not IS_WINDOWS or not hwnd:
        return False
    return bool(user32.IsWindowVisible(hwnd))


def is_window_iconic(hwnd: int) -> bool:
    """判断窗口是否处于最小化状态。"""
    if not IS_WINDOWS or not hwnd:
        return False
    return bool(user32.IsIconic(hwnd))


def get_foreground_window_info() -> WindowInfo | None:
    """获取当前前台窗口信息。"""
    if not IS_WINDOWS:
        return None
    hwnd = int(user32.GetForegroundWindow() or 0)
    if not hwnd:
        return None
    pid = get_window_pid(hwnd)
    if not pid:
        return None
    return WindowInfo(
        hwnd=hwnd,
        pid=pid,
        process_name=get_process_name(pid),
        title=get_window_title(hwnd),
    )


def list_visible_windows(exclude_pid: int | None = None) -> list[WindowInfo]:
    """枚举当前可见的应用窗口，用于 GUI 勾选游戏进程或查找伪装窗口。"""
    if not IS_WINDOWS:
        return []

    results: list[WindowInfo] = []

    def _callback(hwnd: int, _lparam: int) -> bool:
        try:
            if not user32.IsWindowVisible(hwnd):
                return True
            ex_style = user32.GetWindowLongW(hwnd, GWL_EXSTYLE)
            if ex_style & WS_EX_TOOLWINDOW:
                return True
            title = get_window_title(hwnd)
            if not title:
                return True
            pid = get_window_pid(hwnd)
            if not pid or (exclude_pid and pid == exclude_pid):
                return True
            proc_name = get_process_name(pid)
            if not proc_name:
                return True
            results.append(
                WindowInfo(
                    hwnd=int(hwnd),
                    pid=pid,
                    process_name=proc_name,
                    title=title,
                )
            )
        except Exception:
            pass
        return True

    user32.EnumWindows(EnumWindowsProc(_callback), 0)
    return results


def _get_window_rect_size(hwnd: int) -> tuple[int, int]:
    """安全读取窗口宽高（失败返回 (0, 0)）。"""
    if not IS_WINDOWS or not hwnd:
        return 0, 0
    try:
        rect = wintypes.RECT()
        if user32.GetWindowRect(hwnd, ctypes.byref(rect)):
            return max(0, int(rect.right - rect.left)), max(0, int(rect.bottom - rect.top))
    except Exception:
        pass
    return 0, 0


def _select_best_process_windows(
    candidates: list[tuple[WindowInfo, int, int, bool, bool]]
) -> list[WindowInfo]:
    """筛选匹配的顶层窗口：避免小型有标题辅助窗遮盖无标题的大尺寸游戏主窗。"""
    if not candidates:
        return []
    large_threshold_w = 200
    large_threshold_h = 150
    selected: list[tuple[int, int, WindowInfo]] = []
    fallback: list[tuple[int, int, WindowInfo]] = []

    for info, w, h, has_title, is_tool in candidates:
        area = w * h
        is_large = (w >= large_threshold_w and h >= large_threshold_h)
        if (has_title and not is_tool) or (is_large and not is_tool):
            selected.append((area, 1 if has_title else 0, info))
        else:
            fallback.append((area, 1 if has_title else 0, info))

    chosen = selected if selected else fallback
    chosen.sort(key=lambda item: (item[0], item[1]), reverse=True)
    return [item[2] for item in chosen]


def find_windows_by_processes(
    process_names: set[str],
    visible_only: bool = True,
    exclude_pid: int | None = None,
) -> list[WindowInfo]:
    """按进程名集合（忽略大小写及 .exe 后缀）查找匹配的顶层窗口。"""
    if not IS_WINDOWS or not process_names:
        return []

    target_keys = {normalize_proc_name(n) for n in process_names if n.strip()}
    if not target_keys:
        return []

    candidates: list[tuple[WindowInfo, int, int, bool, bool]] = []

    def _callback(hwnd: int, _lparam: int) -> bool:
        try:
            if visible_only and not user32.IsWindowVisible(hwnd):
                return True
            pid = get_window_pid(hwnd)
            if not pid or (exclude_pid and pid == exclude_pid):
                return True
            proc_name = get_process_name(pid)
            if normalize_proc_name(proc_name) not in target_keys:
                return True

            title = get_window_title(hwnd)
            ex_style = user32.GetWindowLongW(hwnd, GWL_EXSTYLE)
            is_tool = bool(ex_style & WS_EX_TOOLWINDOW)
            w, h = _get_window_rect_size(hwnd)
            info = WindowInfo(
                hwnd=int(hwnd),
                pid=pid,
                process_name=proc_name,
                title=title or "(无标题窗口)",
            )
            candidates.append((info, w, h, bool(title), is_tool))
        except Exception:
            pass
        return True

    user32.EnumWindows(EnumWindowsProc(_callback), 0)
    return _select_best_process_windows(candidates)


def _is_fullscreen_or_borderless(hwnd: int) -> bool:
    """粗略判断窗口是否覆盖主屏幕（独占全屏或无边框全屏），仅调用只读 API。"""
    try:
        w, h = _get_window_rect_size(hwnd)
        sw = int(user32.GetSystemMetrics(0) or 0)
        sh = int(user32.GetSystemMetrics(1) or 0)
        if sw > 0 and sh > 0 and w >= sw - 8 and h >= sh - 8:
            return True
    except Exception:
        pass
    return False



def hide_window_with_detail(hwnd: int, minimize_only: bool = True) -> tuple[bool, str]:
    """100% 异步单次非阻塞隐藏/最小化窗口（零重试、零 sleep、零轮询）。"""
    if not IS_WINDOWS:
        return False, "非 Windows 环境"
    if not is_window_valid(hwnd):
        return False, f"窗口句柄无效 (hwnd={hwnd})"
    cmd = SW_MINIMIZE if minimize_only else SW_HIDE
    label = "SW_MINIMIZE" if minimize_only else "SW_HIDE"
    user32.ShowWindowAsync(hwnd, cmd)
    return True, f"已发送异步 {label}"


def hide_window(hwnd: int, minimize_only: bool = True) -> bool:
    """使用单次非阻塞 ShowWindowAsync 安全最小化或隐藏窗口（不终止进程）。"""
    ok, _ = hide_window_with_detail(hwnd, minimize_only=minimize_only)
    return ok


def show_and_focus_window(hwnd: int, minimize_only: bool = True) -> bool:
    """异步恢复窗口并尝试将其切回前台焦点。"""
    if not IS_WINDOWS or not is_window_valid(hwnd):
        return False
    if not minimize_only:
        user32.ShowWindowAsync(hwnd, SW_SHOW)
    if user32.IsIconic(hwnd):
        user32.ShowWindowAsync(hwnd, SW_RESTORE)
    try:
        user32.BringWindowToTop(hwnd)
        user32.SetForegroundWindow(hwnd)
    except Exception:
        pass
    return True


def show_desktop() -> None:
    """轻量异步显示桌面（直接向 Shell_TrayWnd 发送 WM_COMMAND 419，无 comtypes 依赖）。"""
    if not IS_WINDOWS:
        return
    try:
        tray = user32.FindWindowW("Shell_TrayWnd", None)
        if tray:
            user32.PostMessageW(tray, 0x0111, 419, 0)
    except Exception:
        pass


def focus_disguise_process(process_name: str) -> bool:
    """将指定伪装/工作进程窗口切换到前台。"""
    if not IS_WINDOWS or not process_name:
        return False
    wins = find_windows_by_processes({process_name}, visible_only=True)
    if not wins:
        return False
    return show_and_focus_window(wins[0].hwnd)


def get_window_hkl(hwnd: int) -> int:
    """获取指定窗口当前的键盘布局句柄 HKL。"""
    if not IS_WINDOWS or not hwnd:
        return 0
    tid = user32.GetWindowThreadProcessId(hwnd, None)
    if not tid:
        return 0
    return int(user32.GetKeyboardLayout(tid) or 0)


def get_english_us_hkl() -> int:
    """获取英语（美国）键盘布局句柄。"""
    if not IS_WINDOWS:
        return 0
    try:
        count = int(user32.GetKeyboardLayoutList(0, None))
        if count > 0:
            arr_type = wintypes.HKL * count
            arr = arr_type()
            got = int(user32.GetKeyboardLayoutList(count, arr))
            for i in range(max(0, got)):
                hkl_val = int(arr[i] or 0)
                if hkl_val and (hkl_val & 0xFFFF) == 0x0409:
                    return hkl_val
        return int(user32.LoadKeyboardLayoutW(EN_US_HKL_STR, 0) or 0)
    except Exception:
        return 0


def switch_window_hkl(hwnd: int, hkl: int) -> bool:
    """请求目标窗口切换到指定键盘布局（HKL）。"""
    if not IS_WINDOWS or not hwnd or not hkl or not is_window_valid(hwnd):
        return False
    return bool(user32.PostMessageW(hwnd, WM_INPUTLANGCHANGEREQUEST, 0, hkl))


def play_beep(freq: int = 880, duration_ms: int = 70) -> None:
    """可选的轻量提示音。"""
    if not IS_WINDOWS:
        return
    try:
        import winsound

        winsound.Beep(freq, duration_ms)
    except Exception:
        pass


class WinKeyBlocker:
    """低级键盘钩子线程：仅在回调返回 True 时拦截左/右 Win 键。"""

    def __init__(self, should_block: Callable[[], bool]) -> None:
        self._should_block = should_block
        self._thread: threading.Thread | None = None
        self._thread_id: int = 0
        self._ready = threading.Event()
        self._hook_handle = None
        self._hook_proc_ref = None

    def start(self) -> None:
        if not IS_WINDOWS:
            return
        if self._thread and self._thread.is_alive():
            return
        self._ready.clear()
        self._thread = threading.Thread(
            target=self._run, name="WinKeyBlockerThread", daemon=True
        )
        self._thread.start()
        self._ready.wait(timeout=2.0)

    def stop(self) -> None:
        if not IS_WINDOWS or not self._thread_id:
            return
        try:
            user32.PostThreadMessageW(self._thread_id, WM_QUIT, 0, 0)
        except Exception:
            pass
        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=2.0)
        self._thread = None
        self._thread_id = 0

    def _run(self) -> None:
        self._thread_id = int(kernel32.GetCurrentThreadId())

        def _low_level_proc(n_code: int, w_param: int, l_param: int) -> int:
            if n_code >= 0 and w_param in (WM_KEYDOWN, WM_SYSKEYDOWN):
                try:
                    info = ctypes.cast(l_param, ctypes.POINTER(KBDLLHOOKSTRUCT)).contents
                    if info.vkCode in (VK_LWIN, VK_RWIN) and self._should_block():
                        return 1
                except Exception:
                    pass
            return user32.CallNextHookEx(self._hook_handle, n_code, w_param, l_param)

        self._hook_proc_ref = LowLevelKeyboardProc(_low_level_proc)
        module_handle = kernel32.GetModuleHandleW(None)
        self._hook_handle = user32.SetWindowsHookExW(
            WH_KEYBOARD_LL, self._hook_proc_ref, module_handle, 0
        )
        if not self._hook_handle:
            self._hook_handle = user32.SetWindowsHookExW(
                WH_KEYBOARD_LL, self._hook_proc_ref, None, 0
            )
        self._ready.set()

        msg = wintypes.MSG()
        try:
            while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
                user32.TranslateMessage(ctypes.byref(msg))
                user32.DispatchMessageW(ctypes.byref(msg))
        finally:
            if self._hook_handle:
                user32.UnhookWindowsHookEx(self._hook_handle)
                self._hook_handle = None
            self._hook_proc_ref = None


class MouseLRComboListener:
    """轻量轮询鼠标左右键同时按下状态（零钩子侵入、不卡顿鼠标移动）。"""

    def __init__(
        self,
        on_trigger: Callable[[], None],
        is_enabled: Callable[[], bool],
        get_cooldown_ms: Callable[[], int],
        is_paused: Callable[[], bool] | None = None,
    ) -> None:
        self._on_trigger = on_trigger
        self._is_enabled = is_enabled
        self._get_cooldown_ms = get_cooldown_ms
        self._is_paused = is_paused or (lambda: False)
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        if not IS_WINDOWS:
            return
        if self._thread and self._thread.is_alive():
            return
        self._stop_event.clear()
        self._thread = threading.Thread(
            target=self._run, name="MouseLRComboThread", daemon=True
        )
        self._thread.start()

    def stop(self) -> None:
        self._stop_event.set()
        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=1.5)
        self._thread = None

    def _run(self) -> None:
        armed = True
        last_trigger = 0.0

        while not self._stop_event.is_set():
            if not self._is_enabled() or self._is_paused():
                armed = True
                self._stop_event.wait(timeout=0.1)
                continue

            try:
                left_down = bool(int(user32.GetAsyncKeyState(VK_LBUTTON)) & 0x8000)
                right_down = bool(int(user32.GetAsyncKeyState(VK_RBUTTON)) & 0x8000)
            except Exception:
                self._stop_event.wait(timeout=0.05)
                continue

            if not left_down and not right_down:
                armed = True
            elif left_down and right_down and armed:
                now = time.monotonic()
                cooldown_s = max(0.3, float(self._get_cooldown_ms()) / 1000.0)
                if (now - last_trigger) >= cooldown_s:
                    armed = False
                    last_trigger = now
                    try:
                        self._on_trigger()
                    except Exception as exc:
                        logger.warning("鼠标左右键组合回调异常: %s", exc)

            self._stop_event.wait(timeout=0.025)


class GlobalHotkeyListener:
    """使用 Win32 RegisterHotKey 实现低占用、免误报的全局快捷键监听。"""

    HOTKEY_ID = 0x4742  # "GB"

    def __init__(self, on_trigger: Callable[[], None]) -> None:
        self._on_trigger = on_trigger
        self._thread: threading.Thread | None = None
        self._thread_id: int = 0
        self._ready = threading.Event()
        self._register_ok: bool = False
        self._last_error: str = ""
        self._current_hotkey: str = ""

    @property
    def is_registered(self) -> bool:
        return self._register_ok and bool(self._thread and self._thread.is_alive())

    @property
    def current_hotkey(self) -> str:
        return self._current_hotkey

    @property
    def last_error(self) -> str:
        return self._last_error

    def start(self, hotkey_str: str) -> tuple[bool, str]:
        """启动或重新注册全局快捷键，返回 (是否成功, 错误信息)。"""
        self.stop()
        if not IS_WINDOWS:
            self._current_hotkey = format_hotkey_display(hotkey_str)
            self._register_ok = True
            return True, ""

        try:
            modifiers, vk = parse_hotkey(hotkey_str)
        except ValueError as exc:
            self._register_ok = False
            self._last_error = str(exc)
            return False, str(exc)

        self._ready.clear()
        self._register_ok = False
        self._last_error = ""
        self._current_hotkey = format_hotkey_display(hotkey_str)

        self._thread = threading.Thread(
            target=self._run,
            args=(modifiers, vk),
            name="GlobalHotkeyThread",
            daemon=True,
        )
        self._thread.start()
        self._ready.wait(timeout=2.0)
        return self._register_ok, self._last_error

    def stop(self) -> None:
        if not IS_WINDOWS or not self._thread_id:
            self._register_ok = False
            return
        try:
            user32.PostThreadMessageW(self._thread_id, WM_QUIT, 0, 0)
        except Exception:
            pass
        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=2.0)
        self._thread = None
        self._thread_id = 0
        self._register_ok = False

    def _run(self, modifiers: int, vk: int) -> None:
        self._thread_id = int(kernel32.GetCurrentThreadId())
        msg = wintypes.MSG()
        user32.PeekMessageW(ctypes.byref(msg), None, 0, 0, 0)

        kernel32.SetLastError(0)
        if user32.RegisterHotKey(None, self.HOTKEY_ID, modifiers, vk):
            self._register_ok = True
        else:
            err = int(kernel32.GetLastError())
            self._register_ok = False
            self._last_error = (
                f"快捷键 {self._current_hotkey} 注册失败（可能已被其他程序占用，错误码 {err}）"
            )
            self._ready.set()
            return

        self._ready.set()
        try:
            while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
                if msg.message == WM_HOTKEY and msg.wParam == self.HOTKEY_ID:
                    try:
                        self._on_trigger()
                    except Exception as exc:
                        logger.warning("全局热键回调异常: %s", exc)
                time.sleep(0.0)
        finally:
            try:
                user32.UnregisterHotKey(None, self.HOTKEY_ID)
            except Exception:
                pass


def get_sticky_keys_flags() -> int | None:
    """获取当前系统粘滞键标志位（失败返回 None）。"""
    if not IS_WINDOWS:
        return None
    try:
        sk = STICKYKEYS()
        sk.cbSize = ctypes.sizeof(STICKYKEYS)
        sk.dwFlags = 0
        ok = user32.SystemParametersInfoW(
            SPI_GETSTICKYKEYS, sk.cbSize, ctypes.byref(sk), 0
        )
        if not ok:
            return None
        return int(sk.dwFlags)
    except Exception:
        return None


def set_sticky_keys_flags(flags: int) -> bool:
    """设置系统粘滞键标志位（失败静默返回 False；fWinIni=0 绝不发送同步全局广播，防止阻塞游戏）。"""
    if not IS_WINDOWS:
        return False
    try:
        sk = STICKYKEYS()
        sk.cbSize = ctypes.sizeof(STICKYKEYS)
        sk.dwFlags = int(flags)
        return bool(
            user32.SystemParametersInfoW(
                SPI_SETSTICKYKEYS, sk.cbSize, ctypes.byref(sk), 0
            )
        )
    except Exception:
        return False


def disable_sticky_keys_hotkey() -> int | None:
    """若用户未主动开启粘滞键，则清除 5 次 Shift 触发标志并返回原 flags。"""
    flags = get_sticky_keys_flags()
    if flags is None:
        return None
    if flags & SKF_STICKYKEYSON:
        return None
    new_flags = flags & ~(SKF_HOTKEYACTIVE | SKF_CONFIRMHOTKEY)
    if new_flags == flags:
        return None
    if set_sticky_keys_flags(new_flags):
        return flags
    return None


def _run_powercfg(args: list[str]) -> tuple[bool, str]:
    """静默执行 powercfg 命令（使用 CREATE_NO_WINDOW）。"""
    if not IS_WINDOWS:
        return False, ""
    try:
        creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        proc = subprocess.run(
            ["powercfg", *args],
            capture_output=True,
            text=True,
            timeout=3,
            creationflags=creationflags,
            check=False,
        )
        output = (proc.stdout or "") + "\n" + (proc.stderr or "")
        return proc.returncode == 0, output
    except Exception:
        return False, ""


def get_active_power_scheme() -> str:
    """获取当前活动的 Windows 电源计划 GUID（失败返回空字符串）。"""
    ok, output = _run_powercfg(["/getactivescheme"])
    if not ok:
        return ""
    return parse_power_scheme_guid(output)


def set_active_power_scheme(guid: str) -> bool:
    """切换当前活动的 Windows 电源计划（失败静默返回 False，不报错）。"""
    target = parse_power_scheme_guid(guid or "")
    if not target:
        return False
    ok, _ = _run_powercfg(["/setactive", target])
    return ok

def find_chinese_hkl() -> int:
    """通过 GetKeyboardLayoutList 查找系统已安装的中文键盘布局句柄。"""
    if not IS_WINDOWS:
        return 0
    try:
        count = int(user32.GetKeyboardLayoutList(0, None))
        if count <= 0:
            return 0
        arr_type = wintypes.HKL * count
        arr = arr_type()
        got = int(user32.GetKeyboardLayoutList(count, arr))
        for i in range(max(0, got)):
            hkl_val = int(arr[i] or 0)
            if hkl_val and is_chinese_hkl(hkl_val):
                return hkl_val
    except Exception:
        return 0
    return 0


class ChatImeKeyListener:
    """非侵入式边沿检测监听线程：仅轮询 Enter / Esc / Alt，绝不吞键或干扰 Shift 选词。"""

    def __init__(
        self,
        on_enter: Callable[[bool], None],
        on_escape: Callable[[], None],
        is_active: Callable[[], bool],
        poll_interval: float = 0.02,
    ) -> None:
        self._on_enter = on_enter
        self._on_escape = on_escape
        self._is_active = is_active
        self._poll_interval = max(0.01, float(poll_interval))
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        if not IS_WINDOWS:
            return
        if self._thread and self._thread.is_alive():
            return
        self._stop_event.clear()
        self._thread = threading.Thread(
            target=self._run,
            name="ChatImeKeyListener",
            daemon=True,
        )
        self._thread.start()

    def stop(self) -> None:
        self._stop_event.set()
        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=1.5)
        self._thread = None

    def _run(self) -> None:
        prev_enter = False
        prev_escape = False
        while not self._stop_event.is_set():
            try:
                if not self._is_active():
                    prev_enter = False
                    prev_escape = False
                    self._stop_event.wait(self._poll_interval * 2)
                    continue
                enter_down = bool(user32.GetAsyncKeyState(VK_RETURN) & 0x8000)
                escape_down = bool(user32.GetAsyncKeyState(VK_ESCAPE) & 0x8000)
                alt_down = bool(user32.GetAsyncKeyState(VK_MENU) & 0x8000)
                if enter_down and not prev_enter:
                    try:
                        self._on_enter(alt_down)
                    except Exception as exc:
                        logger.warning("聊天 Enter 回调异常: %s", exc)
                if escape_down and not prev_escape:
                    try:
                        self._on_escape()
                    except Exception as exc:
                        logger.warning("聊天 Esc 回调异常: %s", exc)
                prev_enter = enter_down
                prev_escape = escape_down
            except Exception:
                pass
            self._stop_event.wait(self._poll_interval)

def check_target_memory_gb(target_processes) -> tuple[str, float]:
    """只读检查目标游戏进程的最大 RSS 内存占用（GB），不使用 PROCESS_VM_READ，不执行任何写入。"""
    targets = {
        str(p).strip().lower() for p in (target_processes or []) if str(p).strip()
    }
    if not targets:
        return "", 0.0
    max_name = ""
    max_bytes = 0
    try:
        for proc in psutil.process_iter(["name", "memory_info"]):
            try:
                name = str(proc.info.get("name") or "")
                if name.lower() not in targets:
                    continue
                mem = proc.info.get("memory_info")
                rss = int(getattr(mem, "rss", 0) or 0)
                if rss > max_bytes:
                    max_bytes = rss
                    max_name = name
            except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess):
                continue
    except Exception:
        return "", 0.0
    return max_name, max_bytes / (1024 ** 3)


def run_pregame_env_check(target_processes) -> list[str]:
    """严格只读的游戏前环境风险自检，返回提示信息列表（不修改任何系统设置或进程状态）。"""
    warnings: list[str] = []

    # (a) TUN 虚拟网卡代理检测（198.18.0.x 或 flclash/clash/tailscale 进程）
    tun_ips: list[str] = []
    try:
        for _ifname, addrs in psutil.net_if_addrs().items():
            for addr in addrs:
                ip = str(getattr(addr, "address", "") or "")
                if ip.startswith("198.18.0."):
                    tun_ips.append(ip)
    except Exception:
        pass

    running_names: set[str] = set()
    try:
        for proc in psutil.process_iter(["name"]):
            try:
                n = str(proc.info.get("name") or "").lower()
                if n:
                    running_names.add(n)
            except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess):
                continue
    except Exception:
        pass

    tun_procs = sorted(
        n for n in running_names
        if any(k in n for k in ("flclash", "clash", "tailscale"))
    )
    if tun_ips or tun_procs:
        detail = []
        if tun_ips:
            detail.append(f"TUN IP: {', '.join(sorted(set(tun_ips)))}")
        if tun_procs:
            detail.append(f"进程: {', '.join(tun_procs)}")
        warnings.append(f"检测到 TUN 代理/虚拟组网环境（{'；'.join(detail)}），可能增加网络波动或延迟")

    # (b) 远程桌面/串流显示检测（gameviewer/parsec）
    remote_procs = sorted(
        n for n in running_names
        if any(k in n for k in ("gameviewer", "parsec"))
    )
    if remote_procs:
        warnings.append(
            f"检测到远程显示/串流进程（{', '.join(remote_procs)}），可能影响帧率或键鼠延迟"
        )

    # (c) 只读检查 HKCU\System\GameConfigStore GameDVR_Enabled
    if IS_WINDOWS:
        try:
            import winreg

            with winreg.OpenKey(
                winreg.HKEY_CURRENT_USER,
                r"System\GameConfigStore",
                0,
                winreg.KEY_READ,
            ) as key:
                val, _ = winreg.QueryValueEx(key, "GameDVR_Enabled")
                if int(val) != 0:
                    warnings.append(
                        f"检测到 GameDVR_Enabled={val}（已开启），建议在 Windows 设置中关闭以减少游戏录屏开销"
                    )
        except OSError:
            pass
        except Exception:
            pass

    # (d) 目标游戏进程 RSS 内存占用（只读）
    max_name, max_gb = check_target_memory_gb(target_processes)
    if max_name:
        warnings.append(f"当前目标进程 {max_name} 物理内存占用约 {max_gb:.2f} GB")

    return warnings
