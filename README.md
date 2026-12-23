# GameFocusBoss

轻量、干净的 Windows 游戏防打扰与一键隐藏游戏界面（老板键）小工具。

## 功能概览

- **自动/手动防打扰（Game Focus Mode）**：检测到配置的游戏进程（如 `DragonNest.exe`）位于前台时自动生效，支持手动锁定开关。
  - 自动切换输入法为纯英文（ENG / 美式键盘），防止按 Shift 闪避/冲刺时误弹中文候选框，切出游戏或退出时自动恢复原输入法。
  - 可选低级键盘钩子屏蔽左/右 Win 键，防止误触弹出开始菜单。
  - 系统托盘红/绿/琥珀色状态图标区分（绿色待机、红色防打扰、琥珀色隐藏中）。
- **一键隐藏游戏界面（老板键）**：默认全局快捷键 `Ctrl+Alt+H`（可在设置界面自由修改）。
  - 使用 Win32 `ShowWindow(SW_HIDE)` 隐藏窗口并从任务栏消失，不终止游戏进程、不掉线。
  - 联动静音目标游戏进程音量（基于 Windows Core Audio / `pycaw`）。
  - 可选自动切到桌面或指定工作窗口（如 `chrome.exe`、`Code.exe`）。
  - 程序退出、崩溃或异常重启时自动恢复所有隐藏窗口与音量。
- **极简设置与持久化**：内置运行窗口勾选器，所有设置保存在本地 `config.json`。

## 两种获取 `GameFocusBoss.exe` 的方式（免写代码）

### 方式一：本地一键打包（推荐，约 1 分钟）

1. 解压压缩包到任意文件夹。
2. 确保电脑已安装 Python 3.10+（安装时勾选 `Add Python to PATH`）。
3. 双击运行 **`build_exe.bat`**，等待自动完成。
4. 在生成的 `dist\GameFocusBoss.exe` 中双击即可运行。

### 方式二：GitHub Actions 云端自动编译（电脑无需安装 Python）

1. 在 GitHub 新建一个仓库，把解压后的所有文件（包含 `.github` 文件夹）上传进去。
2. 进入仓库顶部的 **Actions** 页面，选择 **Build Windows EXE** 并点击 **Run workflow**（首次上传也会自动触发）。
3. 编译完成后，在任务页面底部 **Artifacts** 下载 `GameFocusBoss-Windows-EXE` 即可拿到 `GameFocusBoss.exe`。

## 安全与防误报说明

- 本工具仅调用 Windows 标准窗口管理、输入法切换、音频会话与全局热键 API，**绝不读取或修改任何游戏进程内存**。
- 使用 PyInstaller 打包的单文件 `.exe` 偶发可能被部分杀毒软件误报，如遇拦截可自行在本地运行 `build_exe.bat` 构建或添加信任白名单。

## 开源协议

MIT License
