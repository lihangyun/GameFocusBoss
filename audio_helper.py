"""进程级音频静音控制模块（优先使用 Windows Core Audio / pycaw）。"""

from __future__ import annotations

import logging
import sys
from typing import Iterable

logger = logging.getLogger(__name__)

_IS_WINDOWS = sys.platform == "win32"

try:
    if _IS_WINDOWS:
        import comtypes
        from pycaw.pycaw import AudioUtilities, ISimpleAudioVolume
    else:
        comtypes = None  # type: ignore[assignment]
        AudioUtilities = None  # type: ignore[assignment]
        ISimpleAudioVolume = None  # type: ignore[assignment]
    PYCAW_AVAILABLE = _IS_WINDOWS
except Exception:
    comtypes = None  # type: ignore[assignment]
    AudioUtilities = None  # type: ignore[assignment]
    ISimpleAudioVolume = None  # type: ignore[assignment]
    PYCAW_AVAILABLE = False


class AudioController:
    """安全控制指定 PID 集合的静音状态，并记住原始静音值以便恢复。"""

    def __init__(self) -> None:
        # 记录 {pid: original_is_muted}
        self._original_mute_states: dict[int, bool] = {}

    @property
    def available(self) -> bool:
        return PYCAW_AVAILABLE

    def mute_pids(self, pids: Iterable[int]) -> list[int]:
        """将指定 PID 的音频会话静音，返回实际被静音的 PID 列表。"""
        target_pids = {int(p) for p in pids if p}
        if not target_pids or not PYCAW_AVAILABLE:
            return []

        muted_pids: list[int] = []
        com_inited = False
        try:
            comtypes.CoInitialize()
            com_inited = True
            sessions = AudioUtilities.GetAllSessions()
            for session in sessions:
                proc = getattr(session, "Process", None)
                if proc is None:
                    continue
                try:
                    pid = int(proc.pid)
                except Exception:
                    continue
                if pid not in target_pids:
                    continue

                volume = session._ctl.QueryInterface(ISimpleAudioVolume)
                try:
                    if pid not in self._original_mute_states:
                        self._original_mute_states[pid] = bool(volume.GetMute())
                    volume.SetMute(1, None)
                    muted_pids.append(pid)
                except Exception as exc:
                    logger.warning("静音 PID=%s 失败: %s", pid, exc)
        except Exception as exc:
            logger.warning("枚举音频会话失败（已安全忽略）: %s", exc)
        finally:
            if com_inited:
                try:
                    comtypes.CoUninitialize()
                except Exception:
                    pass
        return muted_pids

    def restore_pids(self, pids: Iterable[int] | None = None) -> int:
        """恢复指定 PID（或全部已记录 PID）的原始静音状态。"""
        if not PYCAW_AVAILABLE:
            self._original_mute_states.clear()
            return 0

        if pids is None:
            target_map = dict(self._original_mute_states)
        else:
            wanted = {int(p) for p in pids if p}
            target_map = {
                pid: state
                for pid, state in self._original_mute_states.items()
                if pid in wanted
            }

        if not target_map:
            return 0

        restored_count = 0
        com_inited = False
        try:
            comtypes.CoInitialize()
            com_inited = True
            sessions = AudioUtilities.GetAllSessions()
            for session in sessions:
                proc = getattr(session, "Process", None)
                if proc is None:
                    continue
                try:
                    pid = int(proc.pid)
                except Exception:
                    continue
                if pid not in target_map:
                    continue

                volume = session._ctl.QueryInterface(ISimpleAudioVolume)
                try:
                    original_muted = 1 if target_map[pid] else 0
                    volume.SetMute(original_muted, None)
                    restored_count += 1
                except Exception as exc:
                    logger.warning("恢复 PID=%s 音量状态失败: %s", pid, exc)
        except Exception as exc:
            logger.warning("恢复音频会话失败（已安全忽略）: %s", exc)
        finally:
            for pid in target_map:
                self._original_mute_states.pop(pid, None)
            if com_inited:
                try:
                    comtypes.CoUninitialize()
                except Exception:
                    pass
        return restored_count
