"""GameFocusBoss 主程序入口：系统托盘、前台监控、防打扰与老板键调度。"""

from __future__ import annotations

import atexit
import ctypes
import ctypes.wintypes as wintypes
import datetime
import logging
import os
import queue
import signal
import sys
import threading
import time as _time
import tkinter as tk
from tkinter import messagebox
from typing import Any, Callable

import pystray
from PIL import Image, ImageDraw

import config_manager
from audio_helper import AudioController
from config_manager import (
    CONFIG_PATH,
    clear_recovery_state,
    is_autostart_enabled,
    load_config,
    load_recovery_state,
    open_config_dir,
    save_config,
    save_recovery_state,
    set_autostart,
)
from gui import SettingsWindow
from win32_helper import (
    IS_WINDOWS,
    ChatImeKeyListener,
    ChatImeStateMachine,
    GlobalHotkeyListener,
    MouseLRComboListener,
    WinKeyBlocker,
    find_chinese_hkl,
    check_target_memory_gb,
    find_windows_by_processes,
    run_pregame_env_check,
    focus_disguise_process,
    get_english_us_hkl,
    get_foreground_window_info,
    get_window_hkl,
    hide_window_with_detail,
    is_admin,
    is_window_valid,
    is_window_iconic,
    is_window_visible,
    play_beep,
    show_and_focus_window,
    show_desktop,
    switch_window_hkl,
    HIGH_PERF_POWER_GUID,
    disable_sticky_keys_hotkey,
    get_active_power_scheme,
    set_active_power_scheme,
    set_sticky_keys_flags,
)

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
)
logger = logging.getLogger("GameFocusBoss")


def _make_tray_icon(state: str = "idle") -> Image.Image:
    """生成清晰的红/绿/黄状态托盘图标（无需外部 ico 文件）。"""
    size = 64
    img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)

    colors = {
        "idle": ("#16a34a", "#dcfce7"),    # 绿色：待机监控
        "focus": ("#dc2626", "#fee2e2"),   # 红色：防打扰已激活（战斗态-英文）
        "chat": ("#2563eb", "#dbeafe"),    # 蓝色：防打扰已激活（聊天态-中文）
        "hidden": ("#d97706", "#fef3c7"),  # 琥珀色：老板键隐藏中
    }
    fg, bg = colors.get(state, colors["idle"])

    draw.ellipse((4, 4, size - 4, size - 4), fill=fg, outline=bg, width=4)
    draw.rounded_rectangle((20, 22, 44, 42), radius=6, fill=bg)
    draw.ellipse((24, 27, 30, 33), fill=fg)
    draw.ellipse((34, 27, 40, 33), fill=fg)
    return img


