"""本地 JSON 配置持久化管理模块。"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from typing import Any


def get_app_dir() -> Path:
    """返回应用所在目录（兼容源码运行与 PyInstaller 单文件打包）。"""
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent


CONFIG_PATH = get_app_dir() / "config.json"
RECOVERY_STATE_PATH = get_app_dir() / ".hidden_state.json"

DEFAULT_CONFIG: dict[str, Any] = {
    "target_processes": [
        "DragonNest.exe",
        "GenshinImpact.exe",
        "YuanShen.exe",
        "cs2.exe",
        "VALORANT-Win64-Shipping.exe",
    ],
    "auto_focus_mode": True,
    "auto_switch_english_ime": True,
    "block_win_key": True,
    "focus_beep": False,
    "boss_hotkey": "Ctrl+Alt+H",
    "mouse_lr_boss_trigger": False,
    "mouse_lr_cooldown_ms": 800,
    "mute_on_hide": True,
    "switch_to_disguise": False,
    "disguise_mode": "desktop",  # "desktop" | "process"
    "disguise_process": "chrome.exe",
    "poll_interval_ms": 600,
    "start_minimized": False,
}


def load_config() -> dict[str, Any]:
    """加载配置文件；若不存在或损坏则回退到默认配置并写回。"""
    config = dict(DEFAULT_CONFIG)
    if CONFIG_PATH.exists():
        try:
            with CONFIG_PATH.open("r", encoding="utf-8") as f:
                loaded = json.load(f)
            if isinstance(loaded, dict):
                config.update(loaded)
        except (OSError, json.JSONDecodeError):
            pass

    # 规范化进程名列表（去空、去重、保留原大小写展示）
    raw_procs = config.get("target_processes", [])
    seen: set[str] = set()
    cleaned: list[str] = []
    if isinstance(raw_procs, list):
        for item in raw_procs:
            name = str(item).strip()
            if name and name.lower() not in seen:
                seen.add(name.lower())
                cleaned.append(name)
    config["target_processes"] = cleaned

    if not config.get("boss_hotkey"):
        config["boss_hotkey"] = DEFAULT_CONFIG["boss_hotkey"]

    config["mouse_lr_boss_trigger"] = bool(
        config.get("mouse_lr_boss_trigger", False)
    )
    try:
        cooldown = int(config.get("mouse_lr_cooldown_ms", 800))
        config["mouse_lr_cooldown_ms"] = max(300, min(5000, cooldown))
    except (TypeError, ValueError):
        config["mouse_lr_cooldown_ms"] = 800

    try:
        interval = int(config.get("poll_interval_ms", 600))
        config["poll_interval_ms"] = max(250, min(3000, interval))
    except (TypeError, ValueError):
        config["poll_interval_ms"] = 600

    return config


def save_config(config: dict[str, Any]) -> None:
    """将配置以原子方式写入本地 JSON 文件。"""
    CONFIG_PATH.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = CONFIG_PATH.with_suffix(".json.tmp")
    with tmp_path.open("w", encoding="utf-8") as f:
        json.dump(config, f, ensure_ascii=False, indent=2)
    os.replace(tmp_path, CONFIG_PATH)


def save_recovery_state(items: list[dict[str, Any]]) -> None:
    """保存当前被隐藏的窗口与静音记录，防止异常强杀后无法恢复。"""
    if not items:
        clear_recovery_state()
        return
    try:
        tmp_path = RECOVERY_STATE_PATH.with_suffix(".json.tmp")
        with tmp_path.open("w", encoding="utf-8") as f:
            json.dump(items, f, ensure_ascii=False, indent=2)
        os.replace(tmp_path, RECOVERY_STATE_PATH)
    except OSError:
        pass


def load_recovery_state() -> list[dict[str, Any]]:
    """读取上次未正常恢复的隐藏窗口记录。"""
    if not RECOVERY_STATE_PATH.exists():
        return []
    try:
        with RECOVERY_STATE_PATH.open("r", encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, list) else []
    except (OSError, json.JSONDecodeError):
        return []


def clear_recovery_state() -> None:
    """清除隐藏状态恢复文件。"""
    try:
        if RECOVERY_STATE_PATH.exists():
            RECOVERY_STATE_PATH.unlink()
    except OSError:
        pass
