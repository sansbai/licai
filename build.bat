@echo off
chcp 65001 >nul
cd /d "%~dp0"
title 打包流水账本

set "PY=.venv\Scripts\python.exe"

if not exist "%PY%" (
    echo 找不到运行环境，请先双击 start.bat 完成安装。
    pause
    exit /b 1
)

"%PY%" -c "import PyInstaller" >nul 2>nul
if errorlevel 1 (
    echo 正在安装打包工具 PyInstaller...
    "%PY%" -m pip install --quiet pyinstaller -i https://pypi.tuna.tsinghua.edu.cn/simple
    if errorlevel 1 (
        echo 安装失败，请检查网络后重试。
        pause
        exit /b 1
    )
)

echo [1/3] 清理上次的中间文件...
if exist build rmdir /s /q build
rem 只删旧 exe，不要整目录删 dist：dist\data 里可能有账本数据
if exist "dist\流水账本.exe" del "dist\流水账本.exe" >nul

echo [2/3] 正在打包，大约 1-2 分钟，请不要关闭窗口...
"%PY%" -m PyInstaller liushui.spec --noconfirm
if errorlevel 1 (
    echo.
    echo 打包失败。请把上面的报错内容发给维护者。
    pause
    exit /b 1
)

echo [3/3] 整理产物...
if exist "dist\流水账本.exe" del "dist\流水账本.exe" >nul
move /y "dist\Liushui.exe" "dist\流水账本.exe" >nul

echo.
echo ============================================
echo   完成：dist\流水账本.exe
echo   目录里只有这一个 exe，直接发给别人即可
echo   对方第一次打开是空账本，余额从 0 开始
echo ============================================
echo.
echo   想连自己的账目一起带走？
echo   把项目里的 data 文件夹复制到 exe 旁边即可。
echo ============================================
pause