class AppController:
    """核心业务逻辑控制器（线程安全）。"""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self.config: dict[str, Any] = load_config()
        self.audio = AudioController()

        self.manual_focus_override: bool = False
        self.game_foreground_active: bool = False
        self.active_game_name: str = ""
        self.last_external_window: dict[str, Any] | None = None
        self.last_work_window: dict[str, Any] | None = None
        self._saved_sticky_flags: int | None = None
        self._saved_power_guid: str = ""
        self._input_paused: bool = False
        self._active_game_hwnd: int = 0
        self._en_us_hkl: int = 0
        self._fallback_zh_hkl: int = 0
        self._ime_sm = ChatImeStateMachine(en_hkl=0)

        # {hwnd: {"pid": int, "proc_name": str, "title": str, "muted": bool}}
        self.hidden_windows: dict[int, dict[str, Any]] = {}

        self._stop_event = threading.Event()
        self._poll_thread: threading.Thread | None = None
        self._tray: pystray.Icon | None = None
        self._root: tk.Tk | None = None
        self._settings_win: SettingsWindow | None = None
        self._shutting_down = False
        self._last_tray_state = ""
        # 供 WH_KEYBOARD_LL 低级键盘钩子零锁读取的无锁布尔快照，杜绝锁竞争导致卡顿
        self._block_win_flag: bool = False
        # 后台异步系统调整队列（带防抖与最新状态合并，powercfg 至少 2s 冷却）
        self._sys_cond = threading.Condition()
        self._sys_pending_state: dict[str, Any] | None = None
        self._sys_stop = False
        self._last_power_switch_ts: float = 0.0
        self._power_cooldown_s: float = 2.0
        self._boss_busy: bool = False
        self._last_boss_ts: float = 0.0
        self._boss_cooldown_s: float = 0.8
        self._last_mem_check_ts: float = 0.0
        self._last_mem_warn_ts: float = 0.0
        self._sys_worker = threading.Thread(
            target=self._sys_worker_loop, name="SysTweakWorker", daemon=True
        )
        self._sys_worker.start()

        # 独立后台串行音频工作线程，避免 COM 枚举/静音阻塞老板键
        self._audio_queue: queue.Queue[Callable[[], None] | None] = queue.Queue()
        self._audio_worker = threading.Thread(
            target=self._audio_worker_loop, name="AudioAsyncWorker", daemon=True
        )
        self._audio_worker.start()

        self._win_blocker = WinKeyBlocker(should_block=self.should_block_win_key)
        self._hotkey_listener = GlobalHotkeyListener(
            on_trigger=lambda: self._on_boss_trigger("键盘快捷键")
        )
        self._mouse_combo_listener = MouseLRComboListener(
            on_trigger=lambda: self._on_boss_trigger("鼠标左右键同时按"),
            is_enabled=lambda: bool(self.config.get("mouse_lr_boss_trigger", False)),
            get_cooldown_ms=lambda: int(self.config.get("mouse_lr_cooldown_ms", 800)),
            is_paused=lambda: self._input_paused,
        )
        self._chat_ime_listener = ChatImeKeyListener(
            on_enter=self._on_chat_enter,
            on_escape=self._on_chat_escape,
            is_active=self._is_chat_ime_listening,
        )

    def attach_ui(self, root: tk.Tk, settings_win: SettingsWindow) -> None:
        self._root = root
        self._settings_win = settings_win

    def add_log(self, message: str) -> None:
        stamp = datetime.datetime.now().strftime("%H:%M:%S")
        line = f"[{stamp}] {message}"
        logger.info("%s", message)
        if self._root is not None and self._settings_win is not None:
            try:
                self._root.after(0, lambda l=line: self._settings_win.append_log(l))
            except Exception:
                pass

    def get_last_external_window(self) -> dict[str, Any] | None:
        with self._lock:
            return dict(self.last_external_window) if self.last_external_window else None

    def set_autostart_enabled(self, enabled: bool) -> tuple[bool, str]:
        ok, msg = set_autostart(enabled)
        self.add_log(msg)
        return ok, msg

    def open_config_folder(self) -> tuple[bool, str]:
        ok, msg = open_config_dir()
        self.add_log(msg)
        return ok, msg

    def set_input_paused(self, paused: bool, restart_hotkey: bool = True) -> None:
        """录制快捷键期间暂停全局热键与鼠标组合触发。"""
        with self._lock:
            self._input_paused = bool(paused)
        if paused:
            self._hotkey_listener.stop()
        elif restart_hotkey:
            hk = str(self.config.get("boss_hotkey", "Ctrl+Alt+H"))
            ok, err = self._hotkey_listener.start(hk)
            if ok:
                self.add_log(f"热键已恢复监听：{hk}")
            else:
                self.add_log(f"热键监听失败：{err}")

    def _on_boss_trigger(self, source: str) -> None:
        with self._lock:
            if self._input_paused:
                return
        self.toggle_boss_key(source=source)

    def audio_available(self) -> bool:
        return self.audio.available

    def is_focus_active(self) -> bool:
        with self._lock:
            return bool(self.manual_focus_override or self.game_foreground_active)

    def _sync_block_win_flag(self) -> None:
        """同步更新供 WH_KEYBOARD_LL 零锁读取的布尔快照。"""
        if not self.config.get("block_win_key", False):
            self._block_win_flag = False
        else:
            self._block_win_flag = bool(
                self.manual_focus_override or self.game_foreground_active
            )

    def _sync_optional_listeners(self) -> None:
        """仅在对应选项开启时启动钩子或按键轮询线程；关闭时彻底停止/卸载。"""
        if self.config.get("block_win_key", False):
            self._win_blocker.start()
        else:
            self._win_blocker.stop()

        if self.config.get("mouse_lr_boss_trigger", False):
            self._mouse_combo_listener.start()
        else:
            self._mouse_combo_listener.stop()

        if self.config.get("auto_switch_english_ime", False):
            self._ensure_ime_hkls()

        if self.config.get("auto_switch_english_ime", False) and self.config.get(
            "auto_chat_ime_switch", False
        ):
            self._chat_ime_listener.start()
        else:
            self._chat_ime_listener.stop()

    def _enqueue_audio_task(self, fn: Callable[[], None]) -> None:
        """将 COM 音频静音/恢复异步投递至串行后台线程。"""
        try:
            self._audio_queue.put_nowait(fn)
        except Exception:
            pass

    def _audio_worker_loop(self) -> None:
        while True:
            try:
                task = self._audio_queue.get(timeout=0.5)
            except queue.Empty:
                if self._stop_event.is_set():
                    break
                continue
            if task is None:
                break
            try:
                task()
            except Exception as exc:
                logger.debug("后台音频任务执行异常: %s", exc)

    def _enqueue_sys_state(self, state: dict[str, Any]) -> None:
        """投递最新系统调整目标状态（覆盖未执行的旧状态，防止快速切窗堆积）。"""
        with self._sys_cond:
            self._sys_pending_state = dict(state)
            self._sys_cond.notify()

    def _sys_worker_loop(self) -> None:

        while True:
            with self._sys_cond:
                while self._sys_pending_state is None and not self._sys_stop:
                    self._sys_cond.wait(timeout=0.5)
                if self._sys_stop:
                    break
                state = self._sys_pending_state
                assert state is not None
                needs_power = bool(
                    state.get("auto_high_perf") or state.get("saved_power")
                )
                if needs_power and self._last_power_switch_ts > 0.0:
                    elapsed = _time.monotonic() - self._last_power_switch_ts
                    remaining = self._power_cooldown_s - elapsed
                    if remaining > 0.0:
                        self._sys_cond.wait(timeout=remaining)
                        if self._sys_stop:
                            break
                        state = self._sys_pending_state
                        if state is None:
                            continue
                self._sys_pending_state = None

            try:
                mode = state.get("mode")
                if mode == "enter":
                    self._apply_enter_game_sys_tweaks(
                        bool(state.get("disable_sticky", False)),
                        bool(state.get("auto_high_perf", False)),
                    )
                elif mode == "exit":
                    self._apply_exit_game_sys_tweaks(
                        state.get("saved_sticky"),
                        str(state.get("saved_power", "")),
                    )
            except Exception as exc:
                logger.debug("后台系统任务执行异常: %s", exc)

    def _apply_enter_game_sys_tweaks(
        self, disable_sticky: bool, auto_high_perf: bool
    ) -> None:

        if disable_sticky:
            saved_flags = disable_sticky_keys_hotkey()
            if saved_flags is not None:
                with self._lock:
                    self._saved_sticky_flags = saved_flags
        if auto_high_perf:
            cur_guid = get_active_power_scheme()
            self._last_power_switch_ts = _time.monotonic()
            if cur_guid and cur_guid != HIGH_PERF_POWER_GUID:
                if set_active_power_scheme(HIGH_PERF_POWER_GUID):
                    with self._lock:
                        self._saved_power_guid = cur_guid
                else:
                    self.add_log("未检测到高性能电源计划或切换失败，已跳过电源切换。")

    def _apply_exit_game_sys_tweaks(
        self, saved_sticky: int | None, saved_power: str
    ) -> None:

        if saved_sticky is not None:
            set_sticky_keys_flags(saved_sticky)
        if saved_power:
            set_active_power_scheme(saved_power)
            self._last_power_switch_ts = _time.monotonic()

    def should_block_win_key(self) -> bool:
        return self._block_win_flag

    def hidden_count(self) -> int:
        with self._lock:
            return len(self.hidden_windows)

    def _ensure_ime_hkls(self) -> None:
        """仅在显式启用自动切换英文输入法时懒加载 HKL，启动阶段绝不触碰系统输入法布局。"""
        if not IS_WINDOWS:
            return
        with self._lock:
            need_en = not self._en_us_hkl
            need_zh = not self._fallback_zh_hkl
        en_hkl = get_english_us_hkl() if need_en else 0
        zh_hkl = find_chinese_hkl() if need_zh else 0
        with self._lock:
            if en_hkl and not self._en_us_hkl:
                self._en_us_hkl = en_hkl
                self._ime_sm.set_en_hkl(en_hkl)
            if zh_hkl and not self._fallback_zh_hkl:
                self._fallback_zh_hkl = zh_hkl

    def _is_chat_ime_listening(self) -> bool:
        with self._lock:
            if self._input_paused:
                return False
            if not self.config.get("auto_switch_english_ime", False):
                return False
            if not self.config.get("auto_chat_ime_switch", False):
                return False
            return bool(self.game_foreground_active and self._ime_sm.in_game)

    def _on_chat_enter(self, alt_down: bool) -> None:
        if alt_down:
            return
        with self._lock:
            if not self._is_chat_ime_listening():
                return
            hwnd = self._ime_sm.current_hwnd or self._active_game_hwnd
            target_hkl = self._ime_sm.on_enter(
                alt_down=alt_down,
                fallback_zh_hkl=self._fallback_zh_hkl,
            )
            mode_label = "聊天态-中文" if self._ime_sm.chat_mode else "战斗态-英文"
        if target_hkl and hwnd and is_window_valid(hwnd):
            switch_window_hkl(hwnd, target_hkl)
        self.add_log(f"输入法切换（Enter）：{mode_label}")
        self._update_tray_icon()
        self._notify_ui_refresh()

    def _on_chat_escape(self) -> None:
        with self._lock:
            if not self._is_chat_ime_listening():
                return
            hwnd = self._ime_sm.current_hwnd or self._active_game_hwnd
            target_hkl = self._ime_sm.on_escape()
            if not target_hkl:
                return
        if hwnd and is_window_valid(hwnd):
            switch_window_hkl(hwnd, target_hkl)
        self.add_log("输入法切换（Esc）：战斗态-英文")
        self._update_tray_icon()
        self._notify_ui_refresh()

    def is_chat_typing_mode(self) -> bool:
        with self._lock:
            return bool(self._ime_sm.in_game and self._ime_sm.chat_mode)

    def get_ime_mode_label(self) -> str:
        with self._lock:
            if not self.config.get("auto_switch_english_ime", False):
                return ""
            if not self.config.get("auto_chat_ime_switch", False):
                return ""
            return "聊天态-中文" if self._ime_sm.chat_mode else "战斗态-英文"

    def reset_chat_ime_mode(self) -> None:
        with self._lock:
            hwnd = self._ime_sm.current_hwnd or self._active_game_hwnd
            target_hkl = self._ime_sm.reset_to_combat()
        if target_hkl and hwnd and is_window_valid(hwnd):
            switch_window_hkl(hwnd, target_hkl)
        self.add_log("输入法已手动复位：战斗态-英文")
        self._update_tray_icon(force=True)
        self._notify_ui_refresh()

    def start(self) -> tuple[bool, str]:
        """启动监控线程与全局快捷键；可选钩子/轮询线程仅在用户显式启用时启动。"""
        self._recover_orphaned_windows()
        self._sync_block_win_flag()
        self._sync_optional_listeners()
        hk = str(self.config.get("boss_hotkey", "Ctrl+Alt+H"))
        ok, err = self._hotkey_listener.start(hk)

        self._stop_event.clear()
        self._poll_thread = threading.Thread(
            target=self._poll_loop, name="ForegroundMonitorThread", daemon=True
        )
        self._poll_thread.start()
        self._update_tray_icon(force=True)

        perm = "管理员" if is_admin() else "普通用户"
        autostart_state = "已开启" if is_autostart_enabled() else "未开启"
        win_hook_state = "已开启" if self.config.get("block_win_key", False) else "已关闭"
        chat_ime_state = "已开启" if self.config.get("auto_chat_ime_switch", False) else "已关闭"
        power_state = "已开启" if self.config.get("auto_high_perf_power", False) else "已关闭"
        ime_state = "已开启" if self.config.get("auto_switch_english_ime", False) else "已关闭"
        sticky_state = "已开启" if self.config.get("disable_sticky_keys", False) else "已关闭"
        mode_state = "仅最小化" if self.config.get("minimize_only", True) else "SW_HIDE 隐藏"
        self.add_log(
            f"程序已启动 v1.3.4（老板键模式：{mode_state}，权限：{perm}，开机自启：{autostart_state}，英文IME：{ime_state}，粘滞键：{sticky_state}，Win键钩子：{win_hook_state}，聊天态轮询：{chat_ime_state}，电源切换：{power_state}）"
        )
        self.add_log(f"持久化配置文件路径：{CONFIG_PATH}")
        if config_manager.LAST_MIGRATION_MESSAGE:
            self.add_log(f"迁移提示：{config_manager.LAST_MIGRATION_MESSAGE}")
        if ok:
            self.add_log(f"全局老板键注册成功：{hk}")
        else:
            self.add_log(f"⚠ {err}")
        self.log_matching_windows()
        return ok, err

    def log_matching_windows(self) -> list[Any]:
        with self._lock:
            targets = set(self.config.get("target_processes", []))
        wins = find_windows_by_processes(
            targets, visible_only=True, exclude_pid=os.getpid()
        )
        if not targets:
            self.add_log("目标进程列表为空，请先在「游戏进程列表」添加进程名。")
        elif not wins:
            self.add_log(
                f"当前未匹配到可见目标窗口（已配置：{', '.join(sorted(targets))}）"
            )
        else:
            desc = "；".join(
                f"{w.process_name}[hwnd={w.hwnd}, pid={w.pid}, 标题={w.title[:24]}]"
                for w in wins
            )
            self.add_log(f"匹配到 {len(wins)} 个目标窗口：{desc}")
        return wins

    def apply_config(
        self,
        new_config: dict[str, Any],
        force_rebind: bool = False,
        silent: bool = False,
    ) -> tuple[bool, str]:
        """保存并立即应用新配置（支持热更新快捷键与静默自动保存）。"""
        with self._lock:
            old_hotkey = str(self.config.get("boss_hotkey", ""))
            self.config = dict(new_config)
            cfg_snapshot = dict(self.config)
            self._sync_block_win_flag()
            new_hotkey = str(self.config.get("boss_hotkey", "Ctrl+Alt+H"))
        save_config(cfg_snapshot)

        ok, err = True, ""
        if (
            force_rebind
            or new_hotkey != old_hotkey
            or not self._hotkey_listener.is_registered
        ):
            ok, err = self._hotkey_listener.start(new_hotkey)
            if ok:
                if not silent:
                    self.add_log(f"全局老板键已更新并注册成功：{new_hotkey}")
            else:
                self.add_log(f"⚠ {err}")

        self._sync_optional_listeners()
        self._update_tray_icon(force=True)
        self._notify_ui_refresh()
        return ok, err

    def set_manual_focus(self, enabled: bool) -> None:
        with self._lock:
            prev = self.is_focus_active()
            self.manual_focus_override = bool(enabled)
            self._sync_block_win_flag()
            now = self.is_focus_active()

        if now != prev and self.config.get("focus_beep", False):
            play_beep(960 if now else 620, 70)

        self._update_tray_icon()
        self._notify_ui_refresh()

    def toggle_boss_key(self, source: str = "快捷键") -> None:
        """老板键核心逻辑：若已有隐藏窗口则全部恢复，否则隐藏目标游戏窗口。"""
        now = _time.monotonic()
        with self._lock:
            if self._boss_busy:
                return
            if now - self._last_boss_ts < self._boss_cooldown_s:
                return
            self._boss_busy = True
            self._last_boss_ts = now
            has_hidden = bool(self.hidden_windows)

        try:
            self.add_log(f"收到老板键触发（来源：{source}）")
            if has_hidden:
                self.restore_all_hidden()
            else:
                self.hide_target_games()
        finally:
            with self._lock:
                self._boss_busy = False

    def run_env_check(self) -> list[str]:
        """执行开玩前只读环境体检并逐行写入日志。"""
        with self._lock:
            targets = list(self.config.get("target_processes", []))
        lines = run_pregame_env_check(targets)
        for line in lines:
            self.add_log(line)
        return lines

    def hide_target_games(self) -> int:
        """隐藏所有匹配目标进程列表的可见游戏窗口，并按需静音与切换焦点。"""
        with self._lock:
            targets = set(self.config.get("target_processes", []))
            mute_on_hide = bool(self.config.get("mute_on_hide", True))
            minimize_only = bool(self.config.get("minimize_only", True))
            switch_disguise = bool(self.config.get("switch_to_disguise", False))
            disguise_mode = str(self.config.get("disguise_mode", "desktop"))
            disguise_proc = str(self.config.get("disguise_process", "")).strip()

        wins = find_windows_by_processes(
            targets, visible_only=True, exclude_pid=os.getpid()
        )
        if not wins:
            self.add_log(
                "未找到可隐藏的可见目标窗口（请点击“检测当前匹配窗口”确认进程名是否在列表中）"
            )
            return 0

        hidden_now: list[dict[str, Any]] = []
        pids_to_mute: set[int] = set()

        for w in wins:
            ok, detail = hide_window_with_detail(w.hwnd, minimize_only=minimize_only)
            if ok:
                record = {
                    "hwnd": w.hwnd,
                    "pid": w.pid,
                    "proc_name": w.process_name,
                    "title": w.title,
                    "muted": False,
                    "minimize_only": minimize_only,
                }
                hidden_now.append(record)
                pids_to_mute.add(w.pid)
                self.add_log(
                    f"✓ 已隐藏 {w.process_name} (hwnd={w.hwnd}, pid={w.pid}) — {detail}"
                )
            else:
                self.add_log(
                    f"✗ 隐藏失败 {w.process_name} (hwnd={w.hwnd}, pid={w.pid}) — {detail}"
                )

        if not hidden_now:
            return 0

        will_mute = bool(mute_on_hide and pids_to_mute)
        with self._lock:
            prev_game_hwnd = self._ime_sm.current_hwnd or self._active_game_hwnd
            auto_ime = bool(self.config.get("auto_switch_english_ime", False))
            for rec in hidden_now:
                rec["muted"] = will_mute and (rec["pid"] in pids_to_mute)
                self.hidden_windows[rec["hwnd"]] = rec
            self.game_foreground_active = False
            self.active_game_name = ""
            self._active_game_hwnd = 0
            self._sync_block_win_flag()
            switched_hwnd = self._ime_sm.switched_hwnd
            old_hkl = self._ime_sm.exit_game()
            recovery_snapshot = list(self.hidden_windows.values())
        if auto_ime and old_hkl and prev_game_hwnd and switched_hwnd == prev_game_hwnd and is_window_valid(prev_game_hwnd):
            switch_window_hkl(prev_game_hwnd, old_hkl)
        if will_mute:
            pids_snapshot = set(pids_to_mute)
            self._enqueue_audio_task(lambda ps=pids_snapshot: self.audio.mute_pids(ps))
        save_recovery_state(recovery_snapshot)

        if switch_disguise:
            if disguise_mode == "last_work":
                with self._lock:
                    last_work = dict(self.last_work_window) if self.last_work_window else None
                last_hwnd = int(last_work.get("hwnd", 0)) if last_work else 0
                if last_hwnd and is_window_valid(last_hwnd) and (
                is_window_visible(last_hwnd) or is_window_iconic(last_hwnd)
            ):
                    show_and_focus_window(last_hwnd)
                else:
                    show_desktop()
            elif disguise_mode == "process" and disguise_proc:
                if not focus_disguise_process(disguise_proc):
                    show_desktop()
            else:
                show_desktop()

        self._update_tray_icon()
        self._notify_ui_refresh()
        return len(hidden_now)

    def restore_all_hidden(self) -> int:
        """恢复所有由老板键隐藏的游戏窗口并还原静音状态。"""
        with self._lock:
            records = list(self.hidden_windows.values())
            self.hidden_windows.clear()

        if not records:
            clear_recovery_state()
            self._update_tray_icon()
            self._notify_ui_refresh()
            return 0

        restored_count = 0
        pids_to_restore: set[int] = set()

        for rec in records:
            hwnd = int(rec.get("hwnd", 0))
            pid = int(rec.get("pid", 0))
            if rec.get("muted") and pid:
                pids_to_restore.add(pid)
            if hwnd and is_window_valid(hwnd):
                if show_and_focus_window(hwnd, minimize_only=bool(rec.get("minimize_only", True))):
                    restored_count += 1

        if pids_to_restore:
            pids_snapshot = set(pids_to_restore)
            self._enqueue_audio_task(
                lambda ps=pids_snapshot: self.audio.restore_pids(ps)
            )
        else:
            self._enqueue_audio_task(lambda: self.audio.restore_pids())

        clear_recovery_state()
        self._update_tray_icon()
        self._notify_ui_refresh()
        self.add_log(f"✓ 已恢复 {restored_count} 个隐藏窗口并还原音量")
        return restored_count

    def _recover_orphaned_windows(self) -> None:
        """如果上次程序被强杀导致窗口仍处于隐藏状态，启动时自动尝试恢复。"""
        orphans = load_recovery_state()
        if not orphans:
            return
        pids: set[int] = set()
        for rec in orphans:
            hwnd = int(rec.get("hwnd", 0))
            pid = int(rec.get("pid", 0))
            if hwnd and is_window_valid(hwnd):
                show_and_focus_window(hwnd, minimize_only=bool(rec.get("minimize_only", True)))
            if rec.get("muted") and pid:
                pids.add(pid)
        if pids:
            pids_snapshot = set(pids)
            self._enqueue_audio_task(
                lambda ps=pids_snapshot: self.audio.restore_pids(ps)
            )
        clear_recovery_state()

    def _poll_loop(self) -> None:
        while not self._stop_event.is_set():
            try:
                self._check_foreground_once()
            except Exception as exc:
                logger.debug("前台检测异常: %s", exc)

            with self._lock:
                interval_s = float(self.config.get("poll_interval_ms", 600)) / 1000.0
            self._stop_event.wait(timeout=max(0.25, interval_s))

    def _check_foreground_once(self) -> None:
        if not IS_WINDOWS:
            return

        with self._lock:
            auto_enabled = bool(self.config.get("auto_focus_mode", True))
            auto_ime = bool(self.config.get("auto_switch_english_ime", False))
            disable_sticky = bool(self.config.get("disable_sticky_keys", False))
            auto_high_perf = bool(self.config.get("auto_high_perf_power", False))
            targets = {
                p.strip().lower().removesuffix(".exe")
                for p in self.config.get("target_processes", [])
                if p.strip()
            }
            prev_active = self.game_foreground_active
            prev_hwnd = self._active_game_hwnd
            beep_enabled = bool(self.config.get("focus_beep", False))

        info = get_foreground_window_info()
        if info is not None and info.pid != os.getpid() and info.process_name:
            with self._lock:
                self.last_external_window = {
                    "hwnd": info.hwnd,
                    "pid": info.pid,
                    "process_name": info.process_name,
                    "title": info.title,
                }

        if not auto_enabled:
            if prev_active:
                self._exit_game_focus(prev_hwnd, beep_enabled)
            return

        proc_key = info.process_name.lower().removesuffix(".exe") if info else ""
        is_target = bool(info and proc_key in targets)
        if info is not None and info.pid != os.getpid() and info.process_name and not is_target:
            with self._lock:
                self.last_work_window = {
                    "hwnd": info.hwnd,
                    "pid": info.pid,
                    "process_name": info.process_name,
                    "title": info.title,
                }

        if is_target and info is not None:
            if not prev_active or prev_hwnd != info.hwnd:
                with self._lock:
                    self.game_foreground_active = True
                    self.active_game_name = info.process_name
                    self._active_game_hwnd = info.hwnd
                    self._sync_block_win_flag()

                if auto_ime:
                    self._ensure_ime_hkls()
                    cur_hkl = get_window_hkl(info.hwnd)
                    with self._lock:
                        target_hkl = self._ime_sm.enter_game(
                            info.hwnd,
                            cur_hkl,
                            fallback_zh_hkl=self._fallback_zh_hkl,
                        )
                    if target_hkl and cur_hkl != target_hkl:
                        if switch_window_hkl(info.hwnd, target_hkl):
                            with self._lock:
                                self._ime_sm.mark_switched(info.hwnd)
                else:
                    with self._lock:
                        self._ime_sm.in_game = True
                        self._ime_sm.current_hwnd = info.hwnd
                if not prev_active and (disable_sticky or auto_high_perf):
                    self._enqueue_sys_state(
                        {
                            "mode": "enter",
                            "disable_sticky": disable_sticky,
                            "auto_high_perf": auto_high_perf,
                        }
                    )

                if not prev_active and beep_enabled:
                    play_beep(920, 65)

                self._update_tray_icon()
                self._notify_ui_refresh()
            else:
                now = _time.monotonic()
                if now - self._last_mem_check_ts >= 90.0:
                    self._last_mem_check_ts = now
                    mem_name, mem_gb = check_target_memory_gb(targets)
                    if mem_name and mem_gb >= 4.5 and (now - self._last_mem_warn_ts >= 600.0):
                        self._last_mem_warn_ts = now
                        msg = (
                            f"提示：{mem_name} 当前内存占用约 {mem_gb:.1f} GB，"
                            "建议在合适时机关注或重启游戏避免闪退（只读提示，不干扰游戏）。"
                        )
                        self.add_log(msg)
                        if self._tray is not None:
                            try:
                                self._tray.notify(msg, "GameFocusBoss 内存提醒")
                            except Exception:
                                pass
        else:
            if prev_active:
                self._exit_game_focus(prev_hwnd, beep_enabled)

    def _exit_game_focus(self, prev_hwnd: int, beep_enabled: bool) -> None:
        with self._lock:
            self.game_foreground_active = False
            self.active_game_name = ""
            self._active_game_hwnd = 0
            self._sync_block_win_flag()
            switched_hwnd = self._ime_sm.switched_hwnd
            old_hkl = self._ime_sm.exit_game()
            auto_ime = bool(self.config.get("auto_switch_english_ime", False))
            saved_sticky = self._saved_sticky_flags
            self._saved_sticky_flags = None
            saved_power = self._saved_power_guid
            self._saved_power_guid = ""

        if auto_ime and old_hkl and prev_hwnd and switched_hwnd == prev_hwnd and is_window_valid(prev_hwnd):
            switch_window_hkl(prev_hwnd, old_hkl)
        if saved_sticky is not None or saved_power:
            self._enqueue_sys_state(
                {
                    "mode": "exit",
                    "saved_sticky": saved_sticky,
                    "saved_power": saved_power,
                }
            )

        if beep_enabled:
            play_beep(600, 65)

        self._update_tray_icon()
        self._notify_ui_refresh()

    def _restore_all_imes(self) -> None:
        with self._lock:
            hwnd = self._ime_sm.current_hwnd or self._active_game_hwnd
            switched_hwnd = self._ime_sm.switched_hwnd
            old_hkl = self._ime_sm.exit_game()
        auto_ime = bool(self.config.get("auto_switch_english_ime", False))
        if auto_ime and old_hkl and hwnd and switched_hwnd == hwnd and is_window_valid(hwnd):
            switch_window_hkl(hwnd, old_hkl)

    def _tray_state_key(self) -> str:
        if self.hidden_count() > 0:
            return "hidden"
        if self.is_focus_active():
            if self.config.get("auto_chat_ime_switch", False) and self.is_chat_typing_mode():
                return "chat"
            return "focus"
        return "idle"

    def _update_tray_icon(self, force: bool = False) -> None:
        if self._tray is None:
            return
        state = self._tray_state_key()
        if not force and state == self._last_tray_state:
            return
        self._last_tray_state = state
        labels = {
            "idle": "GameFocusBoss - 待机中",
            "focus": "GameFocusBoss - 防打扰中（战斗态-英文）",
            "chat": "GameFocusBoss - 防打扰中（聊天态-中文）",
            "hidden": "GameFocusBoss - 游戏已隐藏",
        }
        try:
            self._tray.icon = _make_tray_icon(state)
            self._tray.title = labels.get(state, "GameFocusBoss")
        except Exception:
            pass

    def _notify_ui_refresh(self) -> None:
        if self._root is not None and self._settings_win is not None:
            try:
                self._root.after(0, self._settings_win.refresh_status)
            except Exception:
                pass

    def set_tray(self, tray: pystray.Icon) -> None:
        self._tray = tray

    def shutdown(self) -> None:
        """安全退出：恢复全部隐藏窗口、还原静音、还原输入法、卸载钩子与热键。"""
        with self._lock:
            if self._shutting_down:
                return
            self._shutting_down = True
            self._block_win_flag = False
            saved_sticky = self._saved_sticky_flags
            self._saved_sticky_flags = None
            saved_power = self._saved_power_guid
            self._saved_power_guid = ""
        with self._sys_cond:
            self._sys_stop = True
            self._sys_pending_state = None
            self._sys_cond.notify_all()
        try:
            if saved_sticky is not None:
                set_sticky_keys_flags(saved_sticky)
        except Exception:
            pass
        try:
            if saved_power:
                set_active_power_scheme(saved_power)
        except Exception:
            pass

        self._stop_event.set()
        try:
            self._chat_ime_listener.stop()
        except Exception:
            pass
        try:
            self._mouse_combo_listener.stop()
        except Exception:
            pass
        try:
            self._hotkey_listener.stop()
        except Exception:
            pass
        try:
            self._win_blocker.stop()
        except Exception:
            pass
        try:
            self._restore_all_imes()
        except Exception:
            pass
        try:
            self.restore_all_hidden()
        except Exception:
            pass
        try:
            self._audio_queue.put_nowait(None)
        except Exception:
            pass
        try:
            self.audio.restore_pids()
        except Exception:
            pass
        if self._tray is not None:
            try:
                self._tray.stop()
            except Exception:
                pass
        if self._poll_thread and self._poll_thread.is_alive():
            self._poll_thread.join(timeout=1.5)


