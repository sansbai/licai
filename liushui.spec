# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller 打包配置：把整个项目压成一个可以双击的 exe。

几个要点：
- static/ 必须以数据文件形式打进去，否则 exe 打开是一片白屏。
- model/ 里是「模型初筛」用的梯度提升树模型（joblib），同样要作为数据文件打进去；
  因此不能再 exclude numpy / scipy / sklearn（之前没用到这些库，现在要用）。
- uvicorn 内部大量使用字符串动态导入（"uvicorn.loops.auto:..."），
  静态分析看不到，得靠 hiddenimports 兜住，否则运行时报 ModuleNotFoundError。
- 这些库项目里根本没用，排掉能把体积压掉一大截。
"""
from PyInstaller.utils.hooks import collect_submodules

hidden = collect_submodules("uvicorn") + collect_submodules("app")

a = Analysis(
    ["run.py"],
    pathex=[],
    binaries=[],
    datas=[("static", "static"), ("model", "model")],
    hiddenimports=hidden,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[
        "tkinter",
        "matplotlib",
        "pandas",
        "IPython",
        "pytest",
        "mcp",
        "PIL",
    ],
    noarchive=False,
)

pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.datas,
    [],
    name="Liushui",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=True,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
)
