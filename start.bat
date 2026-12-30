@echo off
chcp 65001 >nul
cd /d "%~dp0"
title 流水账本

set "PY=.venv\Scripts\python.exe"

if not exist "%PY%" (
    echo [1/3] 第一次启动，正在创建运行环境...
    where py >nul 2>nul
    if errorlevel 1 (
        python -m venv .venv
    ) else (
        py -3 -m venv .venv
    )
    if not exist "%PY%" (
        echo.
        echo 创建失败：没找到 Python。请先安装 Python 3.10 或更高版本。
        echo 下载地址 https://www.python.org/downloads/  ^(安装时勾选 Add to PATH^)
        pause
        exit /b 1
    )
)

echo [2/3] 检查依赖...
"%PY%" -c "import fastapi, uvicorn, openpyxl, xlrd, numpy, sklearn, joblib" >nul 2>nul
if errorlevel 1 (
    echo 正在安装依赖，第一次大约 1 分钟，需要联网...
    "%PY%" -m pip install --quiet --upgrade pip
    "%PY%" -m pip install -r requirements.txt -i https://pypi.tuna.tsinghua.edu.cn/simple
    if errorlevel 1 (
        echo.
        echo 依赖安装失败，请检查网络后重试。
        pause
        exit /b 1
    )
)

echo [3/3] 启动...
set PYTHONUTF8=1
set PYTHONIOENCODING=utf-8
"%PY%" run.py
pause
