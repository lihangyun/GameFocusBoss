"""极简中文 GUI 设置窗口（基于 Python 标准库 tkinter）。"""

from __future__ import annotations

import datetime
import os
import tkinter as tk
from tkinter import messagebox, ttk
from typing import Callable

from config_manager import CONFIG_PATH, is_autostart_enabled
from win32_helper import (
    format_hotkey_display,
    is_admin,
    list_visible_windows,
    parse_hotkey,
)

HOTKEY_PRESETS = [
    "Ctrl+Alt+H",
    "Ctrl+Shift+B",
    "Ctrl+`",
    "Alt+Z",
    "Alt+X",
    "F9",
    "F10",
    "F11",
    "F12",
]

_MODIFIER_KEYSYMS = {
    "Control_L",
    "Control_R",
    "Alt_L",
    "Alt_R",
    "Shift_L",
    "Shift_R",
    "Super_L",
    "Super_R",
    "Win_L",
    "Win_R",
    "Meta_L",
    "Meta_R",
}

_KEYSYM_NAME_MAP = {
    "escape": "Esc",
    "space": "Space",
    "tab": "Tab",
    "return": "Enter",
    "backspace": "Backspace",
    "insert": "Insert",
    "delete": "Delete",
    "home": "Home",
    "end": "End",
    "prior": "PageUp",
    "next": "PageDown",
    "up": "Up",
    "down": "Down",
    "left": "Left",
    "right": "Right",
    "pause": "Pause",
    "scroll_lock": "ScrollLock",
    "grave": "`",
    "asciitilde": "`",
    "minus": "-",
    "equal": "=",
    "bracketleft": "[",
    "bracketright": "]",
    "backslash": "\\",
    "semicolon": ";",
    "apostrophe": "'",
    "comma": ",",
    "period": ".",
    "slash": "/",
}


def _event_to_hotkey(event: tk.Event) -> str | None:
    """将 tkinter 按键事件转换为标准快捷键字符串，如 'Ctrl+Alt+H' 或 'F10'。"""
    keysym = event.keysym
    if not keysym or keysym in _MODIFIER_KEYSYMS:
        return None

    low = keysym.lower()
    if low in _KEYSYM_NAME_MAP:
        key_name = _KEYSYM_NAME_MAP[low]
    elif len(keysym) == 1 and keysym.isalnum():
        key_name = keysym.upper()
    elif low.startswith("f") and low[1:].isdigit():
        num = int(low[1:])
        if 1 <= num <= 12:
            key_name = f"F{num}"
        else:
            return None
    else:
        return None

    state = int(event.state)
    parts: list[str] = []
    if state & 0x0004:  # Control
        parts.append("Ctrl")
    if state & 0x0008 or state & 0x20000:  # Alt (Win32 / Tk mask)
        parts.append("Alt")
    if state & 0x0001:  # Shift
        parts.append("Shift")

    parts.append(key_name)
    return format_hotkey_display("+".join(parts))


