# GameFocusBoss

轻量、干净、零侵入的 Windows 游戏防打扰与一键隐藏游戏界面（老板键）小工具。

## v1.3.4 修复说明

- 修复 `show_and_focus_window()` 无条件发送 `SW_RESTORE` 导致已最大化的 Chrome/工作窗口切回时被取消最大化的 Bug：现在仅在 `IsIconic(hwnd)` 为真时才发 `SW_RESTORE`，已最大化且未最小化的窗口仅执行 `BringWindowToTop` + `SetForegroundWindow`。
- 修复 `_recover_orphaned_windows()` 孤立窗口恢复时未透传 `minimize_only` 的问题。
- 切回上一个工作窗口时新增可见性检查（隐藏到托盘且未最小化时回退至显示桌面）。
- 补齐 `hide_target_games()` 中 `switched_hwnd == prev_game_hwnd` 保护，并调整 `shutdown()` 顺序为先恢复窗口再向音频线程发送停止哨兵。

## v1.3.3 热修复说明

- 修复 `main.py` 顶部缺失 `import time as _time` 导致的 `NameError`（此前会造成老板键 `toggle_boss_key()` 隐藏/恢复失效以及前台内存检查静默跳过）。
- 修复 `_check_foreground_once()` 中 `check_target_memory_gb(targets)` 未解包 `(mem_name, mem_gb)` 二元组导致的 `TypeError`。
- 补充发布前静态未定义名称检查与老板键/内存预警回归测试。

## v1.3.2 更新说明（仅最小化默认安全模式 + 防抖防重入 + 开玩前只读体检）

- **默认仅最小化模式（`minimize_only: true`）**：老板键默认仅执行单次异步 `ShowWindowAsync(hwnd, SW_MINIMIZE)`，零重试、无 sleep 阻塞，兼容切地图加载与反作弊机制。
- **`SW_HIDE` 改为可选并带风险警告**：取消勾选“仅最小化不隐藏”时才会改用 `SW_HIDE` 彻底隐藏任务栏图标，界面已附醒目警告（可能触发部分游戏/反作弊静默退出）。
- **800ms 老板键防抖与防重入保护**：`toggle_boss_key()` 在锁内启用 `_boss_busy` 非阻塞防重入与 `800ms` 冷却时间，避免连按或并发触发异常。
- **默认进程与配置迁移（`config_version: 3`）**：默认目标进程纳入 `dragonnestexws_x64.exe`，并通过 `config_version: 3` 平滑迁移旧版配置。
- **开玩前只读环境体检与 90s 内存提醒**：新增“开玩前环境体检”按钮与只读 `run_env_check()`；游戏保持前台时每 `90s` 只读检查目标进程内存，达到 `4.5GB` 且距上次提醒满 `600s` 时仅做温和日志与托盘提示，不干扰游戏。

## v1.3.1 更新说明（彻底零侵入 + 旧配置自动重置 + 输入法/DX9 卡死修复）

- **旧配置自动重置 (`config_version: 2`)**：升级到 v1.3.1 时自动将旧版配置中的高侵入标志重置为安全默认值，避免升级后仍残留旧版钩子/输入法/粘滞键行为。
- **彻底零侵入默认值**：`auto_switch_english_ime`（切入游戏自动切纯英文输入法）和 `disable_sticky_keys`（屏蔽 5 次 Shift 粘滞键弹窗）现均默认 **`False`**，需在界面中手动勾选才会启用。
- **移除启动期系统输入法改动**：不再在启动阶段调用 `LoadKeyboardLayoutW("00000409", KLF_ACTIVATE)`，改为仅在显式启用自动切换英文输入法时通过 `GetKeyboardLayoutList` 懒加载 HKL。
- **DX9 失焦 `WM_INPUTLANGCHANGEREQUEST` 守卫**：仅在启用自动切换英文输入法且本工具确实为该窗口切换过输入法（`switched_hwnd == hwnd`）时，才在失焦/隐藏退出时发送还原输入法请求，避免干扰 DX9 游戏。

## v1.3.0 零侵入默认配置（反作弊友好 / 零卡顿）

从 **v1.3.0** 起，本工具默认以**极简零侵入模式**运行：仅保留系统原生 `RegisterHotKey` 老板键、纯异步 `ShowWindowAsync` 隐藏/恢复窗口、异步进程静音及切回上一个工作窗口；**所有高存在感或可能触发反作弊/杀软启发式误报的功能均改为默认关闭（Opt-in，需在界面手动勾选才会启动对应钩子或轮询线程）**：

