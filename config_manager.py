"""本地 JSON 配置持久化管理模块。"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

AUTOSTART_REG_PATH = r"Software\Microsoft\Windows\CurrentVersion\Run"
AUTOSTART_VALUE_NAME = "GameFocusBoss"


def get_legacy_app_dir() -> Path:
    """返回旧版应用所在目录（兼容源码运行与 PyInstaller 单文件打包）。"""
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent


def get_app_dir() -> Path:
    """返回持久化配置目录。"""
    if os.name == "nt":
        appdata = os.environ.get("APPDATA")
        if appdata:
            return Path(appdata) / "GameFocusBoss"
        return Path.home() / "AppData" / "Roaming" / "GameFocusBoss"
    return Path.home() / ".config" / "gamefocusboss"


def get_executable_command() -> str:
    """返回用于开机自启动的命令字符串。"""
    if getattr(sys, "frozen", False):
        return f'"{Path(sys.executable).resolve()}"'
    script = Path(__file__).resolve().parent / "main.py"
    return f'"{Path(sys.executable).resolve()}" "{script}"'


CONFIG_PATH = get_app_dir() / "config.json"
RECOVERY_STATE_PATH = get_app_dir() / ".hidden_state.json"

LEGACY_CONFIG_PATH = get_legacy_app_dir() / "config.json"
LEGACY_RECOVERY_STATE_PATH = get_legacy_app_dir() / ".hidden_state.json"

LAST_MIGRATION_MESSAGE: str = ""

# v1.3.2 配置版本：v2->v3 保留用户手动开关，仅强制升级 minimize_only=True 并补充 dragonnestexws_x64.exe。
CURRENT_CONFIG_VERSION = 3

LEGACY_RESET_KEYS = (
    "block_win_key",
    "auto_chat_ime_switch",
    "auto_high_perf_power",
    "mouse_lr_boss_trigger",
    "auto_switch_english_ime",
    "disable_sticky_keys",
)

# v1.3.2 纯零侵入默认配置：仅保留核心安全项（老板键 + 异步隐藏/恢复 + 异步静音 + 切回工作窗口）默认开启，
# 其余所有非必要功能全部改为默认关闭（Opt-in）。
DEFAULT_CONFIG: dict[str, Any] = {
    "config_version": CURRENT_CONFIG_VERSION,
    "target_processes": [
        "DragonNest.exe",
        "dragonnestexws_x64.exe",
        "GenshinImpact.exe",
        "YuanShen.exe",
        "cs2.exe",
        "VALORANT-Win64-Shipping.exe",
    ],
    "auto_focus_mode": True,
    "auto_switch_english_ime": False,
    "auto_chat_ime_switch": False,
    "disable_sticky_keys": False,
    "auto_high_perf_power": False,
    "block_win_key": False,
    "focus_beep": False,
    "boss_hotkey": "Ctrl+Alt+H",
    "mouse_lr_boss_trigger": False,
    "mouse_lr_cooldown_ms": 800,
    "minimize_only": True,
    "mute_on_hide": True,
    "switch_to_disguise": True,
    "disguise_mode": "last_work",  # "last_work" | "desktop" | "process"
    "disguise_process": "chrome.exe",
    "poll_interval_ms": 600,
    "start_minimized": True,
}


def _normalize_config(config: dict[str, Any]) -> dict[str, Any]:
    """规范化配置字段取值。"""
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

    config["auto_focus_mode"] = bool(config.get("auto_focus_mode", True))
    config["auto_switch_english_ime"] = bool(
        config.get("auto_switch_english_ime", False)
    )
    config["auto_chat_ime_switch"] = bool(
        config.get("auto_chat_ime_switch", False)
    )
    config["disable_sticky_keys"] = bool(config.get("disable_sticky_keys", False))
    config["auto_high_perf_power"] = bool(
        config.get("auto_high_perf_power", False)
    )
    config["block_win_key"] = bool(config.get("block_win_key", False))
    config["minimize_only"] = bool(config.get("minimize_only", True))
    config["mute_on_hide"] = bool(config.get("mute_on_hide", True))
    config["switch_to_disguise"] = bool(config.get("switch_to_disguise", True))
    config["start_minimized"] = bool(config.get("start_minimized", True))
    try:
        config["config_version"] = int(config.get("config_version", CURRENT_CONFIG_VERSION))
    except (TypeError, ValueError):
        config["config_version"] = CURRENT_CONFIG_VERSION
    if config.get("disguise_mode") not in ("last_work", "desktop", "process"):
        config["disguise_mode"] = "last_work"
    return config


def load_config() -> dict[str, Any]:
    """加载持久化配置文件；支持从旧版路径自动迁移，不存在时写入默认配置。"""
    global LAST_MIGRATION_MESSAGE
    LAST_MIGRATION_MESSAGE = ""

    config = dict(DEFAULT_CONFIG)
    if CONFIG_PATH.exists():
        try:
            with CONFIG_PATH.open("r", encoding="utf-8") as f:
                loaded = json.load(f)
            if isinstance(loaded, dict):
                missing_keys = [k for k in DEFAULT_CONFIG if k not in loaded]
                config.update(loaded)
                try:
                    raw_ver = int(loaded.get("config_version", 0))
                except (TypeError, ValueError):
                    raw_ver = 0
                if raw_ver < CURRENT_CONFIG_VERSION:
                    if raw_ver < 2:
                        for key in LEGACY_RESET_KEYS:
                            config[key] = False
                    config["minimize_only"] = True
                    procs = config.get("target_processes")
                    if not isinstance(procs, list):
                        procs = list(DEFAULT_CONFIG["target_processes"])
                    if not any(
                        str(p).strip().lower() == "dragonnestexws_x64.exe"
                        for p in procs
                    ):
                        procs.append("dragonnestexws_x64.exe")
                    config["target_processes"] = procs
                    config["config_version"] = CURRENT_CONFIG_VERSION
                    config = _normalize_config(config)
                    save_config(config)
                    LAST_MIGRATION_MESSAGE = (
                        "已升级配置至 v1.3.2：默认开启仅最小化模式并补充 dragonnestexws_x64.exe"
                        if raw_ver >= 2
                        else "检测到旧版配置，已重置高侵入开关为零侵入默认，并升级至 v1.3.2（默认仅最小化并补充 dragonnestexws_x64.exe）"
                    )
                    return config
                if missing_keys:
                    config = _normalize_config(config)
                    save_config(config)
                    LAST_MIGRATION_MESSAGE = (
                        f"已为旧配置自动补全 {len(missing_keys)} 项 v1.3 默认安全配置"
                    )
                    return config
        except (OSError, json.JSONDecodeError):
            pass
    elif LEGACY_CONFIG_PATH.exists() and LEGACY_CONFIG_PATH != CONFIG_PATH:
        try:
            with LEGACY_CONFIG_PATH.open("r", encoding="utf-8") as f:
                loaded = json.load(f)
            if isinstance(loaded, dict):
                config.update(loaded)
            config = _normalize_config(config)
            save_config(config)
            LAST_MIGRATION_MESSAGE = (
                f"已从旧版配置 {LEGACY_CONFIG_PATH} 自动迁移至 {CONFIG_PATH}"
            )
            return config
        except (OSError, json.JSONDecodeError) as exc:
            LAST_MIGRATION_MESSAGE = f"旧版配置迁移失败：{exc}"
    else:
        config = _normalize_config(config)
        try:
            save_config(config)
        except OSError:
            pass
        return config

    return _normalize_config(config)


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
        RECOVERY_STATE_PATH.parent.mkdir(parents=True, exist_ok=True)
        tmp_path = RECOVERY_STATE_PATH.with_suffix(".json.tmp")
        with tmp_path.open("w", encoding="utf-8") as f:
            json.dump(items, f, ensure_ascii=False, indent=2)
        os.replace(tmp_path, RECOVERY_STATE_PATH)
    except OSError:
        pass


def load_recovery_state() -> list[dict[str, Any]]:
    """读取上次未正常恢复的隐藏窗口记录。"""
    target_path = RECOVERY_STATE_PATH
    if not target_path.exists() and LEGACY_RECOVERY_STATE_PATH.exists():
        target_path = LEGACY_RECOVERY_STATE_PATH
    if not target_path.exists():
        return []
    try:
        with target_path.open("r", encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, list) else []
    except (OSError, json.JSONDecodeError):
        return []


def clear_recovery_state() -> None:
    """清除隐藏状态恢复文件。"""
    for path in (RECOVERY_STATE_PATH, LEGACY_RECOVERY_STATE_PATH):
        try:
            if path.exists():
                path.unlink()
        except OSError:
            pass


def is_autostart_enabled() -> bool:
    """检查当前用户 HKCU 注册表是否已开启开机自启动。"""
    if os.name != "nt":
        return False
    try:
        import winreg

        with winreg.OpenKey(
            winreg.HKEY_CURRENT_USER, AUTOSTART_REG_PATH, 0, winreg.KEY_READ
        ) as key:
            value, _ = winreg.QueryValueEx(key, AUTOSTART_VALUE_NAME)
            return bool(str(value).strip())
    except OSError:
        return False


def set_autostart(enabled: bool) -> tuple[bool, str]:
    """设置当前用户 HKCU 注册表开机自启动（无需管理员权限）。"""
    if os.name != "nt":
        return False, "当前系统不支持 Windows HKCU 注册表开机自启动。"
    try:
        import winreg

        with winreg.OpenKey(
            winreg.HKEY_CURRENT_USER,
            AUTOSTART_REG_PATH,
            0,
            winreg.KEY_SET_VALUE | winreg.KEY_READ,
        ) as key:
            if enabled:
                cmd = get_executable_command()
                winreg.SetValueEx(
                    key, AUTOSTART_VALUE_NAME, 0, winreg.REG_SZ, cmd
                )
                return True, f"已开启开机自启动（写入 HKCU 注册表 {AUTOSTART_VALUE_NAME}）。"
            try:
                winreg.DeleteValue(key, AUTOSTART_VALUE_NAME)
            except FileNotFoundError:
                pass
            return True, "已关闭开机自启动。"
    except OSError as exc:
        return False, f"修改开机自启动失败：{exc}"


def open_config_dir() -> tuple[bool, str]:
    """打开配置文件所在目录。"""
    target_dir = CONFIG_PATH.parent
    try:
        target_dir.mkdir(parents=True, exist_ok=True)
        if os.name == "nt":
            os.startfile(str(target_dir))  # type: ignore[attr-defined]
        elif sys.platform == "darwin":
            subprocess.Popen(["open", str(target_dir)])
        else:
            subprocess.Popen(["xdg-open", str(target_dir)])
        return True, f"已打开配置目录：{target_dir}"
    except OSError as exc:
        return False, f"打开配置目录失败：{exc}"