class SettingsWindow:
    """设置界面：支持持久化配置展示、开机自启动、自动保存与快捷添加窗口。"""

    def __init__(
        self,
        root: tk.Tk,
        controller: object,
        on_hide_to_tray: Callable[[], None],
        on_exit_app: Callable[[], None],
    ) -> None:
        self.root = root
        self.controller = controller
        self.on_hide_to_tray = on_hide_to_tray
        self.on_exit_app = on_exit_app
        self._recording_hotkey = False
        self._record_bind_id: str | None = None
        self._syncing = False

        self.root.title("GameFocusBoss v1.3.3 - 游戏防打扰与老板键（零侵入安全版）")
        self.root.geometry("700x800")
        self.root.minsize(640, 680)
        self.root.protocol("WM_DELETE_WINDOW", self.on_hide_to_tray)

        self._build_vars()
        self._build_ui()
        self.sync_from_config()
        self.refresh_status()

    def _build_vars(self) -> None:
        self.var_auto_focus = tk.BooleanVar()
        self.var_manual_focus = tk.BooleanVar()
        self.var_auto_ime = tk.BooleanVar()
        self.var_auto_chat_ime = tk.BooleanVar()
        self.var_disable_sticky = tk.BooleanVar()
        self.var_auto_high_perf = tk.BooleanVar()
        self.var_block_win = tk.BooleanVar()
        self.var_beep = tk.BooleanVar()
        self.var_autostart = tk.BooleanVar()

        self.var_hotkey = tk.StringVar()
        self.var_hotkey_hint = tk.StringVar(value="")
        self.var_mouse_lr = tk.BooleanVar()
        self.var_mouse_cooldown = tk.StringVar(value="800")

        self.var_minimize_only = tk.BooleanVar(value=True)
        self.var_mute_on_hide = tk.BooleanVar()
        self.var_switch_disguise = tk.BooleanVar()
        self.var_disguise_mode = tk.StringVar(value="desktop")
        self.var_disguise_process = tk.StringVar()
        self.var_start_minimized = tk.BooleanVar()
        self.var_add_proc = tk.StringVar()

        self.var_status_badge = tk.StringVar(value="待机中")
        self.var_hidden_count = tk.StringVar(value="当前已隐藏窗口：0")
        self.var_autosave_status = tk.StringVar(value="")

    def _build_ui(self) -> None:
        style = ttk.Style(self.root)
        try:
            style.theme_use("vista")
        except tk.TclError:
            pass

        main = ttk.Frame(self.root, padding=12)
        main.pack(fill="both", expand=True)

        # 顶部运行状态与配置位置栏
        status_frame = ttk.LabelFrame(main, text="运行状态与配置位置", padding=8)
        status_frame.pack(fill="x", pady=(0, 8))

        top_row = ttk.Frame(status_frame)
        top_row.pack(fill="x")

        self.lbl_status_dot = tk.Label(
            top_row,
            text="●",
            font=("Microsoft YaHei UI", 14),
            fg="#16a34a",
        )
        self.lbl_status_dot.pack(side="left", padx=(0, 6))

        ttk.Label(
            top_row,
            textvariable=self.var_status_badge,
            font=("Microsoft YaHei UI", 10, "bold"),
        ).pack(side="left")

        ttk.Label(
            top_row,
            textvariable=self.var_hidden_count,
            foreground="#555555",
        ).pack(side="right")

        admin_flag = is_admin()
        perm_text = (
            "当前权限：管理员（可隐藏普通及管理员权限游戏窗口）"
            if admin_flag
            else "当前权限：普通用户（若游戏以管理员权限运行，请右键“以管理员身份运行”本工具）"
        )
        perm_color = "#15803d" if admin_flag else "#b45309"
        tk.Label(
            status_frame,
            text=perm_text,
            fg=perm_color,
            anchor="w",
            justify="left",
        ).pack(fill="x", pady=(4, 0))

        cfg_row = ttk.Frame(status_frame)
        cfg_row.pack(fill="x", pady=(4, 0))
        ttk.Label(
            cfg_row,
            text=f"配置文件：{CONFIG_PATH}",
            foreground="#444444",
        ).pack(side="left", fill="x", expand=True)
        ttk.Button(
            cfg_row,
            text="打开配置目录",
            command=self._on_open_config_dir,
        ).pack(side="right")

        # 选项卡
        notebook = ttk.Notebook(main)
        notebook.pack(fill="both", expand=True, pady=(0, 8))

        tab_procs = ttk.Frame(notebook, padding=10)
        tab_focus = ttk.Frame(notebook, padding=10)
        tab_boss = ttk.Frame(notebook, padding=10)

        notebook.add(tab_procs, text="游戏进程列表")
        notebook.add(tab_focus, text="防打扰与启动")
        notebook.add(tab_boss, text="老板键与隐藏")

        # --- Tab 1: 游戏进程列表 ---
        quick_bar = ttk.Frame(tab_procs)
        quick_bar.pack(fill="x", pady=(0, 6))

        ttk.Button(
            quick_bar,
            text="从当前运行窗口添加",
            command=self._open_window_picker,
        ).pack(side="left", padx=(0, 8))
        ttk.Button(
            quick_bar,
            text="添加上一个前台窗口",
            command=self._on_add_last_window,
        ).pack(side="left")

        ttk.Label(
            tab_procs,
            text="提示：进程名匹配忽略大小写，兼容带或不带 .exe。添加/删除后会自动保存。",
            foreground="#2563eb",
            wraplength=620,
        ).pack(anchor="w", pady=(0, 6))

        list_frame = ttk.Frame(tab_procs)
        list_frame.pack(fill="both", expand=True)

        self.listbox_procs = tk.Listbox(list_frame, height=8, selectmode="extended")
        scroll = ttk.Scrollbar(
            list_frame, orient="vertical", command=self.listbox_procs.yview
        )
        self.listbox_procs.configure(yscrollcommand=scroll.set)
        self.listbox_procs.pack(side="left", fill="both", expand=True)
        scroll.pack(side="right", fill="y")

        add_frame = ttk.Frame(tab_procs)
        add_frame.pack(fill="x", pady=(8, 0))

        entry_add = ttk.Entry(add_frame, textvariable=self.var_add_proc)
        entry_add.pack(side="left", fill="x", expand=True, padx=(0, 6))
        entry_add.bind("<Return>", lambda _e: self._on_add_proc())

        ttk.Button(add_frame, text="添加进程", command=self._on_add_proc).pack(
            side="left", padx=(0, 6)
        )
        ttk.Button(add_frame, text="删除选中", command=self._on_remove_proc).pack(
            side="left"
        )

        # --- Tab 2: 防打扰与启动 ---
        ttk.Checkbutton(
            tab_focus,
            text="启用自动防打扰（检测到目标游戏位于前台时自动生效）",
            variable=self.var_auto_focus,
            command=self._auto_save,
        ).pack(anchor="w", pady=4)

        ttk.Checkbutton(
            tab_focus,
            text="手动强制防打扰（不限前台窗口，立即锁定 Win 键与状态）",
            variable=self.var_manual_focus,
            command=self._on_manual_focus_toggle,
        ).pack(anchor="w", pady=4)

        ttk.Separator(tab_focus, orient="horizontal").pack(fill="x", pady=8)

        ttk.Checkbutton(
            tab_focus,
            text="切入游戏窗口时自动切一次纯英文（可选，默认关闭）",
            variable=self.var_auto_ime,
            command=self._auto_save,
        ).pack(anchor="w", pady=4)
        ttk.Checkbutton(
            tab_focus,
            text="进游戏屏蔽 5 次 Shift 粘滞键弹窗（可选，默认关闭；切出/退出自动还原）",
            variable=self.var_disable_sticky,
            command=self._auto_save,
        ).pack(anchor="w", pady=4)
        ttk.Checkbutton(
            tab_focus,
            text="进游戏自动切换高性能电源计划（可选，默认关闭；带 ≥2s 防抖合并）",
            variable=self.var_auto_high_perf,
            command=self._auto_save,
        ).pack(anchor="w", pady=4)
        chat_ime_row = ttk.Frame(tab_focus)
        chat_ime_row.pack(fill="x", pady=(2, 0))
        ttk.Checkbutton(
            chat_ime_row,
            text="聊天打字自动切换（可选，默认关闭；50Hz 轮询 Enter/Esc）",
            variable=self.var_auto_chat_ime,
            command=self._auto_save,
        ).pack(side="left")
        ttk.Button(
            chat_ime_row,
            text="复位为战斗态(英文)",
            command=self.controller.reset_chat_ime_mode,
        ).pack(side="right")
        ttk.Label(
            tab_focus,
            text="    说明：忽略 Alt+Enter、不吞按键不干扰 Shift 选词；因游戏不暴露聊天框状态，若在菜单误按一次 Enter，再按一次 Enter/Esc 或点右侧复位按钮即可同步。",
            foreground="#666666",
            wraplength=580,
        ).pack(anchor="w", pady=(2, 6))

        ttk.Checkbutton(
            tab_focus,
            text="防打扰期间屏蔽左/右 Win 键（可选，默认关闭；启用才挂 WH_KEYBOARD_LL）",
            variable=self.var_block_win,
            command=self._auto_save,
        ).pack(anchor="w", pady=4)

        ttk.Checkbutton(
            tab_focus,
            text="切换防打扰状态时播放轻量提示音",
            variable=self.var_beep,
            command=self._auto_save,
        ).pack(anchor="w", pady=4)

        ttk.Separator(tab_focus, orient="horizontal").pack(fill="x", pady=8)

        ttk.Checkbutton(
            tab_focus,
            text="开机自启动（写入当前用户 HKCU 注册表，无需安装器与管理员权限）",
            variable=self.var_autostart,
            command=self._on_autostart_toggle,
        ).pack(anchor="w", pady=4)

        ttk.Checkbutton(
            tab_focus,
            text="启动时自动最小化到系统托盘（推荐配合开机自启动使用）",
            variable=self.var_start_minimized,
            command=self._auto_save,
        ).pack(anchor="w", pady=4)

        # --- Tab 3: 老板键与隐藏 ---
        hk_box = ttk.LabelFrame(
            tab_boss, text="键盘老板键设置（支持直接录制 / 预设 / 手动输入）", padding=8
        )
        hk_box.pack(fill="x", pady=(0, 6))

        hk_row = ttk.Frame(hk_box)
        hk_row.pack(fill="x")

        ttk.Label(hk_row, text="当前快捷键：").pack(side="left")
        self.combo_hotkey = ttk.Combobox(
            hk_row,
            textvariable=self.var_hotkey,
            values=HOTKEY_PRESETS,
            width=18,
        )
        self.combo_hotkey.pack(side="left", padx=(4, 8))
        self.combo_hotkey.bind("<<ComboboxSelected>>", lambda _e: self._on_hotkey_commit())
        self.combo_hotkey.bind("<Return>", lambda _e: self._on_hotkey_commit())
        self.combo_hotkey.bind("<FocusOut>", lambda _e: self._on_hotkey_commit())

        self.btn_record = ttk.Button(
            hk_row,
            text="点击录入快捷键",
            command=self._toggle_record_hotkey,
        )
        self.btn_record.pack(side="left", padx=(0, 8))

        ttk.Label(
            hk_box,
            textvariable=self.var_hotkey_hint,
            foreground="#2563eb",
        ).pack(anchor="w", pady=(4, 0))

        mouse_box = ttk.LabelFrame(tab_boss, text="鼠标快捷触发（可选）", padding=8)
        mouse_box.pack(fill="x", pady=(0, 6))

        ttk.Checkbutton(
            mouse_box,
            text="启用鼠标左右键同时按触发老板键",
            variable=self.var_mouse_lr,
            command=self._auto_save,
        ).pack(anchor="w", pady=(0, 4))

        cd_row = ttk.Frame(mouse_box)
        cd_row.pack(fill="x")
        ttk.Label(cd_row, text="    防误触冷却时间：").pack(side="left")
        spin_cd = ttk.Spinbox(
            cd_row,
            from_=300,
            to=5000,
            increment=100,
            textvariable=self.var_mouse_cooldown,
            width=8,
            command=self._auto_save,
        )
        spin_cd.pack(side="left", padx=4)
        spin_cd.bind("<Return>", lambda _e: self._auto_save())
        spin_cd.bind("<FocusOut>", lambda _e: self._auto_save())
        ttk.Label(
            cd_row,
            text="毫秒（触发后需松开双键才能再次触发）",
            foreground="#666666",
        ).pack(side="left")

        ttk.Checkbutton(
            tab_boss,
            text="仅最小化不隐藏（推荐：单次异步 SW_MINIMIZE，兼容切地图与反作弊）",
            variable=self.var_minimize_only,
            command=self._auto_save,
        ).pack(anchor="w", pady=(2, 0))
        ttk.Label(
            tab_boss,
            text="    警告：取消勾选将改用 SW_HIDE 彻底隐藏任务栏，可能触发部分游戏/反作弊（如龙之谷）静默退出。",
            foreground="#b45309",
            wraplength=580,
        ).pack(anchor="w", pady=(0, 4))

        ttk.Checkbutton(
            tab_boss,
            text="隐藏游戏窗口时同步静音该游戏进程（避免藏了界面声音还在响）",
            variable=self.var_mute_on_hide,
            command=self._auto_save,
        ).pack(anchor="w", pady=2)

        ttk.Checkbutton(
            tab_boss,
            text="隐藏游戏后自动切换焦点到桌面或指定“伪装/工作窗口”",
            variable=self.var_switch_disguise,
            command=self._auto_save,
        ).pack(anchor="w", pady=2)

        mode_frame = ttk.Frame(tab_boss)
        mode_frame.pack(fill="x", padx=22, pady=2)
        ttk.Radiobutton(
            mode_frame,
            text="上一个工作窗口（推荐）",
            variable=self.var_disguise_mode,
            value="last_work",
            command=self._auto_save,
        ).pack(side="left", padx=(0, 12))

        ttk.Radiobutton(
            mode_frame,
            text="最小化窗口并显示桌面",
            variable=self.var_disguise_mode,
            value="desktop",
            command=self._auto_save,
        ).pack(side="left", padx=(0, 12))

        ttk.Radiobutton(
            mode_frame,
            text="切换到进程：",
            variable=self.var_disguise_mode,
            value="process",
            command=self._auto_save,
        ).pack(side="left")
        entry_disguise = ttk.Entry(
            mode_frame, textvariable=self.var_disguise_process, width=18
        )
        entry_disguise.pack(side="left", padx=4)
        entry_disguise.bind("<Return>", lambda _e: self._auto_save())
        entry_disguise.bind("<FocusOut>", lambda _e: self._auto_save())

        # 实时诊断与测试区
        diag_box = ttk.LabelFrame(main, text="实时诊断与测试日志", padding=6)
        diag_box.pack(fill="x", pady=(0, 8))

        diag_btns = ttk.Frame(diag_box)
        diag_btns.pack(fill="x", pady=(0, 4))
        ttk.Button(
            diag_btns,
            text="检测当前匹配窗口",
            command=self._on_scan_matches,
        ).pack(side="left", padx=(0, 6))
        ttk.Button(
            diag_btns,
            text="立刻测试隐藏/恢复",
            command=self._on_toggle_boss_now,
        ).pack(side="left", padx=(0, 6))
        ttk.Button(
            diag_btns,
            text="一键恢复所有隐藏窗口",
            command=self._on_restore_all,
        ).pack(side="left", padx=(0, 6))
        ttk.Button(
            diag_btns,
            text="开玩前环境体检",
            command=self._on_env_check,
        ).pack(side="left", padx=(0, 6))
        ttk.Button(
            diag_btns,
            text="清空日志",
            command=self._clear_log,
        ).pack(side="right")

        log_frame = ttk.Frame(diag_box)
        log_frame.pack(fill="x")
        self.txt_log = tk.Text(
            log_frame,
            height=6,
            state="disabled",
            wrap="word",
            font=("Consolas", 9),
        )
        log_scroll = ttk.Scrollbar(
            log_frame, orient="vertical", command=self.txt_log.yview
        )
        self.txt_log.configure(yscrollcommand=log_scroll.set)
        self.txt_log.pack(side="left", fill="x", expand=True)
        log_scroll.pack(side="right", fill="y")

        # 底部操作栏
        bottom = ttk.Frame(main)
        bottom.pack(fill="x")

        ttk.Button(bottom, text="保存并应用", command=self._on_save).pack(
            side="left", padx=(0, 8)
        )
        ttk.Button(bottom, text="隐藏到托盘", command=self.on_hide_to_tray).pack(
            side="left", padx=(0, 8)
        )
        ttk.Label(
            bottom,
            textvariable=self.var_autosave_status,
            foreground="#15803d",
        ).pack(side="left", padx=(6, 0))
        ttk.Button(bottom, text="安全退出", command=self.on_exit_app).pack(
            side="right"
        )

    def append_log(self, line: str) -> None:
        try:
            self.txt_log.configure(state="normal")
            self.txt_log.insert(tk.END, line + "\n")
            self.txt_log.see(tk.END)
            self.txt_log.configure(state="disabled")
        except Exception:
            pass

    def _clear_log(self) -> None:
        self.txt_log.configure(state="normal")
        self.txt_log.delete("1.0", tk.END)
        self.txt_log.configure(state="disabled")

    def _mark_autosaved(self) -> None:
        stamp = datetime.datetime.now().strftime("%H:%M:%S")
        self.var_autosave_status.set(f"✓ 已自动保存 ({stamp})")

    def _on_open_config_dir(self) -> None:
        ok, msg = self.controller.open_config_folder()
        if not ok:
            messagebox.showwarning("打开失败", msg)

    def _on_autostart_toggle(self) -> None:
        if self._syncing:
            return
        desired = bool(self.var_autostart.get())
        ok, msg = self.controller.set_autostart_enabled(desired)
        if not ok:
            self.var_autostart.set(is_autostart_enabled())
            messagebox.showwarning("开机自启动设置失败", msg)
        else:
            self._mark_autosaved()

    def _on_scan_matches(self) -> None:
        self.controller.log_matching_windows()

    def _toggle_record_hotkey(self) -> None:
        if self._recording_hotkey:
            self._stop_record_hotkey("已取消录入。", restart_hotkey=True)
            return

        self._recording_hotkey = True
        self.controller.set_input_paused(True, restart_hotkey=False)
        self.btn_record.configure(text="取消录入 (Esc)")
        self.var_hotkey_hint.set("请直接按下目标快捷键组合（例如 Ctrl+Alt+H、Shift+Z 或 F10）…")
        self.root.focus_force()
        self._record_bind_id = self.root.bind("<KeyPress>", self._on_record_keypress)

    def _stop_record_hotkey(self, hint: str = "", restart_hotkey: bool = False) -> None:
        self._recording_hotkey = False
        if self._record_bind_id is not None:
            try:
                self.root.unbind("<KeyPress>", self._record_bind_id)
            except Exception:
                pass
            self._record_bind_id = None
        self.btn_record.configure(text="点击录入快捷键")
        self.controller.set_input_paused(False, restart_hotkey=restart_hotkey)
        if hint:
            self.var_hotkey_hint.set(hint)

    def _on_record_keypress(self, event: tk.Event) -> str:
        if not self._recording_hotkey:
            return ""
        if event.keysym == "Escape" and not (
            int(event.state) & (0x0004 | 0x0008 | 0x20000 | 0x0001)
        ):
            self._stop_record_hotkey("已取消录入。", restart_hotkey=True)
            return "break"

        hk = _event_to_hotkey(event)
        if hk is None:
            return "break"

        try:
            parse_hotkey(hk)
        except ValueError as exc:
            self.var_hotkey_hint.set(f"不支持该按键：{exc}")
            return "break"

        self.var_hotkey.set(hk)
        self._stop_record_hotkey("", restart_hotkey=False)
        self._apply_hotkey_only(hk)
        return "break"

    def _on_hotkey_commit(self) -> None:
        if self._syncing or self._recording_hotkey:
            return
        hotkey_raw = self.var_hotkey.get().strip()
        if not hotkey_raw:
            return
        try:
            parse_hotkey(hotkey_raw)
            hotkey_fmt = format_hotkey_display(hotkey_raw)
        except ValueError as exc:
            self.var_hotkey_hint.set(f"⚠ {exc}")
            return
        self.var_hotkey.set(hotkey_fmt)
        self._apply_hotkey_only(hotkey_fmt)

    def _apply_hotkey_only(self, hotkey_fmt: str) -> None:
        new_cfg = dict(self.controller.config)
        new_cfg["boss_hotkey"] = hotkey_fmt
        ok, err = self.controller.apply_config(new_cfg, force_rebind=True, silent=True)
        if ok:
            self.var_hotkey_hint.set(f"✓ 快捷键已保存并生效：{hotkey_fmt}")
            self._mark_autosaved()
        else:
            self.var_hotkey_hint.set(f"⚠ {err}")

    def sync_from_config(self) -> None:
        self._syncing = True
        try:
            cfg = self.controller.config
            self.var_auto_focus.set(bool(cfg.get("auto_focus_mode", True)))
            self.var_manual_focus.set(bool(self.controller.manual_focus_override))
            self.var_auto_ime.set(bool(cfg.get("auto_switch_english_ime", False)))
            self.var_auto_chat_ime.set(bool(cfg.get("auto_chat_ime_switch", False)))
            self.var_disable_sticky.set(bool(cfg.get("disable_sticky_keys", False)))
            self.var_auto_high_perf.set(bool(cfg.get("auto_high_perf_power", False)))
            self.var_block_win.set(bool(cfg.get("block_win_key", False)))
            self.var_beep.set(bool(cfg.get("focus_beep", False)))
            self.var_start_minimized.set(bool(cfg.get("start_minimized", True)))
            self.var_autostart.set(is_autostart_enabled())

            hk = str(cfg.get("boss_hotkey", "Ctrl+Alt+H"))
            self.var_hotkey.set(hk)
            self.var_hotkey_hint.set("点击“点击录入快捷键”直接按键修改；也可下拉选择或手动输入。")

            self.var_mouse_lr.set(bool(cfg.get("mouse_lr_boss_trigger", False)))
            self.var_mouse_cooldown.set(str(cfg.get("mouse_lr_cooldown_ms", 800)))

            self.var_minimize_only.set(bool(cfg.get("minimize_only", True)))
            self.var_mute_on_hide.set(bool(cfg.get("mute_on_hide", True)))
            self.var_switch_disguise.set(bool(cfg.get("switch_to_disguise", True)))
            self.var_disguise_mode.set(str(cfg.get("disguise_mode", "last_work")))
            self.var_disguise_process.set(str(cfg.get("disguise_process", "chrome.exe")))

            self.listbox_procs.delete(0, tk.END)
            for proc in cfg.get("target_processes", []):
                self.listbox_procs.insert(tk.END, proc)
        finally:
            self._syncing = False

    def refresh_status(self) -> None:
        focus_active = self.controller.is_focus_active()
        hidden_count = self.controller.hidden_count()
        game_name = self.controller.active_game_name

        if hidden_count > 0:
            self.lbl_status_dot.configure(fg="#d97706")
            self.var_status_badge.set(f"老板键已隐藏（{hidden_count} 个窗口隐藏中）")
        elif focus_active:
            ime_label = self.controller.get_ime_mode_label()
            is_chat = self.controller.is_chat_typing_mode() and bool(ime_label)
            self.lbl_status_dot.configure(fg="#2563eb" if is_chat else "#dc2626")
            detail = f"：{game_name}" if game_name else "（手动锁定）"
            ime_suffix = f" | {ime_label}" if ime_label else ""
            self.var_status_badge.set(f"防打扰已激活{detail}{ime_suffix}")
        else:
            self.lbl_status_dot.configure(fg="#16a34a")
            self.var_status_badge.set("待机监控中（未触发防打扰）")

        self.var_hidden_count.set(f"当前已隐藏窗口：{hidden_count}")
        self.var_manual_focus.set(bool(self.controller.manual_focus_override))

    def _on_add_proc(self) -> None:
        name = self.var_add_proc.get().strip()
        if not name:
            return
        if not name.lower().endswith(".exe"):
            name += ".exe"
        existing = [
            self.listbox_procs.get(i).lower() for i in range(self.listbox_procs.size())
        ]
        if name.lower() not in existing:
            self.listbox_procs.insert(tk.END, name)
            self._auto_save()
        self.var_add_proc.set("")

    def _on_add_last_window(self) -> None:
        info = self.controller.get_last_external_window()
        if not info or not info.get("process_name"):
            messagebox.showinfo(
                "未记录到上一个窗口",
                "请先切换到目标游戏窗口停留 1 秒，再切回本设置界面点击该按钮。",
            )
            return
        proc_name = str(info["process_name"]).strip()
        existing = [
            self.listbox_procs.get(i).lower() for i in range(self.listbox_procs.size())
        ]
        if proc_name.lower() not in existing:
            self.listbox_procs.insert(tk.END, proc_name)
            self._auto_save()
            self.controller.add_log(f"已从上一个前台窗口添加：{proc_name}")
        else:
            self.controller.add_log(f"进程已在列表中：{proc_name}")

    def _on_remove_proc(self) -> None:
        selected = list(self.listbox_procs.curselection())
        if not selected:
            return
        for idx in reversed(selected):
            self.listbox_procs.delete(idx)
        self._auto_save()

    def _open_window_picker(self) -> None:
        picker = tk.Toplevel(self.root)
        picker.title("从当前运行窗口勾选游戏进程")
        picker.geometry("560x380")
        picker.transient(self.root)
        picker.grab_set()

        ttk.Label(
            picker,
            text="勾选需要加入监控列表的进程（已自动过滤本程序）：",
            padding=(10, 10, 10, 4),
        ).pack(anchor="w")

        container = ttk.Frame(picker, padding=(10, 0, 10, 6))
        container.pack(fill="both", expand=True)

        canvas = tk.Canvas(container, highlightthickness=0)
        scrollbar = ttk.Scrollbar(container, orient="vertical", command=canvas.yview)
        inner = ttk.Frame(canvas)

        inner.bind(
            "<Configure>",
            lambda _e: canvas.configure(scrollregion=canvas.bbox("all")),
        )
        canvas.create_window((0, 0), window=inner, anchor="nw")
        canvas.configure(yscrollcommand=scrollbar.set)
        canvas.pack(side="left", fill="both", expand=True)
        scrollbar.pack(side="right", fill="y")

        windows = list_visible_windows(exclude_pid=os.getpid())
        seen_procs: dict[str, str] = {}
        for w in windows:
            key = w.process_name.lower()
            if key not in seen_procs:
                seen_procs[key] = f"{w.process_name}  —  {w.title[:48]}"

        existing_lower = {
            self.listbox_procs.get(i).lower() for i in range(self.listbox_procs.size())
        }
        check_vars: list[tuple[str, tk.BooleanVar]] = []

        if not seen_procs:
            ttk.Label(inner, text="未检测到其他可见窗口。", foreground="#666666").pack(
                anchor="w", pady=8
            )
        else:
            for key, label in sorted(seen_procs.items(), key=lambda x: x[0]):
                orig_name = label.split("  —  ", 1)[0]
                var = tk.BooleanVar(value=(key in existing_lower))
                ttk.Checkbutton(inner, text=label, variable=var).pack(
                    anchor="w", pady=2
                )
                check_vars.append((orig_name, var))

        def _confirm() -> None:
            current = {
                self.listbox_procs.get(i).lower()
                for i in range(self.listbox_procs.size())
            }
            changed = False
            for proc_name, var in check_vars:
                if var.get() and proc_name.lower() not in current:
                    self.listbox_procs.insert(tk.END, proc_name)
                    current.add(proc_name.lower())
                    changed = True
            picker.destroy()
            if changed:
                self._auto_save()

        btn_bar = ttk.Frame(picker, padding=10)
        btn_bar.pack(fill="x")
        ttk.Button(btn_bar, text="确认添加勾选进程", command=_confirm).pack(
            side="right", padx=(6, 0)
        )
        ttk.Button(btn_bar, text="取消", command=picker.destroy).pack(side="right")

    def _on_manual_focus_toggle(self) -> None:
        self.controller.set_manual_focus(self.var_manual_focus.get())
        self.refresh_status()

    def _on_toggle_boss_now(self) -> None:
        self.controller.toggle_boss_key(source="界面测试按钮")
        self.refresh_status()

    def _on_env_check(self) -> None:
        self.controller.run_env_check()

    def _on_restore_all(self) -> None:
        count = self.controller.restore_all_hidden()
        self.refresh_status()
        messagebox.showinfo("恢复完成", f"已尝试恢复 {count} 个隐藏窗口并还原音量。")

    def _collect_config(self) -> dict[str, object] | None:
        hotkey_raw = self.var_hotkey.get().strip()
        try:
            parse_hotkey(hotkey_raw)
            hotkey_fmt = format_hotkey_display(hotkey_raw)
        except ValueError:
            hotkey_fmt = str(self.controller.config.get("boss_hotkey", "Ctrl+Alt+H"))

        try:
            cooldown_ms = max(300, min(5000, int(self.var_mouse_cooldown.get().strip())))
        except ValueError:
            cooldown_ms = 800
        self.var_mouse_cooldown.set(str(cooldown_ms))

        procs = [
            self.listbox_procs.get(i).strip()
            for i in range(self.listbox_procs.size())
            if self.listbox_procs.get(i).strip()
        ]

        new_cfg = dict(self.controller.config)
        new_cfg.update(
            {
                "target_processes": procs,
                "auto_focus_mode": bool(self.var_auto_focus.get()),
                "auto_switch_english_ime": bool(self.var_auto_ime.get()),
                "auto_chat_ime_switch": bool(self.var_auto_chat_ime.get()),
                "disable_sticky_keys": bool(self.var_disable_sticky.get()),
                "auto_high_perf_power": bool(self.var_auto_high_perf.get()),
                "block_win_key": bool(self.var_block_win.get()),
                "focus_beep": bool(self.var_beep.get()),
                "start_minimized": bool(self.var_start_minimized.get()),
                "boss_hotkey": hotkey_fmt,
                "mouse_lr_boss_trigger": bool(self.var_mouse_lr.get()),
                "mouse_lr_cooldown_ms": cooldown_ms,
                "minimize_only": bool(self.var_minimize_only.get()),
                "mute_on_hide": bool(self.var_mute_on_hide.get()),
                "switch_to_disguise": bool(self.var_switch_disguise.get()),
                "disguise_mode": self.var_disguise_mode.get(),
                "disguise_process": self.var_disguise_process.get().strip(),
            }
        )
        return new_cfg

    def _auto_save(self) -> None:
        if self._syncing:
            return
        new_cfg = self._collect_config()
        if new_cfg is None:
            return
        self.controller.apply_config(new_cfg, force_rebind=False, silent=True)
        self._mark_autosaved()
        self.refresh_status()

    def _on_save(self) -> None:
        if self._recording_hotkey:
            self._stop_record_hotkey("", restart_hotkey=False)

        hotkey_raw = self.var_hotkey.get().strip()
        try:
            parse_hotkey(hotkey_raw)
            hotkey_fmt = format_hotkey_display(hotkey_raw)
        except ValueError as exc:
            messagebox.showerror("快捷键格式错误", str(exc))
            return

        new_cfg = self._collect_config()
        if new_cfg is None:
            return
        new_cfg["boss_hotkey"] = hotkey_fmt

        ok, err = self.controller.apply_config(new_cfg, force_rebind=True, silent=False)
        self.var_hotkey.set(hotkey_fmt)
        self.refresh_status()
        if ok:
            self.var_hotkey_hint.set(f"✓ 快捷键已保存并生效：{hotkey_fmt}")
            self._mark_autosaved()
            messagebox.showinfo("已保存", "设置已保存并立即生效。")
        else:
            self.var_hotkey_hint.set(f"⚠ {err}")
            messagebox.showwarning("部分设置未生效", err)
