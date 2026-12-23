@echo off
chcp 65001 >nul
echo ============================================
echo   GameFocusBoss - Windows 单文件 EXE 打包脚本
echo ============================================
echo.

where python >nul 2>nul
if errorlevel 1 (
    echo [错误] 未检测到 Python，请先安装 Python 3.10+ 并勾选 "Add Python to PATH"。
    pause
    exit /b 1
)

echo [1/3] 正在安装依赖...
python -m pip install --upgrade pip
python -m pip install -r requirements.txt pyinstaller
if errorlevel 1 (
    echo [错误] 依赖安装失败，请检查网络连接。
    pause
    exit /b 1
)

echo.
echo [2/3] 正在使用 PyInstaller 打包单文件可执行程序...
python -m PyInstaller ^
    --noconfirm ^
    --clean ^
    --onefile ^
    --windowed ^
    --name "GameFocusBoss" ^
    --hidden-import "pystray._win32" ^
    --hidden-import "pycaw" ^
    --hidden-import "comtypes" ^
    --hidden-import "comtypes.client" ^
    main.py

if errorlevel 1 (
    echo [错误] 打包失败，请查看上方报错信息。
    pause
    exit /b 1
)

echo.
echo [3/3] 打包完成！
echo 可执行文件位于：dist\GameFocusBoss.exe
echo.
pause
