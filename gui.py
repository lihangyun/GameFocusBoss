"""极简中文 GUI 设置窗口（基于 Python 标准库 tkinter）。"""

from __future__ import annotations

import os
import tkinter as tk
from tkinter import messagebox, ttk
from typing import Callable

from win32_helper import format_hotkey_display, list_visible_windows, parse_hotkey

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
    """设置界面：支持可视化按键录入、鼠标左右键同时按触发及托盘最小化。"""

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

        self.root.title("GameFocusBoss - 游戏防打扰与老板键")
        self.root.geometry("650x660")
        self.root.minsize(590, 590)
        self.root.protocol("WM_DELETE_WINDOW", self.on_hide_to_tray)

        self._build_vars()
        self._build_ui()
        self.sync_from_config()
        self.refresh_status()

    def _build_vars(self) -> None:
        self.var_auto_focus = tk.BooleanVar()
        self.var_manual_focus = tk.BooleanVar()
        self.var_auto_ime = tk.BooleanVar()
        self.var_block_win = tk.BooleanVar()
        self.var_beep = tk.BooleanVar()

        self.var_hotkey = tk.StringVar()
        self.var_hotkey_hint = tk.StringVar(value="")
        self.var_mouse_lr = tk.BooleanVar()
        self.var_mouse_cooldown = tk.StringVar(value="800")

        self.var_mute_on_hide = tk.BooleanVar()
        self.var_switch_disguise = tk.BooleanVar()
        self.var_disguise_mode = tk.StringVar(value="desktop")
        self.var_disguise_process = tk.StringVar()
        self.var_start_minimized = tk.BooleanVar()
        self.var_add_proc = tk.StringVar()

        self.var_status_badge = tk.StringVar(value="待机中")
        self.var_hidden_count = tk.StringVar(value="当前已隐藏窗口：0")

    def _build_ui(self) -> None:
        style = ttk.Style(self.root)
        try:
            style.theme_use("vista")
        except tk.TclError:
            pass

        main = ttk.Frame(self.root, padding=14)
        main.pack(fill="both", expand=True)

        # 顶部状态栏
        status_frame = ttk.LabelFrame(main, text="运行状态", padding=10)
        status_frame.pack(fill="x", pady=(0, 10))

        self.lbl_status_dot = tk.Label(
            status_frame,
            text="●",
            font=("Microsoft YaHei UI", 14),
            fg="#16a34a",
        )
        self.lbl_status_dot.pack(side="left", padx=(0, 6))

        ttk.Label(
            status_frame,
            textvariable=self.var_status_badge,
            font=("Microsoft YaHei UI", 10, "bold"),
        ).pack(side="left")

        ttk.Label(
            status_frame,
            textvariable=self.var_hidden_count,
            foreground="#555555",
        ).pack(side="right")

        # 选项卡
        notebook = ttk.Notebook(main)
        notebook.pack(fill="both", expand=True, pady=(0, 10))

        tab_procs = ttk.Frame(notebook, padding=10)
        tab_focus = ttk.Frame(notebook, padding=10)
        tab_boss = ttk.Frame(notebook, padding=10)

        notebook.add(tab_procs, text="游戏进程列表")
        notebook.add(tab_focus, text="防打扰设置")
        notebook.add(tab_boss, text="老板键与隐藏")

        # --- Tab 1: 游戏进程列表 ---
        ttk.Label(
            tab_procs,
            text="检测到以下进程处于前台时自动触发防打扰；老板键也会优先隐藏这些进程的窗口：",
            wraplength=550,
        ).pack(anchor="w", pady=(0, 6))

        list_frame = ttk.Frame(tab_procs)
        list_frame.pack(fill="both", expand=True)

        self.listbox_procs = tk.Listbox(list_frame, height=10, selectmode="extended")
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
            side="left", padx=(0, 6)
        )
        ttk.Button(
            add_frame, text="从运行窗口勾选...", command=self._open_window_picker
        ).pack(side="left")

        # --- Tab 2: 防打扰设置 ---
        ttk.Checkbutton(
            tab_focus,
            text="启用自动防打扰（检测到目标游戏位于前台时自动生效）",
            variable=self.var_auto_focus,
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
            text="进入游戏时自动切换输入法为纯英文（ENG / 美式键盘）",
            variable=self.var_auto_ime,
        ).pack(anchor="w", pady=4)
        ttk.Label(
            tab_focus,
            text="    说明：防止按 Shift 闪避/冲刺时误弹中文候选框，切出游戏或退出时自动恢复原输入法。",
            foreground="#666666",
            wraplength=530,
        ).pack(anchor="w", pady=(0, 6))

        ttk.Checkbutton(
            tab_focus,
            text="防打扰期间屏蔽左/右 Win 键（低级键盘钩子，防止误触开始菜单）",
            variable=self.var_block_win,
        ).pack(anchor="w", pady=4)

        ttk.Checkbutton(
            tab_focus,
            text="切换防打扰状态时播放轻量提示音",
            variable=self.var_beep,
        ).pack(anchor="w", pady=4)

        ttk.Checkbutton(
            tab_focus,
            text="启动时直接最小化到系统托盘",
            variable=self.var_start_minimized,
        ).pack(anchor="w", pady=4)

        # --- Tab 3: 老板键与隐藏 ---
        hk_box = ttk.LabelFrame(tab_boss, text="键盘老板键设置（支持直接录制 / 预设 / 手动输入）", padding=8)
        hk_box.pack(fill="x", pady=(0, 8))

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
        ).pack(anchor="w", pady=(6, 0))

        # 鼠标左右键同时按触发
        mouse_box = ttk.LabelFrame(tab_boss, text="鼠标快捷触发（可选）", padding=8)
        mouse_box.pack(fill="x", pady=(0, 8))

        ttk.Checkbutton(
            mouse_box,
            text="启用鼠标左右键同时按触发老板键",
            variable=self.var_mouse_lr,
        ).pack(anchor="w", pady=(0, 4))

        cd_row = ttk.Frame(mouse_box)
        cd_row.pack(fill="x")
        ttk.Label(cd_row, text="    防误触冷却时间：").pack(side="left")
        ttk.Spinbox(
            cd_row,
            from_=300,
            to=5000,
            increment=100,
            textvariable=self.var_mouse_cooldown,
            width=8,
        ).pack(side="left", padx=4)
        ttk.Label(cd_row, text="毫秒（触发后需松开双键才能再次触发）", foreground="#666666").pack(
            side="left"
        )

        ttk.Label(
            mouse_box,
            text="    提示：FPS / MOBA 等常需同时按左右键操作的游戏建议关闭，避免团战误隐藏。",
            foreground="#666666",
            wraplength=540,
        ).pack(anchor="w", pady=(4, 0))

        ttk.Checkbutton(
            tab_boss,
            text="隐藏游戏窗口时同步静音该游戏进程（避免藏了界面声音还在响）",
            variable=self.var_mute_on_hide,
        ).pack(anchor="w", pady=3)

        audio_tip = (
            "    音频模块状态：已就绪（Windows Core Audio / pycaw）"
            if self.controller.audio_available()
            else "    音频模块状态：未检测到 pycaw，仅执行窗口隐藏（安装 requirements.txt 可启用静音）"
        )
        ttk.Label(tab_boss, text=audio_tip, foreground="#666666", wraplength=540).pack(
            anchor="w", pady=(0, 6)
        )

        ttk.Separator(tab_boss, orient="horizontal").pack(fill="x", pady=6)

        ttk.Checkbutton(
            tab_boss,
            text="隐藏游戏后自动切换焦点到桌面或指定“伪装/工作窗口”",
            variable=self.var_switch_disguise,
        ).pack(anchor="w", pady=3)

        mode_frame = ttk.Frame(tab_boss)
        mode_frame.pack(fill="x", padx=22, pady=3)

        ttk.Radiobutton(
            mode_frame,
            text="最小化窗口并显示桌面",
            variable=self.var_disguise_mode,
            value="desktop",
        ).pack(anchor="w", pady=2)

        proc_mode_row = ttk.Frame(mode_frame)
        proc_mode_row.pack(fill="x", pady=2)
        ttk.Radiobutton(
            proc_mode_row,
            text="切换到指定进程窗口：",
            variable=self.var_disguise_mode,
            value="process",
        ).pack(side="left")
        ttk.Entry(proc_mode_row, textvariable=self.var_disguise_process, width=20).pack(
            side="left", padx=6
        )
        ttk.Label(
            proc_mode_row, text="如 chrome.exe / Code.exe", foreground="#666666"
        ).pack(side="left")

        safety_box = ttk.LabelFrame(tab_boss, text="安全兜底操作", padding=8)
        safety_box.pack(fill="x", pady=(10, 0))
        btn_row = ttk.Frame(safety_box)
        btn_row.pack(fill="x")
        ttk.Button(
            btn_row,
            text="立即测试隐藏/恢复",
            command=self._on_toggle_boss_now,
        ).pack(side="left", padx=(0, 8))
        ttk.Button(
            btn_row,
            text="一键恢复所有隐藏窗口",
            command=self._on_restore_all,
        ).pack(side="left")

        # 底部操作栏
        bottom = ttk.Frame(main)
        bottom.pack(fill="x")

        ttk.Button(bottom, text="保存并应用", command=self._on_save).pack(
            side="left", padx=(0, 8)
        )
        ttk.Button(bottom, text="隐藏到托盘", command=self.on_hide_to_tray).pack(
            side="left", padx=(0, 8)
        )
        ttk.Button(bottom, text="安全退出", command=self.on_exit_app).pack(
            side="right"
        )

    def _toggle_record_hotkey(self) -> None:
        if self._recording_hotkey:
            self._stop_record_hotkey("已取消录入。")
            return

        self._recording_hotkey = True
        self.controller.set_input_paused(True)
        self.btn_record.configure(text="取消录入 (Esc)")
        self.var_hotkey_hint.set("请直接按下目标快捷键组合（例如 Ctrl+Alt+H、Shift+Z 或 F10）…")
        self.root.focus_force()
        self._record_bind_id = self.root.bind("<KeyPress>", self._on_record_keypress)

    def _stop_record_hotkey(self, hint: str = "") -> None:
        self._recording_hotkey = False
        if self._record_bind_id is not None:
            try:
                self.root.unbind("<KeyPress>", self._record_bind_id)
            except Exception:
                pass
            self._record_bind_id = None
        self.btn_record.configure(text="点击录入快捷键")
        self.controller.set_input_paused(False)
        if hint:
            self.var_hotkey_hint.set(hint)

    def _on_record_keypress(self, event: tk.Event) -> str:
        if not self._recording_hotkey:
            return ""
        if event.keysym == "Escape" and not (
            int(event.state) & (0x0004 | 0x0008 | 0x20000 | 0x0001)
        ):
            self._stop_record_hotkey("已取消录入。")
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
        self._stop_record_hotkey(f"已录入：{hk}，点击下方“保存并应用”立即生效。")
        self._apply_hotkey_only(hk)
        return "break"

    def _apply_hotkey_only(self, hotkey_fmt: str) -> None:
        new_cfg = dict(self.controller.config)
        new_cfg["boss_hotkey"] = hotkey_fmt
        ok, err = self.controller.apply_config(new_cfg, force_rebind=True)
        if ok:
            self.var_hotkey_hint.set(f"✓ 快捷键已保存并生效：{hotkey_fmt}")
        else:
            self.var_hotkey_hint.set(f"⚠ {err}")

    def sync_from_config(self) -> None:
        cfg = self.controller.config
        self.var_auto_focus.set(bool(cfg.get("auto_focus_mode", True)))
        self.var_manual_focus.set(bool(self.controller.manual_focus_override))
        self.var_auto_ime.set(bool(cfg.get("auto_switch_english_ime", True)))
        self.var_block_win.set(bool(cfg.get("block_win_key", True)))
        self.var_beep.set(bool(cfg.get("focus_beep", False)))
        self.var_start_minimized.set(bool(cfg.get("start_minimized", False)))

        hk = str(cfg.get("boss_hotkey", "Ctrl+Alt+H"))
        self.var_hotkey.set(hk)
        self.var_hotkey_hint.set("点击“点击录入快捷键”直接按键修改；也可下拉选择或手动输入。")

        self.var_mouse_lr.set(bool(cfg.get("mouse_lr_boss_trigger", False)))
        self.var_mouse_cooldown.set(str(cfg.get("mouse_lr_cooldown_ms", 800)))

        self.var_mute_on_hide.set(bool(cfg.get("mute_on_hide", True)))
        self.var_switch_disguise.set(bool(cfg.get("switch_to_disguise", False)))
        self.var_disguise_mode.set(str(cfg.get("disguise_mode", "desktop")))
        self.var_disguise_process.set(str(cfg.get("disguise_process", "chrome.exe")))

        self.listbox_procs.delete(0, tk.END)
        for proc in cfg.get("target_processes", []):
            self.listbox_procs.insert(tk.END, proc)

    def refresh_status(self) -> None:
        focus_active = self.controller.is_focus_active()
        hidden_count = self.controller.hidden_count()
        game_name = self.controller.active_game_name

        if hidden_count > 0:
            self.lbl_status_dot.configure(fg="#d97706")
            self.var_status_badge.set(f"老板键已隐藏（{hidden_count} 个窗口隐藏中）")
        elif focus_active:
            self.lbl_status_dot.configure(fg="#dc2626")
            detail = f"：{game_name}" if game_name else "（手动锁定）"
            self.var_status_badge.set(f"防打扰已激活{detail}")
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
        self.var_add_proc.set("")

    def _on_remove_proc(self) -> None:
        selected = list(self.listbox_procs.curselection())
        for idx in reversed(selected):
            self.listbox_procs.delete(idx)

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
            for proc_name, var in check_vars:
                if var.get() and proc_name.lower() not in current:
                    self.listbox_procs.insert(tk.END, proc_name)
                    current.add(proc_name.lower())
            picker.destroy()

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
        self.controller.toggle_boss_key()
        self.refresh_status()

    def _on_restore_all(self) -> None:
        count = self.controller.restore_all_hidden()
        self.refresh_status()
        messagebox.showinfo("恢复完成", f"已尝试恢复 {count} 个隐藏窗口并还原音量。")

    def _on_save(self) -> None:
        if self._recording_hotkey:
            self._stop_record_hotkey("")

        hotkey_raw = self.var_hotkey.get().strip()
        try:
            parse_hotkey(hotkey_raw)
            hotkey_fmt = format_hotkey_display(hotkey_raw)
        except ValueError as exc:
            messagebox.showerror("快捷键格式错误", str(exc))
            return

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
                "block_win_key": bool(self.var_block_win.get()),
                "focus_beep": bool(self.var_beep.get()),
                "start_minimized": bool(self.var_start_minimized.get()),
                "boss_hotkey": hotkey_fmt,
                "mouse_lr_boss_trigger": bool(self.var_mouse_lr.get()),
                "mouse_lr_cooldown_ms": cooldown_ms,
                "mute_on_hide": bool(self.var_mute_on_hide.get()),
                "switch_to_disguise": bool(self.var_switch_disguise.get()),
                "disguise_mode": self.var_disguise_mode.get(),
                "disguise_process": self.var_disguise_process.get().strip(),
            }
        )

        ok, err = self.controller.apply_config(new_cfg, force_rebind=True)
        self.var_hotkey.set(hotkey_fmt)
        self.refresh_status()
        if ok:
            self.var_hotkey_hint.set(f"✓ 快捷键已保存并生效：{hotkey_fmt}")
            messagebox.showinfo("已保存", "设置已保存并立即生效。")
        else:
            self.var_hotkey_hint.set(f"⚠ {err}")
            messagebox.showwarning("部分设置未生效", err)
