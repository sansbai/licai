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
if exist dist rmdir /s /q dist

echo [2/3] 正在打包，大约 1-2 分钟，请不要关闭窗口...
"%PY%" -m PyInstaller liushui.spec --noconfirm
if errorlevel 1 (
    echo.
    echo 打包失败。请把上面的报错内容发给维护者。
    pause
    exit /b 1
)

echo [3/3] 整理产物...
copy /y "dist\Liushui.exe" "dist\流水账本.exe" >nul

echo.
echo ============================================
echo   完成：dist\流水账本.exe
echo   把这一个文件发给别人，双击就能用
echo   数据会存在 exe 旁边的 data 文件夹里
echo ============================================
pause