def _acquire_single_instance_mutex() -> object | None:
    """Windows 单实例互斥体，防止重复多开导致快捷键冲突。"""
    if not IS_WINDOWS:
        return True
    try:
        kernel32 = ctypes.windll.kernel32
        kernel32.CreateMutexW.argtypes = [
            wintypes.LPVOID,
            wintypes.BOOL,
            wintypes.LPCWSTR,
        ]
        kernel32.CreateMutexW.restype = wintypes.HANDLE
        kernel32.GetLastError.argtypes = []
        kernel32.GetLastError.restype = wintypes.DWORD

        mutex = kernel32.CreateMutexW(
            None, False, "Local\\GameFocusBoss_SingleInstance_Mutex"
        )
        if kernel32.GetLastError() == 183:  # ERROR_ALREADY_EXISTS
            return None
        return mutex
    except Exception:
        return True


def main() -> None:
    mutex = _acquire_single_instance_mutex()
    if mutex is None:
        root_tmp = tk.Tk()
        root_tmp.withdraw()
        messagebox.showinfo(
            "GameFocusBoss 已在运行",
            "程序已在系统托盘中运行，请双击右下角托盘图标打开设置界面。",
        )
        root_tmp.destroy()
        return

    controller = AppController()
    root = tk.Tk()

    def hide_to_tray() -> None:
        root.withdraw()

    def show_window() -> None:
        root.after(0, lambda: (root.deiconify(), root.lift(), root.focus_force()))

    def exit_app() -> None:
        controller.shutdown()
        try:
            root.after(0, root.quit)
        except Exception:
            pass

    settings_win = SettingsWindow(
        root=root,
        controller=controller,
        on_hide_to_tray=hide_to_tray,
        on_exit_app=exit_app,
    )
    controller.attach_ui(root, settings_win)

    atexit.register(controller.shutdown)
    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            signal.signal(sig, lambda _s, _f: exit_app())
        except Exception:
            pass

    old_excepthook = sys.excepthook

    def _safe_excepthook(exc_type: Any, exc_value: Any, exc_tb: Any) -> None:
        logger.error("未捕获异常，正在执行安全恢复...", exc_info=(exc_type, exc_value, exc_tb))
        controller.shutdown()
        old_excepthook(exc_type, exc_value, exc_tb)

    sys.excepthook = _safe_excepthook

    ok, err = controller.start()
    if not ok and err:
        messagebox.showwarning("快捷键提示", err)

    def _on_toggle_manual(icon: pystray.Icon, item: pystray.MenuItem) -> None:
        controller.set_manual_focus(not controller.manual_focus_override)

    def _on_boss_key(icon: pystray.Icon, item: pystray.MenuItem) -> None:
        controller.toggle_boss_key(source="托盘菜单")

    def _on_restore(icon: pystray.Icon, item: pystray.MenuItem) -> None:
        controller.restore_all_hidden()

    def _on_reset_ime(icon: pystray.Icon, item: pystray.MenuItem) -> None:
        controller.reset_chat_ime_mode()

    menu = pystray.Menu(
        pystray.MenuItem("打开设置界面", lambda _i, _m: show_window(), default=True),
        pystray.MenuItem(
            "手动防打扰锁",
            _on_toggle_manual,
            checked=lambda _item: controller.manual_focus_override,
        ),
        pystray.MenuItem("老板键：隐藏/恢复游戏", _on_boss_key),
        pystray.MenuItem("一键恢复所有隐藏窗口", _on_restore),
        pystray.MenuItem("输入法复位：切回战斗态（英文）", _on_reset_ime),
        pystray.Menu.SEPARATOR,
        pystray.MenuItem("安全退出", lambda _i, _m: exit_app()),
    )

    tray = pystray.Icon(
        "GameFocusBoss",
        _make_tray_icon("idle"),
        "GameFocusBoss - 待机中",
        menu,
    )
    controller.set_tray(tray)
    controller._update_tray_icon(force=True)

    tray_thread = threading.Thread(
        target=tray.run, name="SystemTrayThread", daemon=True
    )
    tray_thread.start()

    if controller.config.get("start_minimized", False):
        root.withdraw()

    try:
        root.mainloop()
    finally:
        controller.shutdown()
        try:
            root.destroy()
        except Exception:
            pass


if __name__ == "__main__":
    main()