| 功能 | v1.3.0 默认状态 | 说明 |
| :--- | :---: | :--- |
| 系统原生老板键（`RegisterHotKey`） | **开启** | 非钩子、低占用、免误报 |
| 纯异步隐藏/恢复（`ShowWindowAsync`） | **开启** | 移除常规触发时的同步 `ShowWindow` 兜底，杜绝阻塞 |
| 隐藏时异步静音游戏进程（后台线程 COM） | **开启** | 不阻塞老板键主流程 |
| 隐藏后切回上一个工作窗口 | **开启** | 原窗口失效时轻量 `PostMessageW` 显示桌面 |
| `Win` 键屏蔽（`WH_KEYBOARD_LL` 低级钩子） | **关闭（Opt-in）** | 关闭时完全不安装钩子，消除 GIL 卡顿与反作弊特征 |
| 聊天输入法自动切换（50Hz `GetAsyncKeyState`） | **关闭（Opt-in）** | 关闭时不启动按键轮询线程 |
| 鼠标左右键同时按触发（40Hz 轮询） | **关闭（Opt-in）** | 关闭时不启动鼠标轮询线程 |
| 自动切换高性能电源计划（`powercfg`） | **关闭（Opt-in）** | 避免触发 `WM_POWERBROADCAST` 掉帧；启用后带 ≥2s 防抖合并 |
| 开机自启动（`HKCU\...\Run`） | **关闭（Opt-in）** | 取消首次启动自动写入注册表，仅在界面勾选后生效 |

## 核心改动摘要（v1.3.0）

- **100% 异步隐藏/恢复与静音**：
  - `hide_window_with_detail()` 移除常规老板键路径的同步 `user32.ShowWindow(hwnd, SW_HIDE)` 兜底，全部采用 `ShowWindowAsync`；对全屏/无边框窗口若首次异步 `SW_HIDE` 仍可见，安全尝试异步 `SW_MINIMIZE` 后再 `SW_HIDE`。
  - `AudioController` 的 `mute_pids()` / `restore_pids()` 移至独立后台串行音频工作线程，避免 COM 枚举卡慢老板键。
- **边界修复与精简**：
  - `find_windows_by_processes()` 避免有标题的小型辅助窗口遮盖无标题的游戏主窗口（按面积优先并保留大尺寸主窗）。
  - `show_desktop()` 移除 `comtypes` `Shell.Application` 依赖，改为轻量 `PostMessageW(FindWindowW("Shell_TrayWnd", None), 0x0111, 419, 0)`。
  - `get_process_name()` 在 Windows 下优先直接调用 `OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION)` + `QueryFullProcessImageNameW`（无高权限掩码），保留 10 秒 TTL 缓存。
  - `hide_target_games()` 正确处理 `self._ime_sm.exit_game()` 返回值。
  - 电源计划切换后台队列增加 ≥2s 冷却与最新状态合并（coalescing），并修复退出游戏时系统调整任务的队列逻辑。

## 获取方式

### 方式一：GitHub Releases 直接下载
- 主程序：**`GameFocusBoss.exe`**（PyInstaller 单文件版）
- 可选免解压版：**`GameFocusBoss-onedir-win64.zip`**（PyInstaller `--onedir` 绿色压缩包，若杀软对单文件解压敏感推荐使用）

### 方式二：GitHub Actions 云端自动编译
打开仓库顶部的 **Actions → Build Windows EXE** 下载对应 Artifacts。

### 方式三：本地一键打包（Python 3.10+）
双击运行 **`build_exe.bat`**，生成 `dist\GameFocusBoss.exe`。

## 安全与防误报说明

- 本工具仅调用 Windows 标准窗口管理、输入法切换、音频会话与全局热键 API，**绝不读取或修改任何游戏进程内存**。
- 使用 PyInstaller 打包的可执行文件偶发可能被部分杀毒软件误报，如遇拦截可尝试绿色解压版 `GameFocusBoss-onedir-win64.zip` 或自行本地构建。

## 历史版本

- **v1.2.1**：移除跨线程 `AttachThreadInput`，引入 `ShowWindowAsync` 优先与无锁 `WH_KEYBOARD_LL` 布尔快照。
- **v1.2.0**：新增智能聊天输入法状态机、粘滞键屏蔽、高性能电源计划切换及默认切回上一个工作窗口。
- **v1.1 / v1.0**：基础游戏防打扰、全局老板键隐藏/恢复与 `%APPDATA%` 持久化配置。

## 开源协议

MIT License
